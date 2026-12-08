"""The bot's «Plugs & sensors» screen of a printer (spec telegram-printer-plugs-and-sensors).

Every plug of the printer — the power plug first — with its live state and a button by what it
can do; HA scripts are run; the printer's sensors are read-only. Every tap re-asks the right, the
chat's printer scope and that the plug still belongs to this printer, and switches only through
``plug_control.switch_by_person``. Off always asks first.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.services import plug_control
from backend.app.services.plug_control import PlugReading
from backend.app.services.printer_sensors import SensorLine
from backend.app.services.telegram_handlers import power

pytestmark = pytest.mark.unit

ALL = {"smart_plugs:read", "smart_plugs:control", "smart_sensors:read"}
DATA = Path(__file__).resolve().parents[3] / "app" / "data"


class Chat:
    def __init__(self, perms=ALL, scope=None):
        self.perms = set(perms)
        self.scope = scope
        self.provider_id = 1
        self.chat_id = 4242

    def has_permission(self, perm):
        return perm in self.perms

    def allows_printer(self, printer_id):
        return self.scope is None or printer_id in self.scope

    def printer_scope(self):
        return self.scope


@pytest.fixture
def patched_session(test_engine):
    maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    with patch("backend.app.core.database.async_session", maker):
        yield maker


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setattr(power, "get_language", AsyncMock(return_value="en"))


@pytest.fixture
def readings(monkeypatch):
    by_plug: dict[int, PlugReading] = {}

    async def fake(db, plug, *, timeout=None):
        return by_plug.get(plug.id, PlugReading(None, False, None, None))

    monkeypatch.setattr(power, "read_live", fake)
    return by_plug


@pytest.fixture
def printer(monkeypatch, patched_session, printer_factory):
    """A printer in the database and as ``get_printers_data`` gives it."""
    state = {"connected": True, "state": "IDLE"}

    async def make():
        row = await printer_factory(name="X1C-03")
        entry = {"id": row.id, "name": row.name, **state}
        monkeypatch.setattr(power, "get_printers_data", AsyncMock(return_value=[entry]))
        return entry

    return make


@pytest.fixture
def no_sensors(monkeypatch):
    monkeypatch.setattr(power, "printer_sensor_lines", AsyncMock(return_value=[]))


def _callback(data: str):
    callback = MagicMock()
    callback.data = data
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.photo = None
    callback.message.edit_text = AsyncMock()
    callback.message.edit_reply_markup = AsyncMock()
    return callback


def _datas(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def _labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


async def test_screen_lists_mains_first_then_shown_accessories_and_scripts(
    printer, smart_plug_factory, readings, no_sensors
):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"], controls_printer_power=False)
    await smart_plug_factory(name="Lamp", printer_id=p["id"], controls_printer_power=False, show_on_printer_card=False)
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    await smart_plug_factory(name="Purge", plug_type="homeassistant", ha_entity_id="script.purge", printer_id=p["id"])
    readings[mains.id] = PlugReading("ON", True, None, {"power": 182.0})
    readings[fan.id] = PlugReading("OFF", True, None, None)

    text, _markup = await power.render_power_screen(p, Chat(), "en")

    lines = text.split("\n")
    assert lines[0].startswith("🔌 *X1C\\-03*")
    assert lines[1:4] == ["⚡ Mains · ON · 182 W", "🔌 Fan · OFF", "▶ Purge"]
    assert "Lamp" not in text


async def test_buttons_follow_the_state(printer, smart_plug_factory, readings, no_sensors):
    p = await printer()
    on = await smart_plug_factory(name="On", printer_id=p["id"])
    off = await smart_plug_factory(name="Off", printer_id=p["id"])
    lost = await smart_plug_factory(name="Lost", printer_id=p["id"])
    script = await smart_plug_factory(
        name="Purge", plug_type="homeassistant", ha_entity_id="script.purge", printer_id=p["id"]
    )
    meter = await smart_plug_factory(name="Meter", plug_type="mqtt", printer_id=p["id"])
    broken = await smart_plug_factory(name="Broken", ip_address=None, printer_id=p["id"])
    readings[on.id] = PlugReading("ON", True, None, None)
    readings[off.id] = PlugReading("OFF", True, None, None)
    readings[meter.id] = PlugReading("ON", True, None, {"power": 40.0})

    text, markup = await power.render_power_screen(p, Chat(), "en")

    datas = _datas(markup)
    pid = p["id"]

    def of(plug):
        return [d for d in datas if d.count(":") == 3 and d.split(":")[3] == str(plug.id)]

    assert of(on) == [f"power:off_ask:{pid}:{on.id}"]
    assert of(off) == [f"power:on:{pid}:{off.id}"]
    assert of(lost) == [f"power:on:{pid}:{lost.id}", f"power:off_ask:{pid}:{lost.id}"]
    assert of(script) == [f"power:run:{pid}:{script.id}"]
    assert of(meter) == [] and of(broken) == []
    assert datas[-2:] == [f"power:show:{pid}", f"printer:{pid}"]
    assert "Lost · No connection to the device" in text
    assert "Broken · needs setup in the web app" in text
    assert "Meter · ON · 40 W" in text


async def test_no_control_right_draws_no_switch_buttons(printer, smart_plug_factory, readings, no_sensors):
    p = await printer()
    plug = await smart_plug_factory(name="Mains", printer_id=p["id"])
    readings[plug.id] = PlugReading("OFF", True, None, None)

    text, markup = await power.render_power_screen(p, Chat({"smart_plugs:read"}), "en")

    assert "Mains · OFF" in text
    assert _datas(markup) == [f"power:show:{p['id']}", f"printer:{p['id']}"]


async def test_no_plug_right_hides_plugs_sensors_still_shown(printer, smart_plug_factory, readings, monkeypatch):
    p = await printer()
    await smart_plug_factory(name="Mains", printer_id=p["id"])
    monkeypatch.setattr(
        power,
        "printer_sensor_lines",
        AsyncMock(
            return_value=[
                SensorLine("Корпус", "temperature", 41.2, None, "°C", True, False),
                SensorLine("Корпус", "humidity", 23.0, None, "%", False, True),
                SensorLine("Gone", "", None, None, None, False, False),
            ]
        ),
    )

    text, markup = await power.render_power_screen(p, Chat({"smart_sensors:read", "smart_plugs:control"}), "en")

    assert "Mains" not in text
    assert "🌡 Корпус: 41\\.2 °C ⚠️" in text
    assert "💧 Корпус: 23 % \\(stale\\)" in text
    assert "📟 Gone: –" in text
    assert _datas(markup) == [f"power:show:{p['id']}", f"printer:{p['id']}"]


async def test_one_hanging_device_does_not_hold_the_screen(printer, smart_plug_factory, no_sensors, monkeypatch):
    p = await printer()
    slow = await smart_plug_factory(name="Slow", printer_id=p["id"])
    quick = await smart_plug_factory(name="Quick", printer_id=p["id"])

    async def status(plug):
        if plug.id == slow.id:
            await asyncio.sleep(10)
        return {"state": "ON", "reachable": True}

    driver = SimpleNamespace(get_status=status, get_energy=AsyncMock(return_value={"power": 5.0}))
    monkeypatch.setattr(plug_control, "_driver", AsyncMock(return_value=driver))
    monkeypatch.setattr(power, "LIVE_READ_SECONDS", 0.3)
    started = time.monotonic()

    text, markup = await power.render_power_screen(p, Chat(), "en")

    assert time.monotonic() - started < 2
    assert "Slow · No connection to the device" in text
    assert "Quick · ON · 5 W" in text
    assert f"power:off_ask:{p['id']}:{slow.id}" in _datas(markup)
    assert f"power:on:{p['id']}:{slow.id}" in _datas(markup)
    assert f"power:off_ask:{p['id']}:{quick.id}" in _datas(markup)


async def test_off_ask_on_the_mains_of_a_printing_printer_warns(
    printer, smart_plug_factory, readings, no_sensors, monkeypatch
):
    p = await printer()
    p["state"] = "RUNNING"
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    callback = _callback(f"power:off_ask:{p['id']}:{mains.id}")

    await power.cb_power_off_ask(callback, Chat())

    text = callback.answer.await_args.args[0]
    assert '"X1C-03" is currently printing' in text
    assert callback.answer.await_args.kwargs["show_alert"] is True


async def test_off_ask_swaps_only_the_keyboard(printer, smart_plug_factory, readings, no_sensors):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"], controls_printer_power=False)
    callback = _callback(f"power:off_ask:{p['id']}:{fan.id}")

    await power.cb_power_off_ask(callback, Chat())

    assert callback.answer.await_args.args[0] == "Turn off Fan?"
    assert callback.answer.await_args.kwargs["show_alert"] is False
    markup = callback.message.edit_reply_markup.await_args.kwargs["reply_markup"]
    assert _datas(markup) == [f"power:off:{p['id']}:{fan.id}", f"power:show:{p['id']}"]
    callback.message.edit_text.assert_not_awaited()


@pytest.fixture
def switch(monkeypatch):
    door = AsyncMock(return_value="done")
    monkeypatch.setattr(power, "switch_by_person", door)
    return door


async def test_off_tap_switches_through_the_one_door(printer, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    callback = _callback(f"power:off:{p['id']}:{fan.id}")

    await power.cb_power_off(callback, Chat())

    switch.assert_awaited_once()
    assert switch.await_args.args[1].id == fan.id
    assert switch.await_args.args[2] == "off"
    callback.answer.assert_awaited_once_with("Turned off")
    callback.message.edit_text.assert_awaited_once()


async def test_unreachable_outcome_is_answered(printer, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    switch.return_value = "unreachable"
    callback = _callback(f"power:on:{p['id']}:{fan.id}")

    await power.cb_power_on(callback, Chat())

    callback.answer.assert_awaited_once_with("No connection to the device", show_alert=True)


async def test_rebound_plug_is_refused(printer, printer_factory, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    other = await printer_factory(name="Other")
    fan = await smart_plug_factory(name="Fan", printer_id=other.id)
    callback = _callback(f"power:off:{p['id']}:{fan.id}")

    await power.cb_power_off(callback, Chat())

    switch.assert_not_awaited()
    callback.answer.assert_awaited_once_with("The plug has changed – refresh", show_alert=True)
    callback.message.edit_text.assert_awaited_once()


async def test_deleted_plug_is_refused(printer, readings, no_sensors, switch):
    p = await printer()
    callback = _callback(f"power:on:{p['id']}:999")

    await power.cb_power_on(callback, Chat())

    switch.assert_not_awaited()
    callback.answer.assert_awaited_once_with("The plug has changed – refresh", show_alert=True)


async def test_out_of_scope_tap_is_refused(printer, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    callback = _callback(f"power:on:{p['id']}:{fan.id}")

    await power.cb_power_on(callback, Chat(scope=[p["id"] + 100]))

    switch.assert_not_awaited()
    assert callback.answer.await_args.args[0] == "This printer is outside your chat's scope"


async def test_revoked_right_is_refused(printer, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    for data in (f"power:on:{p['id']}:{fan.id}", f"power:off:{p['id']}:{fan.id}", f"power:off_ask:{p['id']}:{fan.id}"):
        callback = _callback(data)
        handler = {"on": power.cb_power_on, "off": power.cb_power_off, "off_ask": power.cb_power_off_ask}[
            data.split(":")[1]
        ]

        await handler(callback, Chat({"smart_plugs:read"}))

        callback.answer.assert_awaited_once_with("No permission", show_alert=True)
    switch.assert_not_awaited()


async def test_run_starts_the_script_with_on(printer, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    purge = await smart_plug_factory(
        name="Purge", plug_type="homeassistant", ha_entity_id="script.purge", printer_id=p["id"]
    )
    callback = _callback(f"power:run:{p['id']}:{purge.id}")

    await power.cb_power_run(callback, Chat())

    assert switch.await_args.args[2] == "on"
    callback.answer.assert_awaited_once_with("Started")


async def test_a_switch_is_not_run_and_a_script_is_not_switched(
    printer, smart_plug_factory, readings, no_sensors, switch
):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    purge = await smart_plug_factory(
        name="Purge", plug_type="homeassistant", ha_entity_id="script.purge", printer_id=p["id"]
    )

    await power.cb_power_run(_callback(f"power:run:{p['id']}:{fan.id}"), Chat())
    await power.cb_power_off(_callback(f"power:off:{p['id']}:{purge.id}"), Chat())

    switch.assert_not_awaited()


async def test_names_are_escaped_and_long_labels_cut(printer, smart_plug_factory, readings, no_sensors):
    p = await printer()
    odd = await smart_plug_factory(name="Fan_1 (top).", printer_id=p["id"])
    long_name = "Enclosure exhaust fan over the left door"
    long = await smart_plug_factory(name=long_name, printer_id=p["id"])
    readings[odd.id] = PlugReading("OFF", True, None, None)
    readings[long.id] = PlugReading("OFF", True, None, None)

    text, markup = await power.render_power_screen(p, Chat(), "en")

    assert "Fan\\_1 \\(top\\)\\. · OFF" in text
    assert f"Turn on · {long_name[:24]}…" in _labels(markup)


async def test_each_action_logs_one_line(printer, smart_plug_factory, readings, no_sensors, switch, caplog):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    caplog.set_level(logging.INFO, logger=power.logger.name)

    await power.cb_power_off(_callback(f"power:off:{p['id']}:{fan.id}"), Chat())

    lines = [r.getMessage() for r in caplog.records if r.name == power.logger.name]
    assert lines == [f"Telegram plug off: bot=1 chat=4242 printer={p['id']} plug={fan.id} -> done"]


def test_power_keys_in_both_languages():
    en = json.loads((DATA / "telegram_ui_en.json").read_text(encoding="utf-8"))["power"]
    uk = json.loads((DATA / "telegram_ui_uk.json").read_text(encoding="utf-8"))["power"]

    assert set(en) == set(uk)
    assert all(uk[key].strip() for key in uk)


async def test_the_printing_warning_fits_telegrams_alert_limit(printer, smart_plug_factory, readings, no_sensors):
    """An alert over 200 characters is refused by Telegram, and then Off could not be asked at all —
    exactly while the printer prints. A long printer name is cut instead."""
    p = await printer()
    p["state"] = "RUNNING"
    p["name"] = "Workshop" + " A" * 46  # 100 characters, the column's limit
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    callback = _callback(f"power:off_ask:{p['id']}:{mains.id}")

    await power.cb_power_off_ask(callback, Chat())

    text = callback.answer.await_args.args[0]
    assert len(text) <= 200
    assert text.startswith('WARNING: "Workshop A A') and "…" in text and "is currently printing" in text
    callback.message.edit_reply_markup.assert_awaited_once()


async def test_a_raising_device_reads_unreachable_and_the_rest_render(
    printer, smart_plug_factory, no_sensors, monkeypatch
):
    p = await printer()
    broken = await smart_plug_factory(name="Broken", printer_id=p["id"])
    await smart_plug_factory(name="Fine", printer_id=p["id"])

    async def status(plug):
        if plug.id == broken.id:
            raise RuntimeError("driver bug")
        return {"state": "ON", "reachable": True}

    driver = SimpleNamespace(get_status=status, get_energy=AsyncMock(return_value={"power": 5.0}))
    monkeypatch.setattr(plug_control, "_driver", AsyncMock(return_value=driver))

    text, _markup = await power.render_power_screen(p, Chat(), "en")

    assert "Broken · No connection to the device" in text
    assert "Fine · ON · 5 W" in text


async def test_a_figure_that_is_not_a_number_is_not_shown(printer, smart_plug_factory, readings, no_sensors):
    p = await printer()
    strip = await smart_plug_factory(name="Strip", printer_id=p["id"])
    readings[strip.id] = PlugReading("ON", True, None, {"power": [10.0, 20.0]})  # a multi-channel figure

    text, _markup = await power.render_power_screen(p, Chat(), "en")

    assert "⚡ Strip · ON" in text.split("\n")


async def test_a_late_answer_still_redraws(printer, smart_plug_factory, readings, no_sensors, switch):
    """Linked scripts can keep the switch past Telegram's answer window; the switch happened, so the
    screen is still redrawn."""
    from aiogram.exceptions import TelegramBadRequest

    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    callback = _callback(f"power:on:{p['id']}:{fan.id}")
    callback.answer.side_effect = TelegramBadRequest(
        method=MagicMock(), message="Bad Request: query is too old and response timeout expired or query ID is invalid"
    )

    await power.cb_power_on(callback, Chat())

    switch.assert_awaited_once()
    callback.message.edit_text.assert_awaited_once()


async def test_control_without_read_is_refused(printer, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    callback = _callback(f"power:on:{p['id']}:{fan.id}")

    await power.cb_power_on(callback, Chat({"smart_plugs:control"}))

    switch.assert_not_awaited()
    callback.answer.assert_awaited_once_with("No permission", show_alert=True)


async def test_a_printer_gone_from_the_chats_list_is_refused(
    printer, smart_plug_factory, readings, no_sensors, switch, monkeypatch
):
    """An archived or deactivated printer leaves the bot's list; an old keyboard must not switch
    its plug and then fail to redraw."""
    p = await printer()
    fan = await smart_plug_factory(name="Fan", printer_id=p["id"])
    monkeypatch.setattr(power, "get_printers_data", AsyncMock(return_value=[]))
    callback = _callback(f"power:on:{p['id']}:{fan.id}")

    await power.cb_power_on(callback, Chat())

    switch.assert_not_awaited()
    callback.answer.assert_awaited_once_with("Printer not found", show_alert=True)


async def test_an_incomplete_plug_is_answered_needs_setup(printer, smart_plug_factory, readings, no_sensors, switch):
    p = await printer()
    broken = await smart_plug_factory(name="Broken", ip_address=None, printer_id=p["id"])
    callback = _callback(f"power:on:{p['id']}:{broken.id}")

    await power.cb_power_on(callback, Chat())

    switch.assert_not_awaited()
    callback.answer.assert_awaited_once_with("needs setup in the web app", show_alert=True)
