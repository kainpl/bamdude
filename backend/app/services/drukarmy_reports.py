"""The one writer of ``drukarmy_reports`` (spec drukarmy-shipping, §3).

A dispatch note with units of a take is told to DrukArmy as a report, with the photos of the batch. A second one
would be a second parcel there, so the report is an intent first: :func:`intend` writes it in the note's own
transaction, and :func:`advance` sends it afterwards, for whoever has just read the take. The note stands whether
it goes or not, and the report goes whatever became of the order or of the take meanwhile: the parcel has left.

* **Nothing is sent before it is looked for.** ``sent_at`` is written before a sending and taken back only when
  it is known that nothing got there. While it is set, the report may be there: the take is read, and what is
  sent again is sent no sooner than :data:`PAUSE` after it, for an upload may still be going on.
* **Whose a report there is, is decided by ``drukarmy_shipping.whose``.** Every one bound to no note is compared,
  whenever BamDude learned of it: its person may have reported on the site first. Only those the order was made
  without (``DrukArmyTake.counted``) are not, and no clock says which they are: theirs and ours may differ by hours.
  What the numbers cannot tell, a person is asked, and the others do not wait for the answer.
* **One after another, the oldest first.** One that waits holds the later ones: two parcels alike could not be
  told apart otherwise. One that is refused or asked about holds nobody.
* **What DrukArmy refused for good is not repeated**; everything else is tried again by itself.

A report made on the site while there is an order gets a row of its own, without a note (§5): :func:`bind` gives it
one, and nothing is sent.

The waybill of a note and of its report is one number in two places (§4): :func:`waybills` takes it to the side
that did not change it, by ``drukarmy_shipping.waybill``.

Whoever sends or answers holds the take's ``drukarmy_takes.lock``. Persons' doors commit; :func:`intend` and :func:`bind` do not.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, delete, false, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import take_write_lock
from backend.app.core.permissions import Permission
from backend.app.models.drukarmy import FINISHED_REPORTS, DrukArmyReport, DrukArmySample, DrukArmyTake
from backend.app.models.stock_issue import WAYBILL_MAX, NpBooking, StockIssue, StockIssueLine
from backend.app.models.user import User
from backend.app.schemas.drukarmy_report import DrukArmyReportAnswer, DrukArmyReportChange, DrukArmyReportIn
from backend.app.services import drukarmy, drukarmy_connection, drukarmy_photos, drukarmy_takes, stock_issues
from backend.app.services.drukarmy_connection import _refusal, code_of, words_of
from backend.app.services.drukarmy_reading import Parcel, TakeFacts, report_sent
from backend.app.services.drukarmy_shipping import Sent, There, key, waybill, whose
from backend.app.services.order_fulfilment import lock_order

logger = logging.getLogger(__name__)

#: From one try to the next.
PAUSE = timedelta(minutes=5)
#: A report that has not gone for so long is told of.
_SILENT = timedelta(hours=1)
#: How long after its report the rating of a parcel is awaited.
_RATED_WITHIN = timedelta(days=60)

# A refusal the person has to do something about; after any other the report waits and goes by itself.
_FOR_GOOD = (
    "drukarmy_waybill_taken",
    "drukarmy_report_refused",
    "drukarmy_request_gone",
    "drukarmy_photo_lost",
)
# Not of the report: whoever asked for the reading has to know.
OF_THE_CONNECTION = ("drukarmy_unreachable", "drukarmy_ended", "drukarmy_not_connected", "cloud_credentials_changed")


def is_due(row: DrukArmyReport | DrukArmySample, now: datetime) -> bool:
    """Whether it may be tried now. A moment further away than a pause is a clock that was set back."""
    pauses = (row.try_after, row.sent_at + PAUSE if row.sent_at is not None else None)
    return not any(is_ahead(end, now) for end in pauses)


def is_ahead(end: datetime | None, now: datetime) -> bool:
    return end is not None and now < end <= now + PAUSE


def ready(rows: Iterable[DrukArmyReport]) -> bool:
    """Whether one of these would be sent now."""
    now = drukarmy_takes._now()
    return any(row.state == "waiting" and is_due(row, now) for row in rows)


# --- What is on its way ----------------------------------------------------------------------------


async def on_the_way(db: AsyncSession, take_id: int) -> list[DrukArmyReport]:
    """The reports of a take (its number there) that DrukArmy does not have, the oldest first."""
    query = _of(take_id).where(DrukArmyReport.state.not_in(FINISHED_REPORTS))
    return list(await db.scalars(query.execution_options(populate_existing=True)))


def unrated():
    """The takes (their rows) with a parcel there whose rating is still awaited."""
    since = drukarmy_takes._now() - _RATED_WITHIN
    return select(DrukArmyReport.take_id).where(
        DrukArmyReport.state == "there", DrukArmyReport.quality.is_(None), DrukArmyReport.created_at >= since
    )


async def unsent(db: AsyncSession) -> list[tuple[int, DrukArmyReport]]:
    """What nobody was told of yet: the reports DrukArmy refused and those that have not gone for an hour, each
    with its take's number there. With this they are told of; the caller commits."""
    rows = await db.execute(
        select(DrukArmyTake.da_id, DrukArmyReport)
        .join(DrukArmyReport, DrukArmyReport.take_id == DrukArmyTake.id)
        .where(DrukArmyReport.state.not_in(FINISHED_REPORTS))
        .order_by(DrukArmyReport.id)
        .execution_options(populate_existing=True)
    )
    late = drukarmy_takes._now() - _SILENT
    found = [
        (take_id, row) for take_id, row in rows if not row.told and (row.state == "refused" or row.created_at <= late)
    ]
    for _, row in found:
        await _put(db, row, told={"unsent": True})
    return found


