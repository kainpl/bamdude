"""The downtime triggers at the hook sites that already exist (``services/downtime_triggers``).

An HMS error while the printer is not printing, a failed print (not one cancelled on the
printer's screen, not a calibration run), an AI detection that pauses, entering the maintenance
mode, and going offline mid-print past the debounce open a record or attach to the open one.
An observed edge into RUNNING — or a reconnect while RUNNING — closes it, and so does leaving
the maintenance mode. A deleted printer's open record closes and stays under its name.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app import main as main_module
from backend.app.models.downtime import DowntimeEvent, DowntimeRecord
from backend.app.models.settings import Settings
from backend.app.services import downtime_records, downtime_triggers, obico_actions
from backend.app.services.printer_manager import printer_manager

pytestmark = [pytest.mark.integration]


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


def _status(monkeypatch, state: str | None) -> None:
    monkeypatch.setattr(
        printer_manager, "get_status", lambda _pid: None if state is None else SimpleNamespace(state=state)
    )


async def _records(db, printer_id: int | None = None) -> list[DowntimeRecord]:
    query = select(DowntimeRecord).order_by(DowntimeRecord.id).execution_options(populate_existing=True)
    if printer_id is not None:
        query = query.where(DowntimeRecord.printer_id == printer_id)
    return list((await db.execute(query)).scalars().all())


async def _kinds(db, record_id: int) -> list[str]:
    rows = await db.execute(select(DowntimeEvent.kind).where(DowntimeEvent.record_id == record_id))
    return list(rows.scalars().all())


@pytest.mark.asyncio
async def test_hms_while_paused_opens_and_while_running_does_not(on, printer_factory, monkeypatch):
    paused = await printer_factory()
    running = await printer_factory()

    _status(monkeypatch, "PAUSE")
    ids = await downtime_triggers.hms_raised(paused.id, [("0300100000010001", "Heatbed temperature abnormal")])
    _status(monkeypatch, "RUNNING")
    assert await downtime_triggers.hms_raised(running.id, [("0300100000010001", "Heatbed temperature abnormal")]) == []

    [record] = await _records(on)
    assert record.printer_id == paused.id
    [event] = (await on.execute(select(DowntimeEvent))).scalars().all()
    assert ids == [event.id]
    assert (event.hms_code, event.hms_text) == ("0300100000010001", "Heatbed temperature abnormal")


@pytest.mark.asyncio
async def test_print_failed_opens_and_a_screen_cancel_does_not(on, printer_factory):
    assert downtime_triggers.opens_on_completion("failed", cancelled_on_printer=False, silent=False) is True
    assert downtime_triggers.opens_on_completion("failed", cancelled_on_printer=True, silent=False) is False
    assert downtime_triggers.opens_on_completion("failed", cancelled_on_printer=False, silent=True) is False
    assert downtime_triggers.opens_on_completion("completed", cancelled_on_printer=False, silent=False) is False
    assert downtime_triggers.opens_on_completion("stopped", cancelled_on_printer=False, silent=False) is False

    printer = await printer_factory()
    await downtime_triggers.print_failed(printer.id, archive_id=None, print_name="Benchy.3mf")

    [record] = await _records(on)
    [event] = (await on.execute(select(DowntimeEvent))).scalars().all()
    assert (event.record_id, event.kind, event.print_name) == (record.id, "print_failed", "Benchy.3mf")


@pytest.mark.parametrize(
    ("action", "print_quality", "opens", "detector"),
    [
        ("pause", None, True, "obico"),
        ("pause_and_off", None, True, "obico"),
        ("pause", 3, True, "octoeverywhere"),
        ("notify", None, False, None),
    ],
)
@pytest.mark.asyncio
async def test_ai_pause_opens_and_notify_only_does_not(
    on, printer_factory, monkeypatch, action, print_quality, opens, detector
):
    printer = await printer_factory()
    monkeypatch.setattr(obico_actions, "_pause_print", lambda _pid: None)
    monkeypatch.setattr(obico_actions, "_turn_off_linked_plugs", AsyncMock(return_value=True))
    notify = AsyncMock()
    monkeypatch.setattr(obico_actions, "_notify", notify)
    with patch("backend.app.services.archive_listing.printer_run_is_listed", return_value=True):
        await obico_actions.execute_action(
            printer.id, action, "Benchy", 0.9, b"frame", print_quality=print_quality, printer_name="P"
        )

    notify.assert_awaited_once()
    records = await _records(on)
    assert bool(records) is opens
    if opens:
        [event] = (await on.execute(select(DowntimeEvent))).scalars().all()
        assert (event.kind, event.detector) == ("ai_detection", detector)


@pytest.mark.asyncio
async def test_offline_after_the_debounce_opens_only_mid_print(on, printer_factory, monkeypatch):
    from backend.app.core import database

    mid_print = await printer_factory()
    idle = await printer_factory()
    monkeypatch.setattr(main_module, "_PRINTER_OFFLINE_NOTIFY_DEBOUNCE_SECONDS", 0)
    monkeypatch.setattr(main_module, "async_session", database.async_session)
    monkeypatch.setattr(printer_manager, "is_connected", lambda _pid: False)
    monkeypatch.setattr(main_module.notification_service, "on_printer_offline", AsyncMock())

    await main_module._maybe_notify_printer_offline(mid_print.id, was_printing=True)
    await main_module._maybe_notify_printer_offline(idle.id)

    [record] = await _records(on)
    assert record.printer_id == mid_print.id
    assert await _kinds(on, record.id) == ["offline"]


@pytest.mark.parametrize(
    ("prev", "state", "reconnected", "closes"),
    [
        ("PAUSE", "RUNNING", False, True),
        ("RUNNING", "RUNNING", False, False),
        ("RUNNING", "RUNNING", True, True),
        (None, "RUNNING", False, True),
        ("FAILED", "IDLE", False, False),
        ("IDLE", "PREPARE", False, False),
        ("PAUSE", "PAUSE", True, False),
    ],
)
def test_may_close(prev, state, reconnected, closes):
    assert downtime_triggers.may_close(prev, state, reconnected=reconnected) is closes


@pytest.mark.asyncio
async def test_printing_again_closes_the_open_record(on, printer_factory, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await downtime_triggers.hms_raised(printer.id, [("0300100000010001", None)])

    await downtime_triggers.printing_again(printer.id)

    [record] = await _records(on)
    assert record.ended_at is not None and record.auto_ended_at == record.ended_at


@pytest.mark.asyncio
async def test_maintenance_mode_on_opens_and_off_closes(on, async_client: AsyncClient, printer_factory, monkeypatch):
    printer = await printer_factory()
    from backend.app.services.cloud_link.service import cloud_link_service

    monkeypatch.setattr(cloud_link_service, "request_snapshot", AsyncMock())
    with patch("backend.app.api.routes.printers.printer_manager") as pm:
        pm.connect_printer = AsyncMock(return_value=True)
        parked = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"is_active": False})
        assert parked.status_code == 200
        [record] = await _records(on)
        assert record.ended_at is None
        assert await _kinds(on, record.id) == ["maintenance_mode"]

        back = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"is_active": True})
        assert back.status_code == 200
    [record] = await _records(on)
    assert record.ended_at is not None


@pytest.mark.asyncio
async def test_deleting_a_printer_closes_and_detaches_its_record(on, async_client: AsyncClient, printer_factory):
    printer = await printer_factory(name="Retired")
    other = await printer_factory()
    record, _ = await downtime_records.open_or_attach(
        on, printer.id, downtime_records.Trigger(kind="offline", at=datetime(2026, 12, 1, 10, 0))
    )
    await on.commit()

    response = await async_client.delete(f"/api/v1/printers/{printer.id}")
    assert response.status_code == 200

    [kept] = await _records(on)
    assert kept.id == record.id
    assert kept.printer_id is None and kept.printer_name == "Retired"
    assert kept.ended_at is not None
    # Listed with no printer scope, hidden under one.
    assert await downtime_records.without_cause_count(on, None) == 1
    assert await downtime_records.without_cause_count(on, frozenset({other.id})) == 0


@pytest.mark.asyncio
async def test_off_no_trigger_writes(db_session, printer_factory, monkeypatch):
    await _switch(db_session, False)
    printer = await printer_factory()
    _status(monkeypatch, "IDLE")

    assert await downtime_triggers.hms_raised(printer.id, [("0300100000010001", None)]) == []
    await downtime_triggers.print_failed(printer.id, archive_id=None, print_name="x")
    await downtime_triggers.ai_detected(printer.id, detector="obico", frame=None)
    await downtime_triggers.went_offline(printer.id)
    await downtime_triggers.printing_again(printer.id)

    assert await _records(db_session) == []


@pytest.mark.asyncio
async def test_printing_in_maintenance_mode_keeps_the_record_open(on, printer_factory, monkeypatch):
    """A test print run from the screen while the printer is parked does not end the downtime;
    leaving the maintenance mode does (spec §6.3)."""
    printer = await printer_factory(is_active=False)
    await downtime_records.open_or_attach(
        on, printer.id, downtime_records.Trigger(kind="maintenance_mode", at=datetime(2026, 12, 1, 9, 0))
    )
    await on.commit()

    await downtime_triggers.printing_again(printer.id)

    [record] = await _records(on)
    assert record.ended_at is None


@pytest.mark.asyncio
async def test_off_still_closes_a_record_left_open(db_session, printer_factory, monkeypatch):
    await _switch(db_session, True)
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await downtime_triggers.hms_raised(printer.id, [("0300100000010001", None)])
    await _switch(db_session, False)

    await downtime_triggers.printing_again(printer.id)

    [record] = await _records(db_session)
    assert record.ended_at is not None


def _fault(full_code: str, severity: int = 2):
    from backend.app.services.bambu_mqtt import HMSError

    attr, code = int(full_code[:8], 16), int(full_code[8:], 16)
    return HMSError(code=f"0x{code:X}", attr=attr, module=attr >> 24, severity=severity, full_code=full_code)


def _print_error(value: int, severity: int = 2):
    """A ``print_error`` fault: the whole 32-bit value in ``attr``, an 8-character full code."""
    from backend.app.services.bambu_mqtt import HMSError

    return HMSError(
        code=f"0x{value & 0xFFFF:x}", attr=value, module=value >> 24, severity=severity, full_code=f"{value:08X}"
    )


@pytest.mark.asyncio
async def test_a_fault_pause_opens_for_the_serious_faults_active_then(on, printer_factory, monkeypatch):
    """The fault announced while the printer still showed RUNNING opens the record on the pause that follows —
    not an INFO notice, not the fault this frame announces itself (the notification path takes that one)."""
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    monkeypatch.setattr(main_module, "hms_device_of", lambda _pid: "")
    earlier = _fault("0700200000020003", severity=2)
    notice = _fault("0500030000030001", severity=4)
    now_announced = _fault("0C00010000010002", severity=1)

    await main_module._downtime_status_edges(
        printer.id,
        "RUNNING",
        "PAUSE",
        reconnected=False,
        connected=True,
        hms_errors=[earlier, notice, now_announced],
        new_error_codes={"0C00010000010002"},
    )

    [record] = await _records(on)
    events = (await on.execute(select(DowntimeEvent).where(DowntimeEvent.record_id == record.id))).scalars().all()
    assert [(e.kind, e.hms_code) for e in events] == [("hms", "0700200000020003")]


@pytest.mark.asyncio
async def test_a_pause_without_a_fault_opens_nothing(on, printer_factory, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")

    await main_module._downtime_status_edges(
        printer.id, "RUNNING", "PAUSE", reconnected=False, connected=True, hms_errors=[], new_error_codes=set()
    )
    await main_module._downtime_status_edges(
        printer.id,
        "PREPARE",
        "PAUSE",
        reconnected=False,
        connected=True,
        hms_errors=[_fault("0700200000020003")],
        new_error_codes=set(),
    )

    assert await _records(on) == []


@pytest.mark.asyncio
async def test_the_status_edges_close_on_printing_again(on, printer_factory, monkeypatch):
    printer = await printer_factory()
    _status(monkeypatch, "PAUSE")
    await downtime_triggers.hms_raised(printer.id, [("0300100000010001", None)])

    await main_module._downtime_status_edges(
        printer.id, "RUNNING", "RUNNING", reconnected=True, connected=True, hms_errors=[], new_error_codes=set()
    )

    [record] = await _records(on)
    assert record.ended_at is not None


@pytest.mark.asyncio
async def test_hms_delivery_hands_the_announced_faults_to_the_journal(on, printer_factory, monkeypatch):
    """The notification path gives the journal the serious faults it announces, by their full code, minus a
    printer-side cancel, and the snapshot it took becomes the record's photo."""
    from backend.app.core import database

    printer = await printer_factory()
    _status(monkeypatch, "IDLE")
    monkeypatch.setattr(main_module, "async_session", database.async_session)
    monkeypatch.setattr(main_module, "hms_device_of", lambda _pid: "")
    monkeypatch.setattr(printer_manager, "session_still_lives", lambda _pid: True)
    monkeypatch.setattr(printer_manager, "get_printer", lambda _pid: None)
    monkeypatch.setattr(main_module.notification_service, "on_printer_error", AsyncMock())
    monkeypatch.setattr(main_module, "_capture_snapshot_for_notification", AsyncMock(return_value=b"frame"))
    attach = AsyncMock()
    monkeypatch.setattr(downtime_triggers, "attach_frame", attach)
    fault = _fault("0300100000010001", severity=1)
    cancel = _print_error(0x0500400E)
    info = _fault("0500030000030001", severity=4)
    errors = [fault, cancel, info]

    await main_module._deliver_hms_notifications(printer.id, errors, {main_module._hms_notify_key(e) for e in errors})

    [record] = await _records(on)
    events = (await on.execute(select(DowntimeEvent).where(DowntimeEvent.record_id == record.id))).scalars().all()
    assert [e.hms_code for e in events] == ["0300100000010001"]
    attach.assert_awaited_once()
    assert attach.await_args.args == ([events[0].id], b"frame")


