"""A plate wait while a job waits for the plate (spec downtime-waits §2.2, §5.4).

A printer stands for its plate when a job of its own unpaused queue waits behind the plate-clear
gate and the gate is armed: the wait opens on the scheduler's pass and closes on the pass that no
longer sees it (the job gone, the queue paused, the gate released) — or at once, when the gate is
released. A gate with no job behind it is the night: nobody is waited for, so no wait.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.models.downtime import DowntimeWait
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.settings import Settings
from backend.app.services import downtime_records, downtime_triggers
from backend.app.services.downtime_waits import PLATE
from backend.app.services.maintenance_reset import Performer
from backend.app.services.printer_manager import printer_manager

pytestmark = [pytest.mark.integration]

T0 = datetime(2026, 12, 10, 22, 0)


async def _switch(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    value = "true" if on else "false"
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value=value))
    else:
        row.value = value
    await db.commit()


@pytest.fixture
async def on(db_session):
    await _switch(db_session, True)
    return db_session


@pytest.fixture
def clock(monkeypatch):
    moment = {"now": T0}
    monkeypatch.setattr(downtime_triggers, "_now", lambda: moment["now"])
    return moment


@pytest.fixture
def gates():
    """The in-memory plate-clear gate, restored after the test."""
    before = set(printer_manager._awaiting_plate_clear)
    yield printer_manager._awaiting_plate_clear
    printer_manager._awaiting_plate_clear.clear()
    printer_manager._awaiting_plate_clear.update(before)


async def _held_printer(db, printer_factory, archive_factory, gates, *, paused_queue=False, job=True):
    """A printer whose gate holds ``archive``'s plate, its queue (paused or not) and a marked job."""
    printer = await printer_factory(name="Mini 1")
    archive = await archive_factory(printer.id, print_name="Bracket", filename="bracket.gcode.3mf")
    printer.awaiting_plate_clear = True
    printer.awaiting_plate_clear_archive_id = archive.id
    queue = PrinterQueue(id=printer.id, printer_id=printer.id, is_paused=paused_queue)
    db.add(queue)
    await db.flush()
    item = None
    if job:
        item = PrintQueueItem(queue_id=queue.id, status="pending", position=1)
        item.waiting_reason = "Plate not cleared"
        item.waiting_reason_code = PLATE
        db.add(item)
    await db.commit()
    gates.add(printer.id)
    return printer, archive, queue, item


async def _waits(db) -> list[DowntimeWait]:
    query = select(DowntimeWait).order_by(DowntimeWait.id).execution_options(populate_existing=True)
    return list((await db.execute(query)).scalars().all())


@pytest.mark.asyncio
async def test_a_plate_held_job_opens_a_plate_wait(on, clock, gates, printer_factory, archive_factory):
    printer, archive, _queue, _item = await _held_printer(on, printer_factory, archive_factory, gates)

    await downtime_triggers.plate_pass()

    [wait] = await _waits(on)
    assert (wait.printer_id, wait.reason, wait.archive_id) == (printer.id, PLATE, archive.id)
    assert wait.ended_at is None and wait.started_at == T0


@pytest.mark.asyncio
async def test_a_gate_without_a_job_is_no_wait(on, clock, gates, printer_factory, archive_factory):
    await _held_printer(on, printer_factory, archive_factory, gates, job=False)

    await downtime_triggers.plate_pass()

    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_a_paused_queue_is_no_wait(on, clock, gates, printer_factory, archive_factory):
    _printer, _archive, queue, _item = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()
    [opened] = await _waits(on)
    assert opened.ended_at is None

    queue.is_paused = True
    await on.commit()
    clock["now"] = T0 + timedelta(minutes=30)
    await downtime_triggers.plate_pass()
    clock["now"] = T0 + timedelta(minutes=31)
    await downtime_triggers.plate_pass()

    [closed] = await _waits(on)
    assert closed.ended_at == T0 + timedelta(minutes=30)