_REFUSAL_MESSAGES = {
    "waybill": "Check the Nova Poshta waybill on the dispatch note before retrying this report.",
}


async def waiting_for_waybill(db: AsyncSession, reports: Iterable[DrukArmyReport]) -> set[int]:
    """Only an unanswered save holds the report. A refusal already waits for a person's decision."""
    ids = {r.issue_id for r in reports if r.issue_id is not None and r.state == "waiting"}
    if not ids:
        return set()
    rows = await db.execute(
        select(NpBooking.issue_id, NpBooking.request_data).where(
            NpBooking.issue_id.in_(ids), NpBooking.waybill.is_(None)
        )
    )
    return {issue_id for issue_id, data in rows if data.get("refused") is not True}


async def hold_for_waybill(db: AsyncSession, issue_id: int) -> None:
    """A refused or released reservation cannot let a waiting photo report leave without its number."""
    await db.execute(
        update(DrukArmyReport)
        .where(
            DrukArmyReport.issue_id == issue_id,
            DrukArmyReport.method == "np",
            DrukArmyReport.state == "waiting",
            DrukArmyReport.da_id.is_(None),
            DrukArmyReport.sent_at.is_(None),
        )
        .values(
            state="refused",
            reason=_REFUSAL_MESSAGES["waybill"],
        )
    )


async def due(db: AsyncSession) -> set[int]:
    """The takes, by their numbers there, with a report or a waybill to send now."""
    rows = await db.execute(
        select(DrukArmyTake.da_id, DrukArmyReport)
        .join(DrukArmyReport, DrukArmyReport.take_id == DrukArmyTake.id)
        .where(or_(DrukArmyReport.state == "waiting", DrukArmyReport.id.in_(waybill_to_tell())))
        .execution_options(populate_existing=True)
    )
    candidates = rows.all()
    held = await waiting_for_waybill(db, (r for _, r in candidates))
    now = drukarmy_takes._now()
    return {
        take_id
        for take_id, row in candidates
        if row.issue_id not in held
        and (is_due(row, now) if row.state == "waiting" else not is_ahead(row.try_after, now))
    }


def waybill_to_tell():
    """The reports whose note has another number than the one both sides had last, or whose old number is being
    taken off there. Not one that is to stay here: asked for once, it is not asked for again."""
    noted = func.coalesce(StockIssue.waybill, "")
    changed = and_(
        noted != DrukArmyReport.agreed_waybill,
        or_(DrukArmyReport.unshared.is_(None), noted != DrukArmyReport.unshared),
    )
    return (
        select(DrukArmyReport.id)
        .join(StockIssue, StockIssue.id == DrukArmyReport.issue_id)
        .where(DrukArmyReport.state == "there", or_(changed, DrukArmyReport.freeing.is_not(None)))
    )


async def tells_a_waybill(db: AsyncSession, take_id: int) -> bool:
    """Whether a waybill of this take (its number there) is to be sent."""
    return (
        await db.scalar(
            _of(take_id).with_only_columns(func.count()).order_by(None).where(DrukArmyReport.id.in_(waybill_to_tell()))
        )
        > 0
    )


async def of_take(db: AsyncSession, take_id: int) -> list[DrukArmyReport]:
    """Every report of a take (its number there), the oldest first."""
    return list(await db.scalars(_of(take_id).execution_options(populate_existing=True)))


