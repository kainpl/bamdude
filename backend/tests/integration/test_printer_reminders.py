"""The printer's own maintenance reminders on its tasks (stage В, ``services/printer_reminders``).

A Bambu printer asks for maintenance with an HMS code of the ``0501_0400_0003`` family («carbon
rods need cleaning now», …). It shows the code until maintenance is confirmed on its screen, so
BamDude shows it — on the tasks it concerns and on the printer — and never clears it. A record
opened from a reminder carries it as its first event.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from backend.app.api.routes.maintenance import DEFAULT_MAINTENANCE_TYPES, MODEL_MAINTENANCE_TYPES
from backend.app.models.downtime import DowntimeRecord
from backend.app.models.settings import Settings
from backend.app.services import hms_catalogue, printer_reminders
from backend.app.services.bambu_mqtt import HMSError, PrinterState
from backend.app.services.printer_manager import printer_manager

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/maintenance"
CARBON = "0501040000030001"
LASER = "0501040000030010"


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


def _hms(full_code: str, severity: int = 3) -> HMSError:
    return HMSError(
        code=f"0x{int(full_code[8:], 16):x}",
        attr=int(full_code[:8], 16),
        module=int(full_code[:2], 16),
        severity=severity,
        full_code=full_code,
    )


def _reports(monkeypatch, codes_by_printer: dict[int, list[HMSError]]) -> None:
    states: dict[int, PrinterState] = {}
    for printer_id, errors in codes_by_printer.items():
        state = PrinterState()
        state.hms_errors = errors
        states[printer_id] = state
    monkeypatch.setattr(printer_manager, "get_status", lambda printer_id: states.get(printer_id))


def _task(overview: dict, type_code: str) -> dict:
    [task] = [item for item in overview["maintenance_items"] if item["maintenance_type_code"] == type_code]
    return task


async def _overview(client: AsyncClient, printer_id: int) -> dict:
    response = await client.get(f"{API}/printers/{printer_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_reminder_shows_on_the_task_it_concerns(on, async_client, printer_factory, monkeypatch):
    printer = await printer_factory(model="X1C", serial_number="00M09A000000777")
    _reports(monkeypatch, {printer.id: [_hms(CARBON)]})

    overview = await _overview(async_client, printer.id)
    task = _task(overview, "clean_carbon_rods")
    expected = {"code": CARBON, "text": "Carbon rods need cleaning now.", "task_ids": [task["id"]]}
    assert task["printer_asks"] == [expected]
    assert overview["printer_reminders"] == [expected]
    # Only the task it concerns carries it.
    assert [item["maintenance_type_code"] for item in overview["maintenance_items"] if item["printer_asks"]] == [
        "clean_carbon_rods"
    ]

    [farm] = [
        entry for entry in (await async_client.get(f"{API}/overview")).json() if entry["printer_id"] == printer.id
    ]
    assert farm["printer_reminders"] == [expected]
    assert _task(farm, "clean_carbon_rods")["printer_asks"] == [expected]


async def test_a_reminder_without_a_task_shows_on_the_printer_only(on, async_client, printer_factory, monkeypatch):
    printer = await printer_factory(model="H2D", serial_number="0930AB000000001")
    _reports(monkeypatch, {printer.id: [_hms(LASER)]})

    overview = await _overview(async_client, printer.id)
    [reminder] = overview["printer_reminders"]
    assert reminder["code"] == LASER
    assert reminder["task_ids"] == []
    assert reminder["text"]
    assert all(item["printer_asks"] == [] for item in overview["maintenance_items"])


async def test_a_disabled_task_does_not_carry_a_reminder(on, async_client, printer_factory, monkeypatch):
    printer = await printer_factory(model="X1C", serial_number="00M09A000000778")
    _reports(monkeypatch, {printer.id: [_hms(CARBON)]})
    task = _task(await _overview(async_client, printer.id), "clean_carbon_rods")
    response = await async_client.patch(f"{API}/items/{task['id']}", json={"enabled": False})
    assert response.status_code == 200, response.text

    overview = await _overview(async_client, printer.id)
    assert _task(overview, "clean_carbon_rods")["printer_asks"] == []
    [reminder] = overview["printer_reminders"]
    assert (reminder["code"], reminder["task_ids"]) == (CARBON, [])


async def test_other_hms_codes_are_not_reminders(on, async_client, printer_factory, monkeypatch):
    printer = await printer_factory(model="X1C", serial_number="00M09A000000779")
    _reports(monkeypatch, {printer.id: [_hms("0300100000010001", severity=2)]})

    overview = await _overview(async_client, printer.id)
    assert overview["printer_reminders"] == []
    assert all(item["printer_asks"] == [] for item in overview["maintenance_items"])


async def test_a_reminder_muted_on_the_printer_card_is_not_shown(on, async_client, printer_factory, monkeypatch):
    """A muted HMS entry lives in ``hms_muted``, not ``hms_errors``: muted, the reminder is gone everywhere."""
    printer = await printer_factory(model="X1C", serial_number="00M09A000000780")
    state = PrinterState()
    state.hms_muted = [_hms(CARBON)]
    monkeypatch.setattr(printer_manager, "get_status", lambda printer_id: state if printer_id == printer.id else None)

    overview = await _overview(async_client, printer.id)
    assert overview["printer_reminders"] == []
    assert all(item["printer_asks"] == [] for item in overview["maintenance_items"])


async def test_a_lower_case_serial_reads_the_catalogue_of_its_model(on, async_client, printer_factory, monkeypatch):
    """The catalogue is filed by the serial's prefix in capitals; a case-sensitive disk has no ``00m.json``."""
    printer = await printer_factory(model="X1C", serial_number="00m09a000000781")
    _reports(monkeypatch, {printer.id: [_hms(CARBON)]})
    asked: list[str] = []
    real = hms_catalogue.describe

    def describe(device, *args, **kwargs):
        asked.append(device)
        return real(device, *args, **kwargs)

    monkeypatch.setattr(hms_catalogue, "describe", describe)

    [reminder] = (await _overview(async_client, printer.id))["printer_reminders"]
    assert reminder["text"] == "Carbon rods need cleaning now."
    assert set(asked) == {"00M"}


