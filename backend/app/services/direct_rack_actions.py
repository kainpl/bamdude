"""A direct rack's slot commands (H3C, P3C) — what each tray takes now, asked in one place.

``utils/direct_rack.slot_actions`` is Bambu Studio's rule; this module feeds it
the printer's live facts (its trays from the feed telemetry, its rack, the
running filament change, whether it is busy) and answers the routes and the
printer status with the same verdict. The routes refuse by it, the status
carries it, the frontend renders it — nobody copies the rule.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import HTTPException

from backend.app.utils.direct_rack import (
    DIRECT_RACK_MESSAGES,
    SlotActions,
    TrayFacts,
    hotend_of_tray,
    slot_actions,
    tray_in_nozzle,
)
from backend.app.utils.tray_ids import TrayLayout, as_int, as_layout, bit_is_set, parse_mask, tray_flag_bit

#: ``ams[].info`` bit 33: the printer reads a TPU285 hotend's input through its rack slot
#: (BS ``DevFilaSystem::IsSupportReadExternalRFID_TPU``, ``DevFilaSystem.cpp:443-461``).
_TPU_EXTERNAL_RFID_INFO_BIT = 33


def _tray_facts(tray: Mapping, *, reading: bool) -> TrayFacts:
    state = as_int(tray.get("state"))
    has_filament = bool(tray.get("tray_type")) or (state is not None and state not in (9, 10))
    known = bool((tray.get("setting_id") or tray.get("tray_info_idx")) and tray.get("tray_type"))
    return TrayFacts(has_filament=has_filament, known=known, reading=reading)


def tray_facts(telemetry, layout: TrayLayout, rack) -> dict[int, TrayFacts]:
    """Every tray a direct rack's hotends reach: the rack AMS, the inputs of its PrintTools, bound sub-AMS trays."""
    if not layout.direct_rack or telemetry is None:
        return {}
    reading_bits = getattr(telemetry, "tray_reading_bits", None)
    bound_units = {u for h in rack.hotends for u in h.bind_ams}
    rack_unit = layout.rack_unit
    out: dict[int, TrayFacts] = {}
    for uid, unit in getattr(telemetry, "units", {}).items():
        if not (rack_unit is not None and uid == rack_unit[0]) and uid not in bound_units:
            continue
        for tray in unit.get("tray", []) or []:
            slot = as_int(tray.get("id"))
            if slot is None:
                continue
            bit = tray_flag_bit(uid, slot, layout.ams_type(uid))
            reading = reading_bits is not None and bit is not None and bit_is_set(reading_bits, bit)
            out[layout.global_tray_id(uid, slot)] = _tray_facts(tray, reading=reading)
    for tid, tray in getattr(telemetry, "external", {}).items():
        if layout.external_in_rack(tid):
            out[tid] = _tray_facts(tray, reading=False)
    return out


def rfid_tpu_supported(telemetry) -> bool:
    """Whether some unit reports ``info`` bit 33 (an input's TPU tag is read through the rack slot)."""
    for unit in getattr(telemetry, "units", {}).values():
        info = parse_mask(unit.get("info"))
        if info is not None and bit_is_set(info, _TPU_EXTERNAL_RFID_INFO_BIT):
            return True
    return False


def actions_of(client) -> dict[int, SlotActions]:
    """``{global tray: SlotActions}`` for a client's direct rack; ``{}`` for every other printer."""
    if client is None:
        return {}
    layout = as_layout(client.tray_layout())
    if not layout.direct_rack:
        return {}
    rack = client.rack_state()
    telemetry = getattr(client.state, "feed_telemetry", None)
    return slot_actions(
        rack,
        layout,
        tray_facts(telemetry, layout, rack),
        printer_busy=client.busy_on_other_job(),
        change=client.filament_change(),
        rfid_tpu_supported=rfid_tpu_supported(telemetry),
    )


def unload_all(client) -> tuple[list[int], str | None]:
    """The trays an Unload all takes now, or why it takes none (upstream #3531, #3737).

    Bambu Studio's batch Unload offers every hotend whose filament is loaded
    (``BatchUnloadModeBuilder``: its line ``loaded``, its nozzle not blocked):
    here every tray in its hotend's nozzle that ``slot_actions`` lets unload.
    With none, the refusal of the first loaded tray, else ``nothing_loaded``.
    """
    actions = actions_of(client)
    if not actions:
        return [], "nothing_loaded"
    layout = as_layout(client.tray_layout())
    rack = client.rack_state()
    loaded = [tray for tray in sorted(actions) if tray_in_nozzle(hotend_of_tray(rack, layout, tray), tray)]
    trays = [tray for tray in loaded if actions[tray].unload_refusal is None]
    if trays:
        return trays, None
    return [], actions[loaded[0]].unload_refusal if loaded else "nothing_loaded"


def filament_change_payload(client) -> dict | None:
    """A direct rack's running filament change for the printer card, else None.

    Its trays, the tray being changed now (the first of ``ams.csl``, else the
    toolhead's), Studio's hand-step prompt (``direct_rack.manual_step_prompt``)
    and its two buttons: Retry only while abnormal, Stop not while printing or
    calibrating (``BuilderFilamentChangeStatus.cpp``).
    """
    from backend.app.utils.direct_rack import manual_step_prompt

    if client is None:
        return None
    layout = as_layout(client.tray_layout())
    if not layout.direct_rack:
        return None
    change = client.filament_change()
    if not change.active:
        return None
    trays = sorted(change.slots)
    current = trays[0] if trays else client.direct_rack_source_now()
    prompt = manual_step_prompt(change.step, current, layout, client.rack_state())
    printing = client.state.state in ("PREPARE", "SLICING", "RUNNING", "PAUSE")
    calibrating = client.state.extrusion_cali_status == "running"
    return {
        "trays": trays,
        "tray": current,
        "step": change.step,
        "prompt": prompt[0] if prompt else None,
        "prompt_number": prompt[1] if prompt else None,
        "can_retry": change.abnormal,
        "can_stop": not printing and not calibrating,
    }


def status_fields(client) -> dict:
    """The printer status's direct-rack keys (REST and live).

    ``rack_slot_actions``, ``rack_unload_all`` (the trays an Unload all takes,
    or its refusal code) and ``filament_change``.
    """
    actions = actions_of(client)
    trays, refusal = unload_all(client)
    return {
        "rack_slot_actions": [actions[tray].to_dict() for tray in sorted(actions)],
        "rack_unload_all": {"trays": trays, "refusal": refusal},
        "filament_change": filament_change_payload(client),
    }


def refusal(code: str, status: int = 409) -> HTTPException:
    """The HTTP refusal of a slot command: ``{"error": code, "message": <Studio's sentence>}``."""
    return HTTPException(status, {"error": code, "message": DIRECT_RACK_MESSAGES[code]})
