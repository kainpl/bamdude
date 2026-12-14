"""The hotends of a direct-connected rack (H3C, P3C) and which trays each may print — Bambu Studio's rule.

On a direct rack the tray decides the PrintTool: rack slot k feeds PrintTool
k + 1, external input v feeds PrintTool 256 - v, a sub-AMS tray the hotend
whose ``bind_ams`` lists its unit. What a print must check is the hotend's
spec, not a position: the hotend the chosen tray leads to must exist and have
the diameter and flow the filament was sliced for.

Everything here is a pure reading of the printer's state, mirrored from Bambu
Studio v02.09.01.70 / v02.09.02.62:

* ``DevNozzleSystem.cpp`` — the nozzle parse (``exist`` / ``hc`` masks, the
  inlet flag from ``stat``, ``snow``), ``sTraverseBindAmsSlot`` (the one bound
  slot);
* ``DevMapping.cpp`` — ``QuerySlotFeedBlock`` (what an automatic mapping may not
  take) and the diameter / flow match;
* ``DevNozzleRack.cpp`` — ``holder.stat``, the docking-calibration bits of
  ``holder.info2``.

Tray numbers come from ``utils/tray_ids`` (the one home of the arithmetic).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from backend.app.utils.tray_ids import (
    EXTERNAL_DEPUTY_ID,
    EXTERNAL_MAIN_ID,
    ZMULTI_TYPES,
    AmsType,
    TrayLayout,
    as_int,
    bit_is_set,
    external_for_print_tool,
    legacy_tray_index,
    parse_mask,
    split_wire_slot,
)

#: ``device.nozzle.info[].id`` of a rack dock: 0x10 + addr (``DevNozzleSystem.cpp:314-320``).
RACK_DOCK_ID_BASE = 0x10
#: ``holder.info2`` bit of dock ``addr``'s docking calibration (``IsHotendDockingCalibrated``).
_DOCK_CALI_BIT_BASE = 5
#: Rack types of ``holder.info2`` bits 1-4 (``DevNozzleRack.h:49-52``).
RACK_TYPE_A = 1  # ZMULTI_A — H3C, AMS 3H
RACK_TYPE_B = 2  # ZMULTI_B — P3C, AMS 3P
#: The rack type each rack AMS pairs with, when the holder was never seen.
_RACK_TYPE_BY_AMS_TYPE = {AmsType.ZMULTI_A: RACK_TYPE_A, AmsType.ZMULTI_B: RACK_TYPE_B}
#: Units whose trays a hotend's ``bind_ams`` may name (AMS, AMS 2 Pro, AMS-HT — ``DevMapping.cpp:243-258``).
_SUB_AMS_TYPES = frozenset({AmsType.AMS, AmsType.N3F, AmsType.N3S})

#: The flow classes a slice's ``volume_type`` names (``DevNozzle::ToNozzleFlowType``), in our vocabulary.
_FLOW_BY_VOLUME_TYPE = {
    "Standard": "standard",
    "High Flow": "high_flow",
    "TPU High Flow": "tpu_high_flow",
    "TPU285": "tpu285",
    "E3D High Flow": "e3d_high_flow",
}
#: A volume type that accepts any flow: none asked, or several flows in one slice.
_ANY_FLOW_VOLUME_TYPES = frozenset({"", "Hybrid"})
TPU285_FLOW = "tpu285"

FEED_OK = None
MANUAL_FEED = "manual_feed"
BLOCKED_BY_EXTERNAL = "blocked_by_external"
BLOCKED_BY_RACK = "blocked_by_rack"
#: A hotend's own rack slot that is not its bound one (a TPU285 hotend's, one fed
#: from its input): Studio's popup offers it as a "preload" card (``HVM:676-700``),
#: so a pin may take it; an automatic mapping never does.
PRELOAD = "preload"

#: ``DevNozzle::FilamentEngagementStatus`` (``stat`` bits 6-8).
ENGAGEMENT_SUSPECT = 1
#: ``device.nozzle.state`` bits 13-20 when the rack reads every hotend (``GetReadingNozzleIdFlag``).
READING_ALL = 0xFF


@dataclass(frozen=True)
class RackHotend:
    """One rack position (``addr`` 0-based, PrintTool ``addr + 1``) as the printer reports it."""

    addr: int
    exists: bool
    is_hotend: bool = True
    diameter: float | None = None
    flow: str = ""
    #: Global tray of the entry's own ``snow``; None when it names nothing.
    slot_now: int | None = None
    #: Filament at the hotend's inlet (``stat`` bit 5, or bits 6-8 not 0).
    inlet_loaded: bool = False
    bind_ams: tuple[int, ...] = ()
    #: Docking calibration of this dock (``holder.info2`` bit 5 + addr); None while
    #: no ``holder.info2`` was seen — Studio has no direct rack without one, so its
    #: calibration checks have nothing to read and do not refuse.
    dock_calibrated: bool | None = None
    #: The tool is missing from its holder (``hc`` set, ``exist`` not): "PrintTool detached".
    detached: bool = False
    #: ``stat`` bits 1-2 (``DevNozzle::IsNormal`` / ``IsAbnormal`` / ``IsUnknown``):
    #: 0 normal, 1 abnormal (a communication error), 2 unknown (a rack hotend's type unread).
    health: int = 0
    #: ``stat`` bits 6-8 (``GetFilamentEngagementStatus``): 0 none, 1 suspect, 2 engaged.
    engagement: int = 0
    #: The hotend's serial (``sn`` / ``serial_number``); "" when not reported (``N/A``).
    serial: str = ""
    #: The filament the hotend itself reports (``fila_id`` / ``color_m``), "" when none.
    own_filament_id: str = ""
    own_filament_color: str = ""
    #: The hotend on the toolhead (its nozzle entry is ``id 0``), not in its dock.
    mounted: bool = False

    @property
    def print_tool(self) -> int:
        return self.addr + 1

    @property
    def tpu285(self) -> bool:
        return self.flow == TPU285_FLOW

    @property
    def nozzle_pos(self) -> int:
        """The K-profile ``nozzle_pos`` of this hotend: ``0x10 + addr`` (BS ``GetNozzlePosId`` on a rack)."""
        return RACK_DOCK_ID_BASE + self.addr

    @property
    def feed_suspect(self) -> bool:
        return self.engagement == ENGAGEMENT_SUSPECT

    @property
    def has_own_filament(self) -> bool:
        """BS ``m_has_filament_in_nozzle``: the hotend reports a filament of its own (id or colour)."""
        return bool(self.own_filament_id or self.own_filament_color)


@dataclass(frozen=True)
class RackState:
    """A direct rack's hotends and its holder."""

    hotends: tuple[RackHotend, ...] = ()
    #: ``holder.stat``: above 0 the rack is moving (``RACK_STATUS_IDLE`` = 0); None never seen.
    status: int | None = None
    #: 1 (A, H3C) or 2 (B, P3C): ``holder.info2`` when seen, else the rack AMS's type.
    rack_type: int | None = None
    #: The printer has reported its nozzles (``device.nozzle.info``) — before that
    #: nothing about a hotend is known, and nothing is refused for its absence.
    known: bool = False
    #: ``device.nozzle.state`` bits 13-20: the nozzle id the rack is reading (``0x10 + addr``,
    #: ``READING_ALL`` every one, 0 none); None never seen.
    reading_flag: int | None = None
    #: ``holder.job``: 1 / 3 taking a hotend, 2 placing one, 0 none (``DevNozzleRack::GetJob``).
    job: int = 0
    #: ``device.nozzle.src_id`` / ``tar_id`` — the nozzle ids a rack job moves between.
    job_src: int | None = None
    job_tar: int | None = None

    @property
    def busy(self) -> bool:
        return self.status is not None and self.status > 0

    def job_target_addr(self) -> int | None:
        """The dock a running rack job takes from or places to (BS ``TargetDisplayIndex``), else None.

        Job 1 / 3 (taking) names its source first, job 2 (placing) its target
        first; a value below ``0x10`` or 0xFF names no dock.
        """
        if not self.job:
            return None
        order = (self.job_src, self.job_tar) if self.job in (1, 3) else (self.job_tar, self.job_src)
        for nozzle_id in order:
            if nozzle_id is not None and RACK_DOCK_ID_BASE <= nozzle_id < 0xFF:
                return nozzle_id - RACK_DOCK_ID_BASE
        return None

    def hotend(self, addr: int | None) -> RackHotend | None:
        if addr is None:
            return None
        for hotend in self.hotends:
            if hotend.addr == addr:
                return hotend
        return None

    @property
    def any_hotend(self) -> bool:
        return any(h.exists and h.is_hotend for h in self.hotends)

    @property
    def any_detached(self) -> bool:
        return any(h.detached for h in self.hotends)

    @property
    def any_dock_calibrated(self) -> bool | None:
        """Whether some dock is calibrated; None while ``holder.info2`` was never seen."""
        if any(h.dock_calibrated is None for h in self.hotends) or not self.hotends:
            return None
        return any(h.dock_calibrated for h in self.hotends)

    def facts(self) -> list:
        """What a routing snapshot's revision hashes: every fact a plan here depends on."""
        return [
            self.status,
            self.rack_type,
            self.known,
            [
                [
                    h.addr,
                    h.exists,
                    h.is_hotend,
                    h.diameter,
                    h.flow,
                    h.slot_now,
                    h.inlet_loaded,
                    list(h.bind_ams),
                    h.dock_calibrated,
                    h.detached,
                    h.health,
                    h.engagement,
                    h.own_filament_id,
                    h.own_filament_color,
                ]
                for h in self.hotends
            ],
        ]