def _of(take_id: int):
    take = select(DrukArmyTake.id).where(DrukArmyTake.da_id == take_id).scalar_subquery()
    return select(DrukArmyReport).where(DrukArmyReport.take_id == take).order_by(DrukArmyReport.id)


# --- The intent ------------------------------------------------------------------------------------


async def intend(
    db: AsyncSession,
    take: DrukArmyTake,
    issue: StockIssue | None,
    product_id: int | None,
    data: DrukArmyReportIn,
    *,
    actor: User,
) -> DrukArmyReport:
    """Write down that a dispatch note is to be told to DrukArmy: so many units of the take's product as it has.
    In the caller's transaction, the order's row held. A note has one report, and one given up may go after all."""
    if take.da_state in ("application", "rejected"):
        raise _refusal(409, "drukarmy_not_accepted", "PrintArmy has not accepted the test print of this take yet.")
    if issue and issue.id in await previous_dispatches(db, take):
        raise _refusal(409, "drukarmy_nothing_to_report", "This dispatch predates linking and was counted already.")
    units = await _units(db, issue.id, product_id) if issue is not None and product_id is not None else 0
    if not units:
        raise _refusal(
            409,
            "drukarmy_nothing_to_report",
            "This dispatch note has no units of the product PrintArmy asked for, so there is nothing to report.",
        )
    row = await db.scalar(
        select(DrukArmyReport)
        .where(DrukArmyReport.issue_id == issue.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        row = DrukArmyReport(take_id=take.id, issue_id=issue.id, quantity=units, known=[])
        db.add(row)
    elif row.state != "dropped":
        raise _changed()
    row.created_by_id, row.created_at = actor.id, drukarmy_takes._now()
    row.method, row.comment, row.unshared = data.method, _clean(data.comment), None
    row.state, row.try_after, row.reason, row.asks, row.told = "waiting", None, None, None, None
    await db.flush()
    await drukarmy_photos.bind(db, row.id, data.photos, take.project_id)
    return row


# --- Made on the site --------------------------------------------------------------------------------


def of_the_site(row: DrukArmyReport) -> bool:
    """Made there, and no note here is known to be it."""
    return row.known is None


async def bind(
    db: AsyncSession,
    take: DrukArmyTake,
    report_id: int,
    issue: StockIssue | None,
    product_id: int | None,
    *,
    actor: User,
) -> DrukArmyReport:
    """A dispatch note is of a report made on the site: nothing is sent, and their waybills are compared at the
    next reading. In the caller's transaction, the order's row held. It has to be of as many units."""
    row = await db.scalar(
        select(DrukArmyReport)
        .where(DrukArmyReport.id == report_id, DrukArmyReport.take_id == take.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or not of_the_site(row):
        raise _changed()
    units = await _units(db, issue.id, product_id) if issue is not None and product_id is not None else 0
    if units != row.quantity:
        raise _refusal(
            409,
            "drukarmy_other_quantity",
            f"The report on PrintArmy's site is of {row.quantity} pcs and the dispatch note of {units}.",
        )
    given_up = await db.scalar(select(DrukArmyReport).where(DrukArmyReport.issue_id == issue.id))
    if given_up is not None:
        if given_up.state != "dropped":
            raise _changed()
        await db.delete(given_up)
        await db.flush()
    row.issue_id, row.known, row.created_by_id = issue.id, [], actor.id
    await db.flush()
    return row


async def _keep_made_there(db: AsyncSession, user: User, take: DrukArmyTake, parcels: Iterable[Parcel]) -> None:
    """The reports made on the site that the order does not count: it is not finished without a note of each.
    One a person is asked about is kept too, for the question to name it."""
    kept = {row.da_id for row in await of_take(db, take.da_id)}
    await db.commit()
    for parcel in parcels:
        if parcel.number in kept:
            continue
        sent, at = (await _as_sent(db, user, parcel)).sent, parcel.created_at or drukarmy_takes._now()
        made = {"take_id": take.id, "state": "there", "da_id": parcel.number, "created_at": at}
        said = {"quantity": sent, "da_quantity": sent, "method": parcel.method, **_said(parcel)}
        await db.execute(insert(DrukArmyReport).values(**made, **said))
        await db.commit()


async def _gone(db: AsyncSession, user: User, rows: Iterable[DrukArmyReport], parcels: Mapping[int, Parcel]) -> bool:
    """A report that is no longer among the take's is read by itself: a hidden one is still there, and the note
    of a deleted one is without a report again. True – one was deleted."""
    found = False
    for row in rows:
        if row.state != "there" or row.da_id in parcels:
            continue
        _, stands = await drukarmy_connection.ask(db, user, lambda token, n=row.da_id: _is_there(token, n))
        if stands:
            continue
        found = True
        if of_the_site(row):
            await db.execute(delete(DrukArmyReport).where(DrukArmyReport.id == row.id))
        else:
            nothing = ("da_id", "da_code", "da_waybill", "da_quantity", "parcel", "quality", "accepted")
            nothing += ("agreed_waybill", "freeing", "unshared", "sent_at", "sent_waybill", "reason", "try_after")
            await _put(db, row, state="dropped", **dict.fromkeys(nothing))
            await drukarmy_photos.unbind(db, row.id)
        await db.commit()
        logger.info("DrukArmy: report %s (%s) was deleted there", row.id, row.da_id)
    return found


async def _is_there(token: str, number: int) -> bool:
    try:
        await drukarmy.report(token, number)
    except drukarmy.RequestsRefused as e:
        if e.reason is not drukarmy.RefusedFor.GONE:
            raise
        return False
    return True


def units_in_note(product_id: int | None):
    """How many finished units of a product a note (``StockIssue``) has, as a part of a query; its loose parts
    are none, and neither is what is left of a product that is gone."""
    of_product = StockIssueLine.product_id == product_id if product_id is not None else false()
    return (
        select(func.coalesce(func.sum(StockIssueLine.quantity), 0))
        .where(StockIssueLine.issue_id == StockIssue.id, of_product, StockIssueLine.part_name.is_(None))
        .correlate(StockIssue)
        .scalar_subquery()
    )


async def previous_dispatches(db: AsyncSession, take: DrukArmyTake) -> set[int]:
    """A linked order's existing dispatches are already reflected in the site's shipped total."""
    from backend.app.models.project import ProjectEvent

    events = await db.scalars(
        select(ProjectEvent.payload).where(
            ProjectEvent.project_id == take.project_id, ProjectEvent.kind == "drukarmy_linked"
        )
    )
    return {i for event in events if event.get("take_id") == take.da_id for i in event.get("prior_issues", [])}


async def _units(db: AsyncSession, issue_id: int, product_id: int) -> int:
    return await db.scalar(select(units_in_note(product_id)).where(StockIssue.id == issue_id))


def _clean(comment: str | None) -> str | None:
    return (comment or "").strip() or None


# --- One move ----------------------------------------------------------------------------------------


async def advance(
    db: AsyncSession, user: User, facts: TakeFacts, *, may_send: bool = True, only: int | None = None
) -> bool:
    """What a take just read says of its reports is kept, and the oldest one that can go is sent (``only`` –
    that one and no other). True – DrukArmy was written to, and the take is to be read again. Under the take's
    lock; raises when DrukArmy does not answer, as a reading does."""
    take = await drukarmy_takes.of_take(db, facts.take_id)
    if facts.parcels is None or take is None:
        return False
    rows = await of_take(db, facts.take_id)
    parcels = {parcel.number: parcel for parcel in facts.parcels}
    await db.commit()
    if await _gone(db, user, rows, parcels):
        rows = await of_take(db, facts.take_id)
    await _refresh(db, rows, parcels)
    # A refresh of the whole take can also reach a report not selected by due().
    waiting = await waiting_for_waybill(db, rows)
    going = [row for row in rows if row.state not in FINISHED_REPORTS and row.issue_id not in waiting]
    notes = await _waybills(db, going)
    await db.commit()
    settled = {row.da_id for row in rows if not of_the_site(row)}.union(take.counted or ())
    free = [parcel for number, parcel in parcels.items() if number not in settled]
    if going:
        there = await _theirs(db, user, free, going)
        for row in going:
            there = await _recognise(db, row, _goes_with(row, notes), there, parcels)
    if going or take.project_id is not None:
        await _keep_made_there(db, user, take, free)
    now = drukarmy_takes._now()
    for row in going:
        if row.state != "waiting" or only not in (None, row.id):
            continue
        if not may_send or not is_due(row, now):
            return False
        return await _send(db, user, facts.take_id, row, _goes_with(row, notes), notes.get(row.issue_id))
    return False


async def _refresh(db: AsyncSession, rows: Sequence[DrukArmyReport], parcels: Mapping[int, Parcel]) -> None:
    for row in rows:
        parcel = parcels.get(row.da_id) if row.state == "there" else None
        if parcel is None:
            continue
        said = _said(parcel)
        if parcel.quality is None:
            said["da_quantity"] = parcel.quantity
            if of_the_site(row):
                said["quantity"] = parcel.quantity
        if any(getattr(row, name) != value for name, value in said.items()):
            await _put(db, row, **said)


def _said(parcel: Parcel) -> dict[str, Any]:
    return {
        "da_code": parcel.code,
        "da_waybill": parcel.waybill,
        "parcel": parcel.status,
        "quality": parcel.quality,
        "accepted": parcel.quantity if parcel.quality is not None else None,
    }


async def _put(db: AsyncSession, row: DrukArmyReport, **values: Any) -> None:
    """Write some columns of a report, and nothing else of it. The caller commits."""
    await db.execute(update(DrukArmyReport).where(DrukArmyReport.id == row.id).values(**values))


async def _waybills(db: AsyncSession, rows: Iterable[DrukArmyReport]) -> dict[int | None, str | None]:
    """The numbers in the notes of these reports: note → number."""
    issues = [row.issue_id for row in rows if row.issue_id is not None]
    found = await db.execute(select(StockIssue.id, StockIssue.waybill).where(StockIssue.id.in_(issues)))
    return dict(found.tuples().all())


def _goes_with(row: DrukArmyReport, notes: Mapping[int | None, str | None]) -> str | None:
    """The waybill the report would be sent with now: the note's, but for one that is to stay here."""
    number = notes.get(row.issue_id)
    return None if row.unshared is not None and key(number, "np") == key(row.unshared, "np") else number


async def _theirs(
    db: AsyncSession, user: User, parcels: Collection[Parcel], going: Sequence[DrukArmyReport]
) -> list[There]:
    """The reports there that no note here has, each with how many were sent: a rating has changed the number
    in the take's list. One that was said to be none of them is not asked for."""
    found = []
    for parcel in parcels:
        if not all(parcel.number in (row.known or ()) for row in going):
            found.append(await _as_sent(db, user, parcel))
    return found


async def _as_sent(db: AsyncSession, user: User, parcel: Parcel) -> There:
    sent = parcel.quantity
    if parcel.quality is not None:
        _, sent = await drukarmy_connection.ask(db, user, lambda token: _sent(token, parcel))
    return There(parcel.number, parcel.code, sent, parcel.waybill, method=parcel.method, created_at=parcel.created_at)


async def _sent(token: str, parcel: Parcel) -> int:
    try:
        return report_sent(await drukarmy.report(token, parcel.number)) or parcel.quantity
    except drukarmy.RequestsRefused as e:
        if e.reason is not drukarmy.RefusedFor.GONE:
            raise
        return parcel.quantity  # hidden there: the number that is left is all there is


async def _recognise(
    db: AsyncSession,
    row: DrukArmyReport,
    waybill: str | None,
    there: list[There],
    parcels: Mapping[int, Parcel],
) -> list[There]:
    """Is one of these reports the one of this note? What is left of them for the next note."""
    mine = _mine(row, waybill)
    verdicts = {theirs.number: whose(mine, theirs) for theirs in there}
    if (found := next((theirs for theirs in there if verdicts[theirs.number] == "mine"), None)) is not None:
        said = _said(parcels[found.number])
        await _arrived(db, row, found.number, agreed=mine.waybill or "", da_quantity=found.sent, **said)
        return [theirs for theirs in there if theirs is not found]
    asks = [number for number, verdict in verdicts.items() if verdict == "ask"]
    if row.state == "refused" or (asks and row.state == "asking" and row.asks in asks):
        return there
    if asks or row.state == "asking":
        state = "asking" if asks else "waiting"
        await _put(db, row, state=state, asks=asks[0] if asks else None, reason=None, try_after=None)
        await db.commit()
    return there


def _mine(row: DrukArmyReport, waybill: str | None) -> Sent:
    """What to look for: a report as it was sent, or as it would go now."""
    went_with = row.sent_waybill if row.sent_at is not None else waybill
    return Sent(row.quantity, went_with, row.known or (), row.sent_at)


# --- One waybill in two places ---------------------------------------------------------------------------


async def waybills(db: AsyncSession, user: User, facts: TakeFacts, *, may_send: bool = True) -> bool:
    """What a take just read says of its waybills is kept, and a number changed here is written there. True –
    DrukArmy was written to, and the take is to be read again. Under the take's lock; raises when DrukArmy does
    not answer. What is broken off anywhere is taken up from what is read next."""
    if facts.parcels is None:
        return False
    parcels = {parcel.number: parcel for parcel in facts.parcels}
    query = _of(facts.take_id).where(DrukArmyReport.state == "there", DrukArmyReport.issue_id.is_not(None))
    rows = [row for row in await db.scalars(query.execution_options(populate_existing=True)) if row.da_id in parcels]
    notes = await _waybills(db, rows)
    await db.commit()
    told: list[_Told] = []
    for row in rows:
        parcel, ours = parcels[row.da_id], notes.get(row.issue_id)
        how = {"method": parcel.method, "code": parcel.code, "freeing": row.freeing, "unshared": row.unshared}
        what = waybill(ours, parcel.waybill, row.agreed_waybill, **how)
        if what == "send" or (what == "remember" and row.freeing is not None):
            told.append(_Told(row, parcel, ours))
        elif what == "write":
            await _write_down(db, user, facts.take_id, row, parcel, ours)
        else:
            await _keep_waybill(db, row, parcel, ours, what)
    if not told or not may_send:
        return False
    try:
        # All of them are free before one is written: the number of one may be another's from now on.
        for parcel in told:
            await _free(db, user, parcel)
        for parcel in told:
            await _tell(db, user, parcel)
    except HTTPException:
        for parcel in told:
            await _put(db, parcel.row, try_after=drukarmy_takes._now() + PAUSE)
        await _written(db, facts.take_id)
        raise
    await _written(db, facts.take_id)
    return True


async def _written(db: AsyncSession, take_id: int) -> None:
    """A list asked for before this has the old numbers, and is no reading of the take any more."""
    await drukarmy_takes.note(db, take_id, read_at=drukarmy_takes._now())


@dataclass(frozen=True)
class _Told:
    """A report whose number is to be written there."""

    row: DrukArmyReport
    parcel: Parcel
    ours: str | None


async def _keep_waybill(db: AsyncSession, row: DrukArmyReport, parcel: Parcel, ours: str | None, what: str) -> None:
    """Nothing is to be written on either side; what both have, or that they differ, is remembered."""
    if what == "differs":  # the next change here goes there
        values = {"agreed_waybill": parcel.waybill or "", "unshared": ours or ""}
    elif key(ours, parcel.method) == key(parcel.waybill, parcel.method):
        values = {"agreed_waybill": ours or "", "unshared": None, "reason": None}
    else:
        values = {"unshared": ours or ""}
    values["freeing"] = None
    if any(getattr(row, name) != value for name, value in values.items()):
        await _put(db, row, **values)
        await db.commit()


async def _write_down(
    db: AsyncSession, user: User, take_id: int, row: DrukArmyReport, parcel: Parcel, ours: str | None
) -> None:
    """A number written there goes into the note, if whoever took the take may and it has room for it."""
    if not user.has_permission(Permission.STOCK_MOVE) or len(parcel.waybill or "") > WAYBILL_MAX:
        return
    take = await drukarmy_takes.of_take(db, take_id)
    await db.commit()
    if take is not None and take.project_id is not None:  # before the note, as whoever deletes the order takes them
        await lock_order(db, take.project_id)
    note = select(StockIssue).where(StockIssue.id == row.issue_id).with_for_update()
    issue = await db.scalar(note.execution_options(populate_existing=True))
    if issue is not None and issue.waybill == ours:  # else it was edited meanwhile, and both have changed
        try:
            await stock_issues.update(db, issue, waybill=parcel.waybill)
        except stock_issues.StockIssueError:
            logger.info("DrukArmy: report %s: dispatch note %s awaits carrier reconciliation", row.id, row.issue_id)
            await db.commit()
            return
        await _put(db, row, agreed_waybill=parcel.waybill or "", unshared=None, reason=None, freeing=None)
        logger.info("DrukArmy: report %s: dispatch note %s has its waybill now", row.id, row.issue_id)
    await db.commit()


async def _free(db: AsyncSession, user: User, told: _Told) -> None:
    """Take the number a report had off DrukArmy's list, where it would be in the way of another report. It is
    in two places there, and saving the report puts its own back into the list."""
    row, parcel, method = told.row, told.parcel, told.parcel.method
    old = row.freeing
    if parcel.waybill and key(parcel.waybill, method) != key(told.ours, method):
        if old is None:
            old = parcel.waybill
            await _put(db, row, freeing=old)
            await db.commit()
        await drukarmy_connection.ask(db, user, lambda token: drukarmy.change_report(token, row.da_id, waybill=""))
    if old is None or key(old, method) == key(told.ours, method):
        return
    _, listed = await drukarmy_connection.ask(db, user, lambda token: drukarmy.waybills(token, row.da_id))
    for entry in listed:
        if key(entry.number, method) == key(old, method):
            await drukarmy_connection.ask(
                db, user, lambda token, e=entry: drukarmy.drop_waybill(token, row.da_id, e.entry)
            )


async def _tell(db: AsyncSession, user: User, told: _Told) -> None:
    """Write the note's number there. One that is not accepted stays here until somebody changes it."""
    row, ours = told.row, told.ours or ""
    values = {"agreed_waybill": ours, "unshared": None, "reason": None}
    if key(ours, told.parcel.method) and key(ours, told.parcel.method) != key(told.parcel.waybill, told.parcel.method):
        try:
            await drukarmy_connection.ask(
                db, user, lambda token: drukarmy.change_report(token, row.da_id, waybill=ours)
            )
        except HTTPException as e:
            if code_of(e) not in ("drukarmy_waybill_taken", "drukarmy_report_refused"):
                raise
            logger.info("DrukArmy: the waybill of report %s was not accepted (%s)", row.id, code_of(e))
            values = {"agreed_waybill": "", "unshared": ours, "reason": words_of(e)[:500]}
    await _put(db, row, **values, freeing=None, try_after=None)
    await db.commit()


async def _arrived(db: AsyncSession, row: DrukArmyReport, number: int, *, agreed: str | None, **said: Any) -> None:
    """DrukArmy has it, under this number. ``agreed`` – the waybill both sides have; None – nobody compared."""
    await db.commit()  # the report's row first, as whoever deletes its order takes them
    # It was taken for one without a note until now.
    await db.execute(delete(DrukArmyReport).where(DrukArmyReport.da_id == number, DrukArmyReport.id != row.id))
    values = {"state": "there", "da_id": number, "da_quantity": row.quantity, "agreed_waybill": agreed, **said}
    await _put(db, row, **values, reason=None, try_after=None, asks=None)
    await drukarmy_photos.released(db, row.id)
    await db.commit()
    logger.info("DrukArmy: report %s of dispatch note %s is there: %s", row.id, row.issue_id, number)


async def _send(
    db: AsyncSession, user: User, take_id: int, row: DrukArmyReport, waybill: str | None, noted: str | None
) -> bool:
    """Send one report. True – what became of it is to be read; False – it waits, and holds the later ones."""
    photos = await drukarmy_photos.pictures(db, row.id)
    before = {"sent_at": row.sent_at, "sent_waybill": row.sent_waybill}
    kept_here = f"ТТН {noted}" if noted and not waybill else None
    comment = "\n".join(words for words in (kept_here, row.comment) if words) or None
    await _put(db, row, sent_at=drukarmy_takes._now(), sent_waybill=waybill, reason=None, try_after=None)
    await db.commit()

    async def send(token: str) -> int | None:
        try:
            return await drukarmy.send_report(
                token,
                take_id,
                quantity=row.quantity,
                method=row.method,
                waybill=waybill,
                comment=comment,
                photos=photos,
            )
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: report %s of take %s: %s", row.id, take_id, e)
            return None
        except OSError as e:
            logger.warning("DrukArmy: a photo of report %s was not read: %s", row.id, type(e).__name__)
            raise _refusal(
                409, "drukarmy_photo_lost", "A photo of this parcel cannot be read. Choose its photos again."
            ) from None

    try:
        _, number = await drukarmy_connection.ask(db, user, send)
    except HTTPException as e:  # nothing got there
        await _held_up(db, row, e, **before)
        logger.info("DrukArmy: report %s of take %s was not sent (%s)", row.id, take_id, code_of(e))
        if code_of(e) in OF_THE_CONNECTION:
            raise
        return row.state == "refused"
    if number is not None:
        await _arrived(db, row, number, agreed=waybill or "")
    return True


async def _held_up(db: AsyncSession, row: DrukArmyReport, error: HTTPException, **before: Any) -> None:
    """Why it did not go, and when it may be tried again: by itself, or when its person says so."""
    for_good = code_of(error) in _FOR_GOOD
    state, try_after = ("refused", None) if for_good else ("waiting", drukarmy_takes._now() + PAUSE)
    await _put(db, row, state=state, try_after=try_after, reason=words_of(error)[:500], **before)
    await db.commit()


async def not_read(db: AsyncSession, take_id: int, error: HTTPException) -> None:
    """Their take could not be read, so nothing of it was sent."""
    now = drukarmy_takes._now()
    for row in await on_the_way(db, take_id):
        if row.state == "waiting" and is_due(row, now):
            await _held_up(db, row, error)
    told = _of(take_id).where(DrukArmyReport.id.in_(waybill_to_tell())).execution_options(populate_existing=True)
    for row in list(await db.scalars(told)):
        if not is_ahead(row.try_after, now):
            await _put(db, row, try_after=now + PAUSE)
    await db.commit()


# --- What a person decides ------------------------------------------------------------------------------


def _changed() -> HTTPException:
    return _refusal(409, "drukarmy_report_changed", "This report has changed since. Look at it again.")


def pressed(db: AsyncSession, report_id: int, *states: str) -> AbstractAsyncContextManager[DrukArmyReport]:
    """A report in one of these states, for a person to change it; committed after it."""
    missing = HTTPException(status_code=404, detail="Report not found")
    return held_row(db, DrukArmyReport, report_id, states, missing=missing, changed=_changed())


@asynccontextmanager
async def held_row[T: (DrukArmyReport, DrukArmySample)](
    db: AsyncSession,
    model: type[T],
    row_id: int,
    states: Sequence[str],
    *,
    missing: HTTPException,
    changed: HTTPException,
) -> AsyncIterator[T]:
    """Something that goes to DrukArmy for a take, in one of these states, for a person to change it; committed
    after it."""
    take = await db.scalar(
        select(DrukArmyTake)
        .join(model, model.take_id == DrukArmyTake.id)
        .where(model.id == row_id)
        .execution_options(populate_existing=True)
    )
    await db.commit()
    if take is None:
        raise missing
    async with drukarmy_takes.lock_soon(take.da_id):
        if take.project_id is not None:  # before the row, as whoever deletes the order takes them
            await lock_order(db, take.project_id)
        await take_write_lock(db, model.__table__, row_id)
        row = await db.scalar(
            select(model).where(model.id == row_id).with_for_update().execution_options(populate_existing=True)
        )
        if row is None or row.state not in states:
            raise changed
        yield row
        await db.commit()


def _anew(row: DrukArmyReport) -> None:
    """It may be tried now. A sending that nobody answered keeps its pause: that one may still arrive."""
    row.state, row.try_after, row.reason, row.asks = "waiting", None, None, None


async def retry(db: AsyncSession, report_id: int) -> None:
    """Send it again as it is."""
    async with pressed(db, report_id, "waiting", "refused") as row:
        _anew(row)


async def change(db: AsyncSession, report_id: int, data: DrukArmyReportChange) -> None:
    """Send it as it is said now; how many is the note's to say."""
    async with pressed(db, report_id, "waiting", "asking", "refused") as row:
        project_id = await db.scalar(select(DrukArmyTake.project_id).where(DrukArmyTake.id == row.take_id))
        issue = await db.get(StockIssue, row.issue_id, populate_existing=True) if row.issue_id is not None else None
        if issue is not None and "waybill" in data.model_fields_set:
            try:
                await stock_issues.update(db, issue, waybill=data.waybill)
            except stock_issues.StockIssueError as exc:
                raise _refusal(
                    409, "np_pending", "Reconcile the Nova Poshta document before changing the waybill."
                ) from exc
        row.method, row.comment = data.method, _clean(data.comment)
        _anew(row)
        await db.flush()
        await drukarmy_photos.bind(db, row.id, data.photos, project_id)


async def without_waybill(db: AsyncSession, report_id: int) -> None:
    """DrukArmy has the note's waybill in another report: send it in the comment. The note keeps it, and it is not
    said again until it is another one there."""
    async with pressed(db, report_id, "waiting", "asking", "refused") as row:
        row.unshared = await db.scalar(select(StockIssue.waybill).where(StockIssue.id == row.issue_id))
        _anew(row)


async def drop(db: AsyncSession, report_id: int) -> None:
    """Do not report it: the note stays without a report, and its photos wait for the next one."""
    async with pressed(db, report_id, "waiting", "asking", "refused") as row:
        _anew(row)
        row.state = "dropped"
        await db.flush()
        await drukarmy_photos.unbind(db, row.id)


async def answer(db: AsyncSession, report_id: int, said: DrukArmyReportAnswer) -> None:
    """Is the report made there the one of this note?"""
    async with pressed(db, report_id, "asking") as row:
        taken = await db.scalar(select(DrukArmyReport).where(DrukArmyReport.da_id == said.site_report))
        if row.asks != said.site_report or (taken is not None and not of_the_site(taken)):
            raise _changed()
        if said.same:
            await _arrived(db, row, said.site_report, agreed=None)
        else:
            row.known = [*(row.known or ()), said.site_report]
            _anew(row)
