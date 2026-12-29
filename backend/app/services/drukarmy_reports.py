"""The one writer of ``drukarmy_reports`` (spec drukarmy-shipping, §3).

A dispatch note with units of a take is told to DrukArmy as a report, with the photos of the batch. A second one
would be a second parcel there, so the report is an intent first: :func:`intend` writes it in the note's own
transaction, and :func:`advance` sends it afterwards, for whoever has just read the take. The note stands whether
it goes or not, and the report goes whatever became of the order or of the take meanwhile: the parcel has left.

* **Nothing is sent before it is looked for.** ``sent_at`` is written before a sending and taken back only when
  it is known that nothing got there. While it is set, the report may be there: the take is read, and what is
  sent again is sent no sooner than :data:`PAUSE` after it, for an upload may still be going on.
* **Whose a report there is, is decided by ``drukarmy_shipping.whose``.** What the numbers cannot tell, a person
  is asked, and the others do not wait for the answer.
* **One after another, the oldest first.** One that waits holds the later ones: two parcels alike could not be
  told apart otherwise. One that is refused or asked about holds nobody.
* **What DrukArmy refused for good is not repeated**; everything else is tried again by itself.

Whoever sends or answers holds the take's ``drukarmy_takes.lock``. Persons' doors commit; :func:`intend` does not.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import take_write_lock
from backend.app.models.drukarmy import FINISHED_REPORTS, DrukArmyReport, DrukArmyTake
from backend.app.models.stock_issue import StockIssue, StockIssueLine
from backend.app.models.user import User
from backend.app.schemas.drukarmy_report import DrukArmyReportAnswer, DrukArmyReportChange, DrukArmyReportIn
from backend.app.services import drukarmy, drukarmy_connection, drukarmy_photos, drukarmy_takes, stock_issues
from backend.app.services.drukarmy_connection import _refusal, code_of, words_of
from backend.app.services.drukarmy_reading import Parcel, TakeFacts, report_sent
from backend.app.services.drukarmy_shipping import Sent, There, key, whose
from backend.app.services.order_fulfilment import lock_order

logger = logging.getLogger(__name__)

#: From one try to the next.
PAUSE = timedelta(minutes=5)

# A refusal the person has to do something about; after any other the report waits and goes by itself.
_FOR_GOOD = (
    "drukarmy_waybill_taken",
    "drukarmy_report_refused",
    "drukarmy_request_gone",
    "drukarmy_photo_lost",
)
# Not of the report: whoever asked for the reading has to know.
_OF_THE_CONNECTION = ("drukarmy_unreachable", "drukarmy_ended", "drukarmy_not_connected", "cloud_credentials_changed")


def is_due(row: DrukArmyReport, now: datetime) -> bool:
    """Whether it may be tried now. A moment further away than a pause is a clock that was set back."""
    pauses = (row.try_after, row.sent_at + PAUSE if row.sent_at is not None else None)
    return not any(end is not None and now < end <= now + PAUSE for end in pauses)


def ready(rows: Iterable[DrukArmyReport]) -> bool:
    """Whether one of these would be sent now."""
    now = drukarmy_takes._now()
    return any(row.state == "waiting" and is_due(row, now) for row in rows)


# --- What is on its way ----------------------------------------------------------------------------


async def on_the_way(db: AsyncSession, take_id: int) -> list[DrukArmyReport]:
    """The reports of a take (its number there) that DrukArmy does not have, the oldest first."""
    query = _of(take_id).where(DrukArmyReport.state.not_in(FINISHED_REPORTS))
    return list(await db.scalars(query.execution_options(populate_existing=True)))


async def due(db: AsyncSession) -> set[int]:
    """The takes, by their numbers there, with a report to send now."""
    rows = await db.execute(
        select(DrukArmyTake.da_id, DrukArmyReport)
        .join(DrukArmyReport, DrukArmyReport.take_id == DrukArmyTake.id)
        .where(DrukArmyReport.state == "waiting")
        .execution_options(populate_existing=True)
    )
    now = drukarmy_takes._now()
    return {take_id for take_id, row in rows if is_due(row, now)}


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
        row = DrukArmyReport(take_id=take.id, issue_id=issue.id, quantity=units, known=_known(take))
        db.add(row)
    elif row.state != "dropped":
        raise _changed()
    row.created_by_id = actor.id
    row.method, row.comment, row.unshared = data.method, _clean(data.comment), None
    row.state, row.try_after, row.reason, row.asks, row.told = "waiting", None, None, None, None
    await db.flush()
    await drukarmy_photos.bind(db, row.id, data.photos, take.project_id)
    return row


def _known(take: DrukArmyTake) -> list[int]:
    """The numbers its reports had when it was last read: none of them is of a note made now."""
    return sorted(int(number) for number in take.reports or {})


async def _units(db: AsyncSession, issue_id: int, product_id: int) -> int:
    """The finished units of a product in a note; its loose parts are none."""
    lines = select(func.coalesce(func.sum(StockIssueLine.quantity), 0)).where(
        StockIssueLine.issue_id == issue_id,
        StockIssueLine.product_id == product_id,
        StockIssueLine.part_name.is_(None),
    )
    return await db.scalar(lines)


def _clean(comment: str | None) -> str | None:
    return (comment or "").strip() or None


# --- One move ----------------------------------------------------------------------------------------


async def advance(
    db: AsyncSession, user: User, facts: TakeFacts, *, may_send: bool = True, only: int | None = None
) -> bool:
    """What a take just read says of its reports is kept, and the oldest one that can go is sent (``only`` –
    that one and no other). True – DrukArmy was written to, and the take is to be read again. Under the take's
    lock; raises when DrukArmy does not answer, as a reading does."""
    if facts.parcels is None:
        return False
    rows = list(await db.scalars(_of(facts.take_id).execution_options(populate_existing=True)))
    parcels = {parcel.number: parcel for parcel in facts.parcels}
    await _refresh(db, rows, parcels)
    going = [row for row in rows if row.state not in FINISHED_REPORTS]
    notes = await _waybills(db, going)
    await db.commit()
    if not going:
        return False
    bound = {row.da_id for row in rows}
    there = await _theirs(db, user, [parcel for number, parcel in parcels.items() if number not in bound], going)
    for row in going:
        there = await _recognise(db, row, _goes_with(row, notes), there, parcels)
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
    in the take's list. One known to every report that waits is nobody's, and is not asked for."""
    found = []
    for parcel in parcels:
        if all(parcel.number in (row.known or ()) for row in going):
            continue
        sent = parcel.quantity
        if parcel.quality is not None:
            _, sent = await drukarmy_connection.ask(db, user, lambda token, p=parcel: _sent(token, p))
        found.append(
            There(parcel.number, parcel.code, sent, parcel.waybill, method=parcel.method, created_at=parcel.created_at)
        )
    return found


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
    went_with = row.sent_waybill if row.sent_at is not None else waybill
    mine = Sent(row.quantity, went_with, row.known or (), row.sent_at)
    verdicts = {theirs.number: whose(mine, theirs) for theirs in there}
    if (found := next((theirs for theirs in there if verdicts[theirs.number] == "mine"), None)) is not None:
        said = _said(parcels[found.number])
        await _arrived(db, row, found.number, agreed=went_with or "", da_quantity=found.sent, **said)
        return [theirs for theirs in there if theirs is not found]
    asks = [number for number, verdict in verdicts.items() if verdict == "ask"]
    if row.state == "refused" or (asks and row.state == "asking" and row.asks in asks):
        return there
    if asks or row.state == "asking":
        state = "asking" if asks else "waiting"
        await _put(db, row, state=state, asks=asks[0] if asks else None, reason=None, try_after=None)
        await db.commit()
    return there


