"""A downtime record has one writer: ``services/downtime_records.py``.

A trigger opens a record or attaches to the open one (one open per printer — the partial
unique index); the printer running again closes it; a person opens one by hand, backdated or
open, edits, closes, dismisses it as no downtime, gives a cause to several, ticks the tasks it
did and deletes it. Switched off, the triggers write nothing. Every writer flushes; the caller
commits.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from backend.app.models.downtime import DowntimeCause, DowntimeEvent, DowntimeHmsExclusion, DowntimeRecord
from backend.app.models.maintenance import MaintenanceHistory, MaintenanceType, PrinterMaintenance
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.services import downtime_records
from backend.app.services.downtime_records import RecordAlreadyOpen, Trigger
from backend.app.services.maintenance_reset import NOBODY, Performer

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

T0 = datetime(2026, 12, 1, 10, 0)
T1 = datetime(2026, 12, 1, 11, 30)
T2 = datetime(2026, 12, 1, 13, 0)


async def _switch(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value="true" if on else "false"))
    else:
        row.value = "true" if on else "false"
    await db.commit()


@pytest.fixture
async def on(db_session):
    await _switch(db_session, True)
    return db_session


async def _records(db) -> list[DowntimeRecord]:
    return list((await db.execute(select(DowntimeRecord).order_by(DowntimeRecord.id))).scalars().all())


async def _events(db, record_id: int) -> list[DowntimeEvent]:
    rows = await db.execute(
        select(DowntimeEvent).where(DowntimeEvent.record_id == record_id).order_by(DowntimeEvent.id)
    )
    return list(rows.scalars().all())


async def _cause(db, code: str = "nozzle_clog") -> DowntimeCause:
    cause = DowntimeCause(cause_code=code, name=code, category="hotend")
    db.add(cause)
    await db.commit()
    return cause


async def _user(db, name: str = "olena") -> User:
    user = User(username=name)
    db.add(user)
    await db.commit()
    return user


async def test_a_trigger_opens_a_record_with_its_event(on, printer_factory):
    printer = await printer_factory(name="Farm-1", runtime_seconds=3600 * 5)
    result = await downtime_records.open_or_attach(
        on, printer.id, Trigger(kind="hms", at=T0, hms_code="0300100000010001", hms_text="Heatbed failure")
    )
    await on.commit()

    record, event = result
    assert record.printer_id == printer.id
    assert record.printer_name == "Farm-1"
    assert record.started_at == T0 and record.auto_started_at == T0
    assert record.ended_at is None
    assert record.hours_at_start == pytest.approx(5.0)
    assert record.opened_by == "system"
    assert event.record_id == record.id
    assert (event.kind, event.hms_code, event.hms_text, event.occurred_at) == (
        "hms",
        "0300100000010001",
        "Heatbed failure",
        T0,
    )
    assert await downtime_records.open_record_id(on, printer.id) == record.id


async def test_a_second_trigger_attaches(on, printer_factory):
    printer = await printer_factory()
    first, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="hms", at=T0, hms_code="03001000"))
    second, event = await downtime_records.open_or_attach(
        on, printer.id, Trigger(kind="print_failed", at=T1, archive_id=None, print_name="Benchy")
    )
    await on.commit()

    assert second.id == first.id
    [record] = await _records(on)
    assert record.started_at == T0
    events = await _events(on, record.id)
    assert [e.kind for e in events] == ["hms", "print_failed"]
    assert events[1].print_name == "Benchy" and event.id == events[1].id


async def test_a_racing_second_open_attaches(on, printer_factory, monkeypatch):
    printer = await printer_factory()
    await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    await on.commit()

    real = downtime_records._open_record
    missed = []

    async def miss_once(db, printer_id):
        if not missed:
            missed.append(printer_id)
            return None
        return await real(db, printer_id)

    monkeypatch.setattr(downtime_records, "_open_record", miss_once)
    record, event = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="maintenance_mode", at=T1))
    await on.commit()

    assert missed == [printer.id]
    records = await _records(on)
    assert len(records) == 1 and record.id == records[0].id
    assert [e.kind for e in await _events(on, record.id)] == ["offline", "maintenance_mode"]


async def test_an_excluded_hms_code_opens_nothing(on, printer_factory):
    printer = await printer_factory()
    on.add(DowntimeHmsExclusion(pattern="07??2?0000020001", seeded=True))
    await on.commit()

    assert (
        await downtime_records.open_or_attach(on, printer.id, Trigger(kind="hms", at=T0, hms_code="0701230000020001"))
        is None
    )
    assert await _records(on) == []


async def test_off_opens_nothing_and_still_closes_the_open_record(db_session, printer_factory):
    """Switched off, nothing new is opened or attached; a record left open still ends when the printer
    prints again — else switching back on would show the whole off period as one downtime."""
    printer = await printer_factory()
    await _switch(db_session, True)
    record, _ = await downtime_records.open_or_attach(db_session, printer.id, Trigger(kind="offline", at=T0))
    await db_session.commit()

    await _switch(db_session, False)
    assert await downtime_records.is_enabled(db_session) is False
    assert await downtime_records.open_or_attach(db_session, printer.id, Trigger(kind="hms", at=T1)) is None
    closed = await downtime_records.close_open(db_session, printer.id, at=T2)
    await db_session.commit()

    assert closed is not None and closed.id == record.id
    await _switch(db_session, True)
    [kept] = await _records(db_session)
    assert kept.id == record.id and kept.ended_at == T2
    assert len(await _events(db_session, record.id)) == 1


async def test_close_open_stamps_end_and_hours(on, printer_factory):
    printer = await printer_factory(runtime_seconds=3600)
    await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    printer.runtime_seconds = 3600 * 2
    await on.commit()

    record = await downtime_records.close_open(on, printer.id, at=T1)
    await on.commit()

    assert record.ended_at == T1 and record.auto_ended_at == T1
    assert record.hours_at_end == pytest.approx(2.0)
    assert await downtime_records.open_record_id(on, printer.id) is None
    assert await downtime_records.close_open(on, printer.id, at=T2) is None


async def test_manual_backdated_record_is_closed_at_creation(on, printer_factory):
    printer = await printer_factory(name="Farm-3")
    user = await _user(on)
    cause = await _cause(on)

    record = await downtime_records.open_manual(
        on,
        printer.id,
        started_at=T0,
        ended_at=T1,
        cause_id=cause.id,
        description="nozzle swapped",
        performer=Performer.of_user(user),
    )
    await on.commit()

    assert record.opened_by == "person"
    assert record.opened_by_user_id == user.id
    assert (record.started_at, record.ended_at) == (T0, T1)
    assert record.auto_started_at is None and record.auto_ended_at is None
    assert record.cause_id == cause.id and record.description == "nozzle swapped"
    assert record.handled_by_user_id == user.id and record.handled_by_name == "olena"
    assert record.printer_name == "Farm-3"
    assert await downtime_records.open_record_id(on, printer.id) is None


async def test_a_manual_open_beside_an_open_record_is_refused(on, printer_factory):
    printer = await printer_factory()
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    await on.commit()

    with pytest.raises(RecordAlreadyOpen) as refused:
        await downtime_records.open_manual(
            on, printer.id, started_at=T1, ended_at=None, cause_id=None, description=None, performer=NOBODY
        )
    assert refused.value.record_id == record.id
    # A backdated, closed one beside it is fine.
    await downtime_records.open_manual(
        on, printer.id, started_at=T0, ended_at=T1, cause_id=None, description=None, performer=NOBODY
    )
    await on.commit()
    assert len(await _records(on)) == 2


async def test_an_end_before_the_start_is_refused(on, printer_factory):
    printer = await printer_factory()
    with pytest.raises(ValueError):
        await downtime_records.open_manual(
            on, printer.id, started_at=T1, ended_at=T0, cause_id=None, description=None, performer=NOBODY
        )
    record = await downtime_records.open_manual(
        on, printer.id, started_at=T0, ended_at=T1, cause_id=None, description=None, performer=NOBODY
    )
    with pytest.raises(ValueError):
        await downtime_records.edit(on, record, performer=NOBODY, ended_at=datetime(2026, 12, 1, 9, 0))
    with pytest.raises(ValueError):
        await downtime_records.edit(on, record, performer=NOBODY, started_at=T2)
    with pytest.raises(ValueError):
        await downtime_records.close_by_person(on, record, at=T2, performer=NOBODY)
    opened, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T1))
    # An open record's end is set by closing it, never by an edit.
    with pytest.raises(ValueError):
        await downtime_records.edit(on, opened, performer=NOBODY, ended_at=T2)
    with pytest.raises(ValueError):
        await downtime_records.close_by_person(on, opened, at=T0, performer=NOBODY)
    closed = await downtime_records.close_by_person(on, opened, at=T2, performer=NOBODY)
    assert closed.ended_at == T2 and closed.auto_ended_at is None


async def test_edit_keeps_what_was_not_sent_and_names_the_person(on, printer_factory):
    printer = await printer_factory()
    cause = await _cause(on)
    user = await _user(on, "taras")
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    await downtime_records.close_open(on, printer.id, at=T1)

    await downtime_records.edit(on, record, performer=Performer.of_user(user), cause_id=cause.id)
    await downtime_records.edit(on, record, performer=Performer.of_user(user), description="belt")
    await on.commit()

    assert (record.cause_id, record.description) == (cause.id, "belt")
    assert (record.started_at, record.ended_at) == (T0, T1)
    assert (record.auto_started_at, record.auto_ended_at) == (T0, T1)
    assert record.handled_by_user_id == user.id and record.handled_by_name == "taras"


async def test_not_downtime_adds_the_hms_code_once(on, printer_factory):
    printer = await printer_factory()
    record, _ = await downtime_records.open_or_attach(
        on, printer.id, Trigger(kind="hms", at=T0, hms_code="0300100000010001")
    )
    await downtime_records.open_or_attach(on, printer.id, Trigger(kind="hms", at=T1, hms_code="0300200000010002"))

    added = await downtime_records.mark_not_downtime(on, record, value=True, exclude_hms=True)
    again = await downtime_records.mark_not_downtime(on, record, value=True, exclude_hms=True)
    await on.commit()

    assert added == "0300100000010001"
    assert again is None
    assert record.not_downtime is True
    patterns = (await on.execute(select(DowntimeHmsExclusion.pattern, DowntimeHmsExclusion.seeded))).all()
    assert [tuple(p) for p in patterns] == [("0300100000010001", False)]
    # A dismissed record is no longer one without a cause, and undoing it brings it back.
    await downtime_records.close_open(on, printer.id, at=T2)
    assert await downtime_records.without_cause_count(on, None) == 0
    assert await downtime_records.mark_not_downtime(on, record, value=False, exclude_hms=False) is None
    assert await downtime_records.without_cause_count(on, None) == 1


async def test_a_dismissed_open_record_closes_so_the_next_failure_opens_a_new_one(on, printer_factory):
    """«Not downtime» on an open record ends it now: a later failure must not join a dismissed record."""
    printer = await printer_factory(runtime_seconds=3600 * 3)
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="hms", at=T0))
    await on.commit()

    await downtime_records.mark_not_downtime(on, record, value=True, exclude_hms=False)
    await on.commit()

    assert record.not_downtime is True
    assert record.ended_at is not None and record.ended_at >= T0
    assert record.hours_at_end == pytest.approx(3.0)
    assert await downtime_records.open_record_id(on, printer.id) is None
    fresh, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="print_failed", at=T2))
    await on.commit()
    assert fresh.id != record.id and fresh.not_downtime is False
    assert [e.kind for e in await _events(on, record.id)] == ["hms"]


async def test_assign_cause_writes_only_the_given_records(on, printer_factory):
    first = await printer_factory()
    second = await printer_factory()
    third = await printer_factory()
    cause = await _cause(on, "belt_or_rod")
    records = []
    for printer in (first, second, third):
        record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
        await downtime_records.close_open(on, printer.id, at=T1)
        records.append(record)
    await on.commit()
    assert await downtime_records.without_cause_count(on, None) == 3

    await downtime_records.assign_cause(
        on, records[:2], cause_id=cause.id, description="worn belts", performer=Performer.of_user(await _user(on))
    )
    await on.commit()

    assert [r.cause_id for r in await _records(on)] == [cause.id, cause.id, None]
    assert [r.description for r in await _records(on)] == ["worn belts", "worn belts", None]
    assert await downtime_records.without_cause_count(on, None) == 1
    assert await downtime_records.without_cause_count(on, frozenset({first.id, second.id})) == 0
    assert await downtime_records.without_cause_count(on, frozenset({third.id})) == 1


async def _task(db, printer_id: int) -> PrinterMaintenance:
    kind = MaintenanceType(name="Clean Nozzle", is_system=True, default_interval_hours=100.0, printer_models='["*"]')
    db.add(kind)
    await db.commit()
    item = PrinterMaintenance(printer_id=printer_id, maintenance_type_id=kind.id)
    db.add(item)
    await db.commit()
    return item


async def test_complete_tasks_resets_through_the_one_writer(on, printer_factory):
    printer = await printer_factory(runtime_seconds=3600 * 10)
    item = await _task(on, printer.id)
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    printer.runtime_seconds = 3600 * 12
    await downtime_records.close_open(on, printer.id, at=T1)
    printer.runtime_seconds = 3600 * 20
    await on.commit()

    [history] = await downtime_records.complete_tasks(on, record, [item.id], performer=NOBODY)
    await on.commit()

    stored = await on.scalar(select(MaintenanceHistory).where(MaintenanceHistory.id == history.id))
    assert stored.downtime_record_id == record.id
    assert stored.hours_at_maintenance == pytest.approx(12.0)
    refreshed = await on.scalar(
        select(PrinterMaintenance)
        .where(PrinterMaintenance.id == item.id)
        .options(selectinload(PrinterMaintenance.maintenance_type))
    )
    assert refreshed.last_performed_hours == pytest.approx(12.0)


async def _item(db, item_id: int) -> PrinterMaintenance:
    return await db.scalar(
        select(PrinterMaintenance).where(PrinterMaintenance.id == item_id).execution_options(populate_existing=True)
    )


def _naive(at: datetime | None) -> datetime | None:
    return at.replace(tzinfo=None) if at is not None and at.tzinfo else at


async def test_tasks_done_in_a_closed_record_are_dated_at_its_end(on, printer_factory):
    """Filled in afterwards, a record's tasks count from when the downtime ended, not from today."""
    printer = await printer_factory(runtime_seconds=3600 * 10)
    item = await _task(on, printer.id)
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    printer.runtime_seconds = 3600 * 12
    await downtime_records.close_open(on, printer.id, at=T1)
    printer.runtime_seconds = 3600 * 20
    await on.commit()

    [history] = await downtime_records.complete_tasks(on, record, [item.id], performer=NOBODY)
    await on.commit()

    assert _naive(history.performed_at) == T1
    stored = await _item(on, item.id)
    assert _naive(stored.last_performed_at) == T1
    assert stored.last_performed_hours == pytest.approx(12.0)


