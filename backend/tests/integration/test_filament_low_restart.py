"""A Spoolman-bound slot announced low stays announced through a restart (upstream #3877, m298).

The memory lived only in the process, so every restart announced each slot that was still low once more,
on every printer, at its first AMS frame. It is kept with the printer record now, as the HMS faults are.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.core import database
from backend.app.models.printer import Printer
from backend.app.services import filament_low
from backend.app.services.printer_manager import printer_manager

pytestmark = pytest.mark.integration

PRINTER = 731


def _status(uuid: str = "u1"):
    tray = {"id": 2, "tray_type": "PLA", "tray_color": "00FF00FF", "remain": 80, "tray_uuid": uuid}
    return SimpleNamespace(raw_data={"ams": [{"id": 0, "tray": [tray]}], "vt_tray": [], "ams_extruder_map": {}})


@pytest.fixture
async def factory(test_engine, monkeypatch):
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    async with factory.begin() as db:
        db.add(Printer(id=PRINTER, name="A1-01", serial_number="fl-restart", ip_address="localhost", access_code="0"))
    filament_low.forget_printer(PRINTER)
    yield factory
    filament_low.forget_printer(PRINTER)


@pytest.fixture
def sent(monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr("backend.app.services.notification_service.notification_service.on_filament_low", sent)
    monkeypatch.setattr("backend.app.services.mqtt_relay.mqtt_relay.on_filament_low", AsyncMock())
    monkeypatch.setattr(printer_manager, "get_printer", lambda pid: SimpleNamespace(name="A1-01"))
    monkeypatch.setattr(filament_low, "read_threshold", AsyncMock(return_value=20.0))
    return sent


def _remaining(monkeypatch, grams: float, uuid: str = "u1"):
    monkeypatch.setattr(filament_low, "_bindings", AsyncMock(return_value=(True, {2: grams}, {2: 1000.0})))
    monkeypatch.setattr(printer_manager, "get_status", lambda pid: _status(uuid))


async def _check(factory) -> int:
    async with factory() as db:
        return await filament_low.check_printer(db, PRINTER)


def _restart():
    filament_low.forget_printer(PRINTER)


async def _stored(factory):
    async with factory() as db:
        return await db.scalar(select(Printer.filament_low_announced).where(Printer.id == PRINTER))


async def test_a_low_slot_is_not_announced_again_after_a_restart(factory, sent, monkeypatch):
    _remaining(monkeypatch, 90.0)
    assert await _check(factory) == 1
    assert await _stored(factory) == {"2": "tray_uuid:u1"}

    _restart()
    assert await _check(factory) == 0
    assert sent.await_count == 1


async def test_a_new_spool_after_a_restart_is_announced(factory, sent, monkeypatch):
    _remaining(monkeypatch, 90.0)
    assert await _check(factory) == 1

    _restart()
    _remaining(monkeypatch, 90.0, uuid="u2")
    assert await _check(factory) == 1
    assert await _stored(factory) == {"2": "tray_uuid:u2"}


async def test_a_refilled_slot_re_arms_through_a_restart(factory, sent, monkeypatch):
    _remaining(monkeypatch, 90.0)
    assert await _check(factory) == 1

    _remaining(monkeypatch, 600.0)
    assert await _check(factory) == 0
    assert await _stored(factory) is None

    _restart()
    _remaining(monkeypatch, 90.0)
    assert await _check(factory) == 1


async def test_a_failed_read_still_announces(factory, sent, monkeypatch):
    _remaining(monkeypatch, 90.0)
    assert await _check(factory) == 1
    _restart()

    class Broken:
        async def scalar(self, *args, **kwargs):
            raise RuntimeError("database gone")

    monkeypatch.setattr(filament_low, "evaluate", AsyncMock(return_value=[filament_low.LowSlot(2, "A3", 9, None)]))
    assert await filament_low.check_printer(Broken(), PRINTER) == 1
    # Unread, the record's memory is not overwritten by the process's.
    assert await _stored(factory) == {"2": "tray_uuid:u1"}


async def test_a_deleted_printer_s_memory_is_not_written(factory, sent, monkeypatch):
    _remaining(monkeypatch, 90.0)
    life = printer_manager.printer_life(PRINTER)
    monkeypatch.setattr(printer_manager, "life_holds", lambda pid, captured: captured != life)
    assert await _check(factory) == 1
    assert await _stored(factory) is None


async def test_the_migration_adds_the_column_once(test_engine):
    from backend.app.migrations import m298_filament_low_announced

    async with test_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE printers DROP COLUMN filament_low_announced"))
        await m298_filament_low_announced.upgrade(conn)
        await m298_filament_low_announced.upgrade(conn)
        columns = {row[1] for row in (await conn.execute(text("PRAGMA table_info(printers)"))).all()}
    assert "filament_low_announced" in columns
