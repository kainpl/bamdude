"""Taking a DrukArmy request, and the order made of it (spec drukarmy-orders, §3).

The one writer of ``drukarmy_takes``.

A take is sent once. The press first writes its intent: a row without a number, holding the numbers of
the takes the person already has for the request. The database lets one stand per person and request.
When the answer is lost, the take is looked for among the person's takes – what is not among those
numbers is the new one – and nothing is sent again before that look. Only a press closes an intent:
reading the strip closed it once, and the next press, which found nothing open, took it all again.

An answer may be lost after BamDude too, and the page that waited for it reloaded or left for another
device. So a press names the takes its person was told of: what they have besides is told, not added to.

What is taken stays taken. Everything after it, from reading the take to the order's line, may fail and
be tried again: the take has its number and no order then, and :func:`unordered` offers it. The order
is made of the take and its file list, never of the request's card: DrukArmy stops showing one that
needs nobody else.

A take is not for ever: its person corrects it, ships it, gives it back or takes the request once more,
here or on DrukArmy's site. A take that is over stands in nobody's way, and what became of the one an
order was made of is read (:func:`look`) and told.

A reading settles what it alone can tell (spec drukarmy-progress, §2–§4). What a recipient found
defective is counted from the rated reports and only moves the correction: nobody prints it again.
What both sides last stood at is forgotten as soon as anything but the taken number changed with it,
for then nobody can say who changed what, and a person is asked. One take is read and changed by one
caller at a time: whoever does holds :func:`lock`.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from typing import Any, NamedTuple, NoReturn

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.i18n import current_language
from backend.app.models.customer import Customer
from backend.app.models.drukarmy import (
    FINISHED_REPORTS,
    DrukArmyProduct,
    DrukArmyProductFile,
    DrukArmyReport,
    DrukArmyTake,
    DrukArmyVariant,
)
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.product import Product
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.schemas.drukarmy import (
    DrukArmyChangesLine,
    DrukArmyHeld,
    DrukArmyLinkIn,
    DrukArmyOption,
    DrukArmyOrder,
    DrukArmyOrderFile,
    DrukArmyOrderIn,
    DrukArmyOrderTake,
    DrukArmyOwnTake,
    DrukArmyTakeOut,
    DrukArmyText,
    DrukArmyUnorderedTake,
)
from backend.app.schemas.product import PartPrintParams
from backend.app.schemas.project import BatchProductLineIn, BatchStockIn
from backend.app.services import (
    combination_gate,
    drukarmy,
    drukarmy_catalog,
    drukarmy_connection,
    drukarmy_files,
    drukarmy_folders,
    drukarmy_shipping,
    finished_stock,
    line_intake,
    order_journal,
    part_stock,
)
from backend.app.services.drukarmy_catalog import Followed
from backend.app.services.drukarmy_connection import _refusal, ask
from backend.app.services.drukarmy_files import CopyState, Job
from backend.app.services.drukarmy_lists import KINDS, Change, Was, changes, holds_other, said_now, version_key
from backend.app.services.drukarmy_reading import (
    Report,
    SpecFile,
    TakeFacts,
    card_infill,
    card_pictures,
    discarded,
    in_language,
    kept_check,
    read_report,
    report_sent,
    shared_material,
    spec_files,
    take_facts,
    variant_name,
)
from backend.app.services.library_file_preparation import Held
from backend.app.services.library_folder_access import FolderActor
from backend.app.services.product_gate import ProductBusy

logger = logging.getLogger(__name__)

_REQUEST_PAGE = "https://app.drukarmy.org.ua/print-tasks/{}"
_CUSTOMER_NAMES = {"uk": "ДрукАрмія", "en": "PrintArmy"}
_CUSTOMER_SETTING = "drukarmy_customer_id"
_PRIORITIES = {"low": "low", "high": "high", "urgent": "urgent"}  # their medium is our normal
OVER = ("cancelled", "fulfilled")
# A write whose answer was lost may still be carried out for so long.
_LANDS_WITHIN = timedelta(hours=1)
# The photos of a parcel go for minutes; whoever presses something meanwhile waits so many seconds.
_PATIENCE = 20.0

# Who is taking what right now, in this process: (person, request).
_RUNNING: set[tuple[int, int]] = set()
# Orders are made one by one: two takes of one product would make its folder twice.
_MAKING: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def making() -> asyncio.Lock:
    return _MAKING.setdefault(asyncio.get_running_loop(), asyncio.Lock())


# A take's lock lives while somebody holds it or waits for it.
_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, weakref.WeakValueDictionary[int, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def lock(take_id: int) -> asyncio.Lock:
    """Held from the first question about a take to the last write of its answer. Never asked for
    under :func:`making`: that one comes after it."""
    return _LOCKS.setdefault(asyncio.get_running_loop(), weakref.WeakValueDictionary()).setdefault(
        take_id, asyncio.Lock()
    )


@asynccontextmanager
async def lock_soon(take_id: int) -> AsyncIterator[None]:
    """The same for a person, who is told when it takes long. With no transaction open."""
    mine = lock(take_id)
    try:
        await asyncio.wait_for(mine.acquire(), _PATIENCE)
    except TimeoutError:
        raise _refusal(
            409,
            "drukarmy_busy",
            "BamDude is sending PrintArmy a parcel or a test print of this take. Try again in a minute.",
        ) from None
    try:
        yield
    finally:
        mine.release()


# --- Taking ------------------------------------------------------------------------------


async def take(
    db: AsyncSession,
    actor: FolderActor,
    request_id: int,
    quantity: int,
    wish: DrukArmyOrderIn,
    *,
    known: Iterable[int],
    authority: Any,
    from_stock: bool,
) -> DrukArmyTakeOut:
    """Take so many of a request, beside the ``known`` takes of it, and make the order. After DrukArmy
    has given it, a failure is a word in the answer and no refusal: the person has it."""
    running = (actor.user.id, request_id)
    if running in _RUNNING:
        _refuse_running()
    _RUNNING.add(running)
    try:
        number = await _take(db, actor, request_id, quantity, frozenset(known))
        if isinstance(number, DrukArmyTakeOut):
            return number
        try:
            project_id = await order(db, actor, number, wish, authority=authority, from_stock=from_stock)
        except Exception as e:
            await db.rollback()
            return DrukArmyTakeOut(state="taken", take_id=number, reason=_why(number, e))
        return DrukArmyTakeOut(state="ordered", take_id=number, project_id=project_id)
    finally:
        _RUNNING.discard(running)


def _refuse_running() -> NoReturn:
    raise _refusal(409, "drukarmy_take_running", "You are already taking this print request.")


def _why(number: int, error: Exception) -> str:
    if not isinstance(error, HTTPException):
        logger.error("DrukArmy: no order was made of take %s", number, exc_info=error)
        error = HTTPException(status_code=500, detail="BamDude could not make the order.")
    detail = error.detail
    return detail["message"] if isinstance(detail, dict) else str(detail)


async def _take(
    db: AsyncSession, actor: FolderActor, request_id: int, quantity: int, known: frozenset[int]
) -> int | DrukArmyTakeOut:
    """The number of the take, or the answer without one."""
    user, user_id = actor.user, actor.user.id
    await drukarmy_folders.check(db, actor)
    account = await _account(db, user)
    shown = await _shown(db, user, request_id=request_id)
    # One left from before: what it made is used, and nothing is sent.
    for intent in await _intents(db, user_id, request_id):
        if (found := await _settle(db, intent, account, shown)) is not None:
            return found
    open_ones = [facts for facts in shown if _is_open(facts)]
    if any(facts.take_id not in known for facts in open_ones):
        orders = await _orders_of(db, open_ones)
        own = [
            DrukArmyOwnTake(take_id=t.take_id, reserved=t.reserved, shipped=t.shipped, project_id=orders.get(t.take_id))
            for t in open_ones
        ]
        return DrukArmyTakeOut(state="already", own=own)

    # The request's smallest batch is a wish: DrukArmy gives less, and makers agree on less with the curator.
    intent = DrukArmyTake(
        request_id=request_id,
        user_id=user_id,
        account_code=account,
        asked=quantity,
        known_ids=[facts.take_id for facts in shown],
    )
    db.add(intent)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        _refuse_running()

    async def send(token: str) -> int | None:
        try:
            return await drukarmy.take(token, request_id, quantity)
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: user %s, request %s: %s", user_id, request_id, e)
            return None

    try:
        _, number = await ask(db, user, send)
    except HTTPException:  # nothing was taken
        await _forget(db, intent.id)
        raise
    if number is None:
        try:
            number = await _made_by(db, intent, await _shown(db, user, request_id=request_id))
        except HTTPException:
            number = None
    if number is None:  # nobody can say whether there is one, and the intent stays
        return DrukArmyTakeOut(state="lost")
    await _found(db, intent.id, number)
    logger.info("DrukArmy: user %s took %s of request %s: take %s", user_id, quantity, request_id, number)
    return number


async def _account(db: AsyncSession, user: User) -> str | None:
    """Whose account it is there; refuses a person without a connection."""
    conn = await drukarmy_connection.load(db, user)
    if not (conn.connected and conn.code):
        conn = await drukarmy_connection.account(db, user)
    return conn.code


async def _shown(
    db: AsyncSession,
    user: User,
    *,
    request_id: int | None = None,
    archived: bool | None = None,
    pages: int | None = None,
) -> list[TakeFacts]:
    """The person's takes, the newest first. What is no print take is passed over."""
    _, rows = await ask(
        db, user, lambda token: drukarmy.takes(token, request_id=request_id, archived=archived, pages=pages)
    )
    found = []
    for row in rows:
        try:
            found.append(take_facts(row))
        except drukarmy.DrukArmyError as e:
            logger.debug("DrukArmy: %s", e)
    return found


