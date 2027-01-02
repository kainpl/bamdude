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

What a person decides on the order's page (:func:`choose`, :func:`prolong`) goes with the same connection,
whoever presses, and only by the numbers the page showed.

A take is also what its parcels are reported to (``drukarmy_reports``, spec drukarmy-shipping). They go in the
same turn, after the numbers: a quantity raised here first, or the report would close a take there is work in.
Their photos go for minutes, so only the runtime sends them, at once when somebody has just asked for it
(:meth:`SyncRuntime.hurry`); a page never waits for that. A report outlives its order, and then it is all that
is looked after.

Before that there is its test print (``drukarmy_samples``, spec drukarmy-quality). A pass keeps what the curator
says of it and sends nothing of it: a video goes for minutes, and the takes of other people would wait. Its files
go from a task beside the passes, one for a take, and the passes leave that take alone meanwhile.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.core.auth import RequestCredentials
from backend.app.core.permissions import Permission
from backend.app.i18n.api_errors import refusal_language, translate_sentence
from backend.app.models.archive import PrintArchive
from backend.app.models.drukarmy import (
    DrukArmyProduct,
    DrukArmyReport,
    DrukArmySample,
    DrukArmyTake,
)
from backend.app.models.library import LibraryFile
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.stock_issue import StockIssue
from backend.app.models.user import User
from backend.app.schemas.drukarmy import DrukArmyAsk, DrukArmyOrder, DrukArmyOrderTake, DrukArmyRestore
from backend.app.schemas.drukarmy_report import DrukArmyReportIn
from backend.app.schemas.drukarmy_sample import DrukArmySampleIn, DrukArmySampleWindow
from backend.app.schemas.project import ProjectLineUpdate
from backend.app.services import (
    cloud_credentials,
    drukarmy,
    drukarmy_check,
    drukarmy_connection,
    drukarmy_news,
    drukarmy_parcels,
    drukarmy_reports,
    drukarmy_samples,
    drukarmy_shipping,
    drukarmy_takes,
)
from backend.app.services.drukarmy_connection import _refusal, code_of, words_of
from backend.app.services.drukarmy_quantity import Move, Sides, decide, ends, printed
from backend.app.services.drukarmy_reading import TakeFacts, verdict
from backend.app.services.drukarmy_restore import HELD, MARKER
from backend.app.services.drukarmy_sampling import fresh_words
from backend.app.services.entity_codes import code_for
from backend.app.services.order_fulfilment import lock_order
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
_READINGS = 6
#: How many times a page's answer is put together when the take is read meanwhile.
_TOLD_ANEW = 3
#: How often the files of a take are compared with DrukArmy's.
_FILES = timedelta(days=1)
#: How often a take is read that only the rating of a parcel is awaited of.
_RATINGS = timedelta(days=1)
#: DrukArmy takes back a small take that stood still for two days, and warns after one.
_SAID_IN_WORK_AFTER = timedelta(hours=20)
#: A queue nobody prints is no work: it would hold somebody else's request for ever.
_QUEUE_WAITS = timedelta(days=3)
_STOPS_WITHIN = 10.0

#: What to tell (``drukarmy_news``), and the numbers it names.
type News = tuple[str, dict[str, Any]]
#: What somebody has just pressed: its kind and its row.
type Only = tuple[Literal["report", "sample"], int]

# The next reading may well go through: nothing for the person to do.
_PASSING = ("drukarmy_unreachable", "cloud_credentials_changed")
# The block says it from the connection itself.
UNCONNECTED = ("drukarmy_not_connected", "drukarmy_ended")


def _monotonic() -> float:
    return time.monotonic()


@dataclass
class _Seen:
    """Our number of a take, and since when it stands."""

    ours: int
    since: float
    settled: bool = False  # a pass has acted on it; what failed waits for the round
    closed: tuple[str | None, bool] | None = None  # the same for the archive: what was owed when one did

    @property
    def quiet(self) -> bool:
        return _monotonic() - self.since >= _QUIET


_SEEN: dict[int, _Seen] = {}


def _seen(take_id: int, ours: int) -> _Seen:
    seen = _SEEN.get(take_id)
    if seen is None or seen.ours != ours:
        seen = _SEEN[take_id] = _Seen(ours, _monotonic())
    return seen


#: The takes DrukArmy did not answer about when it was asked last. Nothing is kept of that: after a start the
#: first pass tells.
_NO_ANSWER: set[int] = set()


def _not_answered(take_id: int, error: HTTPException) -> None:
    if code_of(error) == "drukarmy_unreachable":
        _NO_ANSWER.add(take_id)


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
    fulfilled one added to; of a completed order while something is still to be shipped; and whatever became
    of its order, one with a report or a waybill that DrukArmy does not have, or on its way into the archive."""
    left = and_(
        DrukArmyTake.da_state.is_distinct_from("cancelled"),
        func.coalesce(DrukArmyTake.archived, False).is_(False),
        DrukArmyTake.shipped < DrukArmyTake.reserved,
    )
    reports = select(DrukArmyReport.take_id).where(
        or_(
            DrukArmyReport.state.in_(("waiting", "asking")),
            DrukArmyReport.id.in_(drukarmy_reports.waybill_to_tell()),
        )
    )
    query = (
        select(DrukArmyTake)
        .outerjoin(Project, Project.id == DrukArmyTake.project_id)
        .where(
            DrukArmyTake.da_id.is_not(None),
            or_(
                Project.status == "active",
                and_(Project.status == "completed", left),
                and_(Project.status.in_(("completed", "cancelled")), DrukArmyTake.closing.is_(None)),
                DrukArmyTake.closing == "due",
                DrukArmyTake.id.in_(reports),
            ),
        )
    )
    if user_id is not None:
        query = query.where(DrukArmyTake.user_id == user_id)
    return list(await db.scalars(query.order_by(DrukArmyTake.da_id).execution_options(populate_existing=True)))


async def awaited(db: AsyncSession, user_id: int | None = None) -> list[DrukArmyTake]:
    """The takes with a parcel nobody has rated yet that were not read for a day, whatever became of their
    orders: where the parcel is, and what the recipient made of it, is all that is still to be known."""
    now, read_at = drukarmy_takes._now(), DrukArmyTake.read_at
    query = select(DrukArmyTake).where(
        DrukArmyTake.da_id.is_not(None),
        DrukArmyTake.id.in_(drukarmy_reports.unrated()),
        or_(read_at.is_(None), read_at <= now - _RATINGS, read_at > now),  # the clock was set back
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
    """The take's product, where it can be told."""
    found = await _products_of(db, row)
    return found.pop() if len(found) == 1 else None