NO_RACK = RackState()


def _is_hotend_type(type_code: str) -> bool:
    """Whether a nozzle ``type`` names a hotend, not a cutter, laser or fan (``s_parse_nozzle_type``)."""
    from backend.app.services.bambu_mqtt import _NOZZLE_FULL_NAME_MAP

    code = (type_code or "").strip()
    if code in _NOZZLE_FULL_NAME_MAP or code == "N/A":
        return True
    return len(code) >= 4 and code[0] == "H"


def hotend_flow(type_code: str) -> str:
    """The flow class of a nozzle ``type`` code (``HS00`` standard, ``HT01`` TPU285, ...), "" when unknown."""
    from backend.app.services.bambu_mqtt import _parse_nozzle_type

    return _parse_nozzle_type(type_code)[1]


def _diameter_of(entry: Mapping) -> float | None:
    """The entry's ``diameter``, else the one a long type code carries (``HS00-0.4``, rounded as BS does)."""
    try:
        diameter = float(entry.get("diameter"))
        if 0 < diameter < 3:
            return diameter
    except (TypeError, ValueError):
        pass
    try:
        diameter = float(str(entry.get("type") or "").partition("-")[2])
    except ValueError:
        return None
    return round(diameter * 10) / 10 if 0 < diameter < 3 else None


def inlet_loaded(stat: object) -> bool:
    """Filament at a direct-rack hotend's inlet: ``stat`` bit 5, or bits 6-8 not 0 (``DevNozzleSystem.cpp:1196-1204``)."""
    value = as_int(stat)
    if value is None:
        return False
    return bool((value >> 5) & 1) or ((value >> 6) & 0x7) != 0


def nozzle_health(stat: object) -> int:
    """``stat`` bits 1-2 of a nozzle entry: 0 normal, 1 abnormal, 2 unknown (``DevNozzle::IsAbnormal`` / ``IsUnknown``)."""
    value = as_int(stat)
    return 0 if value is None else (value >> 1) & 0x3


