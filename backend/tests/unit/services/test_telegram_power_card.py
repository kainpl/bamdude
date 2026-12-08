"""The printer card's power in the bot (spec telegram-printer-plugs-and-sensors).

The card shows its power plug's last collected reading — never a live device read — and, on an
offline printer whose power plug is a known-not-ON switch, «⚡ Turn power on», whose tap ends on
the «Plugs & sensors» screen (the live read), not on the card. A printer with a plug or a sensor
gets the screen's button, marked ⚠️ when a sensor alarms.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.services.plug_control import PlugReading
from backend.app.services.plug_power_summary import PowerSummary
from backend.app.services.printer_sensors import SensorLine
from backend.app.services.telegram_handlers import power, printers

pytestmark = pytest.mark.unit

ALL = {"smart_plugs:read", "smart_plugs:control", "smart_sensors:read", "maintenance:read"}
NOT_FRESH = PowerSummary(None, None, False)


class Chat:
    def __init__(self, perms=ALL):
        self.perms = set(perms)
        self.provider_id = 1
        self.chat_id = 4242

    def has_permission(self, perm):
        return perm in self.perms

    def allows_printer(self, printer_id):
        return True

    def printer_scope(self):
        return None


@pytest.fixture
def patched_session(test_engine):
    maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    with patch("backend.app.core.database.async_session", maker):
        yield maker


@pytest.fixture(autouse=True)
def english(monkeypatch):
    monkeypatch.setattr(power, "get_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(printers, "get_language", AsyncMock(return_value="en"))


@pytest.fixture
def printer(monkeypatch, patched_session, printer_factory):
    """A printer in the database and as ``get_printers_data`` gives it — offline by default."""

    async def make(connected=False):
        row = await printer_factory(name="X1C-03")
        entry = {
            "id": row.id,
            "name": row.name,
            "model": "X1C",
            "connected": connected,
            "state": "IDLE" if connected else None,
            "nozzle_temp": None,
            "bed_temp": None,
            "progress": 0,
            "current_file": None,
            "remaining_time": None,
            "awaiting_plate_clear": False,
        }
        data = AsyncMock(return_value=[entry])
        monkeypatch.setattr(power, "get_printers_data", data)
        monkeypatch.setattr(printers, "get_printers_data", data)
        monkeypatch.setattr(printers, "get_total_hours", AsyncMock(return_value=12.0))
        monkeypatch.setattr(printers, "get_next_queue_item", AsyncMock(return_value=None))
        return entry

    return make


@pytest.fixture
def summaries(monkeypatch):
    by_plug: dict[int, PowerSummary] = {}

    async def fake(db, plug):
        return by_plug.get(plug.id, NOT_FRESH)

    monkeypatch.setattr(power, "power_summary", fake)
    return by_plug


@pytest.fixture
def sensors(monkeypatch):
    lines: list[SensorLine] = []
    monkeypatch.setattr(power, "printer_sensor_lines", AsyncMock(side_effect=lambda db, pid: list(lines)))
    return lines


def _callback(data: str):
    callback = MagicMock()
    callback.data = data
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.photo = None
    callback.message.edit_text = AsyncMock()
    callback.message.edit_reply_markup = AsyncMock()
    return callback


async def _card(printer_id: int, chat: Chat) -> tuple[str, list[list[str]]]:
    callback = _callback(f"printer:{printer_id}")
    await printers.show_printer_detail(callback, printer_id, chat)
    text = callback.message.edit_text.await_args.args[0]
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    return text, [[button.callback_data for button in row] for row in markup.inline_keyboard]


def _datas(rows: list[list[str]]) -> list[str]:
    return [data for row in rows for data in row]


async def test_offline_card_with_mains_off_offers_power_on(printer, smart_plug_factory, summaries, sensors):
    p = await printer()
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    summaries[mains.id] = PowerSummary("OFF", 0.0, True)

    text, rows = await _card(p["id"], Chat())

    assert text.split("\n")[-1] == "🔌 Power: OFF · 0 W"
    assert rows[0] == [f"power:on:{p['id']}:{mains.id}"]
    flat = _datas(rows)
    assert flat.index(f"power:show:{p['id']}") < flat.index(f"maint:list:{p['id']}")


async def test_known_on_mains_offers_no_power_on(printer, smart_plug_factory, summaries, sensors):
    p = await printer()
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    summaries[mains.id] = PowerSummary("ON", 182.0, True)

    text, rows = await _card(p["id"], Chat())

    assert "🔌 Power: ON · 182 W" in text
    assert not [d for d in _datas(rows) if d.startswith("power:on:")]


async def test_fresh_reading_without_state_shows_watts_only(printer, smart_plug_factory, summaries, sensors):
    p = await printer()
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    summaries[mains.id] = PowerSummary(None, 3.5, True)

    line, first, _screen = await power.card_power_parts(p, Chat(), "en")

    assert line == "🔌 Power: 3\\.5 W"
    assert first == [[first[0][0]]] and first[0][0].callback_data == f"power:on:{p['id']}:{mains.id}"


async def test_stale_reading_reads_dash_and_offers_power_on(printer, smart_plug_factory, summaries, sensors):
    p = await printer()
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)

    text, rows = await _card(p["id"], Chat())

    assert "🔌 Power: –" in text
    assert rows[0] == [f"power:on:{p['id']}:{mains.id}"]


async def test_connected_printer_offers_no_power_on(printer, smart_plug_factory, summaries, sensors):
    p = await printer(connected=True)
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    summaries[mains.id] = PowerSummary("OFF", 0.0, True)

    _line, first, screen = await power.card_power_parts(p, Chat(), "en")

    assert first == []
    assert [b.callback_data for b in screen] == [f"power:show:{p['id']}"]


@pytest.mark.parametrize(
    "kind",
    [
        {"plug_type": "homeassistant", "ha_entity_id": "script.mains"},
        {"plug_type": "mqtt"},
    ],
    ids=["script", "monitor"],
)
async def test_script_or_monitor_mains_offers_no_power_on(printer, smart_plug_factory, summaries, sensors, kind):
    p = await printer()
    await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True, **kind)

    _line, first, screen = await power.card_power_parts(p, Chat(), "en")

    assert first == []
    assert [b.callback_data for b in screen] == [f"power:show:{p['id']}"]


async def test_no_control_right_no_power_on(printer, smart_plug_factory, summaries, sensors):
    p = await printer()
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    summaries[mains.id] = PowerSummary("OFF", 0.0, True)

    line, first, screen = await power.card_power_parts(p, Chat({"smart_plugs:read"}), "en")

    assert line == "🔌 Power: OFF · 0 W"
    assert first == []
    assert [b.callback_data for b in screen] == [f"power:show:{p['id']}"]


async def test_no_plug_right_no_line(printer, smart_plug_factory, summaries, sensors):
    p = await printer()
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    summaries[mains.id] = PowerSummary("OFF", 0.0, True)

    line, first, screen = await power.card_power_parts(p, Chat({"smart_plugs:control", "smart_sensors:read"}), "en")

    assert (line, first, screen) == (None, [], [])


async def test_printer_without_plugs_or_sensors_has_no_line_and_no_button(printer, summaries, sensors):
    p = await printer()

    assert await power.card_power_parts(p, Chat(), "en") == (None, [], [])
    text, rows = await _card(p["id"], Chat())
    assert "Power" not in text
    assert not [d for d in _datas(rows) if d.startswith("power:")]


async def test_sensor_alarm_marks_the_screen_button(printer, summaries, sensors):
    p = await printer()
    sensors.append(SensorLine("Chamber", "temperature", 61.0, None, "°C", True, False))

    line, first, screen = await power.card_power_parts(p, Chat(), "en")

    assert line is None and first == []
    assert [b.text for b in screen] == ["🔌 Plugs & sensors ⚠️"]

    sensors[0] = SensorLine("Chamber", "temperature", 30.0, None, "°C", False, False)
    _line, _first, screen = await power.card_power_parts(p, Chat(), "en")
    assert [b.text for b in screen] == ["🔌 Plugs & sensors"]


async def test_sensors_without_the_right_give_no_button(printer, summaries, sensors):
    p = await printer()
    sensors.append(SensorLine("Chamber", "temperature", 61.0, None, "°C", True, False))

    assert await power.card_power_parts(p, Chat({"smart_plugs:read"}), "en") == (None, [], [])


async def test_a_failing_power_reader_does_not_break_the_card(
    printer, smart_plug_factory, summaries, monkeypatch, caplog
):
    """The card carries Pause and Stop; a thermometer integration that throws must not take them."""
    p = await printer(connected=True)
    await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    monkeypatch.setattr(power, "printer_sensor_lines", AsyncMock(side_effect=RuntimeError("sensor bug")))

    text, rows = await _card(p["id"], Chat())

    assert "*X1C\\-03*" in text
    assert "Power" not in text
    assert not [d for d in _datas(rows) if d.startswith("power:")]
    assert any("sensor bug" in (r.exc_text or "") or r.exc_info for r in caplog.records)


async def test_a_polled_mains_known_on_by_its_last_switch_offers_no_power_on(
    printer, smart_plug_factory, sensors, monkeypatch
):
    """Tasmota, REST and HA readings carry no relay state; the last switch or live read does."""
    from datetime import datetime, timezone

    from backend.app.services import plug_power_summary
    from backend.app.services.measurement_buffer import MeasurementBuffer

    buffer = MeasurementBuffer()
    monkeypatch.setattr(plug_power_summary, "measurement_buffer", buffer)
    p = await printer()
    mains = await smart_plug_factory(
        name="Mains",
        printer_id=p["id"],
        controls_printer_power=True,
        plug_type="tasmota",
        last_state="ON",
        last_checked=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    buffer.record_power(mains.id, 182.0)  # as the sampler records a polled plug: no state

    line, first, _screen = await power.card_power_parts(p, Chat(), "en")

    assert line == "🔌 Power: ON · 182 W"
    assert first == []


async def test_power_on_from_the_card_ends_on_the_screen(printer, smart_plug_factory, summaries, sensors, monkeypatch):
    p = await printer()
    mains = await smart_plug_factory(name="Mains", printer_id=p["id"], controls_printer_power=True)
    door = AsyncMock(return_value="done")
    monkeypatch.setattr(power, "switch_by_person", door)
    monkeypatch.setattr(power, "read_live", AsyncMock(return_value=PlugReading("ON", True, None, {"power": 9.0})))
    callback = _callback(f"power:on:{p['id']}:{mains.id}")

    await power.cb_power_on(callback, Chat())

    assert door.await_args.args[1].id == mains.id
    assert door.await_args.args[2] == "on"
    callback.answer.assert_awaited_once_with("Turned on")
    text = callback.message.edit_text.await_args.args[0]
    assert text.startswith("🔌 *X1C\\-03* – plugs & sensors")
    assert "⚡ Mains · ON · 9 W" in text