async def _products_of(db: AsyncSession, row: DrukArmyTake, as_one: Collection[int] = ()) -> set[int]:
    """The products the take can be of: its line's, and with the line gone the one its order was made of.
    ``as_one`` – as if these were one product already, known by the smallest of their numbers."""

    def one(products: Iterable[int | None]) -> set[int]:
        return {min(as_one) if n in as_one else n for n in products if n is not None}

    if row.line_id is not None:
        line = select(ProjectLine.product_id).where(
            ProjectLine.id == row.line_id, ProjectLine.project_id == row.project_id
        )
        if (product_id := await db.scalar(line)) is not None:
            return one([product_id])
    if row.da_product_id is None:  # older than m339, which could not tell: any of the order's that came from there
        ordered = set(await db.scalars(select(ProjectLine.product_id).where(ProjectLine.project_id == row.project_id)))
        theirs = select(DrukArmyProduct.product_id).where(DrukArmyProduct.product_id.in_({*ordered, *as_one}))
        return one(ordered) & one(await db.scalars(theirs))
    return one(await db.scalars(select(DrukArmyProduct.product_id).where(DrukArmyProduct.id == row.da_product_id)))


@dataclass(frozen=True)
class Standing:
    sides: Sides
    lines: list[int]  # the numbers of the order's lines that count
    status: str | None  # the order's


async def standing(db: AsyncSession, row: DrukArmyTake) -> Standing:
    """Both sides as they are kept here."""
    product_id = await product_of(db, row)
    return await _stands(db, row, await _counted(db, row, {product_id} - {None}), row.agreed)


async def _counted(db: AsyncSession, row: DrukArmyTake, products: Collection[int]) -> dict[int, int]:
    """The lines of its order a take of these products counts, with their numbers."""
    lines = await db.execute(
        select(ProjectLine.id, ProjectLine.quantity)
        .where(
            ProjectLine.project_id == row.project_id,
            ProjectLine.product_id.in_(products),
            ProjectLine.mode == "product",
        )
        .order_by(ProjectLine.id)
    )
    return dict(lines.tuples().all())


async def _stands(db: AsyncSession, row: DrukArmyTake, counted: dict[int, int], agreed: int | None) -> Standing:
    status = await db.scalar(select(Project.status).where(Project.id == row.project_id))
    sides = Sides(
        state=row.da_state or "",
        archived=bool(row.archived),
        reserved=row.reserved or 0,
        shipped=row.shipped or 0,
        agreed=agreed,
        correction=row.correction or 0,
        ours=sum(counted.values()),
        lines=len(counted),
        active=status == "active",
    )
    return Standing(sides, list(counted), status)


@dataclass(frozen=True)
class OfBoth:
    """A take that would count other lines of its order if two products became one."""

    row: DrukArmyTake
    ours: int  # what those lines ask for
    lines: int
    ask: DrukArmyAsk | None  # what its person would be asked then


async def _now_and_then(db: AsyncSession, both: set[int]) -> list[tuple[DrukArmyTake, set[int], set[int]]]:
    """The takes of the orders with either product, by their numbers there: what each can be of now, and what
    once ``both`` are one. The code of either is the one product's then, and a take may be known by it alone."""
    ordered = select(ProjectLine.project_id).where(ProjectLine.product_id.in_(both))
    takes = select(DrukArmyTake).where(DrukArmyTake.project_id.in_(ordered), DrukArmyTake.da_id.is_not(None))
    rows = (await db.scalars(takes.order_by(DrukArmyTake.da_id))).all()
    return [(row, await _products_of(db, row), await _products_of(db, row, both)) for row in rows]


async def of_both(db: AsyncSession, first_id: int, second_id: int) -> list[OfBoth]:
    """The takes whose number would change by itself if these two products became one. A take counts every
    line of its product in the order: the lines of the other would be of it too. So would they for one whose
    own line is gone, for one that could be of either, and for one that nothing in its order is of yet."""
    both, found = {first_id, second_id}, []
    for row, now, then in await _now_and_then(db, both):
        if then != {min(both)}:
            continue  # of neither, or it still cannot be told
        counted = await _counted(db, row, both)
        if counted != await _counted(db, row, now if len(now) == 1 else ()):
            stand = await _stands(db, row, counted, None)
            found.append(OfBoth(row, stand.sides.ours, len(counted), await _asked(db, row, stand)))
    return found


async def of_a_third(db: AsyncSession, first_id: int, second_id: int) -> dict[int, int]:
    """The takes of another product, known only as the one of PrintArmy's in their order: if these two became
    one, that would be of PrintArmy's too, and nobody could tell any more. Take → its product."""
    takes = await _now_and_then(db, {first_id, second_id})
    return {row.da_id: min(now) for row, now, then in takes if len(now) == 1 and len(then) > 1}


# --- What the order's page is told ----------------------------------------------------------------


