"""A printer's sensors, read without an HTTP request — for the web routes and the Telegram bot.

The sensors are the ones the web printer card shows (``sensorsForPrinter`` and the HA card chips):
a Zigbee sensor with a visible binding to the printer, or an old unbound row of the printer — never
a sensor of the printer's room, which belongs to the room (``inv-sensor-binds-to-a-place-or-a-printer``)
— and the printer's Home Assistant card sensors. Nothing here asks a device: Zigbee readings come
from the sensor store, Home Assistant ones from the poller's cache (spec
telegram-printer-plugs-and-sensors).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.printer_ha_sensor import PrinterHASensor
from backend.app.models.smart_sensor import SmartSensor
from backend.app.models.smart_sensor_binding import SmartSensorBinding, SmartSensorBindingThreshold
from backend.app.models.smart_sensor_threshold import SmartSensorThreshold
from backend.app.schemas.printer_ha_sensor import PrinterHASensorReading
from backend.app.services.ha_sensor_manager import ha_sensor_manager

# Quantities that describe the device, not the place it stands in (frontend ``DEVICE_KEYS``).
DEVICE_KEYS = frozenset({"battery", "battery_voltage"})
OK = "ok"


async def ha_card_readings(db: AsyncSession, printer_ids: set[int]) -> dict[int, list[PrinterHASensorReading]]:
    by_printer: dict[int, list[PrinterHASensorReading]] = {}
    if not printer_ids:
        return by_printer
    result = await db.execute(
        select(PrinterHASensor)
        .where(
            PrinterHASensor.printer_id.in_(printer_ids),
            PrinterHASensor.show_on_printer_card.is_(True),
        )
        .order_by(PrinterHASensor.sort_order, PrinterHASensor.id)
    )

    for sensor in result.scalars().all():
        readings = by_printer.setdefault(sensor.printer_id, [])
        cached = ha_sensor_manager.get_reading(sensor.id)
        readings.append(
            PrinterHASensorReading(
                id=sensor.id,
                name=sensor.name,
                entity_id=sensor.entity_id,
                kind=sensor.kind,
                device_class=sensor.device_class,
                unit=sensor.unit,
                state=cached.state if cached else sensor.last_state,
                value=cached.value if cached else None,
                alerting=cached.alerting if cached else False,
                block_print=sensor.block_print,
                reachable=cached.reachable if cached else False,
                last_changed=sensor.last_changed,
            )
        )
    return by_printer


@dataclass(frozen=True)
class SensorLine:
    """One reading of a printer's sensor as a person reads it.

    ``kind`` is the quantity (``temperature``, ``humidity`` …; a Home Assistant sensor's device
    class or kind; empty for a Zigbee sensor that is off the mesh). ``value`` is None when nothing
    is known — never 0; ``text`` is a non-numeric state (a binary sensor's ``on``). ``alarm`` is
    the state the alert loop keeps for this target; ``stale`` says the value is older than its window
    (Home Assistant: the poller could not reach it).
    """

    name: str
    kind: str
    value: float | None
    text: str | None
    unit: str | None
    alarm: bool
    stale: bool


async def _zigbee_of(db: AsyncSession, printer_id: int) -> list[tuple[SmartSensor, SmartSensorBinding | None]]:
    """The printer's Zigbee sensors with the binding that puts each on its card (None: an old unbound row)."""
    picked = []
    for row in (await db.execute(select(SmartSensor))).scalars().all():
        binding = next((b for b in row.bindings if b.visible and b.printer_id == printer_id), None)
        if binding is not None:
            picked.append((row, binding))
        elif not row.bindings and row.printer_id == printer_id:
            picked.append((row, None))

    def name(item):
        row, binding = item
        return (binding.display_name if binding else None) or row.name

    picked.sort(key=lambda item: ((item[1].sort_order if item[1] else 0), name(item).casefold()))
    return picked


async def printer_sensor_lines(db: AsyncSession, printer_id: int) -> list[SensorLine]:
    """Every reading of the printer's card sensors: its Zigbee sensors, then its Home Assistant ones.

    A Zigbee sensor gives one line per quantity of the place (battery is the device's, not a line);
    a present sensor with nothing to say gives none, an absent one gives one empty line — a dead
    sensor must not look like no sensor. The alarm is the per-target state the alert loop keeps:
    the binding's own row for a bound sensor, the sensor's threshold for an old unbound row.
    """
    # Imported here: the builder pulls in the Zigbee coordinator, which the bot's import need not.
    from backend.app.services.zigbee import sensor_entries as zigbee_entries

    picked = await _zigbee_of(db, printer_id)
    entries = await zigbee_entries.sensor_entries(db, [(row, [binding] if binding else []) for row, binding in picked])

    binding_ids = [binding.id for _row, binding in picked if binding is not None]
    legacy_ids = [row.id for row, binding in picked if binding is None]
    binding_alarms = set()
    if binding_ids:
        # ⚠️ An inherited state counts only while its rule exists: deleting the sensor's rule
        # leaves the binding's state row behind, and the alert loop never visits that quantity
        # again — the state would stay «above» for ever.
        sensor_of = {binding.id: row.id for row, binding in picked if binding is not None}
        defaults = set(
            (
                await db.execute(
                    select(SmartSensorThreshold.sensor_id, SmartSensorThreshold.kind).where(
                        SmartSensorThreshold.sensor_id.in_(set(sensor_of.values()))
                    )
                )
            ).all()
        )
        binding_alarms = {
            (binding_id, kind)
            for binding_id, kind, custom in (
                await db.execute(
                    select(
                        SmartSensorBindingThreshold.binding_id,
                        SmartSensorBindingThreshold.kind,
                        SmartSensorBindingThreshold.custom,
                    ).where(
                        SmartSensorBindingThreshold.binding_id.in_(binding_ids),
                        SmartSensorBindingThreshold.state != OK,
                    )
                )
            ).all()
            if custom or (sensor_of[binding_id], kind) in defaults
        }
    sensor_alarms = set()
    if legacy_ids:
        sensor_alarms = set(
            (
                await db.execute(
                    select(SmartSensorThreshold.sensor_id, SmartSensorThreshold.kind).where(
                        SmartSensorThreshold.sensor_id.in_(legacy_ids),
                        SmartSensorThreshold.enabled.is_(True),
                        SmartSensorThreshold.state != OK,
                    )
                )
            ).all()
        )

    lines: list[SensorLine] = []
    for (row, binding), entry in zip(picked, entries, strict=True):
        name = (binding.display_name if binding else None) or row.name
        room = {key: m for key, m in (entry.get("measurements") or {}).items() if key not in DEVICE_KEYS}
        if not room:
            if not entry.get("present"):
                lines.append(SensorLine(name, "", None, None, None, False, False))
            continue
        for key, measurement in room.items():
            alarm = (binding.id, key) in binding_alarms if binding else (row.id, key) in sensor_alarms
            lines.append(
                SensorLine(
                    name,
                    key,
                    measurement.get("value"),
                    None,
                    measurement.get("unit"),
                    alarm,
                    bool(measurement.get("stale")),
                )
            )

    for reading in (await ha_card_readings(db, {printer_id})).get(printer_id, []):
        lines.append(
            SensorLine(
                reading.name,
                reading.device_class or reading.kind,
                reading.value,
                reading.state if reading.value is None else None,
                reading.unit,
                reading.alerting,
                not reading.reachable,
            )
        )
    return lines