async def newest(db: AsyncSession, user: User) -> list[TakeFacts]:
    """The person's last takes, by one request."""
    return await _shown(db, user, pages=1)


# --- An intent -----------------------------------------------------------------------------


async def _intents(db: AsyncSession, user_id: int, request_id: int) -> list[DrukArmyTake]:
    query = select(DrukArmyTake).where(
        DrukArmyTake.user_id == user_id, DrukArmyTake.request_id == request_id, DrukArmyTake.da_id.is_(None)
    )
    return list(await db.scalars(query.order_by(DrukArmyTake.id).execution_options(populate_existing=True)))


async def _settle(db: AsyncSession, intent: DrukArmyTake, account: str | None, shown: list[TakeFacts]) -> int | None:
    """Close an intent for the press that comes after it: the take it made is this press's now, or it
    goes. Another account's takes say nothing of it, and its own will be in the strip when it is back."""
    ours = None in (intent.account_code, account) or intent.account_code == account
    number = await _made_by(db, intent, shown) if ours else None
    if number is None:
        await _forget(db, intent.id)
    else:
        await _found(db, intent.id, number)
    return number


async def _made_by(db: AsyncSession, intent: DrukArmyTake, shown: list[TakeFacts]) -> int | None:
    """The take that was not there before the press: the one of the asked quantity, else the newest."""
    known = set(intent.known_ids or ())
    new = [t for t in shown if t.request_id == intent.request_id and t.take_id not in known and t.state not in OVER]
    recorded = set(await db.scalars(select(DrukArmyTake.da_id).where(DrukArmyTake.da_id.in_([t.take_id for t in new]))))
    new = [t for t in new if t.take_id not in recorded]
    found = next((t for t in new if t.reserved == intent.asked), new[0] if new else None)
    return found.take_id if found else None


async def _found(db: AsyncSession, intent_id: int, number: int) -> None:
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.id == intent_id).values(da_id=number))
    await db.commit()


async def _forget(db: AsyncSession, intent_id: int) -> None:
    await db.execute(delete(DrukArmyTake).where(DrukArmyTake.id == intent_id, DrukArmyTake.da_id.is_(None)))
    await db.commit()


# --- What is taken and has no order -----------------------------------------------------------


async def unordered(
    db: AsyncSession, user: User, *, also: Mapping[int, DrukArmyTake] | None = None
) -> list[DrukArmyUnorderedTake]:
    """The person's takes with something left to ship and no live order here, wherever they were taken.
    It only reads: an open intent is the next press's to close. ``also`` – these too, by their numbers, whatever
    became of them; one DrukArmy does not list any more is told of by what is kept."""
    also = also or {}
    left = [t for t in await _shown(db, user, archived=False) if _is_open(t) or t.take_id in also]
    ordered = await _orders_of(db, left)
    listed = {t.take_id for t in left}
    return [
        DrukArmyUnorderedTake(
            take_id=t.take_id,
            request_id=t.request_id,
            code=t.code,
            name=t.name,
            options=list(t.options),
            reserved=t.reserved,
            shipped=t.shipped,
            minimum=t.minimum,
            deadline=t.deadline,
            materials=list(t.materials.values()),
            can_order=_is_open(t),
            can_refuse=_is_left(t),
        )
        for t in left
        if t.take_id not in ordered
    ] + [await _as_kept(db, row) for number, row in also.items() if number not in listed]


async def _as_kept(db: AsyncSession, row: DrukArmyTake) -> DrukArmyUnorderedTake:
    made = await db.execute(
        select(DrukArmyProduct.code, Product.name)
        .outerjoin(Product, Product.id == DrukArmyProduct.product_id)
        .where(DrukArmyProduct.id == row.da_product_id)
    )
    code, name = made.tuples().first() or ("", None)
    variant = await db.get(DrukArmyVariant, row.da_variant_id) if row.da_variant_id else None
    return DrukArmyUnorderedTake(
        take_id=row.da_id,
        request_id=row.request_id,
        code=code,
        name=DrukArmyText(uk=name),
        options=_options_of(variant),
        reserved=row.reserved or 0,
        shipped=row.shipped or 0,
        minimum=None,
        deadline=None,
        materials=[],
        can_order=False,
        can_refuse=False,
    )


def _options_of(variant: DrukArmyVariant | None) -> list[DrukArmyOption]:
    return [DrukArmyOption.model_validate(option) for option in (variant.options if variant else None) or ()]


def _is_left(facts: TakeFacts) -> bool:
    return facts.state not in OVER and facts.reserved > facts.shipped


def _is_open(facts: TakeFacts) -> bool:
    return not facts.archived and _is_left(facts)


async def _orders_of(db: AsyncSession, shown: Iterable[TakeFacts]) -> dict[int, int]:
    """Which of these takes have a live order here: take → order."""
    rows = await db.execute(
        select(DrukArmyTake.da_id, Project.id)
        .join(Project, Project.id == DrukArmyTake.project_id)
        .where(DrukArmyTake.da_id.in_([t.take_id for t in shown]), Project.status != "cancelled")
    )
    return dict(rows.tuples().all())


# --- What becomes of a take ------------------------------------------------------------------


