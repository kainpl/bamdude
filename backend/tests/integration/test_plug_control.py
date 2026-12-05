"""A person's plug switch and live read go through one door (spec telegram-printer-plugs-and-sensors).

The web's control button and the Telegram bot both switch a plug by hand. What follows a switch —
the stored state, the auto-off reset on ON, the printer marked offline when its mains go OFF, the
linked scripts — lives in ``plug_control.switch_by_person`` so the second door cannot drift from
the first. The live read is shared the same way, with a bound on the device for the bot's screen.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.services import plug_control
from backend.app.services.plug_control import PlugReading, read_live, switch_by_person

pytestmark = pytest.mark.asyncio


@pytest.fixture
def driver(monkeypatch):
    service = SimpleNamespace(
        turn_on=AsyncMock(return_value=True),
        turn_off=AsyncMock(return_value=True),
        toggle=AsyncMock(return_value=True),
        get_status=AsyncMock(return_value={"state": "ON", "reachable": True, "device_name": "dev"}),
        get_energy=AsyncMock(return_value={"power": 12.0}),
    )
    monkeypatch.setattr(plug_control, "_driver", AsyncMock(return_value=service))
    return service


@pytest.fixture
def effects(monkeypatch):
    switched = AsyncMock()
    offline = MagicMock()
    monkeypatch.setattr(plug_control, "plug_switched", switched)
    monkeypatch.setattr(plug_control.printer_manager, "mark_printer_offline", offline)
    return SimpleNamespace(switched=switched, offline=offline)


async def test_on_writes_state_and_resets_auto_off(db_session, smart_plug_factory, driver, effects):
    plug = await smart_plug_factory(auto_off_executed=True, last_state="OFF")

    assert await switch_by_person(db_session, plug, "on") == "done"

    await db_session.refresh(plug)
    assert plug.last_state == "ON"
    assert plug.auto_off_executed is False
    assert plug.last_checked is not None
    driver.turn_on.assert_awaited_once()
    effects.switched.assert_awaited_once()
    assert effects.switched.await_args.args[1] is True
    assert effects.switched.await_args.kwargs["scripts"] == "manual"


async def test_off_of_the_mains_marks_the_printer_offline(
    db_session, printer_factory, smart_plug_factory, driver, effects
):
    printer = await printer_factory()
    plug = await smart_plug_factory(printer_id=printer.id, controls_printer_power=True)

    assert await switch_by_person(db_session, plug, "off") == "done"

    effects.offline.assert_called_once_with(printer.id)
    await db_session.refresh(plug)
    assert plug.last_state == "OFF"
    assert effects.switched.await_args.args[1] is False


async def test_off_of_an_accessory_leaves_the_printer(db_session, printer_factory, smart_plug_factory, driver, effects):
    printer = await printer_factory()
    plug = await smart_plug_factory(printer_id=printer.id, controls_printer_power=False)

    assert await switch_by_person(db_session, plug, "off") == "done"

    effects.offline.assert_not_called()


async def test_incomplete_row_asks_no_driver(db_session, smart_plug_factory, driver, effects):
    plug = await smart_plug_factory(ip_address=None)

    assert await switch_by_person(db_session, plug, "on") == "incomplete"

    driver.turn_on.assert_not_awaited()
    effects.switched.assert_not_awaited()


async def test_refusing_driver_is_unreachable_and_writes_nothing(db_session, smart_plug_factory, driver, effects):
    plug = await smart_plug_factory(last_state="OFF")
    driver.turn_on.return_value = False

    assert await switch_by_person(db_session, plug, "on") == "unreachable"

    await db_session.refresh(plug)
    assert plug.last_state == "OFF"
    assert plug.last_checked is None
    effects.switched.assert_not_awaited()


async def test_read_live_times_out(db_session, smart_plug_factory, driver):
    plug = await smart_plug_factory()

    async def hang(_plug):
        await asyncio.sleep(10)

    driver.get_status.side_effect = hang
    started = time.monotonic()

    reading = await read_live(db_session, plug, timeout=0.2)

    assert time.monotonic() - started < 2
    assert reading == PlugReading(None, False, None, None)
    await db_session.refresh(plug)
    assert plug.last_checked is None


async def test_read_live_reads_the_driver_and_stores_the_state(db_session, smart_plug_factory, driver):
    plug = await smart_plug_factory(last_state="OFF")

    reading = await read_live(db_session, plug, timeout=5.0)

    assert reading == PlugReading("ON", True, "dev", {"power": 12.0})
    assert reading.watts == 12.0
    await db_session.refresh(plug)
    assert plug.last_state == "ON"


async def test_read_live_mqtt_reads_the_subscription(db_session, smart_plug_factory, driver, monkeypatch):
    plug = await smart_plug_factory(plug_type="mqtt")
    relay = MagicMock()
    relay.smart_plug_service.get_plug_data.return_value = SimpleNamespace(state="ON", power=55.0, energy=1.2)
    relay.smart_plug_service.is_reachable.return_value = True
    monkeypatch.setattr(plug_control, "mqtt_relay", relay)

    reading = await read_live(db_session, plug, timeout=5.0)

    assert reading == PlugReading("ON", True, None, {"power": 55.0, "today": 1.2})
    driver.get_status.assert_not_awaited()


async def test_watts_of_a_known_off_is_zero():
    assert PlugReading("OFF", True, None, {"power": 33.0}).watts == 0.0
    assert PlugReading("ON", True, None, {"power": 33.0}).watts == 33.0
    assert PlugReading("OFF", True, None, {"today": 1.0}).watts is None
    assert PlugReading(None, False, None, None).watts is None
