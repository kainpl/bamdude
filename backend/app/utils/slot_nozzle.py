"""Which nozzle an AMS slot feeds — its extruder, diameter and flow type.

A K profile belongs to a nozzle: BambuStudio identifies one by filament +
extruder + nozzle diameter + nozzle flow type (Standard / High Flow / …), and
filters a slot's candidates by the diameter and flow of the nozzle that slot
feeds (``AMSMaterialsSetting.cpp``). So every binder has to ask about THAT
nozzle, not "the printer's".

They used to rebuild it by hand, six times over: ``state.nozzles[0]`` for the
diameter whatever the slot, a ``getattr(state, "nozzle_volume_type",
"standard")`` for the flow — an attribute the printer state never had, so every
machine read "standard" and a High Flow calibration was never found (upstream
e5a18bf5) — and, on the RFID path and for the external holder, extruder 0.

``state.nozzles`` is indexed by extruder id (0 = the right / main hotend, 1 =
the left), the same convention the calibration sync and the frontend's
``resolveSlotNozzleDiameter`` read it by.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.app.utils.tray_ids import (
    EXTERNAL_AMS_ID,
    external_print_tool,
    external_tray_id,
    is_zmulti,
    state_is_direct_rack,
    unit_type,
)


def _on_direct_rack(state) -> bool:
    """Whether the state is a direct-connected rack's (H3C, P3C): ``tray_ids.state_is_direct_rack``."""
    return state_is_direct_rack(state)


def _rack_hotend(state, addr: int) -> dict | None:
    """The hotend docked at (or picked from) rack address ``addr``, as ``nozzle_rack`` reports it."""
    for entry in getattr(state, "nozzle_rack", None) or []:
        if isinstance(entry, dict) and entry.get("addr_id") == addr:
            return entry
    return None


def _bound_hotend_addr(state, ams_id: int) -> int | None:
    """The dock of the rack hotend whose ``bind_ams`` lists unit ``ams_id``, else None."""
    for entry in getattr(state, "nozzle_rack", None) or []:
        if isinstance(entry, dict) and ams_id in (entry.get("bind_ams") or []) and entry.get("addr_id") is not None:
            return entry.get("addr_id")
    return None


def slot_extruder(state, ams_id: int, tray_id: int) -> int | None:
    """The extruder an AMS slot feeds, or None when the printer does not say.

    None on every printer without an extruder map (single-nozzle) and for an
    AMS the map does not name (it reports 0xE — uninitialised, or behind a
    Filament Track Switch, whose inlet binding we do not parse). The external
    holder names its side directly: tray 0 is Ext-L (extruder 1), tray 1 is
    Ext-R (extruder 0).
    """
    if _on_direct_rack(state):
        # One toolhead: a slot feeds a PrintTool, not "an extruder" (Studio).
        return None
    extruder_map = getattr(state, "ams_extruder_map", None)
    if not extruder_map:
        return None
    if ams_id == 255:
        return 1 - tray_id if tray_id in (0, 1) else None
    mapped = extruder_map.get(str(ams_id))
    try:
        return int(mapped) if mapped is not None else None
    except (TypeError, ValueError):
        return None


def _units(state) -> list:
    raw = getattr(state, "raw_data", None) or {}
    units = raw.get("ams") if isinstance(raw, dict) else None
    if isinstance(units, dict):
        units = units.get("ams")
    return units if isinstance(units, list) else []


@dataclass(frozen=True)
class SlotNozzle:
    # None = the printer does not say which hotend this slot feeds. Kept apart
    # from 0 so "unknown" is never written down as "the right-hand nozzle".
    extruder: int | None
    # As the printer reported it ("0.4"); "0.4" when it reported nothing.
    diameter: str
    # BambuStudio's NozzleVolumeType ("standard" / "high_flow" / "tpu_high_flow"
    # / "e3d_high_flow"), or None when the printer reports its nozzle by
    # material name only (X1C / P1 / A1 send "hardened_steel", no flow class).
    flow: str | None
    # A direct rack: the dock of the hotend the slot feeds (PrintTool ``addr + 1``)
    # and that hotend's serial — a K-profile's ``nozzle_pos`` / ``nozzle_sn``.
    addr: int | None = None
    serial: str = ""

    @property
    def nozzle_pos(self) -> int | None:
        """``0x10 + addr`` of a direct rack's hotend (BS ``GetNozzlePosId``), else None."""
        return None if self.addr is None else 0x10 + self.addr

    @property
    def extruder_or_default(self) -> int:
        """0 when unknown — right on a single-nozzle machine, the binders' old
        default on a dual."""
        return 0 if self.extruder is None else self.extruder

    @property
    def diameter_float(self) -> float:
        try:
            return float(self.diameter)
        except (TypeError, ValueError):
            return 0.4

    @property
    def flow_or_standard(self) -> str:
        """The flow to look a calibration up under. A printer that reports no
        flow class files its calibration table without one either, and the sync
        stores those rows as Standard — so Standard is what finds them."""
        return self.flow or "standard"


def slot_nozzle(state, ams_id: int, tray_id: int) -> SlotNozzle:
    """The nozzle an AMS slot (or the external holder, ``ams_id`` 255) feeds.

    A mapped hotend that has not reported a diameter yet falls back to the main
    nozzle, for the diameter and the flow alike — both describe one nozzle.

    On a direct-connected rack a rack AMS slot ``k`` feeds PrintTool ``k`` and
    an external input ``v`` PrintTool ``255 - v``; a tray of a sub-AMS the
    hotend whose ``bind_ams`` lists its unit (BS ``s_resolve_mapped_nozzle_addr_id``).
    That hotend's own diameter and flow — a TPU285 / High Flow hotend's K is
    filed under its flow — its dock and serial. A slot no hotend reaches is
    unknown: the default, never the mounted hotend's.
    """
    if _on_direct_rack(state):
        from backend.app.utils.direct_rack import hotend_flow

        addr: int | None = None
        pair = None
        if ams_id == EXTERNAL_AMS_ID:
            addr = external_print_tool(external_tray_id(tray_id)) - 1
        else:
            for unit in _units(state):
                found = unit_type(unit)
                if found is not None and found[0] == ams_id:
                    pair = found
                    break
            if pair is not None and is_zmulti(pair[1]):
                addr = tray_id
            else:
                addr = _bound_hotend_addr(state, ams_id)
        hotend = _rack_hotend(state, addr) if addr is not None else None
        if hotend is None:
            return SlotNozzle(extruder=None, diameter="0.4", flow=None)
        diameter = str(hotend.get("diameter") or "") or "0.4"
        flow = hotend_flow(str(hotend.get("type") or "")) or None
        serial = str(hotend.get("serial_number") or "")
        return SlotNozzle(
            extruder=None,
            diameter=diameter,
            flow=flow,
            addr=addr,
            serial="" if serial in ("N/A", "n/a") else serial,
        )
    extruder = slot_extruder(state, ams_id, tray_id)
    nozzles = list(getattr(state, "nozzles", None) or [])
    nozzle = None
    if extruder is not None and 0 <= extruder < len(nozzles) and getattr(nozzles[extruder], "nozzle_diameter", ""):
        nozzle = nozzles[extruder]
    elif nozzles:
        nozzle = nozzles[0]
    diameter = str(getattr(nozzle, "nozzle_diameter", "") or "") or "0.4"
    flow = str(getattr(nozzle, "nozzle_flow", "") or "") or None
    return SlotNozzle(extruder=extruder, diameter=diameter, flow=flow)
