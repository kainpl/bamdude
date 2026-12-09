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