@pytest.mark.asyncio
async def test_a_stale_mark_without_the_gate_is_no_wait(on, clock, gates, printer_factory, archive_factory):
    printer, *_ = await _held_printer(on, printer_factory, archive_factory, gates)
    gates.discard(printer.id)

    await downtime_triggers.plate_pass()

    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_the_job_leaving_closes_the_plate_wait(on, clock, gates, printer_factory, archive_factory):
    _printer, _archive, _queue, item = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()

    await on.delete(item)
    await on.commit()
    clock["now"] = T0 + timedelta(minutes=20)
    await downtime_triggers.plate_pass()

    [closed] = await _waits(on)
    assert closed.ended_at == T0 + timedelta(minutes=20)


@pytest.mark.asyncio
async def test_releasing_the_gate_closes_the_plate_wait(on, clock, gates, printer_factory, archive_factory):
    printer, *_ = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()

    clock["now"] = T0 + timedelta(minutes=8)
    await downtime_triggers.plate_released(printer.id)

    [closed] = await _waits(on)
    assert closed.ended_at == T0 + timedelta(minutes=8)
    assert closed.end_approximate is False


async def _until_awaited(mock: AsyncMock, turns: int = 20) -> None:
    for _ in range(turns):
        if mock.await_count:
            return
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_the_gate_release_schedules_the_close(monkeypatch, gates):
    released = AsyncMock()
    monkeypatch.setattr(downtime_triggers, "plate_released", released)
    monkeypatch.setattr(printer_manager, "_loop", asyncio.get_running_loop())
    for name in ("_persist_awaiting_plate_clear", "_broadcast_status_change", "_emit_plate_clear_state"):
        monkeypatch.setattr(printer_manager, name, AsyncMock())
    monkeypatch.setattr(printer_manager, "_tell_wled", lambda _pid: None)

    gates.add(9101)
    printer_manager.set_awaiting_plate_clear(9101, False)
    await _until_awaited(released)
    released.assert_awaited_once_with(9101)

    released.reset_mock()
    gates.add(9102)
    printer_manager.confirm_awaiting_plate_clear_released(9102)
    await _until_awaited(released)
    released.assert_awaited_once_with(9102)

    released.reset_mock()
    printer_manager.set_awaiting_plate_clear(9103, False)
    printer_manager.confirm_awaiting_plate_clear_released(9104)
    for _ in range(20):
        await asyncio.sleep(0)
    released.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_scheduler_settles_plate_waits_after_each_pass(monkeypatch):
    from backend.app.services import print_scheduler as scheduler_module

    scheduler = scheduler_module.PrintScheduler()
    monkeypatch.setattr(scheduler, "check_queue", AsyncMock(return_value=False))
    plate_pass = AsyncMock()
    monkeypatch.setattr(downtime_triggers, "plate_pass", plate_pass)

    async def one_turn(_seconds):
        scheduler._running = False

    # The loop sleeps through ``_sleep_or_wake`` (a spool read ending wakes it, C25), so the turn ends there.
    monkeypatch.setattr(scheduler, "_sleep_or_wake", one_turn)

    await scheduler.run()

    scheduler.check_queue.assert_awaited_once()
    plate_pass.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("column, value", [("archived", True), ("is_active", False)])
async def test_a_printer_out_of_service_is_no_plate_wait(
    on, clock, gates, printer_factory, archive_factory, column, value
):
    printer, _archive, _queue, _item = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()
    setattr(printer, column, value)
    await on.commit()
    clock["now"] = T0 + timedelta(minutes=5)
    await downtime_triggers.plate_pass()

    [wait] = await _waits(on)
    assert wait.ended_at == T0 + timedelta(minutes=5)


