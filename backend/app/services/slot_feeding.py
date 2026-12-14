"""Whether a running print feeds from an AMS slot now.

One answer for every door that writes a slot's configuration and must not do so
into such a slot: the AMS pass (``main.on_ams_change``: a pending pre-config, a
tag read's preset), Spoolman's pending configuration
(``services/spoolman_pending_config``) and the doors that put a spool's own
preset over a Bambu tag's profile (``services/tag_preset``: a tag linked in a
slot, Re-read RFID).
"""

from __future__ import annotations

from backend.app.utils import tray_ids


def slot_feeds_print(status, ams_id: int, tray_id: int, *, printer_id: int | None) -> bool:
    """Whether this slot is one the printer is feeding from right now.

    ``tray_now`` names one slot for the whole printer, so on a dual-nozzle
    machine each hotend's own fed slot is asked as well, and on a direct rack
    (H3C, P3C) each docked hotend's: a tray loaded into its hotend
    (``direct_rack.tray_in_nozzle``) is printed from without a reload when the
    print switches to that hotend (G03 consilium r8, R8-L1). The rack is read
    through ``printer_id``; None asks the status alone. Meaningful only while a
    print runs; the caller checks that, or asks :func:`running_print_feeds`.
    """
    if status is None:
        return False
    global_id = tray_ids.global_tray_id(ams_id, tray_id)
    if getattr(status, "tray_now", None) == global_id:
        return True
    slots = getattr(status, "extruder_slots", None) or {}
    if any(
        getattr(slot, "has_filament", False) and slot.holds(ams_id, tray_id)
        for slot in (slots.values() if isinstance(slots, dict) else [])
    ):
        return True
    return printer_id is not None and _loaded_in_a_rack_hotend(printer_id, ams_id, tray_id)


def _loaded_in_a_rack_hotend(printer_id: int, ams_id: int, tray_id: int) -> bool:
    from backend.app.services.printer_manager import rack_state_of, tray_layout_of
    from backend.app.utils import direct_rack

    layout = tray_layout_of(printer_id)
    if not layout.direct_rack:
        return False
    tray = layout.global_tray_id(ams_id, tray_id)
    return direct_rack.tray_in_nozzle(direct_rack.hotend_of_tray(rack_state_of(printer_id), layout, tray), tray)


def running_print_feeds(status, ams_id: int, tray_id: int, *, printer_id: int | None) -> bool:
    """A print runs (or stands paused) and feeds from this slot now."""
    if status is None:
        return False
    printing = (getattr(status, "state", "") or "").upper() in ("RUNNING", "PAUSE")
    return printing and slot_feeds_print(status, ams_id, tray_id, printer_id=printer_id)
