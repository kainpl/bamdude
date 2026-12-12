"""The downtime journal's one writer («Extended maintenance», spec maintenance-downtime-and-spare-parts).

A record is one stretch a printer could not print. The triggers — an HMS error, a failed print,
an AI pause, the maintenance mode, the printer going offline — call :func:`open_or_attach`:
the first opens a record, the next attach to it as events (one open per printer: the partial
unique index ``ix_downtime_records_one_open``; a racing second INSERT is refused by it and
attaches instead). The printer running again calls :func:`close_open`. A person opens one by
hand (backdated, or open), edits it, closes it, dismisses it as no downtime (an open one ends
then), gives a cause to several at once, ticks the maintenance tasks done in it and deletes it.

Opening a record — by a trigger or by a person, open — or joining an open one ends the printer's
open wait at that moment (``services/downtime_waits``): every pause is an incident or a wait,
never both.

Switched off (``extended_maintenance_enabled``) the triggers open and attach nothing, while a
record left open still closes when its printer prints again; what was written stays and shows
again when it is switched back on. A record never takes a printer out of the queue — only the
maintenance mode does. Every writer flushes; the caller commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core import printer_scope
from backend.app.i18n import t
from backend.app.models.downtime import (
    DowntimeCause,
    DowntimeEvent,
    DowntimeHmsExclusion,
    DowntimeRecord,
    DowntimeRecordPart,
)
from backend.app.models.maintenance import MaintenanceHistory, PrinterMaintenance
from backend.app.models.printer import Printer
from backend.app.services import downtime_photos
from backend.app.services.downtime_hms import excluded, normalise_pattern
from backend.app.services.maintenance_reset import Performer, record_reset

SETTING = "extended_maintenance_enabled"
KINDS = ("hms", "print_failed", "ai_detection", "maintenance_mode", "offline")


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


#: An :func:`edit` argument that was not sent.
UNSET = _Unset()


@dataclass(frozen=True)
class Trigger:
    """What a trigger saw: its kind and moment, and what it knows about it."""

    kind: str
    at: datetime
    hms_code: str | None = None
    hms_text: str | None = None
    archive_id: int | None = None
    print_name: str | None = None
    detector: str | None = None


class RecordAlreadyOpen(Exception):
    """A printer has an open record already; a second may only be a closed (backdated) one."""

    def __init__(self, record_id: int):
        super().__init__(f"Printer already has an open downtime record ({record_id})")
        self.record_id = record_id


def _utc(at: datetime) -> datetime:
    """The journal's clock: naive UTC."""
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _hours(db: AsyncSession, printer_id: int | None) -> float | None:
    if printer_id is None:
        return None
    from backend.app.api.routes.maintenance import get_printer_total_hours

    return await get_printer_total_hours(db, printer_id)


async def _counters(db: AsyncSession, printer_id: int | None) -> tuple[int | None, float | None]:
    from backend.app.services.printer_counters import counters_of

    return await counters_of(db, printer_id) or (None, None)


async def _stamp_end(db: AsyncSession, record: DowntimeRecord, printer_id: int | None) -> None:
    """The printer's hours and print and filament counters at the record's end: a task completed in
    the record later resets to them (N47)."""
    record.hours_at_end = await _hours(db, printer_id)
    record.prints_at_end, record.grams_at_end = await _counters(db, printer_id)


def _stamp(record: DowntimeRecord, performer: Performer) -> None:
    record.handled_by_user_id = performer.user_id
    record.handled_by_chat_id = performer.chat_id
    record.handled_by_name = performer.name


async def _open_record(db: AsyncSession, printer_id: int) -> DowntimeRecord | None:
    return await db.scalar(
        select(DowntimeRecord).where(DowntimeRecord.printer_id == printer_id, DowntimeRecord.ended_at.is_(None))
    )


# -- readers ------------------------------------------------------------------------


async def is_enabled(db: AsyncSession) -> bool:
    """Whether the farm keeps the downtime journal (off by default)."""
    from backend.app.api.routes.settings import get_setting

    return (await get_setting(db, SETTING) or "").strip().lower() == "true"


def cause_label(cause: DowntimeCause, lang: str) -> str:
    """A cause's name in ``lang``: a seeded cause by its code (``downtime_causes_{lang}.json``)
    while it keeps the seeded English name; one the farm renamed, or made, by its own name."""
    if cause.cause_code:
        key = f"{cause.cause_code}.name"
        if cause.name == t("en", "downtime_causes", key):
            label = t(lang, "downtime_causes", key)
            if label != key:
                return label
    return cause.name


async def open_record_id(db: AsyncSession, printer_id: int) -> int | None:
    record = await _open_record(db, printer_id)
    return record.id if record else None