@pytest.mark.asyncio
async def test_off_with_no_plate_wait_the_pass_reads_no_queue(
    db_session, test_engine, clock, gates, printer_factory, archive_factory
):
    from sqlalchemy import event

    await _switch(db_session, False)
    await _held_printer(db_session, printer_factory, archive_factory, gates)
    statements: list[str] = []

    def _seen(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    event.listen(test_engine.sync_engine, "before_cursor_execute", _seen)
    try:
        await downtime_triggers.plate_pass()
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", _seen)

    assert await _waits(db_session) == []
    assert statements, "the listener saw the pass"
    assert not [statement for statement in statements if re.search(r"\bprint_queue\b", statement)]


async def _drop(db, item, clock, minutes: float) -> None:
    """The scheduler lost the printer for a pass (a restart, a short drop): the job says «offline»."""
    item.waiting_reason = "Printer offline"
    item.waiting_reason_code = "printer_offline"
    await db.commit()
    clock["now"] = T0 + timedelta(minutes=minutes)
    await downtime_triggers.plate_pass()


async def _back(db, item, clock, minutes: float) -> None:
    item.waiting_reason = "Plate not cleared"
    item.waiting_reason_code = PLATE
    await db.commit()
    clock["now"] = T0 + timedelta(minutes=minutes)
    await downtime_triggers.plate_pass()


@pytest.mark.asyncio
@pytest.mark.parametrize("back_after", [1, 5])
async def test_a_plate_wait_back_within_five_minutes_goes_on(
    on, clock, gates, printer_factory, archive_factory, back_after
):
    """A restart or a short drop of the connection: the job said «offline» for a pass, and the same
    print's plate wait goes on as one row — no second row, no gap counted nowhere."""
    _printer, archive, _queue, item = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()
    await _drop(on, item, clock, 20)
    [closed] = await _waits(on)
    assert closed.ended_at == T0 + timedelta(minutes=20)

    await _back(on, item, clock, 20 + back_after)

    [wait] = await _waits(on)
    assert (wait.started_at, wait.ended_at, wait.end_approximate) == (T0, None, False)
    assert wait.archive_id == archive.id


@pytest.mark.asyncio
async def test_a_plate_wait_back_after_five_minutes_is_a_new_one(on, clock, gates, printer_factory, archive_factory):
    """Gone longer — a printer switched off for the night — the first wait stays ended where it ended."""
    _printer, _archive, _queue, item = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()
    await _drop(on, item, clock, 20)

    await _back(on, item, clock, 26)

    first, second = await _waits(on)
    assert (first.started_at, first.ended_at) == (T0, T0 + timedelta(minutes=20))
    assert (second.started_at, second.ended_at) == (T0 + timedelta(minutes=26), None)


@pytest.mark.asyncio
async def test_another_prints_plate_is_a_new_wait(on, clock, gates, printer_factory, archive_factory):
    printer, _archive, _queue, item = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()
    await _drop(on, item, clock, 20)

    other = await archive_factory(printer.id, print_name="Hinge", filename="hinge.gcode.3mf")
    printer.awaiting_plate_clear_archive_id = other.id
    await on.commit()
    await _back(on, item, clock, 21)

    first, second = await _waits(on)
    assert first.ended_at == T0 + timedelta(minutes=20)
    assert (second.archive_id, second.started_at, second.ended_at) == (other.id, T0 + timedelta(minutes=21), None)


@pytest.mark.asyncio
async def test_a_record_in_the_gap_keeps_the_plate_waits_apart(on, clock, gates, printer_factory, archive_factory):
    """An incident in between owns its time: the plate wait it closed does not go on over it."""
    printer, _archive, _queue, item = await _held_printer(on, printer_factory, archive_factory, gates)
    await downtime_triggers.plate_pass()

    opened = await downtime_records.open_or_attach(
        on, printer.id, downtime_records.Trigger(kind="hms", at=T0 + timedelta(minutes=20), hms_code="0300100000010001")
    )
    assert opened is not None
    record, _event = opened
    await downtime_records.close_by_person(
        on, record, at=T0 + timedelta(minutes=22), performer=Performer(None, None, None)
    )
    await on.commit()
    await _back(on, item, clock, 23)

    first, second = await _waits(on)
    assert first.ended_at == T0 + timedelta(minutes=20)
    assert (second.started_at, second.ended_at) == (T0 + timedelta(minutes=23), None)