async def block(
    db: AsyncSession, project_id: int, reader: User, sees: Callable[[LibraryFile], bool]
) -> DrukArmyOrder | None:
    """What an order knows of the request it was made of, from what is kept; None – an ordinary order. All of it is of
    one reading of the take: a page stops asking once nothing is on its way, and a figure of the reading before would
    stay there."""
    for _ in range(_TOLD_ANEW):
        row = await drukarmy_takes.of_order(db, project_id)
        if row is None:
            return None
        read_at = row.read_at
        told = await _block(db, row, reader, sees)
        if await db.scalar(select(DrukArmyTake.read_at).where(DrukArmyTake.project_id == project_id)) == read_at:
            break
    return told


async def _block(
    db: AsyncSession, row: DrukArmyTake, reader: User, sees: Callable[[LibraryFile], bool]
) -> DrukArmyOrder:
    paused = await held(db)
    take = await _shown(db, row, reader, paused=paused)
    order = await drukarmy_takes.block(db, row, reader, sees, take=take, sync_held=paused)
    product_id = await product_of(db, row)
    parcels = await drukarmy_parcels.of_order(db, row, reader, product_id=product_id, connected=take.connected)
    sends = sync_runtime.sends_sample(row.da_id)
    goes = take.connected and (not paused or sends)
    check = await drukarmy_check.of_order(db, row, reader, connected=take.connected, goes=goes, sends=sends)
    return order.model_copy(update={**parcels, "check": check})


async def _shown(db: AsyncSession, row: DrukArmyTake, reader: User, *, paused: bool) -> DrukArmyOrderTake:
    stand, connected = await standing(db, row), await taker(db, row) is not None
    decision = decide(stand.sides)
    goes = decision.move is Move.SEND and connected and not paused and row.trouble is None
    cancels_on = (row.told or {}).get("cancels_on")
    return DrukArmyOrderTake(
        take_id=row.da_id,
        state=row.da_state,
        reserved=row.reserved,
        printed=row.printed,
        shipped=row.shipped,
        read_at=row.read_at,
        ours=stand.sides.ours if stand.lines else None,
        correction=row.correction or 0,
        ask=await _asked(db, row, stand),
        sending=decision.there if goes else None,
        no_answer=row.da_id in _NO_ANSWER,
        trouble=translate_sentence(row.trouble, refusal_language()) if row.trouble else None,
        cancels_on=date.fromisoformat(cancels_on) if cancels_on else None,
        connected=connected,
        can_refuse=row.user_id == reader.id and row.da_state not in drukarmy_takes.OVER,
        restore=_restorable(row, stand) if row.user_id == reader.id and connected else None,
    )


def _restorable(row: DrukArmyTake, stand: Standing) -> DrukArmyRestore | None:
    """What a cancelled take of an active order may be brought back with; None – there is nothing to print."""
    sides = stand.sides
    quantity = sides.ours - sides.correction
    if sides.state != "cancelled" or not sides.active or not sides.lines or quantity <= sides.shipped:
        return None
    # DrukArmy brings it back as a fulfilled one then, and only a request that still wants makers opens it.
    closed = sides.shipped > 0 and row.request_state != "confirmed"
    return DrukArmyRestore(quantity=quantity, then="closed" if closed else "work")


async def _asked(db: AsyncSession, row: DrukArmyTake, stand: Standing) -> DrukArmyAsk | None:
    """What a person has to decide of an order and its take, if anything."""
    sides, theirs = stand.sides, max(0, (row.reserved or 0) + (row.correction or 0))
    if sides.state == "cancelled":
        # What was issued of an order stays issued, whatever became of the take.
        issued = select(func.coalesce(func.sum(ProjectLine.issued), 0)).where(ProjectLine.id.in_(stand.lines))
        left = max(theirs, await db.scalar(issued))
        if not sides.active or (left and left >= sides.ours):
            return None
        adopt = left if left and sides.lines == 1 else None
        return DrukArmyAsk(why="cancelled" if left else "nothing_left", theirs=left, keep=False, adopt=adopt)
    if stand.status == "completed":
        waits = sum(parcel.quantity for parcel in await drukarmy_reports.on_the_way(db, row.da_id))
        if sides.archived or sides.shipped + waits >= sides.reserved:
            return None
        # It made what it made: more than that is news, and otherwise less went there than was taken.
        raised = sides.agreed is None or sides.reserved > sides.agreed
        why = "reopen" if sides.lines and theirs > sides.ours and raised else "left"
        closes = None  # DrukArmy closes only what has something shipped and is not to be made better
        if sides.shipped and sides.state != "rejected":
            closes = "waits" if waits else "now"
        return DrukArmyAsk(why=why, theirs=theirs, keep=False, adopt=None, close=closes)
    decision = decide(sides)
    if decision.move is not Move.ASK and not (decision.move is Move.APPLY and row.trouble):
        return None
    why = decision.why or "trouble"
    return DrukArmyAsk(
        why=why,
        theirs=theirs,
        keep=decision.there is not None,
        adopt=decision.here,
        stays_closed=why == "finished" and row.request_state != "confirmed",
    )


# --- What a person decides ------------------------------------------------------------------------


async def choose(
    db: AsyncSession,
    actor: User,
    creds: RequestCredentials,
    project_id: int,
    side: Literal["here", "there"],
    *,
    ours: int,
    theirs: int,
) -> None:
    """Make both sides the order's quantity (``here``) or DrukArmy's (``there``), if they still are what the
    person was shown."""
    async with _pressed(db, actor, project_id) as (take_id, user, news):
        news += _became(await drukarmy_takes.look(db, user, take_id))
        row = await drukarmy_takes.of_take(db, take_id)
        stand = await standing(db, row)
        ask = await _asked(db, row, stand)
        await db.commit()
        if ask is None or (stand.sides.ours, ask.theirs) != (ours, theirs):
            raise _numbers_changed()
        if side == "here" and ask.keep:
            there = decide(stand.sides).there
            said: dict[str, Any] = {"reserved": there}
            if stand.sides.archived and there > stand.sides.shipped:
                said["archived"] = False  # one in work there would be cancelled at once
            await _send(db, user, row, said)
        elif side == "there" and ask.adopt is not None:
            data = ProjectLineUpdate(quantity=ask.adopt)
            try:
                await edit_line(db, project_id, stand.lines[0], data, actor=actor, creds=creds, expected=ours)
            except LineChanged as e:
                await db.rollback()
                raise _numbers_changed() from e
            await db.commit()
            # What a person has just chosen is no number of a line being edited.
            _SEEN[take_id] = _Seen(ask.adopt, _monotonic() - _QUIET)
        else:
            raise _numbers_changed()