def filament_engagement(stat: object) -> int:
    """``stat`` bits 6-8 of a nozzle entry: 0 none, 1 suspect, 2 engaged (``GetFilamentEngagementStatus``)."""
    value = as_int(stat)
    if value is None:
        return 0
    status = (value >> 6) & 0x7
    return status if status in (1, 2) else 0


def _serial_of(entry: Mapping) -> str:
    serial = str(entry.get("serial_number") or entry.get("sn") or "").strip()
    return "" if serial in ("N/A", "n/a") else serial


def slot_now_of(snow: object, layout: TrayLayout) -> int | None:
    """Global tray of a nozzle entry's ``snow``; None when its low byte is 0xFF ("nothing") or it names no tray."""
    split = split_wire_slot(snow)
    if split is None or split[1] == 0xFF:
        return None
    return layout.decode_wire_slot(snow)


def rack_type_of(rack_type: int | None, layout: TrayLayout) -> int | None:
    """The holder's rack type when seen (above 0), else the rack AMS's (BS pairs ZMULTI_A with A, ZMULTI_B with B)."""
    if isinstance(rack_type, int) and rack_type > 0:
        return rack_type
    listed = layout.rack_unit
    return _RACK_TYPE_BY_AMS_TYPE.get(listed[1]) if listed is not None else None


def build_rack_state(
    nozzle_entries: Iterable[object] | None,
    layout: TrayLayout,
    *,
    exist_mask: int | None = None,
    hc_mask: int | None = None,
    holder_status: int | None = None,
    holder_info2: int | None = None,
    rack_type: int | None = None,
    units: Iterable[int] = (),
    reading_flag: int | None = None,
    holder_job: int | None = None,
    job_src: int | None = None,
    job_tar: int | None = None,
) -> RackState:
    """The rack's hotends from ``device.nozzle.info`` (raw entries or ``PrinterState.nozzle_rack``) and the holder.

    A position's entry is the one whose ``addr_id`` names it (the hotend on the
    toolhead reports ``id 0`` with its ``addr_id``), else the dock entry
    ``0x10 + addr``. ``exists`` follows the ``exist`` mask indexed by the
    entry's full id when the printer sent one, else the entry's presence (BS's
    default). Positions are 0 .. rack size - 1; one without an entry has no
    hotend. ``bind_ams`` keeps only units the printer lists.
    """
    if not layout.direct_rack or layout.rack_size <= 0:
        return NO_RACK
    entries = [e for e in nozzle_entries or () if isinstance(e, Mapping)]
    listed_units = set(units)
    hotends: list[RackHotend] = []
    for addr in range(layout.rack_size):
        entry = next((e for e in entries if as_int(e.get("addr_id")) == addr), None)
        if entry is None:
            entry = next((e for e in entries if as_int(e.get("id")) == RACK_DOCK_ID_BASE + addr), None)
        dock_calibrated = None if holder_info2 is None else bit_is_set(holder_info2, _DOCK_CALI_BIT_BASE + addr)
        if entry is None:
            hotends.append(RackHotend(addr=addr, exists=False, dock_calibrated=dock_calibrated))
            continue
        full_id = as_int(entry.get("id"))
        exists = True if exist_mask is None or full_id is None else bit_is_set(exist_mask, full_id)
        connected = True if hc_mask is None else bit_is_set(hc_mask, addr)
        type_code = str(entry.get("type") or "")
        bind = entry.get("bind_ams")
        hotends.append(
            RackHotend(
                addr=addr,
                exists=exists,
                is_hotend=_is_hotend_type(type_code),
                diameter=_diameter_of(entry),
                flow=hotend_flow(type_code),
                slot_now=slot_now_of(entry.get("snow"), layout),
                inlet_loaded=inlet_loaded(entry.get("stat")),
                bind_ams=tuple(
                    u for u in (as_int(v) for v in bind) if u is not None and (not listed_units or u in listed_units)
                )
                if isinstance(bind, (list, tuple))
                else (),
                dock_calibrated=dock_calibrated,
                detached=connected and not exists,
                health=nozzle_health(entry.get("stat")),
                engagement=filament_engagement(entry.get("stat")),
                serial=_serial_of(entry),
                own_filament_id=str(entry.get("filament_id") or entry.get("fila_id") or ""),
                own_filament_color=str(entry.get("filament_color") or entry.get("color_m") or ""),
                mounted=full_id == 0,
            )
        )
    return RackState(
        hotends=tuple(hotends),
        status=holder_status,
        rack_type=rack_type_of(rack_type, layout),
        known=bool(entries),
        reading_flag=reading_flag,
        job=holder_job or 0,
        job_src=job_src,
        job_tar=job_tar,
    )


# --- which trays a hotend may print -------------------------------------------


def bound_slot(
    hotend: RackHotend,
    layout: TrayLayout,
    trays: set[int],
    externals: set[int],
    rack_type: int | None,
) -> int | None:
    """The one tray bound to ``hotend`` (BS ``sTraverseBindAmsSlot``), or None.

    1. The entry's ``snow`` slot, when it is a hotend and the tray exists — a
       ``bind_ams`` sub-AMS tray only with filament at the inlet.
    2. The rack AMS's slot ``addr`` when that tray exists (even empty) — not
       for a TPU285 hotend on a type-A rack (BS62 narrowed BS70's "any rack").
    3. The external input ``255 - addr`` when it exists.

    ``trays`` are the global ids of the tray objects the printer lists (loaded
    or not), ``externals`` its external inputs' ids.
    """
    now = hotend.slot_now
    if now is not None and hotend.is_hotend and (now in trays or now in externals):
        unit = layout.slot_key(now)[0]
        if unit not in hotend.bind_ams or hotend.inlet_loaded:
            return now
    rack = layout.rack_unit
    if rack is not None and not (hotend.tpu285 and rack_type == RACK_TYPE_A):
        tray = layout.global_tray_id(rack[0], hotend.addr)
        if tray in trays:
            return tray
    external = external_for_print_tool(hotend.print_tool)
    if external in externals:
        return external
    return None