async def covers(db: AsyncSession, printer_id: int, start: datetime, end: datetime) -> bool:
    """Whether a record of the printer covers any moment of ``start``..``end`` — an open one reaches
    now (``downtime_waits``: an incident owns its time, no wait goes on over it)."""
    found = await db.scalar(
        select(DowntimeRecord.id)
        .where(
            DowntimeRecord.printer_id == printer_id,
            DowntimeRecord.started_at <= _utc(end),
            or_(DowntimeRecord.ended_at.is_(None), DowntimeRecord.ended_at >= _utc(start)),
        )
        .limit(1)
    )
    return found is not None


async def without_cause_count(db: AsyncSession, scope: printer_scope.Scope) -> int:
    """Closed records, not dismissed, with no cause — inside ``scope``. A record whose printer was
    deleted is seen only without a printer scope (nobody's printer, everybody's farm)."""
    query = select(func.count()).select_from(DowntimeRecord)
    query = query.where(
        DowntimeRecord.ended_at.is_not(None),
        DowntimeRecord.not_downtime.is_(False),
        DowntimeRecord.cause_id.is_(None),
    )
    narrowed = printer_scope.where_strict(scope, DowntimeRecord.printer_id)
    if narrowed is not None:
        query = query.where(narrowed)
    return int(await db.scalar(query) or 0)


# -- the triggers -------------------------------------------------------------------


async def open_or_attach(
    db: AsyncSession, printer_id: int, trigger: Trigger
) -> tuple[DowntimeRecord, DowntimeEvent] | None:
    """Open a record for ``printer_id`` with the trigger's event, or attach the event to the open one.

    None — the journal is off, the printer is gone, or an HMS code on the farm's «not downtime» list.
    """
    if trigger.kind not in KINDS:
        raise ValueError(f"Unknown downtime trigger: {trigger.kind}")
    if not await is_enabled(db):
        return None
    if trigger.kind == "hms" and trigger.hms_code and await excluded(db, trigger.hms_code):
        return None
    printer_name = await db.scalar(select(Printer.name).where(Printer.id == printer_id))
    if printer_name is None:
        return None
    at = _utc(trigger.at)
    record = await _open_record(db, printer_id)
    if record is None:
        record = DowntimeRecord(
            printer_id=printer_id,
            printer_name=printer_name,
            started_at=at,
            auto_started_at=at,
            hours_at_start=await _hours(db, printer_id),
            opened_by="system",
        )
        try:
            async with db.begin_nested():
                db.add(record)
                await db.flush()
        except IntegrityError:
            # Another writer opened one between the read and the INSERT: the index refused ours.
            record = await _open_record(db, printer_id)
            if record is None:
                raise
    await _end_wait(db, printer_id, at)
    event = DowntimeEvent(
        record_id=record.id,
        kind=trigger.kind,
        occurred_at=at,
        hms_code=trigger.hms_code,
        hms_text=trigger.hms_text,
        archive_id=trigger.archive_id,
        print_name=trigger.print_name,
        detector=trigger.detector,
    )
    db.add(event)
    await db.flush()
    return record, event


async def close_open(db: AsyncSession, printer_id: int, *, at: datetime) -> DowntimeRecord | None:
    """The printer runs again: close its open record. None — nothing open.

    Whatever the switch: a record left open while the journal was off must not stretch over the
    whole off period once it is switched back on.
    """
    record = await _open_record(db, printer_id)
    if record is None:
        return None
    end = max(_utc(at), record.started_at)
    record.ended_at = end
    record.auto_ended_at = end
    await _stamp_end(db, record, printer_id)
    await db.flush()
    return record


# -- a person's doors ---------------------------------------------------------------


async def open_manual(
    db: AsyncSession,
    printer_id: int,
    *,
    started_at: datetime,
    ended_at: datetime | None,
    cause_id: int | None,
    description: str | None,
    performer: Performer,
    reminder: Trigger | None = None,
) -> DowntimeRecord:
    """A person's record — open (``ended_at`` None) or closed at creation (backdated).

    ``reminder`` — the printer's own maintenance reminder the record was opened from: its first event.
    When the printer has an open record already, the reminder becomes that record's event (once per
    code) before :class:`RecordAlreadyOpen` is raised — the caller commits it.
    """
    start = _utc(started_at)
    end = _utc(ended_at) if ended_at is not None else None
    if end is not None and end < start:
        raise ValueError("A downtime cannot end before it starts")
    printer_name = await db.scalar(select(Printer.name).where(Printer.id == printer_id))
    if printer_name is None:
        raise LookupError("Printer not found")
    if end is None:
        current = await _open_record(db, printer_id)
        if current is not None:
            await _attach_reminder(db, current, reminder)
            raise RecordAlreadyOpen(current.id)
    hours = await _hours(db, printer_id)
    prints, grams = await _counters(db, printer_id) if end is not None else (None, None)
    record = DowntimeRecord(
        printer_id=printer_id,
        printer_name=printer_name,
        started_at=start,
        ended_at=end,
        hours_at_start=hours,
        hours_at_end=hours if end is not None else None,
        prints_at_end=prints,
        grams_at_end=grams,
        cause_id=cause_id,
        description=description,
        opened_by="person",
        opened_by_user_id=performer.user_id,
    )
    _stamp(record, performer)
    if end is None:
        try:
            async with db.begin_nested():
                db.add(record)
                await db.flush()
        except IntegrityError:
            current = await _open_record(db, printer_id)
            if current is None:
                raise
            await _attach_reminder(db, current, reminder)
            raise RecordAlreadyOpen(current.id) from None
        await _end_wait(db, printer_id, start)
    else:
        db.add(record)
        await db.flush()
    await _attach_reminder(db, record, reminder)
    return record


