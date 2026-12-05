"""A Zigbee sensor as the web and the Telegram bot see it — one builder, no request.

``GET /zigbee/sensors`` (``api/routes/zigbee.sensor_payloads``) passes the rows its scope admits;
the bot passes a printer's own sensors (``services/printer_sensors.py``). One builder, so the two
never read a sensor differently.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.smart_sensor import SmartSensor
from backend.app.models.smart_sensor_binding import SmartSensorBinding
from backend.app.schemas.printer_location import PrinterLocationOut
from backend.app.services.zigbee.coordinator import zigbee_coordinator
from backend.app.services.zigbee.devices import describe_device


def find_device(app, ieee: str):
    """The paired device with this address, or None.

    Case-insensitive: zigpy stringifies EUI64 lower-case, but a UI echoes
    whatever the operator typed or pasted.
    """
    wanted = str(ieee).strip().lower()
    return next((d for k, d in (getattr(app, "devices", None) or {}).items() if str(k).lower() == wanted), None)


def binding_out(binding: SmartSensorBinding) -> dict:
    return {
        "id": binding.id,
        "sensor_id": binding.sensor_id,
        "printer_id": binding.printer_id,
        "printer_name": binding.printer.name if binding.printer else None,
        "printer_location_id": binding.printer_location_id,
        "location": PrinterLocationOut.from_location(binding.printer_location),
        "storage_location_id": binding.storage_location_id,
        "storage_location_name": binding.storage_location.name if binding.storage_location else None,
        "display_name": binding.display_name,
        "visible": binding.visible,
        "sort_order": binding.sort_order,
        "notify_enabled": binding.notify_enabled,
    }


async def sensor_entries(db: AsyncSession, selected: list[tuple[SmartSensor, list]]) -> list[dict]:
    """One entry per sensor, with the bindings its caller may see — no request needed.

    ``sensor_payloads`` passes the rows its scope admits; the Telegram bot passes a printer's own
    sensors (``services/printer_sensors.py``). One builder, so the two never read a sensor
    differently. Returns the entries in the order of ``selected``.
    """
    from backend.app.models.zigbee_device import ZigbeeDevice
    from backend.app.services.zigbee.device_settings import resolve_reporting, resolve_stale_after_seconds
    from backend.app.services.zigbee.measurements import BY_KEY
    from backend.app.services.zigbee.reporting_targets import targets_for
    from backend.app.services.zigbee.sensors import PowerClass, power_class, sensor_store

    if not selected:
        return []

    # What the radio recorded when the device paired. It is the only thing we
    # still know about a device that is no longer on the mesh.
    hardware_names = {
        str(ieee).lower(): name for ieee, name in (await db.execute(select(ZigbeeDevice.ieee, ZigbeeDevice.name))).all()
    }

    app = zigbee_coordinator.app
    sensors = []
    for row, visible_bindings in selected:
        ieee = str(row.zigbee_ieee).lower()
        device = find_device(app, ieee) if app is not None else None
        bindings = [binding_out(binding) for binding in visible_bindings]
        single = bindings[0] if len(bindings) == 1 else None
        entry = {
            "id": row.id,
            # What the operator calls it. The hardware's own name is a
            # different question, answered by the settings endpoint.
            "name": row.name,
            # The place, resolved -- one shape for a location everywhere.
            "location": single["location"]
            if single
            else PrinterLocationOut.from_location(row.location)
            if not bindings
            else None,
            # Legacy scalar projection is populated only for one binding. The
            # full target list below is authoritative for multi-bound sensors.
            "printer_id": single["printer_id"] if single else row.printer_id if not bindings else None,
            "printer_name": single["printer_name"]
            if single
            else row.printer.name
            if row.printer and not bindings
            else None,
            "bindings": bindings,
            "ieee": ieee,
            "present": device is not None,
        }

        if device is None:
            # Not on the mesh: a downed radio, a flat cell, a device carried out
            # of range. Which quantities it would report is derived from the
            # clusters a live device carries, so there is nothing honest to put
            # in `measurements` -- inventing them would be worse than omitting.
            sensors.append(
                {
                    **entry,
                    "nwk": None,
                    "manufacturer": None,
                    "model": hardware_names.get(ieee),
                    "power": None,
                    "quirk_applied": None,
                    "unreachable": True,
                    "measurements": {},
                }
            )
            continue

        info = describe_device(device)
        parameters = await resolve_reporting(db, info)
        polled = power_class(device) is PowerClass.MAINS
        applied = zigbee_coordinator.applied_reporting(ieee)

        measurements = {}
        # From the targets, which are derived from the clusters the device
        # actually carries. Battery is in that list and NOT in
        # ``info.measurements`` -- a battery cluster alone does not make a
        # sensor -- and listing it by hand here was the second place that
        # knowledge lived.
        for target in targets_for(info):
            measurement = BY_KEY.get(target.key)
            if measurement is None:
                continue
            reading = sensor_store.reading(ieee, target.key)
            max_interval = parameters.get(target.key, {}).get("max_interval", measurement.default_max_interval)
            window = await resolve_stale_after_seconds(db, ieee, polled=polled, max_interval=max_interval)
            state = applied.get(target.key) or {}
            measurements[target.key] = {
                "value": reading.value if reading else None,
                "unit": measurement.unit,
                "last_report_at": reading.at.isoformat() if reading else None,
                "stale": sensor_store.is_stale(ieee, target.key, window, 1),
                # Two facts, not one word: what the device answered, and what
                # reading the configuration back said. Both are unknown after a
                # restart and are re-established at the next contact.
                "reporting": state.get("state", "unknown"),
                "verification": state.get("verification", "not-checked"),
            }

        sensors.append(
            {
                **entry,
                "nwk": info.nwk,
                "manufacturer": info.manufacturer,
                "model": info.model,
                "power": power_class(device).value,
                # A quirk that did not apply is invisible in the values; the
                # class name is the one place it shows.
                "quirk_applied": type(device).__name__ != "Device",
                "unreachable": sensor_store.is_unreachable(ieee),
                "measurements": measurements,
            }
        )
    return sensors