def bind_ams_trays(hotend: RackHotend, layout: TrayLayout, unit_trays: Mapping[int, Iterable[int]]) -> list[int]:
    """Every tray of the sub-AMS units ``hotend``'s ``bind_ams`` names (AMS, AMS 2 Pro, AMS-HT only)."""
    out: list[int] = []
    for uid in hotend.bind_ams:
        if layout.ams_type(uid) not in _SUB_AMS_TYPES:
            continue
        out.extend(unit_trays.get(uid, ()))
    return out


def candidate_print_tools(
    rack: RackState,
    layout: TrayLayout,
    trays: set[int],
    externals: set[int],
    unit_trays: Mapping[int, Iterable[int]],
) -> dict[int, int]:
    """Global tray -> the addr of the hotend it may print through, for every existing hotend.

    A tray reachable from two hotends keeps the first (BS adds a shared slot once).
    """
    out: dict[int, int] = {}
    for hotend in rack.hotends:
        if not hotend.exists:
            continue
        bound = bound_slot(hotend, layout, trays, externals, rack.rack_type)
        for tray in ([bound] if bound is not None else []) + bind_ams_trays(hotend, layout, unit_trays):
            out.setdefault(tray, hotend.addr)
    return out


def can_auto_feed(ams_type: AmsType | None, is_external: bool) -> bool:
    """BS ``CanAutoFeed``: an external input and an AMS 3P (ZMULTI_B) slot are fed by hand."""
    return not is_external and ams_type != AmsType.ZMULTI_B


def can_auto_retract(ams_type: AmsType | None, is_external: bool) -> bool:
    """BS ``CanAutoRetract``: only a sub-AMS unloads its own; an external input and a rack AMS do not."""
    return not is_external and ams_type not in ZMULTI_TYPES


def feed_block(hotend: RackHotend, tray: int, layout: TrayLayout) -> str | None:
    """BS ``QuerySlotFeedBlock``: None when an automatic mapping may take ``tray`` for ``hotend``.

    The occupant (filament at the inlet, ``snow`` naming this tray) needs
    nothing. Otherwise filament from an external input or the rack AMS in the
    hotend blocks every other tray (only a sub-AMS retracts its own); a tray
    nothing feeds by itself (an external input, an AMS 3P slot) needs a hand.
    """
    is_external = layout.is_external(tray)
    if hotend.inlet_loaded and hotend.slot_now == tray:
        return FEED_OK
    if hotend.inlet_loaded and hotend.slot_now is not None:
        occupant_external = layout.is_external(hotend.slot_now)
        occupant_type = None if occupant_external else layout.ams_type(layout.slot_key(hotend.slot_now)[0])
        if not can_auto_retract(occupant_type, occupant_external):
            return BLOCKED_BY_EXTERNAL if occupant_external else BLOCKED_BY_RACK
    tray_type = None if is_external else layout.ams_type(layout.slot_key(tray)[0])
    if not can_auto_feed(tray_type, is_external):
        return MANUAL_FEED
    return FEED_OK


def retracts_itself(tray: int, layout: TrayLayout) -> bool:
    """Whether ``tray`` unloads its own filament (a sub-AMS tray) — two such trays may share a PrintTool silently."""
    if layout.is_external(tray):
        return False
    return can_auto_retract(layout.ams_type(layout.slot_key(tray)[0]), False)


# --- what goes on the wire --------------------------------------------------

#: An unused filament in ``ams_mapping2`` (Studio's ``{255, 255}``).
_UNUSED_WIRE = {"ams_id": 255, "slot_id": 255}


def project_file_entry(tray: int, layout: TrayLayout, *, raw_externals: bool = False) -> tuple[int, dict]:
    """One filament of a direct rack's ``project_file``: ``(flat ams_mapping value, ams_mapping2 entry)``.

    Bambu Studio (``SelectMachine.cpp:1694``, ``CalibUtils.cpp:2465``):

    * a rack AMS slot k: flat ``28 + k`` / ``37 + k``, ``{32 | 33, k}``;
    * an external input 247-253: flat raw, ``{v, 0}``; 254 / 255: flat ``-1``,
      ``{v, 0}`` — Studio rewrites only those two (upstream's ``-1`` for every
      input is rejected) — except a calibration print, which sends its tray raw
      (``raw_externals``);
    * a sub-AMS tray: flat as stored, ``{unit, slot}`` (an AMS-HT ``{id, 0}``);
    * unused (``-1``): ``-1``, ``{255, 255}``.
    """
    if tray < 0:
        return -1, dict(_UNUSED_WIRE)
    if layout.is_external(tray):
        flat = tray if raw_externals or tray not in (EXTERNAL_DEPUTY_ID, EXTERNAL_MAIN_ID) else -1
        return flat, {"ams_id": tray, "slot_id": 0}
    ams_id, slot = layout.slot_key(tray)
    return tray, {"ams_id": ams_id, "slot_id": slot}


def filament_setting_ids(ams_id: int, tray_id: int, layout: TrayLayout) -> tuple[int, int, int] | None:
    """``(ams_id, tray_id, slot_id)`` of an ``ams_filament_setting`` for a direct rack's slot, else None.

    Bambu Studio ``command_ams_filament_settings`` (``DeviceManager.cpp:1801-1838``):
    a rack AMS slot k is ``{ams_id 32 | 33, slot_id k, tray_id k}``; an external
    input v (stored ``(255, idx)``) is ``{ams_id v, slot_id 0}`` with ``tray_id``
    254 for v 254 / 255 (``VIRTUAL_TRAY_DEPUTY_ID``) and 0 for 247-253. None for
    every other slot — the caller keeps its own numbers.
    """
    if not layout.direct_rack:
        return None
    if ams_id == EXTERNAL_MAIN_ID:
        external = layout.global_tray_id(ams_id, tray_id)
        if not layout.external_in_rack(external):
            return None
        return external, (EXTERNAL_DEPUTY_ID if external in (EXTERNAL_DEPUTY_ID, EXTERNAL_MAIN_ID) else 0), 0
    if layout.ams_type(ams_id) in ZMULTI_TYPES:
        return ams_id, tray_id, tray_id
    return None


