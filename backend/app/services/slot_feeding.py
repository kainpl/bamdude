"""Whether a running print feeds from an AMS slot now.

One answer for every door that must not write into such a slot: the AMS pass
(``main.on_ams_change``: unlink holds, a tag read's preset) and the doors that
put a spool's own preset over a Bambu tag's profile (``services/tag_preset``:
a tag linked in a slot, Re-read RFID).
"""

from __future__ import annotations

from backend.app.utils import tray_ids


def slot_feeds_print(status, ams_id: int, tray_id: int) -> bool:
    """Whether this slot is one the printer is feeding from right now.

    ``tray_now`` names one slot for the whole printer, so on a dual-nozzle
    machine each hotend's own fed slot is asked as well. Meaningful only while
    a print runs; the caller checks that, or asks :func:`running_print_feeds`.
    """
    if status is None:
        return False
    global_id = tray_ids.global_tray_id(ams_id, tray_id)
    if getattr(status, "tray_now", None) == global_id:
        return True
    slots = getattr(status, "extruder_slots", None) or {}
    return any(
        getattr(slot, "has_filament", False) and slot.holds(ams_id, tray_id)
        for slot in (slots.values() if isinstance(slots, dict) else [])
    )


def running_print_feeds(status, ams_id: int, tray_id: int) -> bool:
    """A print runs (or stands paused) and feeds from this slot now."""
    if status is None:
        return False
    printing = (getattr(status, "state", "") or "").upper() in ("RUNNING", "PAUSE")
    return printing and slot_feeds_print(status, ams_id, tray_id)