async def close(db: AsyncSession, actor: User, project_id: int, *, reserved: int, shipped: int) -> None:
    """Close the take of a completed order with less shipped than taken, if the numbers still are what the
    person was shown: the rest goes back to the request, and the take stays a fulfilled one, not a cancelled."""
    async with _pressed(db, actor, project_id) as (take_id, user, news):
        news += _became(await drukarmy_takes.look(db, user, take_id))
        row = await drukarmy_takes.of_take(db, take_id)
        stand = await standing(db, row)
        ask = await _asked(db, row, stand)
        await db.commit()
        if ask is None or ask.close is None or (stand.sides.reserved, stand.sides.shipped) != (reserved, shipped):
            raise _numbers_changed()
        if ask.close == "waits":
            raise _refusal(
                409,
                "drukarmy_report_waits",
                "A parcel of this take is still on its way to PrintArmy. Close the take once its report is there.",
            )
        await _send(db, user, row, {"reserved": shipped, "archived": True})


async def restore(db: AsyncSession, actor: User, project_id: int, *, ours: int) -> None:
    """Bring a cancelled take back with the order's quantity, if it still is what the person was shown. Only for
    who took it: it is their promise again. DrukArmy brings back no more than was shipped, so the number goes
    right after it; cut off between the two, a person is asked about it as about any other."""
    await drukarmy_takes.own_take(db, actor, project_id)
    async with _pressed(db, actor, project_id) as (take_id, user, news):
        news += _became(await drukarmy_takes.look(db, user, take_id))
        row = await drukarmy_takes.of_take(db, take_id)
        stand = await standing(db, row)
        await db.commit()
        if (back := _restorable(row, stand)) is None or stand.sides.ours != ours:
            raise _numbers_changed()

        async def bring_back(token: str) -> None:
            try:
                await drukarmy.restore(token, take_id)
            except drukarmy.AnswerLost as e:
                logger.warning("DrukArmy: take %s: %s", take_id, e)

        await drukarmy_connection.ask(db, user, bring_back)
        if (await drukarmy_takes.look(db, user, take_id)).facts.state == "cancelled":
            raise _refusal(502, "drukarmy_unreachable", "PrintArmy did not answer. Try again later.")
        logger.info("DrukArmy: user %s brought back take %s", user.id, take_id)
        await _send(db, user, await drukarmy_takes.of_take(db, take_id), {"reserved": back.quantity, "archived": False})


async def prolong(db: AsyncSession, actor: User, project_id: int) -> None:
    """Tell DrukArmy that a take is in work, though nothing of it is to be seen."""
    async with _pressed(db, actor, project_id) as (take_id, user, _):
        await _send(db, user, await drukarmy_takes.of_take(db, take_id), {"touch": True})


@asynccontextmanager
async def _pressed(db: AsyncSession, actor: User, project_id: int) -> AsyncIterator[tuple[int, User, list[News]]]:
    """A person acts on an order's take with the connection of who took it: under the take's lock, and
    the take is settled after it. Gives its number, who took it and a list for what is to be told."""
    row = await drukarmy_takes.made_of(db, project_id)
    take_id, user = row.da_id, await taker(db, row)
    await db.commit()
    if user is None:
        raise disconnected()
    news: list[News] = []
    try:
        async with drukarmy_takes.lock_soon(take_id):
            yield take_id, user, news
        await settle(db, take_id, by_person=True)
    except HTTPException as e:
        if code_of(e) not in UNCONNECTED:
            raise
        if actor.id != user.id:
            await _ended(take_id, e)
        raise disconnected() from e
    finally:
        for what, facts in news:
            await drukarmy_news.tell(take_id, what, **facts)


def _numbers_changed() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "drukarmy_numbers_changed",
            "message": "The numbers have changed since. Look at them again.",
        },
    )


def disconnected() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "drukarmy_taker_disconnected",
            "message": "BamDude cannot reach PrintArmy for who took this request: they have to connect it again.",
        },
    )


# --- One take -------------------------------------------------------------------------------------