async def _arrived(db: AsyncSession, row: DrukArmyReport, number: int, *, agreed: str | None, **said: Any) -> None:
    """DrukArmy has it, under this number. ``agreed`` – the waybill both sides have; None – nobody compared."""
    await db.commit()  # the report's row first, as whoever deletes its order takes them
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
        if code_of(e) in _OF_THE_CONNECTION:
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
    await db.commit()


# --- What a person decides ------------------------------------------------------------------------------


def _changed() -> HTTPException:
    return _refusal(409, "drukarmy_report_changed", "This report has changed since. Look at it again.")


@asynccontextmanager
async def _pressed(db: AsyncSession, report_id: int, *states: str) -> AsyncIterator[DrukArmyReport]:
    """A report in one of these states, for a person to change it; committed after it."""
    take = await db.scalar(
        select(DrukArmyTake)
        .join(DrukArmyReport, DrukArmyReport.take_id == DrukArmyTake.id)
        .where(DrukArmyReport.id == report_id)
        .execution_options(populate_existing=True)
    )
    await db.commit()
    if take is None:
        raise HTTPException(status_code=404, detail="Report not found")
    async with drukarmy_takes.lock_soon(take.da_id):
        if take.project_id is not None:  # before the report, as whoever deletes the order takes them
            await lock_order(db, take.project_id)
        await take_write_lock(db, DrukArmyReport.__table__, report_id)
        row = await db.scalar(
            select(DrukArmyReport)
            .where(DrukArmyReport.id == report_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None or row.state not in states:
            raise _changed()
        yield row
        await db.commit()


def _anew(row: DrukArmyReport) -> None:
    """It may be tried now. A sending that nobody answered keeps its pause: that one may still arrive."""
    row.state, row.try_after, row.reason, row.asks, row.told = "waiting", None, None, None, None


async def retry(db: AsyncSession, report_id: int) -> None:
    """Send it again as it is."""
    async with _pressed(db, report_id, "waiting", "refused") as row:
        _anew(row)


async def change(db: AsyncSession, report_id: int, data: DrukArmyReportChange) -> None:
    """Send it as it is said now; how many is the note's to say."""
    async with _pressed(db, report_id, "waiting", "asking", "refused") as row:
        project_id = await db.scalar(select(DrukArmyTake.project_id).where(DrukArmyTake.id == row.take_id))
        issue = await db.get(StockIssue, row.issue_id, populate_existing=True) if row.issue_id is not None else None
        if issue is not None and "waybill" in data.model_fields_set:
            await stock_issues.update(db, issue, waybill=data.waybill)
        row.method, row.comment = data.method, _clean(data.comment)
        row.unshared = issue.waybill if issue is not None and data.without_waybill else None
        _anew(row)
        await db.flush()
        await drukarmy_photos.bind(db, row.id, data.photos, project_id)


async def drop(db: AsyncSession, report_id: int) -> None:
    """Do not report it: the note stays without a report, and its photos wait for the next one."""
    async with _pressed(db, report_id, "waiting", "asking", "refused") as row:
        _anew(row)
        row.state = "dropped"
        await db.flush()
        await drukarmy_photos.unbind(db, row.id)


async def answer(db: AsyncSession, report_id: int, said: DrukArmyReportAnswer) -> None:
    """Is the report made there the one of this note?"""
    async with _pressed(db, report_id, "asking") as row:
        taken = await db.scalar(select(DrukArmyReport.id).where(DrukArmyReport.da_id == said.site_report))
        if row.asks != said.site_report or taken is not None:
            raise _changed()
        if said.same:
            await _arrived(db, row, said.site_report, agreed=None)
        else:
            row.known = [*(row.known or ()), said.site_report]
            _anew(row)