async def test_tasks_done_in_an_older_record_never_move_the_counter_back(on, printer_factory):
    """A task reset since the record ended keeps its later reset; the record still gets its history row."""
    printer = await printer_factory(runtime_seconds=3600 * 10)
    item = await _task(on, printer.id)
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    printer.runtime_seconds = 3600 * 12
    await downtime_records.close_open(on, printer.id, at=T1)
    item.last_performed_at = T2
    item.last_performed_hours = 15.0
    await on.commit()

    [history] = await downtime_records.complete_tasks(on, record, [item.id], performer=NOBODY)
    await on.commit()

    assert history.downtime_record_id == record.id and _naive(history.performed_at) == T1
    assert history.hours_at_maintenance == pytest.approx(12.0)
    stored = await _item(on, item.id)
    assert _naive(stored.last_performed_at) == T2
    assert stored.last_performed_hours == pytest.approx(15.0)


async def test_a_task_done_twice_in_one_record_is_recorded_once(on, printer_factory):
    printer = await printer_factory()
    item = await _task(on, printer.id)
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    await on.commit()

    first = await downtime_records.complete_tasks(on, record, [item.id], performer=NOBODY)
    await on.commit()
    second = await downtime_records.complete_tasks(on, record, [item.id], performer=NOBODY)
    await on.commit()

    assert len(first) == 1 and second == []
    assert await on.scalar(select(func.count()).select_from(MaintenanceHistory)) == 1