async def settle(
    db: AsyncSession,
    take_id: int,
    *,
    facts: tuple[TakeFacts, datetime] | None = None,
    by_person: bool = False,
    only: Only | None = None,
    sample: bool = False,
) -> None:
    """Read a take and carry out what its numbers, its test print and its parcels ask for. ``facts`` – what a
    list has just said of it, and when it was asked. ``by_person`` – somebody waits for it: no report is sent.
    ``sample`` – its test print goes, if it has one on its way; else only what the curator says of it is kept.
    ``only`` – this report or test print goes and nothing else is written there. Raises when DrukArmy does not
    answer or does not show it; what it or the line refuses is written beside the take or the report. Its person
    is told when the take is let go: a slow channel holds nobody up."""
    news: list[News] = []
    kind, number = only or (None, None)
    by_itself = only is None and not await held(db)  # what nobody pressed waits after a restore
    await db.commit()
    try:
        async with drukarmy_takes.lock_soon(take_id) if by_person else drukarmy_takes.lock(take_id):
            steps = len(await drukarmy_reports.on_the_way(db, take_id))
            steps += await drukarmy_samples.left(db, take_id) if sample else 0
            for left in reversed(range(_READINGS + steps)):
                row, parcels = await drukarmy_takes.of_take(db, take_id), await drukarmy_reports.on_the_way(db, take_id)
                if row is None or (user := await taker(db, row)) is None:
                    await db.commit()
                    return
                try:
                    # A list asked for a moment ago says nothing of what was sent since.
                    reading = await drukarmy_takes.look(db, user, take_id, None if parcels else facts)
                except HTTPException as e:
                    await _read_failed(db, take_id, e)
                    raise
                _NO_ANSWER.discard(take_id)
                fresh, facts, may_send = facts is None or bool(parcels), None, left > 0
                news += _became(reading)
                if only is None and row.project_id is not None:
                    ships = drukarmy_reports.ready(parcels)
                    if await _move(db, user, take_id, reading.facts, news, may_send=may_send, ships=ships):
                        continue
                goes = may_send and sample and (by_itself or kind == "sample")
                mine = number if kind == "sample" else None
                if await drukarmy_samples.advance(db, user, reading.facts, may_send=goes, only=mine):
                    continue
                if by_itself and await drukarmy_reports.waybills(db, user, reading.facts, may_send=may_send):
                    continue
                uploads, mine = may_send and not by_person and kind != "sample", number if kind == "report" else None
                if await drukarmy_reports.advance(db, user, reading.facts, may_send=uploads, only=mine):
                    continue
                if by_itself and await _close(db, user, take_id, reading.facts, may_send=may_send, fresh=fresh):
                    continue
                return
    except HTTPException as e:
        _not_answered(take_id, e)
        raise
    finally:
        for what, said in news:
            await drukarmy_news.tell(take_id, what, **said)


async def _close(db: AsyncSession, user: User, take_id: int, facts: TakeFacts, *, may_send: bool, fresh: bool) -> bool:
    """A take that is over goes into DrukArmy's archive with its order, once, when all its parcels are there: one
    still in work would be cancelled by that. The taken number goes with it, so only one read just now
    (``fresh``) will do. True – the take is to be read again."""
    row = await drukarmy_takes.of_take(db, take_id)
    status = await db.scalar(select(Project.status).where(Project.id == row.project_id))
    waits = bool(await drukarmy_reports.on_the_way(db, take_id))
    over = drukarmy_shipping.over(facts.state, facts.reserved, facts.shipped)
    closing = drukarmy_shipping.closing(status, row.closing, over=over, waits=waits)
    if closing == "due" and facts.archived:
        closing = "done"
    if closing != row.closing:
        await drukarmy_takes.note(db, take_id, closing=closing)
    await db.commit()
    if closing != "due" or not over or waits or not may_send:
        return False
    if fresh:
        try:
            await _send(db, user, row, {"reserved": facts.reserved, "archived": True})
        except HTTPException as e:
            if code_of(e) in (*_PASSING, *UNCONNECTED):
                raise
            logger.info("DrukArmy: take %s was not archived: %s", take_id, words_of(e))
            return False
    return True


async def report(
    db: AsyncSession, project_id: int, issue: StockIssue | None, data: DrukArmyReportIn, *, actor: User
) -> DrukArmyReport:
    """Write down that a dispatch note of an order is to be told to DrukArmy, in the caller's transaction."""
    take = await drukarmy_takes.made_of(db, project_id)
    return await drukarmy_reports.intend(db, take, issue, await product_of(db, take), data, actor=actor)


async def report_note(db: AsyncSession, project_id: int, issue_id: int, data: DrukArmyReportIn, *, actor: User) -> int:
    """The same for a note that is there already and has no report, whatever became of its order since."""
    take_id = (await drukarmy_takes.made_of(db, project_id)).da_id
    await db.commit()
    async with drukarmy_takes.lock_soon(take_id):
        await lock_order(db, project_id)
        issue = await _note_of(db, project_id, issue_id)
        take = await drukarmy_takes.made_of(db, project_id)
        made = (await drukarmy_reports.intend(db, take, issue, await product_of(db, take), data, actor=actor)).id
        await db.commit()
    return made


async def _note_of(db: AsyncSession, project_id: int | None, issue_id: int) -> StockIssue:
    issue = await db.scalar(select(StockIssue).where(StockIssue.id == issue_id, StockIssue.project_id == project_id))
    if issue is None:
        raise HTTPException(status_code=404, detail="Dispatch note not found")
    return issue


async def report_there(
    db: AsyncSession, project_id: int, issue: StockIssue | None, report_id: int, *, actor: User
) -> DrukArmyReport:
    """A dispatch note just made is of a report that is on DrukArmy's site already, in the caller's transaction."""
    take = await drukarmy_takes.made_of(db, project_id)
    return await drukarmy_reports.bind(db, take, report_id, issue, await product_of(db, take), actor=actor)


async def is_note(db: AsyncSession, report_id: int, issue_id: int, *, actor: User) -> None:
    """The same for a note that is there already: somebody says that the parcel is one."""
    async with drukarmy_reports.pressed(db, report_id, "there") as row:
        take = await db.get(DrukArmyTake, row.take_id, populate_existing=True)
        issue = await _note_of(db, take.project_id, issue_id)
        await drukarmy_reports.bind(db, take, report_id, issue, await product_of(db, take), actor=actor)


async def hurry(db: AsyncSession, report_id: int) -> None:
    """Commit what a person has just decided about a report, and see to it now, beside their request."""
    await _hurry(db, DrukArmyReport, ("report", report_id))


async def _hurry(db: AsyncSession, model: type[DrukArmyReport] | type[DrukArmySample], what: Only) -> None:
    take = select(DrukArmyTake.da_id).join(model, model.take_id == DrukArmyTake.id).where(model.id == what[1])
    take_id = await db.scalar(take)
    await db.commit()
    if take_id is not None:
        sync_runtime.hurry(take_id, what)


