"""A printer's sensors, read without an HTTP request (spec telegram-printer-plugs-and-sensors).

The bot shows the same sensors as the web printer card (``sensorsForPrinter``): a Zigbee sensor
with a visible binding to this printer, or an old unbound row of this printer — never a sensor of
the printer's room (``inv-sensor-binds-to-a-place-or-a-printer``) — and the printer's Home
Assistant card sensors. A missing value stays None, never 0. The alarm is the state the alert
loop keeps per target.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.models.printer_ha_sensor import PrinterHASensor
from backend.app.models.printer_location import PrinterLocation
from backend.app.models.smart_sensor import SmartSensor
from backend.app.models.smart_sensor_binding import SmartSensorBinding, SmartSensorBindingThreshold
from backend.app.models.smart_sensor_threshold import SmartSensorThreshold
from backend.app.services import printer_sensors
from backend.app.services.printer_sensors import SensorLine, printer_sensor_lines
from backend.app.services.zigbee import sensor_entries as zigbee_entries

pytestmark = pytest.mark.asyncio

_ieee = iter(f"00:11:22:33:44:55:66:{n:02x}" for n in range(1, 200))


def _measure(value, unit="°C", stale=False):
    return {"value": value, "unit": unit, "stale": stale}


@pytest.fixture
def entries(monkeypatch):
    """What ``sensor_entries`` builds for each selected row, keyed by sensor name."""
    by_name: dict[str, dict] = {}

    async def fake(db, selected):
        return [by_name[row.name] for row, _bindings in selected]

    monkeypatch.setattr(zigbee_entries, "sensor_entries", fake)
    return by_name


@pytest.fixture(autouse=True)
def no_ha_cache(monkeypatch):
    monkeypatch.setattr(printer_sensors.ha_sensor_manager, "get_reading", lambda sensor_id: None)


async def _sensor(db, name: str, *, printer_id=None, bindings=()):
    sensor = SmartSensor(name=name, zigbee_ieee=next(_ieee), printer_id=printer_id)
    db.add(sensor)
    await db.flush()
    rows = []
    for fields in bindings:
        binding = SmartSensorBinding(sensor_id=sensor.id, **fields)
        db.add(binding)
        rows.append(binding)
    await db.commit()
    return sensor, rows


async def test_the_reader_asks_no_route_module():
    """A service reaching into an API route module inverts the layers: the sensor builder lives
    in ``services/zigbee/sensor_entries.py`` and the route uses it from there."""
    from pathlib import Path

    source = Path(printer_sensors.__file__).read_text(encoding="utf-8")
    assert "backend.app.api" not in source


async def test_visible_binding_to_the_printer_is_listed_with_its_display_name(db_session, printer_factory, entries):
    printer = await printer_factory()
    await _sensor(db_session, "th-1", bindings=[{"printer_id": printer.id, "display_name": "Корпус"}])
    entries["th-1"] = {"present": True, "measurements": {"temperature": _measure(38.5)}}

    assert await printer_sensor_lines(db_session, printer.id) == [
        SensorLine("Корпус", "temperature", 38.5, None, "°C", False, False)
    ]


async def test_hidden_binding_is_not_listed(db_session, printer_factory, entries):
    printer = await printer_factory()
    await _sensor(db_session, "th-1", bindings=[{"printer_id": printer.id, "visible": False}])
    entries["th-1"] = {"present": True, "measurements": {"temperature": _measure(38.5)}}

    assert await printer_sensor_lines(db_session, printer.id) == []


async def test_a_sensor_of_the_printers_location_is_not_listed(db_session, printer_factory, entries):
    room = PrinterLocation(name="Workshop", name_key="workshop")
    db_session.add(room)
    await db_session.commit()
    printer = await printer_factory(location_id=room.id)
    await _sensor(db_session, "room", bindings=[{"printer_location_id": room.id}])
    entries["room"] = {"present": True, "measurements": {"temperature": _measure(21.0)}}

    assert await printer_sensor_lines(db_session, printer.id) == []


async def test_legacy_unbound_row_of_the_printer_is_listed(db_session, printer_factory, entries):
    printer = await printer_factory()
    await _sensor(db_session, "old", printer_id=printer.id)
    entries["old"] = {"present": True, "measurements": {"humidity": _measure(23.0, unit="%")}}

    assert await printer_sensor_lines(db_session, printer.id) == [
        SensorLine("old", "humidity", 23.0, None, "%", False, False)
    ]


async def test_battery_is_not_a_line(db_session, printer_factory, entries):
    printer = await printer_factory()
    await _sensor(db_session, "th-1", bindings=[{"printer_id": printer.id}])
    await _sensor(db_session, "only-battery", bindings=[{"printer_id": printer.id}])
    entries["th-1"] = {
        "present": True,
        "measurements": {"temperature": _measure(30.0), "battery": _measure(90, unit="%")},
    }
    entries["only-battery"] = {"present": True, "measurements": {"battery": _measure(90, unit="%")}}

    lines = await printer_sensor_lines(db_session, printer.id)

    assert [(line.name, line.kind) for line in lines] == [("th-1", "temperature")]


async def test_absent_sensor_is_one_dash_line(db_session, printer_factory, entries):
    printer = await printer_factory()
    await _sensor(db_session, "gone", bindings=[{"printer_id": printer.id}])
    entries["gone"] = {"present": False, "measurements": {}}

    assert await printer_sensor_lines(db_session, printer.id) == [
        SensorLine("gone", "", None, None, None, False, False)
    ]


async def test_threshold_above_is_an_alarm(db_session, printer_factory, entries):
    printer = await printer_factory()
    sensor, (binding,) = await _sensor(db_session, "th-1", bindings=[{"printer_id": printer.id}])
    db_session.add(SmartSensorThreshold(sensor_id=sensor.id, kind="temperature", max_value=40))
    db_session.add(SmartSensorBindingThreshold(binding_id=binding.id, kind="temperature", state="above"))
    await db_session.commit()
    entries["th-1"] = {"present": True, "measurements": {"temperature": _measure(45.0), "humidity": _measure(20, "%")}}

    lines = await printer_sensor_lines(db_session, printer.id)

    assert [(line.kind, line.alarm) for line in lines] == [("temperature", True), ("humidity", False)]


async def test_a_custom_rule_of_the_binding_alarms_without_a_default(db_session, printer_factory, entries):
    printer = await printer_factory()
    _sensor_row, (binding,) = await _sensor(db_session, "th-2", bindings=[{"printer_id": printer.id}])
    db_session.add(
        SmartSensorBindingThreshold(binding_id=binding.id, kind="temperature", custom=True, max_value=40, state="above")
    )
    await db_session.commit()
    entries["th-2"] = {"present": True, "measurements": {"temperature": _measure(45.0)}}

    assert (await printer_sensor_lines(db_session, printer.id))[0].alarm is True


async def test_an_inherited_state_whose_rule_was_deleted_is_no_alarm(db_session, printer_factory, entries):
    """Deleting the sensor's rule leaves the inherited per-target state behind, and the alert loop
    no longer visits that quantity — the state is an orphan, not a live alarm."""
    printer = await printer_factory()
    _sensor_row, (binding,) = await _sensor(db_session, "th-3", bindings=[{"printer_id": printer.id}])
    db_session.add(SmartSensorBindingThreshold(binding_id=binding.id, kind="temperature", state="above"))
    await db_session.commit()
    entries["th-3"] = {"present": True, "measurements": {"temperature": _measure(45.0)}}

    assert (await printer_sensor_lines(db_session, printer.id))[0].alarm is False


async def test_legacy_row_alarm_is_the_sensors_own_threshold(db_session, printer_factory, entries):
    printer = await printer_factory()
    sensor, _ = await _sensor(db_session, "old", printer_id=printer.id)
    db_session.add(SmartSensorThreshold(sensor_id=sensor.id, kind="temperature", max_value=40, state="above"))
    await db_session.commit()
    entries["old"] = {"present": True, "measurements": {"temperature": _measure(45.0)}}

    assert (await printer_sensor_lines(db_session, printer.id))[0].alarm is True


async def test_stale_reading_is_marked(db_session, printer_factory, entries):
    printer = await printer_factory()
    await _sensor(db_session, "th-1", bindings=[{"printer_id": printer.id}])
    entries["th-1"] = {"present": True, "measurements": {"temperature": _measure(30.0, stale=True)}}

    assert (await printer_sensor_lines(db_session, printer.id))[0].stale is True


async def test_bindings_follow_their_sort_order(db_session, printer_factory, entries):
    printer = await printer_factory()
    await _sensor(db_session, "b", bindings=[{"printer_id": printer.id, "sort_order": 2}])
    await _sensor(db_session, "a", bindings=[{"printer_id": printer.id, "sort_order": 5}])
    await _sensor(db_session, "c", bindings=[{"printer_id": printer.id, "sort_order": 2}])
    for name in "abc":
        entries[name] = {"present": True, "measurements": {"temperature": _measure(20.0)}}

    assert [line.name for line in await printer_sensor_lines(db_session, printer.id)] == ["b", "c", "a"]


async def test_ha_alerting_is_an_alarm_and_unreachable_is_stale(db_session, printer_factory, entries, monkeypatch):
    printer = await printer_factory()
    door = PrinterHASensor(printer_id=printer.id, name="Door", entity_id="binary_sensor.door", kind="binary")
    temp = PrinterHASensor(
        printer_id=printer.id,
        name="Chamber",
        entity_id="sensor.t",
        kind="numeric",
        device_class="temperature",
        unit="°C",
    )
    hidden = PrinterHASensor(printer_id=printer.id, name="Hidden", entity_id="sensor.h", show_on_printer_card=False)
    db_session.add_all([door, temp, hidden])
    await db_session.commit()
    cache = {
        door.id: SimpleNamespace(state="on", value=None, alerting=True, reachable=True),
        temp.id: SimpleNamespace(state="41.2", value=41.2, alerting=False, reachable=False),
    }
    monkeypatch.setattr(printer_sensors.ha_sensor_manager, "get_reading", cache.get)

    assert await printer_sensor_lines(db_session, printer.id) == [
        SensorLine("Door", "binary", None, "on", None, True, False),
        SensorLine("Chamber", "temperature", 41.2, None, "°C", False, True),
    ]