async def refuse(db: AsyncSession, user: User, take_id: int) -> None:
    """Give back what is not shipped of a take. Safe to repeat: whatever DrukArmy answered, the take
    itself tells what became of it. With no live order it has nothing to wait for, and goes to their archive
    as well; an order closes its take itself (``drukarmy_sync``)."""
    await db.commit()
    async with lock_soon(take_id):
        await _same_account(db, user, await of_take(db, take_id))
        live = await db.scalar(
            select(Project.id)
            .join(DrukArmyTake, DrukArmyTake.project_id == Project.id)
            .where(DrukArmyTake.da_id == take_id, Project.status != "cancelled")
        )
        facts = await _refuse(db, user, take_id, archive=live is None)
    if facts.state == "fulfilled":
        refuse_nothing_left()
    if facts.state != "cancelled":
        raise _refusal(502, "drukarmy_unreachable", "PrintArmy did not answer. Try again later.")
    logger.info("DrukArmy: user %s gave back take %s of request %s", user.id, take_id, facts.request_id)


async def _refuse(db: AsyncSession, user: User, take_id: int, *, archive: bool) -> TakeFacts:
    async def send(token: str) -> None:
        try:
            await drukarmy.refuse(token, take_id, archive=archive)
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: take %s: %s", take_id, e)
        except drukarmy.RequestsRefused as e:  # over already, or not there
            if e.reason is not drukarmy.RefusedFor.GONE:
                raise

    await ask(db, user, send)
    return (await look(db, user, take_id)).facts


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass(frozen=True)
class Defects:
    """What the ratings since the last reading say, in units."""

    found: int = 0  # accepted less than was counted, or than was sent
    withdrawn: int = 0  # accepted more than was counted
    hidden: bool = False  # DrukArmy did not show a report: the whole difference is defects


@dataclass(frozen=True)
class Reading:
    before: str | None  # the state known until now; None – never read
    facts: TakeFacts
    words_before: str | None = None  # the curator's, from before the test print that is there now


async def look(db: AsyncSession, user: User, take_id: int, listed: tuple[TakeFacts, datetime] | None = None) -> Reading:
    """Read a take and what was rated of it, and keep what that says. ``listed`` – what a list has just
    said of the take, and when it was asked. Under the take's :func:`lock`."""
    known = _known_reports(await of_take(db, take_id))

    async def state(token: str) -> tuple[TakeFacts, datetime, Defects]:
        if listed is not None:
            facts, asked_at = listed
        else:
            asked_at = _now()
            facts = take_facts(await drukarmy.take_by_id(token, take_id))
        return facts, asked_at, await defects(token, facts, known)

    _, (facts, asked_at, found) = await ask(db, user, state)
    return await keep(db, take_id, facts, asked_at, found)


def _known_reports(row: DrukArmyTake | None) -> dict[int, Report] | None:
    """The reports as they were last read; None – never."""
    if row is None or row.reports is None:
        return None
    return {int(number): (accepted, digest) for number, (accepted, digest) in row.reports.items()}


async def defects(token: str, facts: TakeFacts, known: Mapping[int, Report] | None) -> Defects:
    """What the reports say that are rated, and not as they were known. How many were sent only the
    report itself tells; without an answer there is no reading at all."""
    found = withdrawn = 0
    for number, entry in facts.reports.items() if known is not None else ():
        accepted, _ = entry
        if accepted is None or known.get(number) == entry:
            continue
        try:
            raw = await drukarmy.report(token, number)
        except drukarmy.RequestsRefused as e:
            if e.reason is not drukarmy.RefusedFor.GONE:
                raise
            return Defects(hidden=True)
        if read_report(raw) != entry:  # rated again since: the take's numbers are of before it
            raise drukarmy.DrukArmyError(f"report {number}: changed while the take was read")
        sent = report_sent(raw)
        counted, _ = known.get(number, (None, ""))
        found += max(0, (sent if counted is None else min(counted, sent)) - accepted)
        if counted is not None and accepted > counted and sent > 0:
            withdrawn += accepted - counted
    return Defects(found, withdrawn)


async def keep(db: AsyncSession, take_id: int, facts: TakeFacts, asked_at: datetime, found: Defects) -> Reading:
    """Write a reading down. A slow answer never replaces one that was asked for after it, a refusal's
    above all: the stored numbers are the reading then."""
    row = await of_take(db, take_id)
    if row is None:  # taken on the site, and no order made of it
        await db.commit()
        return Reading(None, facts)
    before, now = row.da_state, _now()
    # A time still to come is a clock that was set back, not a later reading.
    if row.read_at is not None and asked_at < row.read_at <= now:
        newer = replace(
            facts,
            state=row.da_state,
            archived=bool(row.archived),
            reserved=row.reserved,
            printed=row.printed,
            shipped=row.shipped,
            request_state=row.request_state,
            reports=_known_reports(row) or {},
            check=None,
            parcels=None,
        )
        await db.commit()
        return Reading(before, newer)
    values = {**_standing(facts, asked_at, row.quality), **_agreement(row, facts, found, now)}
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.da_id == take_id).values(**values))
    await db.commit()
    return Reading(before, facts, values["quality"]["words_before"])


async def note(db: AsyncSession, take_id: int, **values: Any) -> None:
    """Remember something of a take beside its reading: what is about to be sent, what its person was told."""
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.da_id == take_id).values(**values))
    await db.commit()


async def forget_agreed(db: AsyncSession, take_ids: Iterable[int]) -> None:
    """Nobody can say any more where both sides of these takes stood together, so their person is asked. Under
    each one's :func:`lock`; the caller commits."""
    values = {"agreed": None, "sent_reserved": None, "sent_at": None}
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.da_id.in_(list(take_ids))).values(**values))


async def tie(db: AsyncSession, take_id: int, product_id: int) -> None:
    """Write down which product of its order a take is of, by a line of it. The caller commits."""
    line = select(func.min(ProjectLine.id)).where(
        ProjectLine.project_id == DrukArmyTake.project_id, ProjectLine.product_id == product_id
    )
    tied = update(DrukArmyTake).where(DrukArmyTake.da_id == take_id)
    tied = tied.values(line_id=line.correlate(DrukArmyTake).scalar_subquery())
    await db.execute(tied.execution_options(synchronize_session=False))


def _standing(facts: TakeFacts, asked_at: datetime, quality: dict[str, Any] | None) -> dict[str, Any]:
    """What a take's row keeps of the last reading, and when that reading was asked for. ``quality`` – what it
    kept of the test print."""
    before = facts.check.words if facts.state == "application" else (quality or {}).get("words_before")
    return {
        "quality": {**kept_check(facts.check), "words_before": before},
        "da_state": facts.state,
        "archived": facts.archived,
        "reserved": facts.reserved,
        "printed": facts.printed,
        "shipped": facts.shipped,
        "request_state": facts.request_state,
        "reports": {str(number): list(report) for number, report in facts.reports.items()},
        "read_at": asked_at,
    }


