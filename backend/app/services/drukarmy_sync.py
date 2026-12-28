"""A DrukArmy take and its order kept at one number (spec drukarmy-progress, §1–§4).

There is no queue of what is to be sent: the difference between the two sides is the work. A take is read,
the numbers say which side changed (``drukarmy_quantity``), one move is made, and the take is read again –
nothing is taken from a write's own answer. Everything sent is an absolute number, so a move cut off in the
middle is made again by whoever reads next, after a restart too. :func:`settle` does it for one take, under
the take's lock; the order's page calls it, and so does the :class:`SyncRuntime`.

No door that changes a line knows of DrukArmy. The runtime looks at the lines of the followed takes once a
minute, and a number of ours counts only when it has stood still for a minute, whoever reads: a line split in
two passes through a number nobody meant.

BamDude asks with the connection of who took the request. Whether that person may still be asked for is seen
before anything goes out (:func:`taker`), for a token's refresh is a request too. After a restore it asks
nothing by itself until an administrator says so (:func:`held`, ``drukarmy_restore``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.core.permissions import Permission
from backend.app.models.archive import PrintArchive
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyTake, DrukArmyVariant
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.schemas.project import ProjectLineUpdate
from backend.app.services import cloud_credentials, drukarmy, drukarmy_connection, drukarmy_news, drukarmy_takes
from backend.app.services.drukarmy_quantity import Move, Sides, decide, ends, printed
from backend.app.services.drukarmy_reading import TakeFacts
from backend.app.services.drukarmy_restore import HELD, MARKER
from backend.app.services.order_line_edit import LineChanged, edit_line
from backend.app.services.order_metrics import grouped_figures
from backend.app.services.order_queue import live_archive_conditions

logger = logging.getLogger(__name__)

SOURCE = "drukarmy"
#: How long our number stands still before anything follows from it.
_QUIET = 60.0
_PASS = 60.0
_ROUND = 30 * 60.0
_RETRY = 5 * 60.0
#: A take is read at most so many times in one go, with a write between two readings.
_READINGS = 3
#: DrukArmy takes back a small take that stood still for two days, and warns after one.
_SAID_IN_WORK_AFTER = timedelta(hours=20)
#: A queue nobody prints is no work: it would hold somebody else's request for ever.
_QUEUE_WAITS = timedelta(days=3)
_STOPS_WITHIN = 10.0

#: What to tell (``drukarmy_news``), and the numbers it names.
type News = tuple[str, dict[str, Any]]

# The next reading may well go through: nothing for the person to do.
_PASSING = ("drukarmy_unreachable", "cloud_credentials_changed")
# The block says it from the connection itself.
_UNCONNECTED = ("drukarmy_not_connected", "drukarmy_ended")
_MAY_NOT = "Who took this request may not change orders."


def _monotonic() -> float:
    return time.monotonic()


@dataclass
class _Seen:
    """Our number of a take, and since when it stands."""

    ours: int
    since: float
    settled: bool = False  # a pass has acted on it; what failed waits for the round

    @property
    def quiet(self) -> bool:
        return _monotonic() - self.since >= _QUIET


_SEEN: dict[int, _Seen] = {}


def _seen(take_id: int, ours: int) -> _Seen:
    seen = _SEEN.get(take_id)
    if seen is None or seen.ours != ours:
        seen = _SEEN[take_id] = _Seen(ours, _monotonic())
    return seen


# --- After a restore -----------------------------------------------------------------------------


async def held(db: AsyncSession) -> bool:
    """Whether BamDude waits for an administrator before it asks DrukArmy anything by itself."""
    return await db.scalar(select(Settings.id).where(Settings.key == HELD)) is not None


async def resume(db: AsyncSession) -> None:
    """Let it ask again; the first round is at the next pass. What was not told of it yet need not be."""
    await db.execute(delete(Settings).where(Settings.key.in_((HELD, MARKER))))
    await db.commit()
    logger.info("DrukArmy: the sync goes on")


# --- Which takes, whose, and where they stand ---------------------------------------------------


async def followed(db: AsyncSession, user_id: int | None = None) -> list[DrukArmyTake]:
    """The takes to keep in step: every one of an active order, for a cancelled one may be restored and a
    fulfilled one added to; and of a completed order while something is still to be shipped."""
    left = and_(
        DrukArmyTake.da_state.is_distinct_from("cancelled"),
        func.coalesce(DrukArmyTake.archived, False).is_(False),
        DrukArmyTake.shipped < DrukArmyTake.reserved,
    )
    query = (
        select(DrukArmyTake)
        .join(Project, Project.id == DrukArmyTake.project_id)
        .where(
            DrukArmyTake.da_id.is_not(None),
            or_(Project.status == "active", and_(Project.status == "completed", left)),
        )
    )
    if user_id is not None:
        query = query.where(DrukArmyTake.user_id == user_id)
    return list(await db.scalars(query.order_by(DrukArmyTake.da_id).execution_options(populate_existing=True)))


async def taker(db: AsyncSession, row: DrukArmyTake) -> User | None:
    """Who took it, if BamDude may still ask for them: active, with the right, and connected to the
    account it was taken with. Nothing is asked to find out."""
    theirs = row.account_code
    user = await db.get(User, row.user_id, populate_existing=True) if row.user_id is not None else None
    if user is None or not user.is_active or not user.has_permission(Permission.DRUKARMY_AUTH):
        return None
    conn = await drukarmy_connection.load(db, user)
    return user if conn.connected and theirs in (None, conn.code) else None


async def product_of(db: AsyncSession, row: DrukArmyTake) -> int | None:
    """The take's product: its line's, and with the line gone the one its files or its variant stand for."""
    if row.line_id is not None:
        line = select(ProjectLine.product_id).where(
            ProjectLine.id == row.line_id, ProjectLine.project_id == row.project_id
        )
        if (product_id := await db.scalar(line)) is not None:
            return product_id
    if row.files:
        made = select(DrukArmyProductFile.da_product_id).where(DrukArmyProductFile.id == row.files[0][0])
    else:
        made = select(DrukArmyVariant.da_product_id).where(DrukArmyVariant.id == row.da_variant_id)
    return await db.scalar(select(DrukArmyProduct.product_id).where(DrukArmyProduct.id == made.scalar_subquery()))


@dataclass(frozen=True)
class Standing:
    sides: Sides
    lines: list[int]  # the numbers of the order's lines that count
    status: str | None  # the order's


async def standing(db: AsyncSession, row: DrukArmyTake) -> Standing:
    """Both sides as they are kept here."""
    product_id = await product_of(db, row)
    lines = await db.execute(
        select(ProjectLine.id, ProjectLine.quantity)
        .where(
            ProjectLine.project_id == row.project_id,
            ProjectLine.product_id == product_id,
            ProjectLine.mode == "product",
        )
        .order_by(ProjectLine.id)
    )
    quantities = dict(lines.tuples().all())
    status = await db.scalar(select(Project.status).where(Project.id == row.project_id))
    sides = Sides(
        state=row.da_state or "",
        archived=bool(row.archived),
        reserved=row.reserved or 0,
        shipped=row.shipped or 0,
        agreed=row.agreed,
        correction=row.correction or 0,
        ours=sum(quantities.values()),
        lines=len(quantities),
        active=status == "active",
    )
    return Standing(sides, list(quantities), status)


# --- One take -------------------------------------------------------------------------------------


async def settle(db: AsyncSession, take_id: int, *, facts: tuple[TakeFacts, datetime] | None = None) -> None:
    """Read a take and carry out what its numbers ask for. ``facts`` – what a list has just said of it, and
    when it was asked. Raises when DrukArmy does not answer or does not show it; what it or the line
    refuses is written beside the take. Its person is told when the take is let go: a slow channel
    holds nobody up."""
    news: list[News] = []
    try:
        async with drukarmy_takes.lock(take_id):
            for left in reversed(range(_READINGS)):
                row = await drukarmy_takes.of_take(db, take_id)
                if row is None or row.project_id is None or (user := await taker(db, row)) is None:
                    await db.commit()
                    return
                try:
                    reading = await drukarmy_takes.look(db, user, take_id, facts)
                except HTTPException as e:
                    await _read_failed(db, take_id, e)
                    raise
                facts = None
                news += _became(reading)
                if not await _move(db, user, take_id, reading.facts, news, may_send=left > 0):
                    return
    finally:
        for what, said in news:
            await drukarmy_news.tell(take_id, what, **said)


def _became(reading: drukarmy_takes.Reading) -> list[News]:
    """What a changed state says to the person. What BamDude did itself was read by who did it."""
    before, facts = reading.before, reading.facts
    if before in (None, facts.state):
        return []
    match facts.state:
        case "accepted" if before in ("application", "rejected"):
            return [("accepted", {})]
        case "rejected":
            return [("rejected", {"verdict": facts.verdict})]
        case "cancelled":
            return [("cancelled", {"shipped": facts.shipped})]
        case "fulfilled" if facts.shipped < facts.reserved:
            return [("closed", {"shipped": facts.shipped, "reserved": facts.reserved})]
    return []


async def _move(
    db: AsyncSession, user: User, take_id: int, facts: TakeFacts, news: list[News], *, may_send: bool
) -> bool:
    """One move by the numbers just read, and what it has to tell added to ``news``. True – DrukArmy was
    written to, and the take is to be read again."""
    row = await drukarmy_takes.of_take(db, take_id)
    stand = await standing(db, row)
    await db.commit()
    sides, trouble, said = stand.sides, None, {}
    decision = decide(sides)
    waits = decision.move is Move.SEND and not _seen(take_id, sides.ours).quiet
    if decision.move is Move.SEND and not waits:
        said["reserved"] = decision.there
    elif decision.move is Move.APPLY:
        trouble = await _apply(user, row, stand.lines[0], sides.ours, decision.here, news)
    elif decision.move is Move.REMEMBER:
        await drukarmy_takes.note(db, take_id, agreed=sides.reserved)
    said |= await _of_the_work(db, row, stand, facts, said.get("reserved", sides.reserved), silent=not said)
    if said and may_send:
        refused = await _send(db, user, row, said)
        if refused is None:
            return True
        trouble = refused
    if trouble != row.trouble:
        await drukarmy_takes.note(db, take_id, trouble=trouble)
    asks = decision.move is Move.ASK or (decision.move is Move.APPLY and trouble is not None)
    news += await _once(db, row, sides, facts, asks=asks, waits=waits)
    return False


async def _once(
    db: AsyncSession, row: DrukArmyTake, sides: Sides, facts: TakeFacts, *, asks: bool, waits: bool
) -> list[News]:
    """What stands until somebody acts, and is told once: a question about two numbers, when ours has stood
    still, and the day DrukArmy cancels a take it was sent nothing for."""
    news, told, pair = [], dict(row.told or {}), [sides.ours, sides.reserved]
    if asks and told.get("asks") != pair and _seen(row.da_id, sides.ours).quiet:
        told["asks"] = pair
        news.append(("asks", {"ours": sides.ours, "theirs": sides.reserved + sides.correction}))
    elif sides.ours == sides.reserved + sides.correction:  # the same two numbers will be another question
        told.pop("asks", None)
    stands_still = row.da_state in ("application", "accepted") and not waits
    if stands_still and (when := ends(facts.updated_at, facts.days)) is not None:
        warned, cancelled = when
        if drukarmy_takes._now() >= warned and told.get("cancels_on") != f"{cancelled:%Y-%m-%d}":
            told["cancels_on"] = f"{cancelled:%Y-%m-%d}"
            news.append(("ends", {"day": cancelled}))
    if told != (row.told or {}):
        await drukarmy_takes.note(db, row.da_id, told=told)
    return news


async def _of_the_work(
    db: AsyncSession, row: DrukArmyTake, stand: Standing, facts: TakeFacts, reserved: int, *, silent: bool
) -> dict[str, Any]:
    """What the order's prints have to say to DrukArmy: how many units are ready, or, when nothing else goes
    out (``silent``), that a take which stands still there is in work here."""
    idle = facts.updated_at is not None and drukarmy_takes._now() - facts.updated_at >= _SAID_IN_WORK_AFTER
    reports = row.da_state == "accepted" and stand.status in ("active", "completed") and stand.lines
    keeps = idle and silent and stand.sides.active and row.da_state in ("application", "accepted")
    if not (reports or keeps):
        return {}
    (order,) = await grouped_figures(db, project_ids=[row.project_id])
    ended = await db.scalar(
        select(func.max(PrintArchive.completed_at)).where(
            PrintArchive.project_id == row.project_id, *live_archive_conditions()
        )
    )
    since = ended or await db.scalar(select(Project.created_at).where(Project.id == row.project_id))
    await db.commit()
    if reports:
        covered = sum(line.covered_units for line in order.lines if line.line_id in stand.lines)
        ready = printed(
            covered, row.printed or 0, reserved, stand.sides.shipped, stand.sides.correction, row.sent_printed
        )
        if ready is not None:
            return {"printed": ready}
    queued = order.prints_queued > 0 and drukarmy_takes._now() - since < _QUEUE_WAITS
    checked = facts.photos and row.da_state == "application"
    return {"touch": True} if keeps and (order.prints_in_progress > 0 or queued or checked) else {}


async def _send(db: AsyncSession, user: User, row: DrukArmyTake, said: dict[str, Any]) -> str | None:
    """Send DrukArmy what changed here, its numbers written down before they go; why it did not take them."""
    take_id = row.da_id
    notes = {}
    if "reserved" in said:
        notes |= {"sent_reserved": said["reserved"], "sent_at": drukarmy_takes._now()}
    if "printed" in said:
        notes["sent_printed"] = said["printed"]
    before = {name: getattr(row, name) for name in notes}
    if notes:
        await drukarmy_takes.note(db, take_id, **notes)

    async def change(token: str) -> None:
        try:
            await drukarmy.change(token, take_id, **said)
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: take %s: %s", take_id, e)

    try:
        await drukarmy_connection.ask(db, user, change)
    except HTTPException as e:  # nothing was changed there
        if before:
            await drukarmy_takes.note(db, take_id, **before)
        if _code(e) in (*_PASSING, *_UNCONNECTED):
            raise
        return _words(e)
    logger.info("DrukArmy: take %s of user %s: sent %s", take_id, user.id, said)
    return None


async def _apply(user: User, row: DrukArmyTake, line_id: int, ours: int, quantity: int, news: list[News]) -> str | None:
    """Make the line what DrukArmy says, in a transaction of its own; why it could not be."""
    if not user.has_permission(Permission.ORDERS_UPDATE):
        return _MAY_NOT
    take_id, agreed = row.da_id, row.reserved
    async with database.async_session() as db:
        actor = await db.get(User, user.id)
        await db.commit()
        try:
            data = ProjectLineUpdate(quantity=quantity)
            await edit_line(db, row.project_id, line_id, data, actor=actor, creds=None, source=SOURCE, expected=ours)
            await drukarmy_takes.note(db, take_id, agreed=agreed)
        except LineChanged:  # somebody was quicker: the next pass decides anew
            await db.rollback()
        except HTTPException as e:
            await db.rollback()
            logger.info("DrukArmy: take %s: the line stays %s, not %s: %s", take_id, ours, quantity, _words(e))
            return _words(e)
        else:
            logger.info("DrukArmy: take %s: order %s follows, %s now", take_id, row.project_id, quantity)
            news.append(("changed", {"was": ours, "now": quantity}))
    return None


async def _read_failed(db: AsyncSession, take_id: int, error: HTTPException) -> None:
    """Keep the words of a refusal its person can do something about."""
    await db.rollback()
    if _code(error) not in (*_PASSING, *_UNCONNECTED):
        await drukarmy_takes.note(db, take_id, trouble=_words(error))


async def _ended(take_id: int, error: HTTPException) -> None:
    """A connection found ended is told of once: nobody is asked for with it again."""
    if _code(error) == "drukarmy_ended":
        await drukarmy_news.tell(take_id, "disconnected")


def _code(error: HTTPException) -> str | None:
    return error.detail.get("error") if isinstance(error.detail, dict) else None


def _words(error: HTTPException) -> str:
    detail = error.detail
    return str(detail["message"] if isinstance(detail, dict) else detail)


# --- By itself ---------------------------------------------------------------------------------------


class SyncRuntime:
    """BamDude's own passes: over its lines once a minute, over each person's takes every half an hour."""

    def __init__(self) -> None:
        self.admitting = False
        self._first = 0.0
        self._due: dict[int, float] = {}  # person → when their round is
        self._retried: set[int] = set()
        self._turn = asyncio.Lock()  # held while a pass runs
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self.admitting, self._first = True, _monotonic() + _RETRY
        self._task = asyncio.create_task(self._run(), name="drukarmy-sync")

    def close_admission(self) -> None:
        """No other take is begun until the process starts anew."""
        self.admitting = False

    async def quiesce_for_restore(self, timeout: float = 60.0) -> bool:
        """Wait for the take being settled; the rest are left. False – it is still going."""
        self.close_admission()
        try:
            async with asyncio.timeout(timeout), self._turn:
                return True
        except TimeoutError:
            return False

    async def stop(self) -> None:
        """The call under way is let to its end: a pair of tokens cut off between DrukArmy and the
        database would be a lost connection."""
        await self.quiesce_for_restore(_STOPS_WITHIN)
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=5)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(_PASS)
            try:
                await self.tick()
            except Exception:
                logger.exception("DrukArmy: a pass failed")

    def _open(self) -> bool:
        return self.admitting and cloud_credentials.admission_open()

    async def tick(self) -> None:
        async with self._turn:
            if not self._open():
                return
            async with database.async_session() as db:
                if await held(db):
                    return
            people = await self._lines()
            for user_id in self._due.keys() - people:
                del self._due[user_id]
            for user_id in sorted(people):
                if self._open() and _monotonic() >= self._due.setdefault(user_id, self._first):
                    self._after(user_id, await self._round(user_id))

    async def _lines(self) -> set[int]:
        """Settle the takes whose number here has just stood still for long enough. Whose takes are followed."""
        async with database.async_session() as db:
            stands = [(row, (await standing(db, row)).sides) for row in await followed(db)]
        for take_id in _SEEN.keys() - {row.da_id for row, _ in stands}:
            del _SEEN[take_id]
        for row, sides in stands:
            seen = _seen(row.da_id, sides.ours)
            if seen.settled or not seen.quiet:
                continue
            seen.settled = True
            if self._open() and _asks_for_a_reading(row, sides) and not await self._settled(row.da_id):
                self._due[row.user_id] = min(self._due.get(row.user_id, self._first), _monotonic() + _RETRY)
        return {row.user_id for row, _ in stands if row.user_id is not None}

    async def _round(self, user_id: int) -> bool:
        """Every followed take of a person: one request for the fifty newest, one for each that is not
        among them. False – DrukArmy did not answer."""
        async with database.async_session() as db:
            user, numbers = None, []
            for row in await followed(db, user_id):
                if (found := await taker(db, row)) is not None:
                    user = found
                    numbers.append(row.da_id)
            if user is None:
                return True
            asked_at = drukarmy_takes._now()
            try:
                shown = {facts.take_id: facts for facts in await drukarmy_takes.newest(db, user)}
            except HTTPException as e:
                for number in numbers:
                    await _read_failed(db, number, e)
                await _ended(numbers[0], e)
                return _code(e) not in _PASSING
        answered = True
        for number in numbers:
            if not self._open():
                break
            facts = shown.get(number)
            answered &= await self._settled(number, (facts, asked_at) if facts is not None else None)
        return answered

    async def _settled(self, take_id: int, facts: tuple[TakeFacts, datetime] | None = None) -> bool:
        """Settle one take. One that fails does not hold the others; False – it is worth another try soon."""
        try:
            async with database.async_session() as db:
                await settle(db, take_id, facts=facts)
        except HTTPException as e:
            logger.info("DrukArmy: take %s was not settled: %s", take_id, _words(e))
            await _ended(take_id, e)
            return _code(e) not in _PASSING
        except Exception:
            logger.exception("DrukArmy: take %s was not settled", take_id)
        return True

    def _after(self, user_id: int, answered: bool) -> None:
        """When this person's next round is: without an answer soon, and then with everybody's pace."""
        soon = not answered and user_id not in self._retried
        if soon:
            self._retried.add(user_id)
        elif answered:
            self._retried.discard(user_id)
        self._due[user_id] = _monotonic() + (_RETRY if soon else _ROUND)


def _asks_for_a_reading(row: DrukArmyTake, sides: Sides) -> bool:
    """Whether our number asks for anything that is not done or told yet."""
    move = decide(sides).move
    told = (row.told or {}).get("asks")
    return move in (Move.SEND, Move.REMEMBER) or (move is Move.ASK and told != [sides.ours, sides.reserved])


sync_runtime = SyncRuntime()
