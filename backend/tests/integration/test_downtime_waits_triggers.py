"""A pause is an incident or a wait (spec downtime-waits §5.3, §5.7) — the status edges.

A RUNNING → PAUSE edge opens a wait with the reason the pause was classified with, unless a fault
or the printer's own AI detection made it an incident; any way out of PAUSE closes it. The first
frame after BamDude started finds a printer still paused (the wait opens, its start approximate,
or the old one goes on) or no longer paused (the wait left open closes, its end approximate); a
reconnect out of the pause marks the end approximate too.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.app import main as main_module
from backend.app.models.downtime import DowntimeEvent, DowntimeRecord, DowntimeWait
from backend.app.models.settings import Settings
from backend.app.services import downtime_records, downtime_triggers, downtime_waits
from backend.app.services.maintenance_reset import Performer
from backend.app.services.printer_manager import printer_manager

pytestmark = [pytest.mark.integration]

T0 = datetime(2026, 12, 10, 10, 0)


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
    """The triggers' clock, moved by the test."""
    moment = {"now": T0}
    monkeypatch.setattr(downtime_triggers, "_now", lambda: moment["now"])
    monkeypatch.setattr(main_module, "hms_device_of", lambda _pid: "")
    return moment


def _status(monkeypatch, state: str) -> None:
    monkeypatch.setattr(printer_manager, "get_status", lambda _pid: SimpleNamespace(state=state))


def _live(monkeypatch, state: str, errors=(), *, connected: bool = True) -> None:
    """What BamDude sees of the printer now: its state, the connection and the standing codes."""
    status = SimpleNamespace(state=state, connected=connected, hms_errors=list(errors))
    monkeypatch.setattr(printer_manager, "get_status", lambda _pid: status)


def _fault(full_code: str, severity: int = 2):
    from backend.app.services.bambu_mqtt import HMSError

    attr, code = int(full_code[:8], 16), int(full_code[8:], 16)
    return HMSError(code=f"0x{code:X}", attr=attr, module=attr >> 24, severity=severity, full_code=full_code)


def _print_error(value: int, severity: int = 2):
    from backend.app.services.bambu_mqtt import HMSError

    return HMSError(
        code=f"0x{value & 0xFFFF:x}", attr=value, module=value >> 24, severity=severity, full_code=f"{value:08X}"
    )


@pytest.fixture(autouse=True)
def _fresh_observations():
    main_module._downtime_observed.clear()
    yield
    main_module._downtime_observed.clear()


async def _edges(printer_id, prev, current, *, errors=(), pause=None, reconnected=False):
    """One frame after an observed ``prev`` — none when ``prev`` was not reported."""
    if prev in main_module._UNREPORTED_STATES:
        main_module._downtime_observed.discard(printer_id)
    else:
        main_module._downtime_observed.add(printer_id)
    await main_module._downtime_status_edges(
        printer_id,
        prev,
        current,
        reconnected=reconnected,
        connected=True,
        hms_errors=list(errors),
        new_error_codes=set(),
        pause=pause,
    )


async def _waits(db) -> list[DowntimeWait]:
    query = select(DowntimeWait).order_by(DowntimeWait.id).execution_options(populate_existing=True)
    return list((await db.execute(query)).scalars().all())


async def _records(db) -> list[DowntimeRecord]:
    query = select(DowntimeRecord).order_by(DowntimeRecord.id).execution_options(populate_existing=True)
    return list((await db.execute(query)).scalars().all())


async def _events(db) -> list[DowntimeEvent]:
    return list((await db.execute(select(DowntimeEvent).order_by(DowntimeEvent.id))).scalars().all())


RUNOUT = ("filament_runout", "Filament runout", "0300_8004")