def _agreement(old: DrukArmyTake, facts: TakeFacts, seen: Defects, now: datetime) -> dict[str, Any]:
    """What still holds of the numbers both sides stood at, after a reading (spec drukarmy-progress, §3–§4)."""
    reports, agreed, taken = _known_reports(old), old.agreed, facts.reserved
    found, withdrawn = seen.found, seen.withdrawn
    if reports is None:
        agreed, found, withdrawn = None, 0, 0
    elif seen.hidden:
        found = max(0, (agreed or 0) - taken)
    whole = taken + found  # the number there as if the defects were still in it

    sent = old.sent_reserved
    if sent is not None and whole == sent:
        agreed, sent = sent, None
    elif sent is not None and (whole != old.reserved or old.sent_at is None or now - old.sent_at >= _LANDS_WITHIN):
        sent = None
    if agreed is not None:
        agreed -= found
    printed = {max((old.printed or 0) - found, facts.shipped)}
    sent_printed = old.sent_printed
    if sent_printed is not None:
        sent_printed = max(sent_printed - found, facts.shipped)
        printed.add(sent_printed)

    if agreed not in (None, taken) and whole != old.reserved:
        # Their site sends the taken number its page was opened with beside every printed one.
        old_page = facts.printed not in printed or taken == old.reserved_before
        # A take brought back there is one more batch beside what was shipped; a fulfilled one is added to.
        brought_back = old.da_state != "fulfilled" and (
            facts.state != old.da_state or (facts.minimum is not None and taken == facts.shipped + facts.minimum)
        )
        if facts.reports != reports or old_page or brought_back:
            agreed = None
    if withdrawn or facts.state == "cancelled":
        agreed = None
    return {
        "agreed": agreed,
        "correction": (old.correction or 0) + found - withdrawn,
        "reserved_before": old.reserved if taken != old.reserved else old.reserved_before,
        "sent_reserved": sent,
        "sent_at": old.sent_at if sent is not None else None,
        "sent_printed": sent_printed,
    }


# What an order made of a take begins without, whatever an older order of it left.
_ANEW = dict.fromkeys(
    (
        "sent_reserved",
        "sent_at",
        "sent_printed",
        "reserved_before",
        "told",
        "trouble",
        "files_checked_at",
        "contents",
        "file_changes",
        "closing",
    )
)


async def made_of(db: AsyncSession, project_id: int) -> DrukArmyTake:
    """The take an order was made of."""
    row = await of_order(db, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="This order was not made of a PrintArmy request.")
    return row


async def taken_by(db: AsyncSession, user_id: int, project_id: int) -> DrukArmyTake:
    """An order's take, for who took it. Nothing is asked."""
    row = await made_of(db, project_id)
    if row.user_id != user_id:
        raise _refusal(403, "drukarmy_not_yours", "Only the person who took this print request can do this.")
    return row


async def own_take(db: AsyncSession, user: User, project_id: int) -> int:
    """The number of an order's take, for who took it and with the account it was taken with."""
    row = await taken_by(db, user.id, project_id)
    take_id = row.da_id
    await _same_account(db, user, row)
    return take_id


async def _same_account(db: AsyncSession, user: User, row: DrukArmyTake | None) -> None:
    theirs = row.account_code if row is not None else None
    account = await _account(db, user)
    if theirs is not None and theirs != account:
        raise _refusal(
            409,
            "drukarmy_other_account",
            "This print request was taken with another PrintArmy account. Connect that one first.",
        )


async def of_take(db: AsyncSession, take_id: int) -> DrukArmyTake | None:
    return await db.scalar(
        select(DrukArmyTake).where(DrukArmyTake.da_id == take_id).execution_options(populate_existing=True)
    )


def refuse_nothing_left() -> NoReturn:
    raise _refusal(409, "drukarmy_nothing_left", "Nothing is left to print of this PrintArmy take.")


def _refuse_closed_list() -> NoReturn:
    raise _refusal(409, "drukarmy_files_closed", "PrintArmy no longer shows the files of this print request.")


# --- The order ------------------------------------------------------------------------------------


async def link_options(db: AsyncSession) -> list[dict]:
    """Only whole, active, single-product orders with no other take."""
    occupied = select(DrukArmyTake.id).where(DrukArmyTake.project_id == Project.id).exists()
    rows = await db.execute(
        select(Project.id, Project.name, ProjectLine, Product.name)
        .join(ProjectLine, ProjectLine.project_id == Project.id)
        .join(Product, Product.id == ProjectLine.product_id)
        .where(
            Project.status == "active",
            ~occupied,
            Project.id.in_(select(ProjectLine.project_id).group_by(ProjectLine.project_id).having(func.count() == 1)),
            ProjectLine.mode == "product",
            ProjectLine.quantity > ProjectLine.issued,
        )
        .order_by(Project.id.desc())
    )
    return [
        {
            "project_id": pid,
            "name": name,
            "product": product,
            "product_id": line.product_id,
            "line_id": line.id,
            "quantity": line.quantity,
            "issued": line.issued,
        }
        for pid, name, line, product in rows
    ]