# --- slot commands: load, unload, RFID (N01 stage C) ------------------------

#: The refusals of a slot command on a direct rack, by code — Bambu Studio's sentences where
#: it has one (``AFH/PageFilament.cpp``, ``AFH/PageHotend.cpp``, ``ResolverDeviceState.cpp``,
#: ``DevicePageDialogHelpers.cpp``, ``BatchModeCommon.cpp``). English; the API boundary
#: translates them (``scripts/api_error_catalog.py`` reads this map).
DIRECT_RACK_MESSAGES = {
    "printer_busy": "The printer is busy on other job",
    "filament_change_running": "A filament change is already in progress on this printer",
    "unknown_filament": (
        "Filament type is unknown which is required to perform this action. Please set target filament's information."
    ),
    "no_hotend": "There are no nozzle installed",
    "hotend_detached": "PrintTool detached. Cannot load.",
    "hotend_error": "PrintTool communication error. Please check the PrintTool cable and try again.",
    "hotend_unknown": "Hotend type unknown",
    "not_a_hotend": "This tool cannot take filament",
    "hotend_busy": "The rack is reading or moving this PrintTool. Try again when it is done",
    "slot_empty": "This slot has no filament",
    "slot_reading": "This slot's filament is being read",
    "awaiting_tpu_read": "Read the TPU filament on this input first",
    "already_loaded": "This slot's filament is already loaded",
    "not_in_hotend": "No hotend is loaded from that slot",
    "rfid_external_not_tpu": "RFID is read on an input only for a TPU285 hotend.",
    "rfid_inlet_occupied": (
        "Unable to read filament information.\n"
        "Filament is currently loaded in the feeding inlet. Please pull it out first and try again."
    ),
    "no_slot": "This printer has no such slot",
    "unload_needs_source": "No hotend is loaded from that slot",
    "nothing_loaded": "No hotend is loaded",
}


@dataclass(frozen=True)
class TrayFacts:
    """What one tray reports, for its slot commands."""

    #: The tray holds filament (it exists and is not empty).
    has_filament: bool
    #: Its filament is known: a setting id and a type (BS ``ResolveCardState``'s "unknown").
    known: bool
    #: Its RFID is being read (``tray_reading_bits``).
    reading: bool = False


@dataclass(frozen=True)
class FilamentChange:
    """A running filament change as Studio reads it (``BuilderFilamentChangeStatus``)."""

    #: ``device.extruder.state`` bit 19 with the new protocol (``DevExtderSystem::IsBusyLoading``).
    active: bool = False
    #: The global trays it changes (``ams.csl`` / ``ams.cs``).
    slots: frozenset[int] = frozenset()
    #: ``ams.stat`` bits 0-3 == 1 (``AMS_TASK_RUN_ABNORMAL``): Retry is offered.
    abnormal: bool = False
    #: The toolhead's step (``device.extruder.info[].stat`` bits 0-7; 0x04 pull, 0x05 push).
    step: int | None = None


@dataclass(frozen=True)
class SlotActions:
    """Which slot commands one tray takes now, and why not — ``slot_actions``'s answer."""

    tray: int
    print_tool: int | None
    load_refusal: str | None
    unload_refusal: str | None
    read_refusal: str | None

    @property
    def can_load(self) -> bool:
        return self.load_refusal is None

    @property
    def can_unload(self) -> bool:
        return self.unload_refusal is None

    @property
    def can_read(self) -> bool:
        return self.read_refusal is None

    def to_dict(self) -> dict:
        return {
            "tray": self.tray,
            "print_tool": self.print_tool,
            "can_load": self.can_load,
            "can_unload": self.can_unload,
            "can_read": self.can_read,
            "load_refusal": self.load_refusal,
            "unload_refusal": self.unload_refusal,
            "read_refusal": self.read_refusal,
        }


#: ``device.extruder.info[].stat`` steps a person has to do by hand (``DevFilamentStep``).
STEP_PULL_CURR_FILAMENT = 0x04
STEP_PUSH_NEW_FILAMENT = 0x05


def hotend_of_tray(rack: RackState, layout: TrayLayout, tray: int) -> RackHotend | None:
    """The hotend a tray feeds (BS ``get_nozzle_addr_id`` / ``s_resolve_mapped_nozzle_addr_id``).

    Rack slot k → the hotend in dock k; external input v → dock ``255 - v``; a
    sub-AMS tray → the hotend whose ``bind_ams`` lists its unit.
    """
    rack_slot = layout.rack_slot(tray)
    if rack_slot is not None:
        return rack.hotend(rack_slot[1])
    if layout.is_external(tray):
        return rack.hotend(EXTERNAL_MAIN_ID - tray)
    unit = layout.slot_key(tray)[0]
    return next((h for h in rack.hotends if unit in h.bind_ams), None)


def tray_in_nozzle(hotend: RackHotend | None, tray: int) -> bool:
    """BS ``IsTraySlotLoadedInNozzle``: the tray's hotend has filament at its inlet and its ``snow`` is this tray."""
    return hotend is not None and hotend.inlet_loaded and hotend.slot_now == tray