async def _end_wait(db: AsyncSession, printer_id: int, at: datetime) -> None:
    """The printer stands for an incident now: its open wait ends at this moment — every pause is
    an incident or a wait, never both (``services/downtime_waits``)."""
    from backend.app.services import downtime_waits

    await downtime_waits.close_open(db, printer_id, at=at)


async def _rest_is_a_wait(db: AsyncSession, record: DowntimeRecord) -> None:
    """A person ended this record and the printer may still stand paused: the rest of the pause is a
    wait from the record's end (``services/downtime_waits``)."""
    from backend.app.services import downtime_waits

    if record.printer_id is not None:
        await downtime_waits.rest_of_pause(db, record.printer_id, at=min(record.ended_at, _now()))


async def _attach_reminder(db: AsyncSession, record: DowntimeRecord, reminder: Trigger | None) -> None:
    """The reminder as ``record``'s event — once: a code the record carries already adds nothing."""
    if reminder is None:
        return
    known = await db.scalar(
        select(DowntimeEvent.id)
        .where(
            DowntimeEvent.record_id == record.id,
            DowntimeEvent.kind == reminder.kind,
            DowntimeEvent.hms_code == reminder.hms_code,
        )
        .limit(1)
    )
    if known is not None:
        return
    db.add(
        DowntimeEvent(
            record_id=record.id,
            kind=reminder.kind,
            occurred_at=_utc(reminder.at),
            hms_code=reminder.hms_code,
            hms_text=reminder.hms_text,
        )
    )
    await db.flush()


async def edit(
    db: AsyncSession,
    record: DowntimeRecord,
    *,
    performer: Performer,
    cause_id=UNSET,
    description=UNSET,
    started_at=UNSET,
    ended_at=UNSET,
) -> DowntimeRecord:
    """Change what was sent. An open record's end is set by closing it, never here."""
    if started_at is not UNSET and started_at is None:
        raise ValueError("A downtime needs its start")
    if ended_at is not UNSET:
        if record.ended_at is None:
            raise ValueError("An open downtime is ended by closing it")
        if ended_at is None:
            raise ValueError("A closed downtime keeps its end")
    start = _utc(started_at) if started_at is not UNSET else record.started_at
    end = _utc(ended_at) if ended_at is not UNSET else record.ended_at
    if end is not None and end < start:
        raise ValueError("A downtime cannot end before it starts")
    record.started_at = start
    if ended_at is not UNSET:
        record.ended_at = end
    if cause_id is not UNSET:
        record.cause_id = cause_id
    if description is not UNSET:
        record.description = description
    _stamp(record, performer)
    await db.flush()
    return record


async def close_by_person(
    db: AsyncSession, record: DowntimeRecord, *, at: datetime | None, performer: Performer
) -> DowntimeRecord:
    """A person closes an open record — now, or at the moment they name."""
    if record.ended_at is not None:
        raise ValueError("The downtime is already closed")
    end = _utc(at) if at is not None else _now()
    if end < record.started_at:
        raise ValueError("A downtime cannot end before it starts")
    record.ended_at = end
    await _stamp_end(db, record, record.printer_id)
    _stamp(record, performer)
    await db.flush()
    await _rest_is_a_wait(db, record)
    return record