async def test_a_task_of_another_printer_is_refused(on, printer_factory):
    printer = await printer_factory()
    other = await printer_factory()
    foreign = await _task(on, other.id)
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    await on.commit()

    with pytest.raises(ValueError):
        await downtime_records.complete_tasks(on, record, [foreign.id], performer=NOBODY)
    with pytest.raises(ValueError):
        await downtime_records.complete_tasks(on, record, [999999], performer=NOBODY)
    assert await on.scalar(select(func.count()).select_from(MaintenanceHistory)) == 0


async def test_forget_printer_closes_and_detaches(on, printer_factory):
    printer = await printer_factory(name="Doomed")
    old = await downtime_records.open_manual(
        on, printer.id, started_at=T0, ended_at=T1, cause_id=None, description=None, performer=NOBODY
    )
    current, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T1))
    await on.commit()

    await downtime_records.forget_printer(on, printer.id, at=T2)
    await on.commit()

    records = await _records(on)
    assert [r.id for r in records] == [old.id, current.id]
    assert all(r.printer_id is None for r in records)
    assert all(r.printer_name == "Doomed" for r in records)
    assert records[1].ended_at == T2
    assert await downtime_records.open_record_id(on, printer.id) is None


async def test_delete_record_takes_its_events_and_keeps_the_task_history(on, printer_factory):
    printer = await printer_factory()
    item = await _task(on, printer.id)
    record, _ = await downtime_records.open_or_attach(on, printer.id, Trigger(kind="offline", at=T0))
    [history] = await downtime_records.complete_tasks(on, record, [item.id], performer=NOBODY)
    await on.commit()

    await downtime_records.delete_record(on, record)
    await on.commit()

    assert await _records(on) == []
    assert await on.scalar(select(func.count()).select_from(DowntimeEvent)) == 0
    stored = await on.scalar(select(MaintenanceHistory).where(MaintenanceHistory.id == history.id))
    assert stored is not None and stored.downtime_record_id is None