def hotend_block(rack: RackState, hotend: RackHotend | None) -> str | None:
    """Why ``hotend`` cannot take or give filament now (BS ``ResolveOpState`` + ``is_hotend_ready_for_filament``).

    The rack reading it (or every hotend) or moving it comes first, then its
    health. A dock without a hotend is refused, as Studio's batch path refuses
    it (its single card offers Load on a synthesised empty hotend — not copied).
    """
    if hotend is None:
        return "no_hotend"
    flag = rack.reading_flag
    if flag is not None and flag and (flag == READING_ALL or flag == hotend.nozzle_pos):
        return "hotend_busy"
    if rack.job_target_addr() == hotend.addr:
        return "hotend_busy"
    if hotend.detached:
        return "hotend_detached"
    if not hotend.exists:
        return "no_hotend"
    if not hotend.is_hotend:
        return "not_a_hotend"
    if hotend.health == 1:
        return "hotend_error"
    if hotend.health == 2:
        return "hotend_unknown"
    return None


def can_read_external_tpu(rack: RackState, tray: int, *, rfid_tpu_supported: bool) -> bool:
    """BS ``CanReadExternalRFID_TPU``: an input whose hotend is a TPU285 one, on a printer that reads it (``info`` bit 33)."""
    if not rfid_tpu_supported:
        return False
    hotend = rack.hotend(EXTERNAL_MAIN_ID - tray)
    return hotend is not None and hotend.exists and hotend.is_hotend and hotend.tpu285


def rfid_read_target(rack: RackState, layout: TrayLayout, ams_id: int, slot: int) -> tuple[int, int, int] | None:
    """``(ams_id, slot_id, mode)`` of an ``ams_get_rfid`` for a direct rack's slot, else None.

    BS ``command_ams_refresh_rfid2`` (``DeviceManager.cpp:1848-1879``): a rack
    AMS slot k is read as ``{32 | 33, k, mode 0}``; an external input v whose
    hotend is a TPU285 one is read through that hotend's rack slot,
    ``{<rack AMS id>, addr, mode 1}``. Every other slot keeps its own numbers.
    """
    if not layout.direct_rack:
        return None
    if ams_id == EXTERNAL_MAIN_ID:
        tray = layout.global_tray_id(ams_id, slot)
        rack_unit = layout.rack_unit
        if rack_unit is None or not layout.is_external(tray):
            return None
        return rack_unit[0], EXTERNAL_MAIN_ID - tray, 1
    if layout.ams_type(ams_id) in ZMULTI_TYPES:
        return ams_id, slot, 0
    return None


def slot_actions(
    rack: RackState,
    layout: TrayLayout,
    trays: Mapping[int, TrayFacts],
    *,
    printer_busy: bool,
    change: FilamentChange,
    rfid_tpu_supported: bool,
) -> dict[int, SlotActions]:
    """Load / unload / RFID of every tray a direct rack's hotends reach, and why not — the one reader.

    Bambu Studio reaches each tray of a hotend — its own rack slot, its
    external input, the trays of its bound sub-AMS — in the per-hotend
    ``ConnectedSlots`` dialog, whose rule is applied here
    (``ConnectedSlots/ViewModelState.cpp:225-245``): a normal hotend, filament
    in the tray, the tray not being read and no filament change running; load
    a tray not in the nozzle, unload the one that is. On top of it the device
    page's own blocks (``AFH/PageHotend.cpp:173-183``, 496-513): the rack
    reading or moving the hotend, an input waiting for its TPU read, and the
    RFID rules — a rack slot is read without asking the hotend, an input only
    for a TPU285 hotend and only with its own rack slot empty. The checks Studio
    makes when the action is sent are here too: the printer busy
    (``BlockIfBusy``) and, for a load, an unknown filament
    (``BlockLoadForUnknownFilament``).
    """
    if not layout.direct_rack:
        return {}
    out: dict[int, SlotActions] = {}
    rack_unit = layout.rack_unit
    for tray, facts in trays.items():
        hotend = hotend_of_tray(rack, layout, tray)
        block = hotend_block(rack, hotend)
        external = layout.is_external(tray)
        in_nozzle = tray_in_nozzle(hotend, tray)
        changing = change.active
        tpu_input = external and can_read_external_tpu(rack, tray, rfid_tpu_supported=rfid_tpu_supported)

        def first(*checks: tuple[bool, str]) -> str | None:
            return next((code for failed, code in checks if failed), None)

        load_refusal = first(
            (printer_busy, "printer_busy"),
            (block is not None, block or ""),
            (changing, "filament_change_running"),
            (not facts.has_filament, "slot_empty"),
            (facts.reading, "slot_reading"),
            (tpu_input and not facts.known, "awaiting_tpu_read"),
            (in_nozzle, "already_loaded"),
            (not facts.known, "unknown_filament"),
        )
        unload_refusal = first(
            (printer_busy, "printer_busy"),
            (block is not None, block or ""),
            (changing, "filament_change_running"),
            (not facts.has_filament, "slot_empty"),
            (facts.reading, "slot_reading"),
            (not in_nozzle, "not_in_hotend"),
        )
        if external:
            own_slot = (
                layout.global_tray_id(rack_unit[0], hotend.addr)
                if rack_unit is not None and hotend is not None
                else None
            )
            own_facts = trays.get(own_slot) if own_slot is not None else None
            read_refusal = first(
                (not tpu_input, "rfid_external_not_tpu"),
                (changing and tray in change.slots, "filament_change_running"),
                (facts.reading, "slot_reading"),
                (own_facts is not None and own_facts.has_filament, "rfid_inlet_occupied"),
            )
        elif layout.rack_slot(tray) is not None:
            read_refusal = first(
                (not facts.has_filament, "slot_empty"),
                (facts.reading, "slot_reading"),
                (changing and tray in change.slots, "filament_change_running"),
            )
        else:
            health = None if hotend is None else hotend_block(rack, hotend)
            read_refusal = first(
                (health is not None, health or ""),
                (not facts.has_filament, "slot_empty"),
                (facts.reading, "slot_reading"),
                (changing, "filament_change_running"),
            )
        out[tray] = SlotActions(
            tray=tray,
            print_tool=hotend.print_tool if hotend is not None else None,
            load_refusal=load_refusal,
            unload_refusal=unload_refusal,
            read_refusal=read_refusal,
        )
    return out