@pytest.mark.asyncio
async def test_a_runout_pause_opens_a_wait_and_resume_closes_it(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _edges(printer.id, "RUNNING", "PAUSE", errors=[_print_error(0x03008004, severity=3)], pause=RUNOUT)
    clock["now"] = T0 + timedelta(minutes=2)
    await _edges(printer.id, "PAUSE", "RUNNING")

    [wait] = await _waits(on)
    assert wait.reason == "filament_runout"
    assert (wait.ended_at - wait.started_at).total_seconds() == 120
    assert (wait.start_approximate, wait.end_approximate) == (False, False)
    assert await _records(on) == []


@pytest.mark.asyncio
async def test_the_printers_own_detection_opens_a_record_not_a_wait(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _edges(
        printer.id,
        "RUNNING",
        "PAUSE",
        errors=[_print_error(0x03008003, severity=3)],
        pause=("ai_spaghetti", "AI: spaghetti", "0300_8003"),
    )

    [record] = await _records(on)
    [event] = await _events(on)
    assert event.record_id == record.id
    assert (event.kind, event.detector, event.hms_code, event.hms_text) == (
        "ai_detection",
        "printer",
        "03008003",
        "AI: spaghetti",
    )
    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_a_pause_over_a_standing_fault_is_a_record_not_a_wait(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _edges(
        printer.id,
        "RUNNING",
        "PAUSE",
        errors=[_fault("0300100000010001", severity=1)],
        pause=("hms_other", "Heatbed temperature abnormal", "0300_1000"),
    )

    assert len(await _records(on)) == 1
    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_a_fault_announced_after_the_pause_leaves_no_wait(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _edges(printer.id, "RUNNING", "PAUSE", pause=("user", "Paused by user", "0300_8001"))
    assert len(await _waits(on)) == 1

    clock["now"] = T0 + timedelta(seconds=10)
    await downtime_triggers.hms_raised(printer.id, [("0C00010000010002", "Camera fault")])

    assert len(await _records(on)) == 1
    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_a_stop_while_paused_closes_the_wait(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _edges(printer.id, "RUNNING", "PAUSE", pause=("door_open", "Door open", "0300_800F"))
    clock["now"] = T0 + timedelta(minutes=3)
    await _edges(printer.id, "PAUSE", "FAILED")

    [wait] = await _waits(on)
    assert (wait.reason, wait.ended_at, wait.end_approximate) == ("door_open", T0 + timedelta(minutes=3), False)


@pytest.mark.asyncio
async def test_the_first_frame_in_pause_opens_an_approximate_wait(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    standing = [_fault("07FF200000020001", severity=2)]
    await _edges(printer.id, None, "PAUSE", errors=standing)
    await _edges(printer.id, None, "PAUSE", errors=standing)

    [wait] = await _waits(on)
    assert (wait.reason, wait.hms_code, wait.start_approximate) == ("filament_runout", "07FF200000020001", True)
    assert wait.ended_at is None


@pytest.mark.asyncio
async def test_the_first_frame_out_of_pause_closes_the_left_wait(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    await downtime_waits.open_wait(on, printer.id, reason="person_pause", at=T0)
    await on.commit()
    clock["now"] = T0 + timedelta(minutes=10)
    _status(monkeypatch, "IDLE")
    await _edges(printer.id, None, "IDLE")

    [wait] = await _waits(on)
    assert (wait.ended_at, wait.end_approximate) == (T0 + timedelta(minutes=10), True)


@pytest.mark.asyncio
async def test_the_first_frame_in_a_detection_pause_opens_one_record(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    standing = [_print_error(0x03008003, severity=3)]
    await _edges(printer.id, None, "PAUSE", errors=standing)
    await _edges(printer.id, None, "PAUSE", errors=standing)

    assert len(await _records(on)) == 1
    [event] = await _events(on)
    assert (event.kind, event.detector) == ("ai_detection", "printer")
    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_the_pause_edge_returns_its_classification(printer_factory, monkeypatch):
    printer = await printer_factory()
    monkeypatch.setattr(main_module, "hms_device_of", lambda _pid: "")
    monkeypatch.setattr(printer_manager, "session_still_lives", lambda _pid: False)
    state = SimpleNamespace(
        hms_errors=[_print_error(0x03008004, severity=3)],
        pause_reason=None,
        pause_reason_label=None,
        pause_started_at=None,
        layer_num=0,
        subtask_name="part",
        gcode_file=None,
    )

    reason_code, label, hms_code = await main_module._handle_pause_edge(printer.id, state)

    assert (reason_code, hms_code) == ("filament_runout", "0300_8004")
    assert isinstance(label, str) and label


@pytest.mark.asyncio
async def test_off_a_pause_opens_no_wait(db_session, printer_factory, clock, monkeypatch):
    await _switch(db_session, False)
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _edges(printer.id, "RUNNING", "PAUSE", pause=RUNOUT)

    assert await _waits(db_session) == []


# The frames as a connection delivers them (review C1): a client's first callback comes from
# ``_on_connect`` before any report, its state still ``"unknown"``; a paho reconnect replays the
# last state it had. Neither is an observation of the printer.
async def _frame(printer_id, prev, current, *, errors=(), pause=None, reconnected=False, connected=True):
    await main_module._downtime_status_edges(
        printer_id,
        prev,
        current,
        reconnected=reconnected,
        connected=connected,
        hms_errors=list(errors),
        new_error_codes=set(),
        pause=pause,
    )


@pytest.mark.asyncio
async def test_an_open_wait_goes_on_across_a_restart_still_paused(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    await downtime_waits.open_wait(on, printer.id, reason="person_pause", at=T0)
    await on.commit()
    clock["now"] = T0 + timedelta(minutes=10)
    _status(monkeypatch, "PAUSE")
    await _frame(printer.id, None, "unknown")
    await _frame(printer.id, "unknown", "PAUSE")

    [wait] = await _waits(on)
    assert (wait.ended_at, wait.start_approximate) == (None, False)


@pytest.mark.asyncio
async def test_started_mid_pause_the_wait_opens_after_the_unknown_frame(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _frame(printer.id, None, "unknown")
    await _frame(printer.id, "unknown", "PAUSE", errors=[_fault("07FF200000020001", severity=2)])

    [wait] = await _waits(on)
    assert (wait.reason, wait.start_approximate, wait.ended_at) == ("filament_runout", True, None)


@pytest.mark.asyncio
async def test_a_rebuilt_client_keeps_the_pause_wait(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _frame(printer.id, None, "RUNNING")
    await _frame(printer.id, "RUNNING", "PAUSE", pause=RUNOUT)
    clock["now"] = T0 + timedelta(minutes=30)
    await _frame(printer.id, "PAUSE", "unknown")
    await _frame(printer.id, "unknown", "PAUSE")

    [wait] = await _waits(on)
    assert (wait.reason, wait.ended_at, wait.start_approximate) == ("filament_runout", None, False)


@pytest.mark.asyncio
async def test_a_resume_seen_only_after_a_reconnect_is_approximate(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await _frame(printer.id, None, "RUNNING")
    await _frame(printer.id, "RUNNING", "PAUSE", pause=RUNOUT)
    await _frame(printer.id, "PAUSE", "PAUSE", connected=False)
    clock["now"] = T0 + timedelta(minutes=20)
    await _frame(printer.id, "PAUSE", "PAUSE", reconnected=True)
    await _frame(printer.id, "PAUSE", "RUNNING")

    [wait] = await _waits(on)
    assert (wait.ended_at, wait.end_approximate) == (T0 + timedelta(minutes=20), True)


@pytest.mark.asyncio
async def test_a_classifier_failure_on_the_first_frame_breaks_nothing(on, printer_factory, clock, monkeypatch):
    from backend.app.services import hms_errors

    printer = await printer_factory()

    def _broken(*_args, **_kwargs):
        raise RuntimeError("catalogue gone")

    monkeypatch.setattr(hms_errors, "classify_pause_reason", _broken)
    await _frame(printer.id, None, "PAUSE")

    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_a_runout_beside_another_pause_reason_takes_the_runouts_own_text(on, printer_factory, clock, monkeypatch):
    from backend.app.services import hms_catalogue

    printer = await printer_factory()
    monkeypatch.setattr(hms_catalogue, "describe", lambda _device, full, _short, lang="en": f"text of {full}")
    await downtime_triggers.paused(
        printer.id,
        reason_code="user",
        reason_label="Paused by user",
        hms_code="0300_400C",
        full_codes=["07FF200000020001"],
    )

    [wait] = await _waits(on)
    assert (wait.reason, wait.hms_code, wait.hms_text) == (
        "filament_runout",
        "07FF200000020001",
        "text of 07FF200000020001",
    )


@pytest.mark.asyncio
async def test_a_wait_stores_its_code_in_the_records_form(on, printer_factory, clock, monkeypatch):
    printer = await printer_factory()
    await downtime_triggers.paused(
        printer.id,
        reason_code="door_open",
        reason_label="The door is open",
        hms_code="0300_8019",
        full_codes=["03008019"],
    )

    [wait] = await _waits(on)
    assert (wait.reason, wait.hms_code, wait.hms_text) == ("door_open", "03008019", "The door is open")


SPAGHETTI = ("ai_spaghetti", "AI: spaghetti", "0300_8003")
NOBODY = Performer(None, None, None)


@pytest.mark.asyncio
async def test_a_dismissed_detection_leaves_the_rest_of_the_pause_a_wait(on, printer_factory, clock, monkeypatch):
    """A false alarm of the printer's own detection, dismissed «not downtime» while the printer still
    stands paused: the record ends at the dismissal, and the rest of the pause is a wait for the
    printer's message until a person resumes it."""
    printer = await printer_factory()
    spaghetti = _print_error(0x03008003, severity=3)
    _live(monkeypatch, "PAUSE", [spaghetti])
    await _edges(printer.id, "RUNNING", "PAUSE", errors=[spaghetti], pause=SPAGHETTI)
    [record] = await _records(on)

    dismissed = T0 + timedelta(minutes=5)
    monkeypatch.setattr(downtime_records, "_now", lambda: dismissed)
    await downtime_records.mark_not_downtime(on, record, value=True, exclude_hms=False)
    await on.commit()

    [wait] = await _waits(on)
    assert (wait.reason, wait.hms_code, wait.started_at, wait.ended_at) == (
        "printer_message",
        "03008003",
        dismissed,
        None,
    )
    assert wait.start_approximate is False
    clock["now"] = T0 + timedelta(minutes=9)
    await _edges(printer.id, "PAUSE", "RUNNING")
    [wait] = await _waits(on)
    assert (wait.ended_at - wait.started_at).total_seconds() == 240


@pytest.mark.asyncio
async def test_a_record_a_person_closes_mid_pause_leaves_the_rest_a_wait(on, printer_factory, clock, monkeypatch):
    """A person closes a fault's record while the printer still stands paused on the fault: from the
    moment the record ends the printer waits for a person, the fault's own message the reason, its
    code as the pause classifier names it (as on the pause edge)."""
    printer = await printer_factory()
    fault = _fault("0300100000010001", severity=1)
    _live(monkeypatch, "PAUSE", [fault])
    await _edges(
        printer.id, "RUNNING", "PAUSE", errors=[fault], pause=("hms_other", "Heatbed temperature abnormal", "0300_1000")
    )
    [record] = await _records(on)

    closed = T0 + timedelta(minutes=7)
    await downtime_records.close_by_person(on, record, at=closed, performer=NOBODY)
    await on.commit()

    [wait] = await _waits(on)
    assert (wait.reason, wait.hms_code, wait.started_at, wait.ended_at) == (
        "printer_message",
        fault.short_code.replace("_", ""),
        closed,
        None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "connected"), [("IDLE", True), ("FINISH", True), ("PAUSE", False)])
async def test_a_record_ended_with_no_pause_standing_leaves_no_wait(
    on, printer_factory, clock, monkeypatch, state, connected
):
    """Not paused now — or not seen now, the connection down — nothing stands for a person: no wait."""
    printer = await printer_factory()
    spaghetti = _print_error(0x03008003, severity=3)
    _live(monkeypatch, "PAUSE", [spaghetti])
    await _edges(printer.id, "RUNNING", "PAUSE", errors=[spaghetti], pause=SPAGHETTI)
    [record] = await _records(on)

    _live(monkeypatch, state, [spaghetti], connected=connected)
    await downtime_records.close_by_person(on, record, at=None, performer=NOBODY)
    await on.commit()

    assert await _waits(on) == []


@pytest.mark.asyncio
async def test_dismissing_a_closed_record_opens_no_wait(on, printer_factory, clock, monkeypatch):
    """A record already over: its dismissal ends nothing, so it leaves no rest to count."""
    printer = await printer_factory()
    spaghetti = _print_error(0x03008003, severity=3)
    _live(monkeypatch, "PAUSE", [spaghetti])
    await _edges(printer.id, "RUNNING", "PAUSE", errors=[spaghetti], pause=SPAGHETTI)
    [record] = await _records(on)
    _live(monkeypatch, "IDLE")
    await downtime_records.close_by_person(on, record, at=None, performer=NOBODY)
    await on.commit()

    _live(monkeypatch, "PAUSE", [spaghetti])
    await downtime_records.mark_not_downtime(on, record, value=True, exclude_hms=False)
    await on.commit()

    assert await _waits(on) == []