async def press_sample(db: AsyncSession, project_id: int, data: DrukArmySampleIn, *, actor: User) -> int:
    """Write down that a test print of an order goes to DrukArmy's curator, and commit."""
    take_id = (await drukarmy_takes.made_of(db, project_id)).da_id
    await db.commit()
    async with drukarmy_takes.lock_soon(take_id):
        await lock_order(db, project_id)
        take = await drukarmy_takes.made_of(db, project_id)
        made = (await drukarmy_samples.press(db, take, data, actor=actor)).id
        await db.commit()
    return made


#: Why the window could not read the take, when it is not that PrintArmy did not answer.
_NOT_READ = {"drukarmy_busy": None, "drukarmy_ended": "disconnected", "drukarmy_not_connected": "disconnected"}


async def sample_window(db: AsyncSession, project_id: int, *, printers: Collection[int] | None) -> DrukArmySampleWindow:
    """What the window of a test print opens with. The take is read first, with the connection of who took it whoever
    opens it: what is written there is replaced by what the window says. Raises when nobody waits for one."""
    row, not_read = await drukarmy_takes.made_of(db, project_id), None
    take_id = row.da_id
    if await held(db):
        not_read = "held"
    elif await taker(db, row) is None:
        not_read = "disconnected"
    elif not sync_runtime.sends_sample(take_id):  # it goes for minutes, and is read there
        try:
            await settle(db, take_id, by_person=True)
        except HTTPException as e:
            await _ended(take_id, e)
            not_read = _NOT_READ.get(code_of(e), "no_answer")
    row = await drukarmy_takes.made_of(db, project_id)
    await drukarmy_samples.is_wanted(db, row)
    return await drukarmy_check.window(db, row, not_read=not_read, printers=printers)


async def hurry_sample(db: AsyncSession, sample_id: int) -> None:
    """The same as :func:`hurry` for a test print."""
    await _hurry(db, DrukArmySample, ("sample", sample_id))


async def _files(db: AsyncSession, take_id: int) -> None:
    """Once a day, while a take and its order are in work: tell its person what DrukArmy has changed of its files."""
    row, now = await drukarmy_takes.of_take(db, take_id), drukarmy_takes._now()
    in_work = row is not None and row.project_id is not None and row.da_state not in drukarmy_takes.OVER
    in_work = in_work and await db.scalar(select(Project.status).where(Project.id == row.project_id)) == "active"
    due = in_work and row.files and (row.files_checked_at is None or now - row.files_checked_at >= _FILES)
    user = await taker(db, row) if due else None
    await db.commit()
    if user is None:
        return
    news = await drukarmy_takes.compare_files(db, user, take_id)
    if news.renewed:
        await drukarmy_news.tell(take_id, "files", names=", ".join(news.renewed))
    if news.list_differs:
        await drukarmy_news.tell(take_id, "list", **news.list_differs)


def _became(reading: drukarmy_takes.Reading) -> list[News]:
    """What a changed state says to the person. What BamDude did itself was read by who did it."""
    before, facts = reading.before, reading.facts
    if before in (None, facts.state):
        return []
    match facts.state:
        case "accepted" if before in ("application", "rejected"):
            return [("accepted", {})]
        case "rejected":
            words = fresh_words(facts.check.words, reading.words_before)
            return [("rejected", {"verdict": verdict(facts.check, words)})]
        case "cancelled":
            return [("cancelled", {"shipped": facts.shipped})]
        case "fulfilled" if facts.shipped < facts.reserved:
            return [("closed", {"shipped": facts.shipped, "reserved": facts.reserved})]
    return []


async def _move(
    db: AsyncSession, user: User, take_id: int, facts: TakeFacts, news: list[News], *, may_send: bool, ships: bool
) -> bool:
    """One move by the numbers just read, and what it has to tell added to ``news``. True – DrukArmy was
    written to, and the take is to be read again. ``ships`` – a report goes next: a larger number of ours is no
    longer being typed then, and it goes first, for the report alone would close the take."""
    row = await drukarmy_takes.of_take(db, take_id)
    stand = await standing(db, row)
    await db.commit()
    sides, trouble, said = stand.sides, None, {}
    decision, stands = decide(sides), _seen(take_id, sides.ours).quiet
    stands = stands or (ships and decision.move is Move.SEND and decision.there > sides.reserved)
    waits = decision.move is Move.SEND and not stands
    if decision.move is Move.SEND and stands:
        said["reserved"] = decision.there
    elif decision.move is Move.APPLY:
        trouble = await _apply(user, row, stand.lines[0], sides.ours, decision.here, news)
    elif decision.move is Move.REMEMBER and stands:
        await drukarmy_takes.note(db, take_id, agreed=sides.reserved)
    # A line being typed or split covers as little of its prints as its number says.
    counts = stands or decision.move in (Move.NOTHING, Move.APPLY)
    reserved = said.get("reserved", sides.reserved)
    said |= await _of_the_work(db, row, stand, facts, reserved, counts=counts, silent=not said)
    if said and may_send:
        try:
            await _send(db, user, row, said)
            return True
        except HTTPException as e:
            if code_of(e) in (*_PASSING, *UNCONNECTED):
                raise
            trouble = words_of(e)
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
    in_work = row.da_state in ("application", "accepted")
    warned, cancelled = (ends(facts.updated_at, facts.days) if in_work else None) or (None, None)
    if warned is None or drukarmy_takes._now() < warned:
        told.pop("cancels_on", None)
    elif not waits and told.get("cancels_on") != (day := f"{drukarmy_news.here(cancelled):%Y-%m-%d}"):
        told["cancels_on"] = day
        news.append(("ends", {"day": cancelled}))
    if told != (row.told or {}):
        await drukarmy_takes.note(db, row.da_id, told=told)
    return news