def multi_unload_request(trays: Iterable[int], layout: TrayLayout) -> list[dict[str, int]] | None:
    """The ``request_array`` of a direct rack's ``multi_slot_ams_change_filament`` unload; None elsewhere.

    Bambu Studio's Unload of several hotends at once (``AFH/PageFilament.cpp``
    ``batch_run`` → ``DeviceManager::command_multi_slot_ams_change_filament``):
    ``{ams_id, slot_id}`` per tray, a rack AMS slot k as ``255 - k`` and every
    other tray — an external input, a sub-AMS tray — as 255, "unload whatever
    is loaded" on that feed. The order is the caller's.
    """
    if not layout.direct_rack:
        return None
    request: list[dict[str, int]] = []
    for tray in trays:
        rack_slot = layout.rack_slot(tray)
        if rack_slot is not None:
            request.append({"ams_id": rack_slot[0], "slot_id": 255 - rack_slot[1]})
        elif layout.is_external(tray):
            request.append({"ams_id": tray, "slot_id": 255})
        else:
            request.append({"ams_id": layout.slot_key(tray)[0], "slot_id": 255})
    return request


def change_filament_fields(tray: int, layout: TrayLayout, *, load: bool) -> dict[str, int] | None:
    """``{ams_id, target, slot_id}`` of an ``ams_change_filament`` on a direct rack; None elsewhere.

    Bambu Studio — the tray decides the PrintTool, nothing names a hotend:

    * a rack AMS slot k (``AFH/PageFilament.cpp:304-334``, 395-438): load
      ``{32 | 33, target 32 | 33, k}``; unload ``{32 | 33, target 255, 255 - k}``;
    * an external input v: load ``{v, target v, 0}``; unload ``{v, target 255, 255}``;
    * a tray k of a sub-AMS bound to a hotend (``ConnectedSlots/ViewModelActions.cpp:43-66``,
      114-127): load as ``command_ams_change_filament`` builds it — ``target``
      the global tray ``unit * 4 + k`` below unit 16, else the unit id
      (``DeviceManager.cpp:1696-1734``); unload ``{unit, target 255, 255 - k}``:
      "slot_id 255 … the N-series firmware reads as 'unload whatever is loaded'".

    The caller adds ``extruder_id 0`` and the temperatures.
    """
    if not layout.direct_rack:
        return None
    if layout.is_external(tray):
        return {"ams_id": tray, "target": tray if load else 255, "slot_id": 0 if load else 255}
    unit, slot = layout.slot_key(tray)
    if layout.rack_slot(tray) is not None:
        return {"ams_id": unit, "target": unit if load else 255, "slot_id": slot if load else 255 - slot}
    if load:
        return {"ams_id": unit, "target": legacy_tray_index(unit, slot) if unit < 16 else unit, "slot_id": slot}
    return {"ams_id": unit, "target": 255, "slot_id": 255 - slot}


def manual_step_prompt(
    step: int | None, tray: int | None, layout: TrayLayout, rack: RackState
) -> tuple[str, int] | None:
    """``(code, number)`` of the hand step a running change waits for (BS ``filament_step_style``), else None.

    ``pull_slot`` / ``pull_hotend`` / ``push_hotend`` / ``push_slot``, with the
    number Studio shows — the hotend display index of the changing tray
    (``GetSlot2HotendDisplayIdx``, ``addr + 1``).
    """
    if step not in (STEP_PULL_CURR_FILAMENT, STEP_PUSH_NEW_FILAMENT) or tray is None or not layout.direct_rack:
        return None
    hotend = hotend_of_tray(rack, layout, tray)
    number = hotend.print_tool if hotend is not None else layout.slot_key(tray)[1] + 1
    external = layout.is_external(tray)
    tray_type = None if external else layout.ams_type(layout.slot_key(tray)[0])
    rack_type = rack.rack_type
    if step == STEP_PULL_CURR_FILAMENT:
        if (rack_type == RACK_TYPE_A and tray_type == AmsType.ZMULTI_A) or (
            rack_type == RACK_TYPE_B and tray_type == AmsType.ZMULTI_B
        ):
            return "pull_slot", number
        if external:
            return "pull_hotend", number
        return None
    if external:
        return "push_hotend", number
    if rack_type == RACK_TYPE_B and tray_type == AmsType.ZMULTI_B:
        return "push_slot", number
    return None


# --- drying (N01 stage C) ---------------------------------------------------

#: The P3C "ht" drying module dries these AMS 3P slots, 45-75 °C (BS62 ``DevDryer.cpp:16-18``).
HT_DRYER_SLOTS = (1, 3)
HT_DRYER_TEMP_RANGE = (45, 75)
#: An AMS 3H dries 45-85 °C in its drying zone (BS70 ``AMSDryControl.cpp:1818-1856``,
#: BS62 ``DevDryer.cpp:26-31``).
ZMULTI_A_DRY_TEMP_RANGE = (45, 85)


def dryable_zone(unit: Mapping) -> tuple[int, list[int], Mapping] | None:
    """``(zone_id, slots, zone)`` of a rack AMS's first zone that can dry — exactly two slots (``DevAmsZone::SupportDrying``).

    The zone comes from each report's ``zone_info``; no slot numbers are
    assumed (upstream saw slots 5 and 7).
    """
    for index, zone in enumerate(unit.get("zone_info") or []):
        if not isinstance(zone, Mapping):
            continue
        slots: list[int] = []
        for raw in zone.get("zone_slots") or []:
            slot = as_int(raw)
            if slot is not None and slot >= 0 and slot not in slots:
                slots.append(slot)
        if len(slots) != 2:
            continue
        zone_id = as_int(zone.get("zone_id"))
        return (zone_id if zone_id is not None else index), slots, zone
    return None