async def link_existing(db: AsyncSession, user: User, take_id: int, body: DrukArmyLinkIn) -> None:
    """Keep production, stock and dispatch history. No take, report or quantity write to PrintArmy."""
    from backend.app.models.stock_issue import StockIssue

    def stale():
        return HTTPException(409, "Take or order changed. Review both quantities before linking.")

    await db.commit()
    async with lock_soon(take_id):
        account = await _account(db, user)
        row = await of_take(db, take_id)
        if row and row.project_id is not None:
            # The first answer may have been lost. Never write another event or reset a later shipment.
            if (
                account
                and row.account_code == account
                and row.user_id == user.id
                and row.request_id == body.request_id
                and row.project_id == body.project_id
                and row.line_id == body.line_id
            ):
                return
            raise stale()
        # Membership in the current person's open list matters even when the ID was supplied directly.
        facts = next(
            (
                t
                for t in await _shown(db, user, request_id=body.request_id, archived=False)
                if t.take_id == take_id and t.request_id == body.request_id and _is_open(t)
            ),
            None,
        )
        if not account or not facts or (facts.reserved, facts.shipped) != (body.reserved, body.shipped):
            raise stale()
        asked_at = _now()
        await db.commit()
        async with making():
            project = await db.scalar(
                select(Project)
                .where(Project.id == body.project_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            lines = list(
                await db.scalars(
                    select(ProjectLine)
                    .where(ProjectLine.project_id == body.project_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if not project or project.status != "active" or len(lines) != 1:
                raise stale()
            line = lines[0]
            if (
                line.mode != "product"
                or (line.id, line.product_id, line.quantity, line.issued)
                != (body.line_id, body.product_id, body.quantity, body.issued)
                or line.issued >= line.quantity
                or line.issued != facts.shipped
            ):
                raise stale()
            if await db.scalar(select(DrukArmyTake.id).where(DrukArmyTake.project_id == project.id).limit(1)):
                raise stale()
            row = await of_take(db, take_id)
            if row and (
                row.project_id is not None
                or row.user_id != user.id
                or row.account_code != account
                or row.request_id != facts.request_id
                or row.closing
            ):
                raise stale()
            if row and await db.scalar(
                select(DrukArmyReport.id)
                .where(DrukArmyReport.take_id == row.id, DrukArmyReport.state.not_in(FINISHED_REPORTS))
                .limit(1)
            ):
                raise stale()
            linked_product = await drukarmy_catalog.for_link(db, line.product_id, facts.code)
            if linked_product == "other":
                raise stale()
            if not row:
                row = DrukArmyTake(
                    da_id=take_id,
                    asked=facts.reserved,
                    request_id=facts.request_id,
                    user_id=user.id,
                    account_code=account,
                )
                db.add(row)
            row.request_key = facts.request_key
            row.project_id, row.line_id = project.id, line.id
            row.da_product_id = linked_product.id if linked_product else None
            row.da_variant_id = None
            row.files = None
            for key, value in {**_ANEW, **_standing(facts, asked_at, row.quality)}.items():
                setattr(row, key, value)
            # Both totals already include the same past shipments. Mismatches must go through decide(ASK).
            row.correction = 0
            row.agreed = facts.reserved if facts.reserved == line.quantity else None
            row.counted = sorted(facts.reports)
            old_notes = list(await db.scalars(select(StockIssue.id).where(StockIssue.project_id == project.id)))
            await order_journal.record(
                db,
                project.id,
                "drukarmy_linked",
                {
                    "take_id": take_id,
                    "request_id": facts.request_id,
                    "quantity": line.quantity,
                    "reserved": facts.reserved,
                    "issued": line.issued,
                    "prior_issues": old_notes,
                },
                actor=user,
            )
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                raise stale() from None


async def order(
    db: AsyncSession, actor: FolderActor, take_id: int, wish: DrukArmyOrderIn, *, authority: Any, from_stock: bool
) -> int:
    """Make the order of a take, whole or not at all; its number. A take that has a live order is
    answered by that one. Its files come after it, with ``authority`` – the person's."""
    await db.commit()
    async with lock_soon(take_id):
        return await _order(db, actor, take_id, wish, authority, from_stock)


async def _order(
    db: AsyncSession, actor: FolderActor, take_id: int, wish: DrukArmyOrderIn, authority: Any, from_stock: bool
) -> int:
    account = await _account(db, actor.user)
    read, asked_at = await read_now(db, actor.user, take_id)
    async with making():
        made = await db.scalar(
            select(Project.id)
            .join(DrukArmyTake, DrukArmyTake.project_id == Project.id)
            .where(DrukArmyTake.da_id == take_id, Project.status != "cancelled")
        )
        on_its_way = await db.scalar(
            select(DrukArmyReport.id)
            .join(DrukArmyTake, DrukArmyTake.id == DrukArmyReport.take_id)
            .where(DrukArmyTake.da_id == take_id, DrukArmyReport.state.not_in(FINISHED_REPORTS))
            .limit(1)
        )
        await db.commit()
        if made is not None:
            return made
        if on_its_way is not None:  # what is left to print would be counted without that parcel
            raise _refusal(
                409,
                "drukarmy_report_waits",
                "A parcel of this take is still on its way to PrintArmy. Make the order once its report is there.",
            )
        if not _is_left(read.facts):
            refuse_nothing_left()
        try:
            made, da_product_id, job = await _make(db, actor, authority, account, read, asked_at, wish, from_stock)
        except line_intake.LineIntakeError as e:
            raise HTTPException(status_code=e.status, detail=combination_gate.refusal_detail(e)) from e
        except (ProductBusy, part_stock.PartStockError, finished_stock.FinishedStockError) as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        await db.commit()
        await drukarmy_files.start(db, da_product_id, job)
    logger.info("DrukArmy: order %s was made of take %s", made, take_id)
    return made


class Read(NamedTuple):
    """A take as DrukArmy has it now. The links in it are signed: it is kept in memory only."""

    facts: TakeFacts
    files: list[SpecFile] | None  # None – DrukArmy does not show their list any more
    discarded: frozenset[tuple[datetime, str]]  # by what a file is known by
    pictures: tuple[str, ...]


async def read_now(db: AsyncSession, user: User, take_id: int) -> tuple[Read, datetime]:
    """A take, its files and its pictures, and when they were asked for."""
    asked_at = _now()
    _, read = await ask(db, user, lambda token: _read(token, take_id))
    return read, asked_at


async def _read(token: str, take_id: int) -> Read:
    facts = take_facts(await drukarmy.take_by_id(token, take_id))

    async def card() -> dict[str, Any]:
        """Only a word for the print parameters, and pictures: the order does not wait for it."""
        try:
            return await drukarmy.request_by_key(token, facts.request_key) if facts.request_key else {}
        except drukarmy.DrukArmyError as e:
            logger.info("DrukArmy: the request's card was not read: %s", e)
            return {}

    listed, shown = await asyncio.gather(_specs(token, facts.request_id), card())
    return Read(
        facts,
        None if listed is None else spec_files(listed, facts, card_infill(shown)),
        discarded(listed or []),
        card_pictures(shown),
    )


async def _specs(token: str, request_id: int) -> list[dict] | None:
    """A request's files; None – DrukArmy does not show their list any more."""
    try:
        return await drukarmy.print_specs(token, request_id)
    except drukarmy.RequestsRefused as e:
        if e.reason is not drukarmy.RefusedFor.GONE:
            raise
        return None


async def _make(
    db: AsyncSession,
    actor: FolderActor,
    authority: Any,
    account: str | None,
    read: Read,
    asked_at: datetime,
    wish: DrukArmyOrderIn,
    from_stock: bool,
) -> tuple[int, int, Job]:
    """The order, whose code at DrukArmy it is of, and what is to be loaded."""
    lang, facts, files = current_language(), read.facts, read.files
    built = await drukarmy_catalog.build(
        db, facts, files, lang, separate_product=wish.separate_product, user_id=actor.user.id
    )
    await drukarmy_catalog.mark_withdrawn(db, built.da_product.id, files or (), read.discarded)
    notes, material = built.notes, wish.material
    job = Job(user_id=actor.user.id, authority=authority)
    if built.files:
        folders = await _folders(db, actor, built.da_product, built.da_variant, facts)
        await drukarmy_files.compare(db, actor.user.id, built.files)
        job = await drukarmy_files.plan(db, actor, authority, built.files, folders, built.da_variant)
    if built.created:
        job = replace(job, da_product_id=built.da_product.id, pictures=read.pictures)
    if material and shared_material(files or (), wish.material_name or material) is None:
        notes = [*notes, {"code": "materials_differ", "ours": wish.material_name or material}]
        material = None

    project = Project(
        name=f"{facts.code} {in_language(facts.name, lang) or ''}".strip()[: Project.name.type.length],
        customer_id=await _customer(db, lang),
        external_id=str(facts.request_id),
        url=_REQUEST_PAGE.format(facts.request_id),
        due_date=datetime.combine(facts.deadline, time()) if facts.deadline else None,
        priority=_PRIORITIES.get(facts.priority or "", "normal"),
        responsible_id=actor.user.id,
    )
    project.lines = []  # before the flush, as ``create_project`` does: a lazy load is refused
    db.add(project)
    await db.flush()
    await order_journal.record(
        db,
        project.id,
        "order_created",
        {"source": "drukarmy", "request_id": facts.request_id},
        actor=actor.user,
    )
    spec = BatchProductLineIn(
        kind="product",
        product_id=built.product.id,
        quantity=facts.reserved - facts.shipped,
        material=material,
        color=wish.color,
        choices=built.choices,
        part_counts=built.part_counts,
        stock="auto" if from_stock else BatchStockIn(from_finished=0, from_kits=0),
    )
    # The request is promised already: what is not sliced yet, the order's plan shows.
    (intake,) = await line_intake.add_lines(db, project, [spec], actor=actor.user, unsliced_ok=True)

    row = await of_take(db, facts.take_id)
    if row is None:  # taken on the site
        row = DrukArmyTake(da_id=facts.take_id, asked=facts.reserved)
        db.add(row)
    row.request_id, row.request_key = facts.request_id, facts.request_key
    row.user_id, row.account_code = actor.user.id, account
    row.project_id, row.line_id = project.id, intake.line.id
    for name, value in {**_ANEW, **_standing(facts, asked_at, row.quality)}.items():
        setattr(row, name, value)
    row.agreed, row.correction, row.counted = facts.reserved, -facts.shipped, sorted(facts.reports)
    row.da_product_id = built.da_product.id
    row.da_variant_id = built.da_variant.id if built.da_variant else None
    row.notes = notes
    if files is not None:
        row.files_checked_at = asked_at
        units: dict[int, int] = defaultdict(int)  # one file may be listed twice
        for file, asked in built.files:
            units[file.id] += asked.qty
        row.files = [list(entry) for entry in units.items()]
        row.contents = {str(number): entry for number, entry in built.contents.items()}
    await db.flush()
    return project.id, built.da_product.id, job


async def _folders(
    db: AsyncSession,
    actor: FolderActor,
    da_product: DrukArmyProduct,
    da_variant: DrukArmyVariant | None,
    facts: TakeFacts,
) -> dict[int | None, LibraryFolder]:
    """The product's folder under None, and its variant's."""
    lang = current_language()
    name = drukarmy_folders.folder_name(facts.code, facts.name, lang)
    folders = {None: await drukarmy_folders.place(db, actor, da_product, None, name=name)}
    if da_variant is not None:
        folders[da_variant.id] = await drukarmy_folders.place(
            db, actor, da_product, da_variant, name=name, variant_name=variant_name(facts.options, lang)
        )
    return folders


async def _customer(db: AsyncSession, lang: str) -> int:
    """DrukArmy as a customer, one for the farm: remembered by its number, else known by its name."""
    from backend.app.api.routes.settings import get_setting, set_setting

    chosen = await get_setting(db, _CUSTOMER_SETTING)
    if chosen and chosen.isdigit() and await db.scalar(select(Customer.id).where(Customer.id == int(chosen))):
        return int(chosen)
    names = [name.casefold() for name in _CUSTOMER_NAMES.values()]
    found = await db.scalar(select(Customer.id).where(func.lower(Customer.name).in_(names)).order_by(Customer.id))
    if found is None:
        customer = Customer(name=_CUSTOMER_NAMES.get(lang, _CUSTOMER_NAMES["en"]), kind="company")
        db.add(customer)
        await db.flush()
        found = customer.id
    await set_setting(db, _CUSTOMER_SETTING, str(found))
    return found


async def requests_of(db: AsyncSession, project_ids: Iterable[int]) -> dict[int, int]:
    """Which of these orders are DrukArmy's: order → the request's number."""
    ids = sorted(set(project_ids))
    if not ids:
        return {}
    rows = await db.execute(
        select(DrukArmyTake.project_id, DrukArmyTake.request_id).where(DrukArmyTake.project_id.in_(ids))
    )
    return dict(rows.tuples().all())


# --- What its ready 3MFs are made of -------------------------------------------------------


@dataclass(frozen=True)
class Listing:
    """What an active order of a take was made of."""

    take_id: int  # its number here
    user_id: int | None
    project_id: int
    line_id: int | None
    set_key: str  # of the variant; "" – none
    files: dict[int, int]  # ``drukarmy_files.id`` → how many a unit takes
    contents: dict[int, dict[str, str]]

    @property
    def versions(self) -> dict[int, str]:
        """The ready 3MFs the order has by their parts."""
        return {number: said["at"] for number, said in self.contents.items() if said["is"] == "parts"}


async def listings(db: AsyncSession) -> list[Listing]:
    """Of every active order."""
    rows = await db.execute(
        select(DrukArmyTake, DrukArmyVariant.set_key)
        .join(Project, Project.id == DrukArmyTake.project_id)
        .outerjoin(DrukArmyVariant, DrukArmyVariant.id == DrukArmyTake.da_variant_id)
        .where(Project.status == "active", DrukArmyTake.files.is_not(None))
        .order_by(DrukArmyTake.id)
        .execution_options(populate_existing=True)
    )
    return [
        Listing(
            take_id=row.id,
            user_id=row.user_id,
            project_id=row.project_id,
            line_id=row.line_id,
            set_key=key or "",
            files=dict(row.files or ()),
            contents={int(number): said for number, said in (row.contents or {}).items()},
        )
        for row, key in rows
    ]


async def opened(
    db: AsyncSession,
    row_id: int,
    file_id: int,
    version: str,
    became: str,
    *,
    name: str | None = None,
    notes: Iterable[Mapping[str, Any]] = (),
) -> None:
    """Write down what became of a ready 3MF of an order. By its parts, what was said of the whole file, called
    ``name``, is true no more, and ``notes`` are. Under :func:`making`; the caller commits."""
    row = await db.get(DrukArmyTake, row_id, populate_existing=True)
    row.contents = {**(row.contents or {}), str(file_id): {"at": version, "is": became}}
    if became == "parts":
        kept = [note for note in row.notes or () if note["code"] not in _OF_A_PART or note.get("file") != name]
        row.notes = kept + [note for note in notes if note not in kept]
    await db.flush()


#: What is said of a part by its file (``drukarmy_catalog``).
_OF_A_PART = ("part_new", "part_new_zero", "count_kept", "params_kept")


# --- An order of theirs --------------------------------------------------------------------


async def block(
    db: AsyncSession,
    row: DrukArmyTake,
    reader: User,
    sees: Callable[[LibraryFile], bool],
    *,
    take: DrukArmyOrderTake,
    sync_held: bool,
) -> DrukArmyOrder:
    """What the order's page says of the request, from what is kept (``drukarmy_sync.block`` has how the
    ``take`` stands beside the order). ``sees`` – whether the reader may open a library file."""
    units = dict(row.files or ())
    made = await _files_of(db, units)
    copies = await drukarmy_files.copies(db, row.user_id, list(units))
    variant = await db.get(DrukArmyVariant, row.da_variant_id) if row.da_variant_id else None
    # A deleted person's copies went with them; the library's files did not.
    none = CopyState("failed", "deleted") if row.user_id is not None else CopyState("unknown")
    stand = [copies.get(file.id, none) for file in made]
    project = await db.get(Project, row.project_id)
    told = {file.id: _told_apart(row, file, copy, project) for file, copy in zip(made, stand, strict=True)}
    silent = {file.id for file, copy in zip(made, stand, strict=True) if _is_silent(file, copy)}
    inside = await _inside(db, row, made, {file_id for file_id, how in told.items() if how in _READ} - silent)
    names = {file.id: file.library_name for file in made}
    files = [
        DrukArmyOrderFile(
            id=file.id,
            name=file.library_name,
            qty=units[file.id],
            state=copy.state,
            error=copy.error,
            newer=copy.newer,
            updating=copy.updating,
            library_file_id=copy.file.id if copy.file is not None and sees(copy.file) else None,
            params=PartPrintParams.read(file.params),
            parts=told[file.id],
            contents=[DrukArmyHeld(name=name, count=count, by_model=by) for name, count, by in held.held]
            if held
            else None,
            same_as=names.get(held.same_as) if held else None,
            left=units[file.id] == 0,
        )
        for file, copy, held in zip(made, stand, [inside.get(file.id) for file in made], strict=True)
    ]
    mine = row.user_id == reader.id
    return DrukArmyOrder(
        request_id=row.request_id,
        url=_REQUEST_PAGE.format(row.request_id),
        options=_options_of(variant),
        taken_by=await db.scalar(select(User.username).where(User.id == row.user_id)),
        mine=mine,
        line_id=row.line_id,
        take=take,
        files=files,
        notes=row.notes or [],
        changes=_changes_line(row, project, mine),
        can_retry=mine and any(file.state in ("failed", "withheld") and not file.left for file in files),
        can_update=mine and any(copy.can_update and units[file.id] for file, copy in zip(made, stand, strict=True)),
        sync_held=sync_held,
    )


def _changes_line(row: DrukArmyTake, project: Project | None, mine: bool) -> DrukArmyChangesLine | None:
    """How DrukArmy's list differs from the order's, while the order can still follow it."""
    kept = row.file_changes or {}
    if not kept.get("now") or row.da_state in OVER or not _follows(row, project.status if project else None):
        return None
    count, of = Counter(kind for _, kind, _ in kept["now"]), Counter(number for *_, number in kept["now"])
    files = len(of) + max(0, of[None] - 1)  # a file nobody has here has no number yet
    settled = {mark for mark, *_ in kept["now"]} <= set(kept["settled"])
    return DrukArmyChangesLine(**{kind: count[kind] for kind in KINDS}, files=files, settled=settled, can_open=mine)


def _follows(row: DrukArmyTake, status: str | None) -> bool:
    """Whether an order still has what a list can change: it is active, and the line its take made is there."""
    return status == "active" and row.line_id is not None


#: What was read of a ready 3MF, whether the order is made of its parts or not.
_READ = ("parts", "held", "changed", "moved")


def _is_silent(file: DrukArmyProductFile, copy: CopyState) -> bool:
    """The version in the library does not say what it holds, whatever the one before it did."""
    if copy.state != "ready" or copy.updated_at is None:
        return False
    return drukarmy_catalog.held_in(file, version_key(copy.updated_at)) == ()


def _told_apart(row: DrukArmyTake, file: DrukArmyProductFile, copy: CopyState, project: Project | None) -> str | None:
    """How a ready 3MF stands in the order; None – the file is no such, or nothing will be made of it."""
    if not drukarmy_catalog.is_set(file) or not dict(row.files)[file.id]:
        return None
    became = (row.contents or {}).get(str(file.id), {}).get("is", "waits")
    if became not in drukarmy_catalog.WAITING:
        return "unread" if became == "parts" and _is_silent(file, copy) else became
    if copy.state == "withheld" or (copy.state == "ready" and copy.updated_at is None):
        return "unread"  # there is no file to read, or it is a person's own now
    return became if project is not None and project.status == "active" else None


async def _inside(
    db: AsyncSession, row: DrukArmyTake, files: Sequence[DrukArmyProductFile], read: Collection[int]
) -> dict[int, drukarmy_catalog.Inside]:
    known = await drukarmy_catalog.known(db, files[0].da_product_id) if read else None
    return known.inside(row.files, {number: row.contents[str(number)]["at"] for number in read}) if known else {}


async def load_files(
    db: AsyncSession, actor: FolderActor, project_id: int, *, authority: Any, newer: bool = False
) -> None:
    """Ask for what is missing of an order's files again, with fresh links; ``newer`` – and for what
    DrukArmy has changed since."""
    take_id = await own_take(db, actor.user, project_id)
    await drukarmy_folders.check(db, actor)
    read, asked_at = await read_now(db, actor.user, take_id)
    if read.files is None and newer:
        _refuse_closed_list()
    async with making():
        await db.commit()
        row = await of_order(db, project_id)
        da_product_id = await code_id(db, row)
        if da_product_id is None:
            return
        said, _ = await _compare(db, row, da_product_id, read, asked_at, pressed=True)
        job = await to_load(db, actor, authority, row, da_product_id, said, read.facts, newer=newer)
        await db.commit()
        await drukarmy_files.start(db, da_product_id, job)


async def to_load(
    db: AsyncSession,
    actor: FolderActor,
    authority: Any,
    row: DrukArmyTake,
    da_product_id: int,
    files: Iterable[tuple[DrukArmyProductFile, SpecFile | None]],
    facts: TakeFacts,
    *,
    newer: bool = False,
) -> Job:
    """The job of these files of an order's code, into the folders of its product and variant. Flushes; start it
    after the commit."""
    da_product = await db.get(DrukArmyProduct, da_product_id, populate_existing=True)
    variant = await db.get(DrukArmyVariant, row.da_variant_id) if row.da_variant_id else None
    folders = await _folders(db, actor, da_product, variant, facts)
    return await drukarmy_files.plan(db, actor, authority, files, folders, variant, newer=newer)


# --- What DrukArmy has now ----------------------------------------------------------------


@dataclass(frozen=True)
class News:
    """What a look at DrukArmy's list brought that its person was not told of yet."""

    renewed: list[str]  # the files with a newer version
    list_differs: dict[str, int] | None  # from the order's: a kind of change – how many


#: So many changes that are no more are remembered as told: a list goes there and back.
_TOLD = 50


async def compare_files(db: AsyncSession, user: User, take_id: int) -> News:
    """Look what DrukArmy has now of the files a take's order was made of. With the list shown no more, what is
    known stays."""
    read, asked_at = await read_now(db, user, take_id)
    async with making():
        await db.commit()
        row = await of_take(db, take_id)
        da_product_id = await code_id(db, row)
        if da_product_id is None:
            return News([], None)
        _, news = await _compare(db, row, da_product_id, read, asked_at)
        await db.commit()
    await drukarmy_files.retag(db, da_product_id)
    return news


async def looked_at(db: AsyncSession, project_id: int, read: Read, asked_at: datetime) -> None:
    """Its person looks at the list just read, so they know how it differs. Under :func:`making`; commits. Refuses when
    there is no list, or an order that follows none any more."""
    row = await of_order(db, project_id)
    da_product_id, follows = await code_id(db, row), await follows_list(db, row, read.facts)
    if da_product_id is not None:
        await _compare(db, row, da_product_id, read, asked_at, pressed=True)
        await db.commit()
        await drukarmy_files.retag(db, da_product_id)
    if not follows:
        refuse_nothing_left()
    if not read.files:
        _refuse_closed_list()


async def follows_list(db: AsyncSession, row: DrukArmyTake | None, facts: TakeFacts) -> bool:
    """Whether what DrukArmy changes in the list can still come into the order."""
    if row is None or not row.files or facts.state in OVER:
        return False
    return _follows(row, await db.scalar(select(Project.status).where(Project.id == row.project_id)))


async def follow_list(
    db: AsyncSession,
    row: DrukArmyTake,
    da_product_id: int,
    followed: Followed,
    listed: Sequence[SpecFile],
    *,
    ticked: Collection[str],
    left: Collection[str],
) -> None:
    """An order is made of another list now. ``ticked`` – the marks of the changes that came into it: such a one would
    be news again; ``left`` – of those its person has seen and left as they are. Under :func:`making`; flushes."""
    row.files = [[number, qty] for number, qty in followed.files.items()]
    row.contents = {str(number): entry for number, entry in followed.contents.items()}
    row.notes = followed.notes
    await db.flush()
    if kept := row.file_changes:
        row.file_changes = {name: [mark for mark in kept[name] if mark not in ticked] for name in ("told", "settled")}
    _remember(row, await differences(db, row, da_product_id, listed), pressed=True, settled=left)
    await db.flush()


async def look_again(db: AsyncSession, file_id: int) -> None:
    """Another version of a ready 3MF is here, and what it holds is known: the orders made of its parts say at once how
    it differs, for whoever loaded it is about to slice it. DrukArmy is asked, and its person told, at the next round,
    not the next day. Commits."""
    async with making():
        await db.commit()
        made_of_it = [listing.take_id for listing in await listings(db) if file_id in listing.versions]
        of_these = select(DrukArmyTake).where(DrukArmyTake.id.in_(made_of_it)).order_by(DrukArmyTake.id)
        for row in (await db.scalars(of_these.execution_options(populate_existing=True))).all():
            row.files_checked_at = None
            await _say_contents(db, row, file_id)
        await db.commit()


async def _say_contents(db: AsyncSession, row: DrukArmyTake, file_id: int) -> None:
    """Put what a 3MF holds now in place of what was said of it; the rest of the list is as DrukArmy last had it."""
    kept = row.file_changes or {}
    now = [entry for entry in kept.get("now", ()) if entry[1:] != ["contents", file_id]]
    if any(number == file_id and kind in ("added", "removed") for _, kind, number in now):
        return  # nothing is made of it in this order
    da_product_id = await code_id(db, row)
    if da_product_id is None or (sides := await _sides(db, row, da_product_id)) is None:
        return
    before, holds = sides
    for was in before:
        if was.file_id == file_id and (found := holds_other(was, holds.get(file_id))):
            now.append([found.id, found.kind, found.file_id])
    if kept or now:
        row.file_changes = {"told": [], "settled": [], **kept, "now": now}


async def code_id(db: AsyncSession, row: DrukArmyTake | None) -> int | None:
    """``drukarmy_products.id`` of the files an order was made of; None – of none."""
    if row is None or not row.files:
        return None
    of = select(DrukArmyProductFile.da_product_id).where(DrukArmyProductFile.id == row.files[0][0])
    return await db.scalar(of)


async def _compare(
    db: AsyncSession, row: DrukArmyTake, da_product_id: int, read: Read, asked_at: datetime, *, pressed: bool = False
) -> tuple[list[tuple[DrukArmyProductFile, SpecFile | None]], News]:
    """Write down what the list just read says: which files have a newer version, which are in it no more, and how it
    differs from what the order is made of. The files of the order, each with what is said of it now; of one the order
    let go nothing is asked. ``pressed`` – its person looks at the answer. Under :func:`making`; flushes."""
    files = await _files_of(db, [number for number, qty in row.files if qty])
    row.files_checked_at = asked_at
    if read.files is None:
        return [(file, None) for file in files], News([], None)
    gone, differs = set(), None
    if read.files and await follows_list(db, row, read.facts):
        found = await differences(db, row, da_product_id, read.files)
        differs = _remember(row, found, pressed=pressed)
        gone = await _wanted_nowhere(db, row, {one.file_id for one in found if one.kind == "removed"})
    await drukarmy_catalog.mark_withdrawn(db, da_product_id, read.files, read.discarded, gone)
    said = list(zip(files, said_now([(file.da_created_at, file.da_name) for file in files], read.files), strict=True))
    return said, News(await drukarmy_files.compare(db, row.user_id, said), differs)


async def differences(
    db: AsyncSession, row: DrukArmyTake, da_product_id: int, listed: Sequence[SpecFile]
) -> list[Change]:
    """How DrukArmy's list differs from the one an order is made of."""
    sides = await _sides(db, row, da_product_id)
    return changes(sides[0], listed, sides[1]) if sides else []


async def _sides(
    db: AsyncSession, row: DrukArmyTake, da_product_id: int
) -> tuple[list[Was], dict[int, tuple[Held, ...] | None]] | None:
    """The files as an order has them, and what the ready 3MFs its person has now hold. None – the order is of another
    product by now, and nothing is said of it."""
    known = await drukarmy_catalog.known(db, da_product_id)
    ordered = await db.scalar(select(ProjectLine.product_id).where(ProjectLine.id == row.line_id))
    if known is None or known.product_id != ordered:
        return None
    versions = {int(number): said["at"] for number, said in (row.contents or {}).items() if said["is"] == "parts"}
    copies = await drukarmy_files.copies(db, row.user_id, list(versions))
    holds = {
        number: drukarmy_catalog.held_in(known.rows[number], version_key(copy.updated_at))
        for number, copy in copies.items()
        if copy.updated_at is not None and number in known.rows
    }
    return known.was(row.files, versions), holds


def _remember(
    row: DrukArmyTake, found: list[Change], *, pressed: bool, settled: Collection[str] = ()
) -> dict[str, int] | None:
    """Keep how a list differs from the order's; what its person is to be told of it, if any of it is new to them.
    ``settled`` – what they have just left as it is."""
    kept = row.file_changes or {}
    told, now = kept.get("told", []), [one.id for one in found]
    if not kept and not now:
        return None
    before = [mark for mark in told if mark not in now][-_TOLD:]
    row.file_changes = {
        "now": [[one.id, one.kind, one.file_id] for one in found],
        "told": before + now,
        "settled": [mark for mark in before + now if mark in settled or mark in kept.get("settled", ())],
    }
    return None if pressed or set(now) <= set(told) else dict(Counter(one.kind for one in found))


async def _wanted_nowhere(db: AsyncSession, row: DrukArmyTake, left: set[int]) -> set[int]:
    """Of the files that left a take's list, those DrukArmy wants for nothing else BamDude knows of: no other variant
    of the product was said to have one, and no other take in work has it in its own list."""
    if not left:
        return left
    mine = await db.scalar(select(DrukArmyVariant.set_key).where(DrukArmyVariant.id == row.da_variant_id)) or ""
    for file in await _files_of(db, left):
        if any(count for variant, count in (file.counts or {}).items() if variant != mine):
            left = left - {file.id}
    others = (
        select(DrukArmyTake.files, DrukArmyTake.file_changes)
        .join(Project, Project.id == DrukArmyTake.project_id)
        .where(DrukArmyTake.id != row.id, Project.status == "active", DrukArmyTake.files.is_not(None))
        .where(or_(DrukArmyTake.da_state.is_(None), DrukArmyTake.da_state.not_in(OVER)))
    )
    for files, kept in await db.execute(others):
        gone = {number for _, kind, number in (kept or {}).get("now", ()) if kind == "removed"}
        left = left - ({number for number, qty in files or () if qty} - gone)
    return left


async def of_order(db: AsyncSession, project_id: int) -> DrukArmyTake | None:
    return await db.scalar(
        select(DrukArmyTake).where(DrukArmyTake.project_id == project_id).execution_options(populate_existing=True)
    )


async def _files_of(db: AsyncSession, ids: Iterable[int]) -> list[DrukArmyProductFile]:
    """In the order asked for."""
    wanted = list(ids)
    rows = await db.scalars(
        select(DrukArmyProductFile).where(DrukArmyProductFile.id.in_(wanted)).execution_options(populate_existing=True)
    )
    return sorted(rows, key=lambda row: wanted.index(row.id))


# --- What is deleted here ------------------------------------------------------------


async def detach_project(db: AsyncSession, project_id: int) -> None:
    """An order about to go leaves its take: at DrukArmy it is still taken, unless the order was closed and
    only the archive is left."""
    if (row := await of_order(db, project_id)) is None:
        return
    status = await db.scalar(select(Project.status).where(Project.id == project_id))
    waits = await db.scalar(
        select(func.count(DrukArmyReport.id)).where(
            DrukArmyReport.take_id == row.id, DrukArmyReport.state.not_in(FINISHED_REPORTS)
        )
    )
    over = drukarmy_shipping.over(row.da_state, row.reserved or 0, row.shipped or 0)
    closing = drukarmy_shipping.closing(status, row.closing, over=over, waits=waits > 0)
    await db.execute(
        update(DrukArmyTake).where(DrukArmyTake.id == row.id).values(project_id=None, line_id=None, closing=closing)
    )


async def detach_line(db: AsyncSession, line_id: int) -> None:
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.line_id == line_id).values(line_id=None))


async def detach_customer(db: AsyncSession, customer_id: int) -> None:
    """A customer about to go; the next one may get its number."""
    await db.execute(delete(Settings).where(Settings.key == _CUSTOMER_SETTING, Settings.value == str(customer_id)))