async def _of_the_work(
    db: AsyncSession, row: DrukArmyTake, stand: Standing, facts: TakeFacts, reserved: int, *, counts: bool, silent: bool
) -> dict[str, Any]:
    """What the order's prints have to say to DrukArmy: how many units are ready (``counts`` – the lines can
    say it), or, when nothing else goes out (``silent``), that a take which stands still there is in work here."""
    idle = facts.updated_at is not None and drukarmy_takes._now() - facts.updated_at >= _SAID_IN_WORK_AFTER
    reports = counts and _reports(row, stand)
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
        ready = _ready(row, stand, {line.line_id: line.covered_units for line in order.lines}, reserved)
        if ready is not None:
            return {"printed": ready}
    queued = order.prints_queued > 0 and drukarmy_takes._now() - since < _QUEUE_WAITS
    checked = facts.photos and row.da_state == "application"
    return {"touch": True} if keeps and (order.prints_in_progress > 0 or queued or checked) else {}


def _reports(row: DrukArmyTake, stand: Standing) -> bool:
    """DrukArmy is told how many units the order has ready."""
    return row.da_state == "accepted" and stand.status in ("active", "completed") and bool(stand.lines)


def _ready(row: DrukArmyTake, stand: Standing, covered: Mapping[int, int], reserved: int) -> int | None:
    units = sum(covered.get(line_id, 0) for line_id in stand.lines)
    return printed(units, row.printed or 0, reserved, stand.sides.shipped, stand.sides.correction, row.sent_printed)


async def would_say(db: AsyncSession, row: DrukArmyTake, covered: Mapping[int, int]) -> int | None:
    """The printed number BamDude would send for an order with so many units ready (line → units); None – none."""
    stand = await standing(db, row)
    return _ready(row, stand, covered, stand.sides.reserved) if _reports(row, stand) else None


async def _send(db: AsyncSession, user: User, row: DrukArmyTake, said: dict[str, Any]) -> None:
    """Send DrukArmy what changed here, its numbers written down before they go. Raises when it did not
    take them."""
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
    except HTTPException:  # nothing was changed there
        if before:
            await drukarmy_takes.note(db, take_id, **before)
        raise
    logger.info("DrukArmy: take %s of user %s: sent %s", take_id, user.id, said)


async def _apply(user: User, row: DrukArmyTake, line_id: int, ours: int, quantity: int, news: list[News]) -> str | None:
    """Make the line what DrukArmy says, in a transaction of its own; why it could not be."""
    take_id, agreed, may = row.da_id, row.reserved, user.has_permission(Permission.ORDERS_UPDATE)
    async with database.async_session() as db:
        actor = await db.get(User, user.id)
        await db.commit()
        try:
            if not may:
                raise HTTPException(status_code=403, detail="Who took this request may not change orders.")
            data = ProjectLineUpdate(quantity=quantity)
            await edit_line(db, row.project_id, line_id, data, actor=actor, creds=None, source=SOURCE, expected=ours)
            await drukarmy_takes.note(db, take_id, agreed=agreed)
        except LineChanged:  # somebody was quicker: the next pass decides anew
            await db.rollback()
        except HTTPException as e:
            await db.rollback()
            logger.info("DrukArmy: take %s: the line stays %s, not %s: %s", take_id, ours, quantity, words_of(e))
            return words_of(e)
        else:
            logger.info("DrukArmy: take %s: order %s follows, %s now", take_id, row.project_id, quantity)
            news.append(("changed", {"was": ours, "now": quantity}))
    return None


async def _read_failed(db: AsyncSession, take_id: int, error: HTTPException) -> None:
    """Keep the words of a refusal its person can do something about, and let its reports wait."""
    await db.rollback()
    _not_answered(take_id, error)
    if code_of(error) not in (*_PASSING, *UNCONNECTED):
        await drukarmy_takes.note(db, take_id, trouble=words_of(error))
    await drukarmy_reports.not_read(db, take_id, error)
    await drukarmy_samples.not_read(db, take_id, error)