async def test_reminders_need_extended_maintenance(db_session, async_client, printer_factory, monkeypatch):
    await _switch(db_session, False)
    printer = await printer_factory(model="X1C", serial_number="00M09A000000780")
    _reports(monkeypatch, {printer.id: [_hms(CARBON)]})

    overview = await _overview(async_client, printer.id)
    assert overview["printer_reminders"] == []
    assert _task(overview, "clean_carbon_rods")["printer_asks"] == []
    [farm] = [
        entry for entry in (await async_client.get(f"{API}/overview")).json() if entry["printer_id"] == printer.id
    ]
    assert farm["printer_reminders"] == []


async def test_a_record_from_a_reminder_carries_it_as_an_event(on, async_client, printer_factory, monkeypatch):
    printer = await printer_factory(model="X1C", serial_number="00M09A000000781")
    _reports(monkeypatch, {printer.id: [_hms(CARBON)]})
    started = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

    response = await async_client.post(
        "/api/v1/downtime/records",
        json={"printer_id": printer.id, "started_at": started.isoformat(), "reminder_code": CARBON},
    )
    assert response.status_code == 201, response.text
    [event] = response.json()["events"]
    assert event["kind"] == "printer_reminder"
    assert event["hms_code"] == CARBON
    assert event["hms_text"] == "Carbon rods need cleaning now."
    assert event["occurred_at"].startswith("2026-12-01T09:00:00")


async def test_a_reminder_the_printer_no_longer_reports_is_refused(on, async_client, printer_factory, monkeypatch):
    printer = await printer_factory(model="X1C", serial_number="00M09A000000782")
    _reports(monkeypatch, {printer.id: []})

    response = await async_client.post(
        "/api/v1/downtime/records",
        json={
            "printer_id": printer.id,
            "started_at": datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc).isoformat(),
            "reminder_code": CARBON,
        },
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "The printer does not ask for this maintenance now"
    assert await on.scalar(select(func.count()).select_from(DowntimeRecord)) == 0


async def test_a_reminder_for_a_printer_with_an_open_record_joins_that_record(
    on, async_client, printer_factory, monkeypatch
):
    """Maintenance Mode opened a record first: the reminder becomes its event, once, and the answer
    names that record."""
    printer = await printer_factory(model="X1C", serial_number="00M09A000000782")
    _reports(monkeypatch, {printer.id: [_hms(CARBON)]})
    opened = await async_client.post(
        "/api/v1/downtime/records", json={"printer_id": printer.id, "started_at": "2026-12-10T08:00:00Z"}
    )
    assert opened.status_code == 201, opened.text
    body = {"printer_id": printer.id, "started_at": "2026-12-10T09:00:00Z", "reminder_code": CARBON}

    first = await async_client.post("/api/v1/downtime/records", json=body)
    again = await async_client.post("/api/v1/downtime/records", json=body)

    for response in (first, again):
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["record_id"] == opened.json()["id"]
    record = (await async_client.get(f"/api/v1/downtime/records/{opened.json()['id']}")).json()
    reminders = [event for event in record["events"] if event["kind"] == "printer_reminder"]
    assert [event["hms_code"] for event in reminders] == [CARBON]


async def test_every_mapped_task_type_exists():
    known = {entry["type_code"] for entry in DEFAULT_MAINTENANCE_TYPES}
    known |= {entry["type_code"] for types in MODEL_MAINTENANCE_TYPES.values() for entry in types}
    mapped = {code for codes in printer_reminders.TASKS_FOR_REMINDER.values() for code in codes}
    assert mapped
    assert mapped <= known, sorted(mapped - known)
    assert all(code.startswith(printer_reminders.REMINDER_FAMILY) for code in printer_reminders.TASKS_FOR_REMINDER)