def _reason_codes(value: object) -> list[int]:
    if not isinstance(value, list):
        return []
    return [code for code in (as_int(v) for v in value) if code is not None]


def lift_rack_drying(unit: dict, ams_type: AmsType | None, ht_dryer: Mapping | None) -> None:
    """Put a rack AMS's dryer on the unit, so every unit-level drying reader sees it.

    An AMS 3H reports its drying per zone: the first two-slot zone's
    ``dry_time``, phase (``info`` bits 4-7 / 22-25) and ``dry_sf_reason`` become
    the unit's. An AMS 3P dries only through the P3C "ht" module
    (``print.device.ht``, BS62 ``DevHtDryerModule::ParseV1_0``): ``remain_time``
    (minutes), ``state`` bits 2-5 / 7-8 and ``forbid_reason``. The dryer's zone
    id and slots ride along (``dry_zone_id``, ``dry_zone_slots``); a unit that
    cannot dry gets nothing.
    """
    if ams_type == AmsType.ZMULTI_A:
        found = dryable_zone(unit)
        if found is None:
            return
        zone_id, slots, zone = found
        unit["dry_zone_id"] = zone_id
        unit["dry_zone_slots"] = slots
        if "dry_time" in zone and as_int(zone.get("dry_time")) is not None:
            unit["dry_time"] = as_int(zone.get("dry_time"))
        info = parse_mask(zone.get("info"))
        if info is not None:
            unit["dry_status"] = (info >> 4) & 0xF
            unit["dry_sub_status"] = (info >> 22) & 0xF
        if "dry_sf_reason" in zone:
            unit["dry_sf_reason"] = _reason_codes(zone.get("dry_sf_reason"))
        from backend.app.utils.ams_humidity import ams_humidity_percent

        humidity = ams_humidity_percent(zone)
        if humidity is not None:
            unit["dry_zone_humidity"] = humidity
        return
    if ams_type == AmsType.ZMULTI_B and ht_dryer:
        unit["ht_dryer"] = True
        unit["dry_zone_id"] = 0
        unit["dry_zone_slots"] = list(HT_DRYER_SLOTS)
        remain = as_int(ht_dryer.get("remain_time"))
        if remain is not None:
            unit["dry_time"] = remain
        state = as_int(ht_dryer.get("state"))
        if state is not None:
            unit["dry_status"] = (state >> 2) & 0xF
            unit["dry_sub_status"] = (state >> 7) & 0x3
        if "forbid_reason" in ht_dryer:
            unit["dry_sf_reason"] = _reason_codes(ht_dryer.get("forbid_reason"))
        # ``humidity_raw`` is the percentage (BS62 ``humidity_percent``); ``humidity_level`` the 1-5 index.
        humidity = as_int(ht_dryer.get("humidity_raw"))
        if humidity is not None and 0 <= humidity <= 100:
            unit["dry_zone_humidity"] = humidity


def dry_zone_slots(unit: Mapping) -> tuple[int, ...]:
    """The slots a rack AMS's dryer dries, as ``lift_rack_drying`` put them on the unit; empty when not reported."""
    raw = unit.get("dry_zone_slots")
    slots = {as_int(slot) for slot in raw} if isinstance(raw, list) else set()
    return tuple(sorted(slot for slot in slots if slot is not None and slot >= 0))


def drying_fields(ams_type: AmsType | None, unit: Mapping | None, *, start: bool) -> dict:
    """The extra ``ams_filament_drying`` fields of a rack AMS's dryer (BS ``CtrlAmsStartDryingHour`` / ``…Stop…``).

    An AMS 3H's start names its drying zone; its stop names none. The P3C
    module's commands carry ``is_ht: 1``, its start ``zone_id 0``. ``{}`` for
    every other unit.
    """
    if ams_type == AmsType.ZMULTI_A:
        if not start:
            return {}
        zone_id = as_int((unit or {}).get("dry_zone_id"))
        if zone_id is None and unit is not None:
            found = dryable_zone(unit)
            zone_id = found[0] if found else None
        return {"zone_id": zone_id if zone_id is not None else 0}
    if ams_type == AmsType.ZMULTI_B and unit is not None and unit.get("ht_dryer"):
        return {"zone_id": 0, "is_ht": 1} if start else {"is_ht": 1}
    return {}


# --- the slice's demand -----------------------------------------------------


def flow_of_volume_type(volume_type: str | None) -> str | None:
    """The flow class a slice's ``volume_type`` asks for; None when any flow will do (empty, "Hybrid")."""
    name = (volume_type or "").strip()
    if name in _ANY_FLOW_VOLUME_TYPES:
        return None
    return _FLOW_BY_VOLUME_TYPE.get(name, f"unknown:{name}")


def hotend_matches(hotend: RackHotend, diameter: float | None, volume_type: str | None) -> bool:
    """BS's ``Require`` match: the hotend's diameter (±1e-3) and flow are the slice's.

    No diameter asked, or none reported, compares nothing (BS needs both). An
    unknown volume type still mismatches (BS: "an unknown flow still mismatches").
    """
    return hotend_spec_matches(hotend, diameter, flow_of_volume_type(volume_type))


def hotend_spec_matches(hotend: RackHotend, diameter: float | None, flow: str | None) -> bool:
    """``hotend_matches`` with the flow in our vocabulary (``standard``, ``high_flow``, ...); None any flow."""
    if not hotend.exists or not hotend.is_hotend:
        return False
    if diameter and hotend.diameter is not None and abs(float(diameter) - hotend.diameter) >= 1e-3:
        return False
    return flow is None or flow == "hybrid" or flow == hotend.flow