async def _ended(take_id: int, error: HTTPException) -> None:
    """A connection found ended is told of once: nobody is asked for with it again."""
    if code_of(error) == "drukarmy_ended":
        await drukarmy_news.tell(take_id, "disconnected")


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
        #: Beside the passes: what somebody has just asked for, and the test prints.
        self.hurried: set[asyncio.Task] = set()
        self._shown: dict[asyncio.Task, int] = {}  # of those the test prints, each with its take

    def start(self) -> None:
        self.admitting, self._first = True, _monotonic() + _RETRY
        drukarmy_samples.open_uploads()
        self._task = asyncio.create_task(self._run(), name="drukarmy-sync")

    def close_admission(self) -> None:
        """No other take is begun until the process starts anew."""
        self.admitting = False

    async def quiesce_for_restore(self, timeout: float = 60.0) -> bool:
        """Wait for what is being settled; the rest is left. A file of a test print is cut off: it goes for
        minutes, and is looked for before it goes again. False – it is still going, and so is the sync."""
        was, self.admitting = self.admitting, False
        await drukarmy_samples.close_uploads()
        try:
            async with asyncio.timeout(timeout), self._turn:
                if self.hurried:
                    await asyncio.wait(self.hurried)
                return True
        except TimeoutError:
            self.admitting = was
            if was:
                drukarmy_samples.open_uploads()
            return False

    async def stop(self) -> None:
        """The call under way is let to its end: a pair of tokens cut off between DrukArmy and the
        database would be a lost connection. So this comes before the credentials' doors close. A second
        call finds nothing to stop."""
        await self.quiesce_for_restore(_STOPS_WITHIN)
        self.close_admission()
        await drukarmy_samples.close_uploads()
        tasks = {self._task, *self.hurried} - {None}
        for task in tasks:  # a report cut off here is looked for before it is sent again
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=5)

    def hurry(self, take_id: int, what: Only) -> None:
        """Settle a take now for a report or a test print somebody has just asked for, who does not wait for it.
        Held after a restore, that one goes and nothing else. With the runtime closed the next pass will do."""
        if self._open():
            self._beside(take_id, what)

    def sends_sample(self, take_id: int) -> bool:
        """Whether the test print of a take is going now: it is in one pair of hands for as long as that takes."""
        return take_id in self._shown.values()

    def _beside(self, take_id: int, pressed: Only | None = None) -> None:
        sample = pressed is None or pressed[0] == "sample"
        task = asyncio.create_task(
            self._settled(take_id, pressed=pressed, sample=sample),
            name="drukarmy-sample" if sample else "drukarmy-report",
        )
        self.hurried.add(task)
        task.add_done_callback(self.hurried.discard)
        if sample:
            self._shown[task] = take_id
            task.add_done_callback(self._shown.pop)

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
            await self._tell_unsent()

    async def _lines(self) -> set[int]:
        """Settle the takes whose number here has just stood still for long enough, those with a report to send,
        and those whose order was just closed, and let the test prints go. Whose takes are followed."""
        async with database.async_session() as db:
            stands = [(row, await standing(db, row)) for row in await followed(db)]
            ship = await drukarmy_reports.due(db)
            people = {row.user_id for row in await awaited(db)}
            await drukarmy_samples.end_closed(db)
            shown = await drukarmy_samples.due(db)
            await db.commit()
        ours = {row.da_id for row, _ in stands}
        _NO_ANSWER.intersection_update(ours)
        for take_id in _SEEN.keys() - ours:
            del _SEEN[take_id]
        silent: set[int | None] = set()  # whose DrukArmy did not answer: their other parcels wait a minute more
        for row, stand in stands:
            if self.sends_sample(row.da_id):
                continue
            seen, owed = _seen(row.da_id, stand.sides.ours), _owes_the_archive(row, stand)
            changed = not seen.settled and seen.quiet and _asks_for_a_reading(row, stand.sides)
            changed = changed or (owed is not None and owed != seen.closed)
            seen.settled, seen.closed = seen.settled or seen.quiet, owed
            ships = row.da_id in ship and row.user_id not in silent
            if not (changed or ships) or not self._open() or await self._settled(row.da_id):
                continue
            silent.add(row.user_id)
            if changed:
                self._due[row.user_id] = min(self._due.get(row.user_id, self._first), _monotonic() + _RETRY)
        for row, _ in stands:
            if row.da_id in shown and row.user_id not in silent and self._open() and not self.sends_sample(row.da_id):
                self._beside(row.da_id)
        return (people | {row.user_id for row, _ in stands}) - {None}

    async def _tell_unsent(self) -> None:
        """Tell of the reports and the test prints that do not go, each once, when everything was tried."""
        news = []
        async with database.async_session() as db:
            for take_id, row in await drukarmy_reports.unsent(db):
                reason, take = row.reason, await drukarmy_takes.of_take(db, take_id)
                if await taker(db, take) is None:
                    reason = words_of(disconnected())
                note = code_for("dispatch_note", row.issue_id)
                facts = {"note": note, "quantity": row.quantity, "reason": reason, "asks": row.state == "asking"}
                news.append((take_id, "unsent", facts))
            for take_id, row in await drukarmy_samples.unsent(db):
                reason, take = row.reason, await drukarmy_takes.of_take(db, take_id)
                if await taker(db, take) is None:
                    reason = words_of(disconnected())
                news.append((take_id, "sample_unsent", {"reason": reason}))
            await db.commit()
        for take_id, what, facts in news:
            await drukarmy_news.tell(take_id, what, **facts)

    async def _round(self, user_id: int) -> bool:
        """Every followed take of a person, and those read once a day: one request for the fifty newest, one for
        each that is not among them. False – DrukArmy did not answer."""
        async with database.async_session() as db:
            user, numbers = None, []
            for row in [*await followed(db, user_id), *await awaited(db, user_id)]:
                if row.da_id not in numbers and (found := await taker(db, row)) is not None:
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
                return code_of(e) not in _PASSING
        answered = True
        for number in numbers:
            if not self._open():
                break
            if self.sends_sample(number):
                continue
            facts = shown.get(number)
            answered &= await self._settled(number, (facts, asked_at) if facts is not None else None, files=True)
        return answered

    async def _settled(
        self,
        take_id: int,
        facts: tuple[TakeFacts, datetime] | None = None,
        *,
        files: bool = False,
        pressed: Only | None = None,
        sample: bool = False,
    ) -> bool:
        """Settle one take, and look after its ``files``. ``pressed`` – what somebody has just asked for.
        ``sample`` – its test print goes. One that fails does not hold the others; False – it is worth another
        try soon."""
        try:
            async with database.async_session() as db:
                only = pressed if pressed is not None and await held(db) else None
                await settle(db, take_id, facts=facts, only=only, sample=sample)
                if files:
                    await _files(db, take_id)
        except HTTPException as e:
            logger.info("DrukArmy: take %s was not settled: %s", take_id, words_of(e))
            await _ended(take_id, e)
            return code_of(e) not in _PASSING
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


def _owes_the_archive(row: DrukArmyTake, stand: Standing) -> tuple[str | None, bool] | None:
    """What of a take's way into the archive is to be seen to now: its order was closed since, or it is over."""
    sides = stand.sides
    over = drukarmy_shipping.over(sides.state, sides.reserved, sides.shipped)
    since = row.closing is None and stand.status in ("completed", "cancelled")
    return (row.closing, over) if since or (row.closing == "due" and over) else None


sync_runtime = SyncRuntime()