async def mark_not_downtime(db: AsyncSession, record: DowntimeRecord, *, value: bool, exclude_hms: bool) -> str | None:
    """Dismiss (or restore) a record. A dismissed open record ends now, so a later failure opens a
    record of its own instead of joining this one. With ``exclude_hms`` its first HMS code joins the
    farm's list; returns the pattern added, None when nothing was added."""
    record.not_downtime = value
    if value and record.ended_at is None:
        record.ended_at = max(_now(), record.started_at)
        await _stamp_end(db, record, record.printer_id)
        await db.flush()
        await _rest_is_a_wait(db, record)
    added = None
    if value and exclude_hms:
        code = await db.scalar(
            select(DowntimeEvent.hms_code)
            .where(
                DowntimeEvent.record_id == record.id, DowntimeEvent.kind == "hms", DowntimeEvent.hms_code.is_not(None)
            )
            .order_by(DowntimeEvent.id)
            .limit(1)
        )
        try:
            pattern = normalise_pattern(code) if code else None
        except ValueError:
            pattern = None
        if (
            pattern
            and await db.scalar(select(DowntimeHmsExclusion.id).where(DowntimeHmsExclusion.pattern == pattern)) is None
        ):
            db.add(DowntimeHmsExclusion(pattern=pattern, seeded=False))
            added = pattern
    await db.flush()
    return added


async def assign_cause(
    db: AsyncSession,
    records: list[DowntimeRecord],
    *,
    cause_id: int,
    description: str | None,
    performer: Performer,
) -> None:
    """One cause for several records (the journal's bulk action); a description, when sent, for each."""
    for record in records:
        record.cause_id = cause_id
        if description is not None:
            record.description = description
        _stamp(record, performer)
    await db.flush()


async def complete_tasks(
    db: AsyncSession, record: DowntimeRecord, item_ids: list[int], *, performer: Performer
) -> list[MaintenanceHistory]:
    """Reset the record's printer's maintenance tasks done in it, through the one reset writer.

    A closed record's tasks are dated at its end, with its end's hours (a counter reset later than
    that stays); an open one's at the printer's now. A task already done in this record is not
    recorded again: the result holds only the new history rows.
    """
    wanted = sorted(set(item_ids))
    items = (
        (
            await db.execute(
                select(PrinterMaintenance)
                .where(PrinterMaintenance.id.in_(wanted))
                .options(selectinload(PrinterMaintenance.maintenance_type))
                .order_by(PrinterMaintenance.id)
            )
        )
        .scalars()
        .all()
    )
    if (
        not wanted
        or record.printer_id is None
        or len(items) != len(wanted)
        or any(item.printer_id != record.printer_id for item in items)
    ):
        raise ValueError("Only the record's printer's maintenance tasks can be completed in it")
    done = set(
        (
            await db.execute(
                select(MaintenanceHistory.printer_maintenance_id).where(
                    MaintenanceHistory.downtime_record_id == record.id,
                    MaintenanceHistory.printer_maintenance_id.in_(wanted),
                )
            )
        )
        .scalars()
        .all()
    )
    closed = record.ended_at is not None
    hours = record.hours_at_end if closed else None
    # A record closed before the counters existed has no snapshot (NULL): they stood at 0 then.
    prints = (record.prints_at_end or 0) if closed else None
    grams = (record.grams_at_end or 0.0) if closed else None
    at = record.ended_at if closed else None
    return [
        await record_reset(
            db,
            item,
            performer=performer,
            hours=hours,
            prints=prints,
            grams=grams,
            at=at,
            downtime_record_id=record.id,
        )
        for item in items
        if item.id not in done
    ]


async def remove_used_part(db: AsyncSession, part: DowntimeRecordPart) -> None:
    await db.delete(part)
    await db.flush()


async def illustrate(db: AsyncSession, event_ids: list[int], photo_id: int) -> None:
    """The frame the trigger already took is these events' picture (a photo of their record)."""
    await db.execute(update(DowntimeEvent).where(DowntimeEvent.id.in_(event_ids)).values(photo_id=photo_id))
    await db.flush()


async def delete_record(db: AsyncSession, record: DowntimeRecord) -> None:
    """Delete a record with its events, parts used and photos (their files after the commit);
    the task history and the stock acts it names stay."""
    record_id = record.id
    await downtime_photos.forget_record(db, record_id)
    # Its stock acts stay, with what they cost; only the link to the record goes.
    from backend.app.services import spare_parts_stock

    await spare_parts_stock.forget_record(db, record_id)
    for model in (DowntimeEvent, DowntimeRecordPart):
        await db.execute(delete(model).where(model.record_id == record_id))
    await db.execute(
        update(MaintenanceHistory)
        .where(MaintenanceHistory.downtime_record_id == record_id)
        .values(downtime_record_id=None)
    )
    await db.delete(record)
    await db.flush()


async def forget_printer(db: AsyncSession, printer_id: int, *, at: datetime) -> None:
    """A printer about to be deleted: its open record closes, every record stays under its name.

    Whatever the switch: the records must not point at a printer that is gone.
    """
    record = await _open_record(db, printer_id)
    if record is not None:
        end = max(_utc(at), record.started_at)
        record.ended_at = end
        record.auto_ended_at = end
        await _stamp_end(db, record, printer_id)
    await db.execute(update(DowntimeRecord).where(DowntimeRecord.printer_id == printer_id).values(printer_id=None))
    await db.flush()