@pytest.mark.asyncio
async def test_a_downtime_failure_does_not_block_the_maintenance_switch(
    on, async_client: AsyncClient, printer_factory, monkeypatch
):
    printer = await printer_factory()
    from backend.app.services.cloud_link.service import cloud_link_service

    monkeypatch.setattr(cloud_link_service, "request_snapshot", AsyncMock())
    monkeypatch.setattr(downtime_records, "open_or_attach", AsyncMock(side_effect=RuntimeError("journal broke")))
    with patch("backend.app.api.routes.printers.printer_manager") as pm:
        pm.connect_printer = AsyncMock(return_value=True)
        parked = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"is_active": False})

    assert parked.status_code == 200, parked.text
    assert parked.json()["is_active"] is False


def test_a_failed_print_reaches_the_journal_only_through_its_gate():
    """``_on_print_complete_impl`` spawns ``print_failed`` only under ``opens_on_completion`` asked with the
    print's status, the printer's own cancel flag and the calibration silence."""
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(main_module._on_print_complete_impl)))
    gates = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and any(
            isinstance(call, ast.Call) and getattr(call.func, "attr", None) == "opens_on_completion"
            for call in ast.walk(node.test)
        )
    ]
    assert len(gates) == 1
    [gate] = gates
    [call] = [
        c
        for c in ast.walk(gate.test)
        if isinstance(c, ast.Call) and getattr(c.func, "attr", None) == "opens_on_completion"
    ]
    assert ast.unparse(call.args[0]) == "print_status"
    keywords = {k.arg: ast.unparse(k.value) for k in call.keywords}
    assert keywords == {"cancelled_on_printer": "bool(data.get('cancelled_on_printer'))", "silent": "silent_run"}
    spawned = [c for c in ast.walk(gate) if isinstance(c, ast.Call) and getattr(c.func, "attr", None) == "print_failed"]
    assert len(spawned) == 1
    everywhere = [
        c for c in ast.walk(tree) if isinstance(c, ast.Call) and getattr(c.func, "attr", None) == "print_failed"
    ]
    assert everywhere == spawned
