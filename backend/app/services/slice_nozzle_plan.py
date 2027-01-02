"""The nozzles of a slice, planned once: the printer profile, the printers' nozzles, the flow
per extruder – a direct rack's hotends in its place – and the filament map (G01·П1, vault
``60-specs/g01-p1-dual-nozzle-flow-spec``).

Inside the planner a side is always the SLICER extruder (1, 2 — the profile's order: on an
H2D and an X2D 1 is the left). A printer's nozzles are keyed by the MQTT extruder and reached
through the profile's ``physical_extruder_map`` (index = slicer extruder − 1, value = MQTT
extruder); no MQTT number reaches a map or a flow list untranslated.

Everything here is pure except :func:`read_printer_nozzles`, which reads one printer's
state through ``peek_status`` (never ``get_status`` / ``is_connected``: both may reconnect a
stale client, and a reconnect empties the feed snapshot mid-plan).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import zipfile
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from io import BytesIO
from itertools import product
from typing import TYPE_CHECKING, get_args

from fastapi import HTTPException

from backend.app.core import printer_scope
from backend.app.schemas.slicer import NozzleFlowName
from backend.app.services.filament_routing import color_quality
from backend.app.utils.color_utils import color_match_key, forced_colors_match
from backend.app.utils.direct_rack import _FLOW_BY_VOLUME_TYPE
from backend.app.utils.filament_name_type import filament_type_in_name
from backend.app.utils.filament_types import filament_types_compatible, routing_filament_type
from backend.app.utils.printer_models import is_nozzle_rack_model, known_printer_model, normalize_model_name

if TYPE_CHECKING:
    from backend.app.services.printer_feed_snapshot import FeedSource
    from backend.app.services.slicer_api import SidecarVersion
    from backend.app.utils.mixed_filaments import SlotMap

logger = logging.getLogger(__name__)

#: Bambu Studio's flow classes, in its order (``NozzleVolumeType``). Hybrid is no class to slice for.
FLOW_NAMES: tuple[str, ...] = get_args(NozzleFlowName)
#: OrcaSlicer has no TPU285.
ORCA_FLOW_NAMES = tuple(name for name in FLOW_NAMES if name != "TPU285")
STANDARD = "Standard"
_NAME_BY_FLOW = {flow: name for name, flow in _FLOW_BY_VOLUME_TYPE.items()}
#: Bambu Studio's default ``extruder_type`` (``etDirectDrive``).
_DEFAULT_EXTRUDER_TYPE = "Direct Drive"
_MODEL_FIELDS = ("printer_model", "printer_settings_id", "name", "inherits")

FLOW_LENGTH_REFUSAL = "The nozzle flow list needs one entry per extruder of the printer profile"
FLOW_VARIANT_REFUSAL = "A nozzle flow named in the request has no variant in this printer profile"
FLOW_UNKNOWN_REFUSAL = "A nozzle flow named in the request is unknown to the slicer"
MAP_LENGTH_REFUSAL = "The filament map needs one entry per filament"
MAP_PROFILE_REFUSAL = "A filament side can be picked only for a printer profile with two extruders and no nozzle rack"
SIDECAR_OUTDATED_REFUSAL = "The slicer sidecar is too old for this slice's nozzle plan – rebuild the slicer containers."
SIDECAR_UNAVAILABLE_REFUSAL = "The slicer did not answer its health check, so the nozzle plan could not be sent."


def flow_name(flow_class: str | None) -> str | None:
    """Bambu Studio's name of one of our flow classes (``high_flow`` → ``High Flow``), else None."""
    return _NAME_BY_FLOW.get(flow_class) if flow_class else None


def slicer_flow_names(slicer: str | None) -> tuple[str, ...]:
    """The flow names the slicer that cuts knows (the sidecar refuses any other)."""
    return ORCA_FLOW_NAMES if slicer == "orcaslicer" else FLOW_NAMES


def same_size(a, b) -> bool:
    """One nozzle size however spelled (``"0.40"`` = ``0.4``); anything not a number is no size."""
    if a is None or b is None or isinstance(a, bool) or isinstance(b, bool):
        return False
    try:
        return round(float(a), 2) == round(float(b), 2)
    except (TypeError, ValueError):
        return False


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


# --- the profile (§5) ------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileExtruders:
    """What one resolved printer profile says about its extruders."""

    count: int
    #: MQTT extruder of each slicer extruder.
    physical_map: tuple[int, ...]
    diameters: tuple[float | None, ...]
    #: Per extruder: the flow names the profile has a variant for.
    variants: tuple[frozenset[str], ...]
    #: Per extruder: the default flow, read as Bambu Studio reads it, Standard when unusable.
    defaults: tuple[str, ...]
    #: The slicer extruder (from 1) that is a rack (H2C's stand, a direct rack's only one).
    rack_extruder: int | None
    direct_rack: bool
    model: str | None
    #: Per extruder: the profile named a default it has no variant for, so ``defaults`` holds
    #: Standard in its place.
    default_unusable: tuple[bool, ...] = ()
    #: How many hotends the rack extruder holds; 0 without a rack.
    rack_slots: int = 0


def _list(values: dict, key: str) -> list | None:
    value = values.get(key)
    return value if isinstance(value, list) else None


def _extruder_type(values: dict, index: int) -> str:
    types = _list(values, "extruder_type") or []
    return str(types[index]).strip() if index < len(types) and types[index] else _DEFAULT_EXTRUDER_TYPE


def _variants(values: dict, count: int) -> tuple[frozenset[str], ...]:
    per_extruder = _list(values, "extruder_variant_list")
    flat = [str(v).strip() for v in _list(values, "printer_extruder_variant") or []]
    result = []
    for i in range(count):
        extruder_type = _extruder_type(values, i)
        if per_extruder is not None and i < len(per_extruder):
            listing = {v.strip() for v in str(per_extruder[i]).split(",")}
        else:
            listing = set(flat)
        result.append(frozenset(name for name in FLOW_NAMES if f"{extruder_type} {name}" in listing))
    return tuple(result)


def _slot_counts(values: dict, count: int) -> list[int]:
    raw = _list(values, "extruder_max_nozzle_count") or []
    counts = []
    for i in range(count):
        value = _int(raw[i]) if i < len(raw) else None
        counts.append(max(1, value) if value is not None else 1)
    return counts


def _defaults(
    values: dict, count: int, slots: list[int], variants: tuple[frozenset[str], ...]
) -> tuple[tuple[str, ...], tuple[bool, ...]]:
    """Bambu Studio's ``get_extruder_default_nozzle_volume_type`` (``PrintConfig.cpp`` 1490-1536)
    per extruder; a result that is no flow name, or has no variant there, is Standard – and
    marked as such."""
    given = [str(v).strip() for v in _list(values, "default_nozzle_volume_type") or []]
    total = sum(slots)
    result = []
    unusable = []
    for i in range(count):
        if not given:
            chosen = [STANDARD]
        elif len(given) <= count:
            chosen = [given[min(i, len(given) - 1)]]
        elif len(given) == total:
            offset = sum(slots[:i])
            chosen = given[offset : offset + slots[i]]
        else:
            chosen = [STANDARD]
        name = chosen[0] if all(c == chosen[0] for c in chosen) else "Hybrid"
        usable = name in FLOW_NAMES and name in variants[i]
        result.append(name if usable else STANDARD)
        unusable.append(not usable and name != STANDARD)
    return tuple(result), tuple(unusable)


def _model(values: dict) -> str | None:
    for key in _MODEL_FIELDS:
        raw = values.get(key)
        if isinstance(raw, str):
            model = known_printer_model(raw)
            if model is not None:
                return model
    return None


def profile_extruders(values: dict | None) -> ProfileExtruders | None:
    """Read a resolved printer profile (§5); None when it cannot say how many extruders it has
    and where each one is."""
    if not isinstance(values, dict):
        return None
    diameters = _list(values, "nozzle_diameter")
    if not diameters:
        return None
    count = len(diameters)
    raw_map = _list(values, "physical_extruder_map")
    physical = [_int(v) for v in raw_map] if raw_map is not None else None
    if physical is None or len(physical) != count or any(v is None for v in physical):
        if count > 1:
            return None
        physical = [0]
    variants = _variants(values, count)
    slots = _slot_counts(values, count)
    racks = [i + 1 for i, n in enumerate(slots) if n > 1]
    direct_rack = count == 1 and bool(racks)
    rack_extruder = racks[0] if len(racks) == 1 and (direct_rack or count == 2) else None
    defaults, default_unusable = _defaults(values, count, slots, variants)
    return ProfileExtruders(
        count=count,
        physical_map=tuple(physical),
        diameters=tuple(_float(d) for d in diameters),
        variants=variants,
        defaults=defaults,
        rack_extruder=rack_extruder,
        direct_rack=direct_rack,
        model=_model(values),
        default_unusable=default_unusable,
        rack_slots=slots[rack_extruder - 1] if rack_extruder is not None else 0,
    )


# --- the printers' nozzles (§3) -----------------------------------------------------


def dialog_extruders(values: dict | None) -> dict | None:
    """What the slice dialog offers for a resolved printer profile (§11), by :func:`profile_extruders`:
    each slicer extruder's side (``left`` / ``right`` by its MQTT extruder, ``single``, or ``rack``), its
    flow classes in :data:`FLOW_NAMES` order and its default, and whether one is a rack — a direct rack
    too. None when the reader cannot read the profile."""
    profile = profile_extruders(values)
    if profile is None:
        return None
    sides = []
    for index in range(profile.count):
        extruder = index + 1
        if profile.rack_extruder == extruder:
            side = "rack"
        elif profile.count == 1:
            side = "single"
        else:
            side = "left" if profile.physical_map[index] == 1 else "right"
        sides.append(
            {
                "extruder": extruder,
                "side": side,
                "classes": [name for name in FLOW_NAMES if name in profile.variants[index]],
                "default": profile.defaults[index] if index < len(profile.defaults) else None,
            }
        )
    return {
        "count": profile.count,
        "sides": sides,
        "rack": profile.rack_extruder is not None,
        "direct_rack": profile.direct_rack,
    }


@dataclass(frozen=True)
class Hotend:
    diameter: float | None
    #: Our flow class (``high_flow``), None when unread.
    flow: str | None


@dataclass(frozen=True)
class PrinterNozzles:
    printer_id: int
    #: The hotend on each MQTT extruder.
    heads: dict[int, Hotend]
    #: A rack's hotends: an H2C's docks and mounted carriage, a direct rack's existing hotends.
    rack: tuple[Hotend, ...]
    sources: tuple
    #: A direct rack position by position, None where no hotend stands; empty on any other printer.
    positions: tuple[Hotend | None, ...] = ()


def _h2c_rack(state) -> tuple[Hotend, ...]:
    from backend.app.services.bambu_mqtt import _parse_nozzle_type
    from backend.app.services.printer_feed_snapshot import _hotend_states_empty

    hotends = []
    for entry in getattr(state, "nozzle_rack", None) or []:
        if not isinstance(entry, dict):
            continue
        nid = _int(entry.get("id"))
        if nid is None or not (nid >= 16 or (nid == 0 and not _hotend_states_empty(entry))):
            continue
        hotends.append(Hotend(_float(entry.get("diameter")), _parse_nozzle_type(entry.get("type"))[1] or None))
    return tuple(hotends)


def read_printer_nozzles(printer_manager, printer_id: int) -> PrinterNozzles | None:
    """One printer's nozzles, from one ``peek_status`` and one feed snapshot; None without a client."""
    state, _received_at, _stale = printer_manager.peek_status(printer_id)
    if state is None:
        return None
    snapshot = printer_manager.get_feed_snapshot(printer_id)
    diameters = dict(getattr(snapshot, "nozzle_diameters", None) or {})
    nozzles = list(getattr(state, "nozzles", None) or [])
    heads = {}
    for mqtt in set(diameters) | set(range(len(nozzles))):
        sizes = diameters.get(mqtt) or ()
        flow = getattr(nozzles[mqtt], "nozzle_flow", "") if mqtt < len(nozzles) else ""
        heads[mqtt] = Hotend(sizes[0] if len(sizes) == 1 else None, flow or None)
    layout = getattr(snapshot, "layout", None)
    positions: tuple[Hotend | None, ...] = ()
    if getattr(layout, "direct_rack", False):
        positions = tuple(
            Hotend(h.diameter, h.flow or None) if h.exists and h.is_hotend else None
            for h in getattr(getattr(snapshot, "rack", None), "hotends", ())
        )
        rack = tuple(h for h in positions if h is not None)
    elif is_nozzle_rack_model(getattr(snapshot, "model", None)):
        rack = _h2c_rack(state)
    else:
        rack = ()
    return PrinterNozzles(printer_id, heads, rack, tuple(getattr(snapshot, "sources", ()) or ()), positions)


# --- fit (§6) ---------------------------------------------------------------------------


def _class_on(profile: ProfileExtruders, printer: PrinterNozzles, extruder: int, *, sized: bool) -> str | None:
    """The flow name the printer has on a slicer extruder, None when it does not say one.

    A rack: one class shared by every hotend of the profile's size (none of that size, an
    unread class among them, or two classes — None). A head: its class, and with ``sized``
    only at the profile's size."""
    want = profile.diameters[extruder - 1]
    if extruder == profile.rack_extruder:
        fitting = [h for h in printer.rack if same_size(h.diameter, want)]
        names = {flow_name(h.flow) for h in fitting}
        return names.pop() if len(names) == 1 and None not in names else None
    head = printer.heads.get(profile.physical_map[extruder - 1])
    if head is None or (sized and not same_size(head.diameter, want)):
        return None
    return flow_name(head.flow)


def printer_fits(profile: ProfileExtruders, printer: PrinterNozzles, extruders: Iterable[int]) -> dict[int, str] | None:
    """The flow name on each of ``extruders`` (slicer numbers), or None when one of them has no
    read class at the profile's diameter (§6)."""
    found = {}
    for extruder in extruders:
        name = _class_on(profile, printer, extruder, sized=True)
        if name is None:
            return None
        found[extruder] = name
    return found


# --- the flow (§6) ------------------------------------------------------------------------


@dataclass(frozen=True)
class FlowDecision:
    #: One flow name per slicer extruder, None = send nothing.
    names: tuple[str, ...] | None
    #: A person named at least one class (blocks the file-settings retry, §9).
    explicit: bool
    log: tuple[str, ...]
    #: Per extruder: where its class came from — ``person``, ``printer`` (with the printer's
    #: id), ``project``, ``profile``, ``standard`` (no usable variant; with the printer's id when
    #: its class has none), ``unread`` (the printer's id: it did not say) or ``outdated`` (the
    #: sidecar knows only Standard and High Flow); empty when nothing is sent.
    sources: tuple[tuple[str, int | None], ...] = ()


Placed = tuple[str, tuple[str, int | None]]


def _side(profile: ProfileExtruders | None, extruder: int) -> str:
    if profile is None or profile.count == 1:
        return f"extruder {extruder}"
    mqtt = profile.physical_map[extruder - 1]
    return "left" if mqtt == 1 else "right" if mqtt == 0 else f"extruder {extruder}"


def _usable(profile: ProfileExtruders, extruder: int, name: str | None) -> bool:
    return name in FLOW_NAMES and name in profile.variants[extruder - 1]


def _from_printer(
    profile: ProfileExtruders, printer: PrinterNozzles, fit: dict[int, str], extruder: int, log: list[str]
) -> Placed:
    """The class one extruder takes from the chosen printer: a used one its fitting class, an
    unused one whatever its nozzle says (upstream ``d82d5dda7``); Standard without a variant,
    or when the printer did not say."""
    name = fit.get(extruder) or _class_on(profile, printer, extruder, sized=False)
    if name is None:
        return STANDARD, ("unread", printer.printer_id)
    if not _usable(profile, extruder, name):
        log.append(
            f"printer {printer.printer_id} has {name} on the {_side(profile, extruder)}; the profile has no such "
            f"variant there, sliced as {STANDARD}"
        )
        return STANDARD, ("standard", printer.printer_id)
    return name, ("printer", printer.printer_id)


def _without_printer(
    profile: ProfileExtruders, extruder: int, project_flow: tuple[str, ...] | None, log: list[str]
) -> Placed:
    """What the CLI takes with no list: the source project's entry when it has one per extruder,
    else the profile's default — Standard when unusable, never the next source."""
    if project_flow is not None and len(project_flow) >= profile.count:
        name = project_flow[extruder - 1]
        if _usable(profile, extruder, name):
            return name, ("project", None)
        log.append(f"the project's flow {name!r} on the {_side(profile, extruder)} is unusable, sliced as {STANDARD}")
        return STANDARD, ("standard", None)
    if profile.default_unusable and profile.default_unusable[extruder - 1]:
        return STANDARD, ("standard", None)
    return profile.defaults[extruder - 1], ("profile", None)


def _first_fitting(
    profile: ProfileExtruders, printers: Sequence[PrinterNozzles], extruders: Iterable[int]
) -> tuple[PrinterNozzles, dict[int, str]] | None:
    wanted = sorted(extruders)
    for printer in printers:
        fit = printer_fits(profile, printer, wanted)
        if fit is not None:
            return printer, fit
    return None


def _decision(placed: list[Placed], explicit: bool, log: list[str]) -> FlowDecision:
    return FlowDecision(tuple(n for n, _ in placed), explicit, tuple(log), tuple(s for _, s in placed))


def plan_flow(
    profile: ProfileExtruders | None,
    requested: list[str | None] | None,
    printers: list[PrinterNozzles],
    used: frozenset[int],
    *,
    slicer: str,
    project_flow: tuple[str, ...] | None,
) -> FlowDecision:
    """The flow per slicer extruder for one slice (§6, the older sidecar aside)."""
    log: list[str] = []
    if requested is not None and all(entry is None for entry in requested):
        requested = None
    known = slicer_flow_names(slicer)
    if requested is not None and any(entry is not None and entry not in known for entry in requested):
        raise HTTPException(422, FLOW_UNKNOWN_REFUSAL)

    if profile is None:
        if requested is None:
            log.append("the printer profile is not resolved: the flow is not planned")
            return FlowDecision(None, False, tuple(log))
        placed = [(entry, ("person", None)) if entry else (STANDARD, ("standard", None)) for entry in requested]
        return _decision(placed, True, log)

    extruders = range(1, profile.count + 1)
    if requested is not None:
        if len(requested) != profile.count:
            raise HTTPException(422, FLOW_LENGTH_REFUSAL)
        if any(
            entry is not None and not _usable(profile, i, entry) for i, entry in zip(extruders, requested, strict=True)
        ):
            raise HTTPException(422, FLOW_VARIANT_REFUSAL)
        unnamed = [i for i, entry in zip(extruders, requested, strict=True) if entry is None]
        chosen = _first_fitting(profile, printers, [i for i in unnamed if i in used])
        placed: list[Placed] = []
        for i, entry in zip(extruders, requested, strict=True):
            if entry is not None:
                placed.append((entry, ("person", None)))
            elif chosen is not None:
                placed.append(_from_printer(profile, chosen[0], chosen[1], i, log))
            else:
                placed.append(_without_printer(profile, i, project_flow, log))
        if chosen is not None and unnamed:
            log.append(f"unnamed extruders planned from printer {chosen[0].printer_id}")
        return _decision(placed, True, log)

    used_here = [i for i in extruders if i in used]
    if not used_here:
        log.append("the slice uses no extruder of the profile: the flow is not planned")
        return FlowDecision(None, False, tuple(log))
    chosen = _first_fitting(profile, printers, used_here)
    if chosen is None:
        log.append("no printer reads a flow at the profile's diameter on every used extruder: the flow is not sent")
        return FlowDecision(None, False, tuple(log))
    printer, fit = chosen
    placed = [_from_printer(profile, printer, fit, i, log) for i in extruders]
    log.append(f"flow planned from printer {printer.printer_id}: {', '.join(n for n, _ in placed)}")
    return _decision(placed, False, log)


# --- a direct rack's hotends (G01·C01, upstream #3987) ---------------------------------------


@dataclass(frozen=True)
class SpoolFilament:
    """One filament of the slice as a spool is matched against it."""

    #: The material as routing types a slot (``routing_filament_type``), None when unread.
    material: str | None
    #: ``color_match_key`` of the slot's colour after the request's and the 3MF's colours.
    colour_key: str
    #: The filament id of its profile, as routing asks a tray's (``tray_info_idx``); None when unread.
    variant: str | None = None


@dataclass(frozen=True)
class HotendRack:
    """The hotends of one H3C or P3C as the slicer takes them: one entry per rack position."""

    printer_id: int
    #: Bambu Studio's flow name of each hotend.
    volume_types: tuple[str, ...]
    #: Its diameter in mm.
    diameters: tuple[str, ...]
    #: The hotend each filament is cut for, from 1; None leaves that to the slicer.
    filaments: tuple[int, ...] | None = None
    #: The filaments, from 1, on the hotend their own spool feeds.
    by_spool: frozenset[int] = frozenset()


def _rack_report(profile: ProfileExtruders, printer: PrinterNozzles) -> HotendRack | None:
    """The printer's rack for a slice of ``profile``; None when no hotend on it can be sliced for.

    A position with nothing to slice for – no hotend, one the printer has not read, a flow the
    profile has no variant for – keeps its place as a hotend of another size: the slicer leaves
    those out, and the hotends after it keep their numbers (measured on the 02.09.02.65 CLI)."""
    want = profile.diameters[0]
    elsewhere = "0.4" if same_size(want, 0.2) else "0.2"
    volume_types, diameters, fits = [], [], False
    for hotend in printer.positions:
        name = flow_name(hotend.flow) if hotend is not None else None
        if hotend is None or hotend.diameter is None or not _usable(profile, 1, name):
            volume_types.append(STANDARD)
            diameters.append(elsewhere)
            continue
        volume_types.append(name)
        diameters.append(f"{hotend.diameter:g}")
        fits = fits or same_size(hotend.diameter, want)
    return HotendRack(printer.printer_id, tuple(volume_types), tuple(diameters)) if fits else None


def _is_its_colour(filament: SpoolFilament, colour: str | None) -> bool:
    """Whether a spool's colour is the filament's: the same, or one no eye tells from it, as a
    forced colour match has it (``forced_colors_match``, #3763) – but a clear spool is not a black one."""
    wanted, seen = filament.colour_key, color_match_key(colour)
    return bool(wanted) and (wanted == seen or (wanted[6:] == seen[6:] and forced_colors_match(wanted, seen)))


def _spool_rank(filament: SpoolFilament, source: FeedSource) -> tuple:
    """How a spool of its material suits a filament, the best first, as the router ranks the trays:
    its own colour, a tray the printer feeds by itself, its own profile (another one is refused
    where the job's owner asks for that), then the nearest colour."""
    own = _is_its_colour(filament, source.rule_color)
    other_profile = bool(filament.variant and source.rule_variant and source.rule_variant != filament.variant)
    distance = -color_quality(filament.colour_key, source.rule_color)
    return not own, source.feed_block is not None, own and other_profile, distance, other_profile


#: The rank of a filament with no spool of its material: as one of another colour that waits for a hand.
_NO_SPOOL = (True, True, False, 0, False)


@dataclass(frozen=True)
class _RackView:
    """One printer's rack as the filaments of a slice see it."""

    rack: HotendRack
    #: The hotends of the profile's size, positions from 1, by their flow.
    hotends: dict[str, list[int]]
    #: Per filament, by the flow of the hotend they feed: the spools of its material that suit it
    #: best – how well (``_spool_rank``) and the hotends they feed.
    spools: tuple[dict[str, tuple[tuple, set[int]]], ...]
    #: What ``suits`` has worked out, per filament and flows.
    asked: dict[tuple[int, frozenset[str]], tuple[int, ...]] = field(default_factory=dict, compare=False)

    def best(self, slot: int, flows: frozenset[str]) -> tuple[tuple | None, tuple[int, ...]]:
        """How well the spool suits filament ``slot`` that suits it best on a hotend of ``flows``,
        and the hotends such spools feed; (None, ()) with no spool of its material there."""
        offers = [offer for flow, offer in self.spools[slot - 1].items() if flow in flows]
        best = min((rank for rank, _positions in offers), default=None)
        return best, tuple(sorted(p for rank, positions in offers if rank == best for p in positions))

    def suits(self, slots: Iterable[int], flows: Sequence[frozenset[str]]) -> tuple[int, ...]:
        """How this printer suits the filaments ``slots`` cut for ``flows``, the best first: a hotend
        for the most of them, a spool for the most, the most of their own colours, the nearest
        colours for the rest, their own profiles. Without a hotend or a spool of the material – one of
        another colour that waits for a hand is none – it prints nothing of the plate, whatever else
        it holds."""
        return tuple(map(sum, zip(*(self._suits_one(slot, flows[slot - 1]) for slot in slots), strict=True)))

    def _suits_one(self, slot: int, flows: frozenset[str]) -> tuple[int, ...]:
        if (known := self.asked.get((slot, flows))) is None:
            other, by_hand, profile, distance, any_profile = self.best(slot, flows)[0] or _NO_SPOOL
            far, shade = (distance, 0) if other else (0, distance)
            no_hotend = not flows & self.hotends.keys()
            known = (no_hotend, other and by_hand, other, by_hand, far, profile, shade, any_profile)
            self.asked[slot, flows] = known
        return known


def _rack_view(rack: HotendRack, printer: PrinterNozzles, want, filaments: Sequence[SpoolFilament]) -> _RackView:
    flow_at = {
        position: name
        for position, (name, size) in enumerate(zip(rack.volume_types, rack.diameters, strict=True), start=1)
        if same_size(size, want)
    }
    hotends: dict[str, list[int]] = {}
    for position, name in flow_at.items():
        hotends.setdefault(name, []).append(position)
    spools = []
    for filament in filaments:
        best: dict[str, tuple[tuple, set[int]]] = {}
        for source in printer.sources if filament.material is not None else ():
            position = source.rack_addr + 1 if source.rack_addr is not None else None
            if position not in flow_at or not filament_types_compatible(source.material, filament.material):
                continue
            rank, flow = _spool_rank(filament, source), flow_at[position]
            if flow not in best or rank < best[flow][0]:
                best[flow] = (rank, set())
            if rank == best[flow][0]:
                best[flow][1].add(position)
        spools.append(best)
    return _RackView(rack, hotends, tuple(spools))


#: How many times one group of shared filaments asks a printer about a plate, at most.
_MOST_ASKED = 20_000


def _flows_to_cut(
    views: Sequence[_RackView], plates: Iterable[set[int]], flows: Sequence[frozenset[str]]
) -> tuple[tuple[int, ...], list[frozenset[str]]]:
    """The flows each filament is cut for, out of ``flows``, and how well the plates are then served.

    A plate is a job of its own and prints on the printer that suits it best, so its filaments are
    cut for the hotends their spools feed there. A filament several plates print is cut once, so the
    flows of those are chosen first, together and for all their plates: the fewest plates wait, the
    most have all their own colours, then as ``_RackView.suits`` says. Decided plate by plate or one
    filament after the other, a plate waited on every printer though one cut served them all. Only a
    slice too large for that (``_MOST_ASKED``) takes them in groups."""
    flows, plates = list(flows), [tuple(sorted(plate)) for plate in plates if plate]
    known: dict[tuple, tuple] = {}

    def served(plates: Iterable[tuple[int, ...]], flows: Sequence[frozenset[str]]) -> tuple[int, ...]:
        ranks = []
        for slots in plates:
            key = slots, tuple(flows[slot - 1] for slot in slots)
            if key not in known:
                rank = min(view.suits(slots, flows) for view in views)
                known[key] = (any(rank[:2]), any(rank[:3]), *rank)
            ranks.append(known[key])
        return tuple(map(sum, zip(*ranks, strict=True)))

    hotends = Counter(flow for view in views for flow, positions in view.hotends.items() for _ in positions)
    printing = Counter(slot for slots in plates for slot in slots)
    shared = [slot for slot, count in sorted(printing.items()) if count > 1 and flows[slot - 1]]
    while shared:
        group, cuts = [], len(views) * len(plates)
        while shared and (not group or cuts * len(flows[shared[0] - 1]) <= _MOST_ASKED):
            cuts *= len(flows[shared[0] - 1])
            group.append(shared.pop(0))
        theirs = [slots for slots in plates if not set(group).isdisjoint(slots)]

        def with_cut(cut: Sequence[str], group=group, flows=flows) -> list[frozenset[str]]:
            flows = list(flows)
            for slot, flow in zip(group, cut, strict=True):
                flows[slot - 1] = frozenset({flow})
            return flows

        def cost(cut: Sequence[str], theirs=theirs, with_cut=with_cut) -> tuple:
            return served(theirs, with_cut(cut)), -sum(hotends[flow] for flow in cut), -cut.count(STANDARD), cut

        flows = with_cut(min(product(*(sorted(flows[slot - 1]) for slot in group)), key=cost))
    result = served(plates, flows)
    for slots in plates:
        view = min(views, key=lambda view, slots=slots: view.suits(slots, flows))
        for slot in slots:
            positions = view.best(slot, flows[slot - 1])[1]
            fed = {flow for flow, at in view.hotends.items() if not set(at).isdisjoint(positions)}
            flows[slot - 1] = flows[slot - 1] & frozenset(fed or view.hotends) or flows[slot - 1]
    return result, flows


def _place_filaments(
    view: _RackView, flows: Sequence[frozenset[str]], plates: Sequence[set[int]], first: int
) -> tuple[tuple[int, ...], frozenset[int]]:
    """A hotend per filament, from 1, and the filaments on the hotend their own spool feeds. A direct
    rack prints a filament from the hotend its tray feeds, so that is the one to cut it for.

    A filament with no spool there takes a hotend of a flow it is cut for (``_flows_to_cut``), the
    one its material's nearest colour feeds, else of the flow most hotends are – a hotend of its own
    where the plates allow it: two on one are purged between.

    The filaments no plate is known to print come last, beside all of them (a slice of every plate
    does not know its support filament); one with no hotend takes ``first``: the slicer refuses a
    list with a gap."""
    placed: dict[int, int] = {}
    printed = set().union(*plates) if plates else set()
    fit, spool, near = {}, {}, {}
    for slot, wanted in enumerate(flows, start=1):
        fit[slot] = sorted(p for flow, positions in view.hotends.items() if flow in wanted for p in positions)
        rank, near[slot] = view.best(slot, wanted)
        spool[slot] = near[slot] if rank is not None and not rank[0] else ()

    def order(slot: int) -> tuple:
        return slot not in printed, not spool[slot], len(spool[slot] or fit[slot]), slot

    for slot in sorted((slot for slot in fit if fit[slot]), key=order):
        beside = (set().union(*(plate for plate in plates if slot in plate)) or printed) - {slot}

        def rank_of(position: int, slot=slot, beside=beside) -> tuple:
            name = view.rack.volume_types[position - 1]
            return (
                sum(placed.get(other) == position for other in beside),
                position not in near[slot],
                -len(view.hotends[name]),
                name != STANDARD,
                position,
            )

        placed[slot] = min(spool[slot] or fit[slot], key=rank_of)
    return tuple(placed.get(slot, first) for slot in fit), frozenset(slot for slot in fit if spool[slot])


def plan_rack(
    profile: ProfileExtruders | None,
    printers: Sequence[PrinterNozzles],
    filaments: Sequence[SpoolFilament],
    needs: Sequence[frozenset[str]],
    plates: Sequence[set[int]],
    *,
    slicer: str,
    log: list[str],
) -> HotendRack | None:
    """The rack one slice is told about and the hotend each filament is cut for; None for any
    printer without a direct rack.

    One rack goes out for all the plates: the one with whose flows the plates are served best
    (``_flows_to_cut``), then the one that suits all the filaments best itself, then the first read.
    ``needs``: per filament the flows its profile has settings for, empty when not known. The
    slicer slices a filament whose hotend is not there for Standard and says nothing, so a farm
    with the TPU285 hotend on one H3C gets that H3C's rack for a TPU 2.85 mm slice; when no rack
    has it, the hotends are left to the slicer. ``plates``: the filaments each plate prints."""
    if profile is None or not profile.direct_rack or slicer == "orcaslicer":
        return None
    want = profile.diameters[0]
    printed = sorted(set().union(*plates)) if plates else []
    views = []
    for printer in printers:
        if not printer.positions:
            log.append(f"printer {printer.printer_id} has not reported its rack")
            continue
        if len(printer.positions) != profile.rack_slots:
            log.append(
                f"printer {printer.printer_id} reports {len(printer.positions)} rack positions, the profile has "
                f"{profile.rack_slots}: its rack is not sent"
            )
            continue
        if (rack := _rack_report(profile, printer)) is None:
            log.append(f"printer {printer.printer_id} has no hotend of the profile's size on its rack")
            continue
        views.append(_rack_view(rack, printer, want, filaments))
    if not views:
        return None
    # What a rack lets the plates be cut for is its set of flows, whichever printer has it.
    cuts = {}
    for view in views:
        offered = frozenset(view.hotends)
        if offered not in cuts:
            cuts[offered] = _flows_to_cut(views, plates, [frozenset(need or offered) & offered for need in needs])

    def rack_rank(view: _RackView) -> tuple:
        served, flows = cuts[frozenset(view.hotends)]
        return served, view.suits(printed, flows)

    view = min(views, key=rack_rank)
    flows, rack = cuts[frozenset(view.hotends)][1], view.rack
    log.append(f"the rack of printer {rack.printer_id}: {', '.join(rack.volume_types)}")
    missing = [slot for slot in printed if not flows[slot - 1]]
    for slot in missing:
        log.append(f"the rack has no hotend filament {slot} needs ({', '.join(sorted(needs[slot - 1]))})")
    if missing:
        return rack
    for slot in set(range(1, len(filaments) + 1)) - set(printed):
        holders = [v for v in (view, *views) if v.best(slot, flows[slot - 1])[0] is not None]
        flows = _flows_to_cut(holders[:1] or [view], [{slot}], flows)[1]
    placed, by_spool = _place_filaments(view, flows, plates, min(p for ps in view.hotends.values() for p in ps))
    for slot in printed:
        position = placed[slot - 1]
        holder = next((v for v in (view, *views) if v.best(slot, flows[slot - 1])[0] is not None), None)
        near = (
            f"for a spool of its material on printer {holder.rack.printer_id}"
            if holder
            else "no spool of its material on a hotend of that flow and size"
        )
        why = "its spool's" if slot in by_spool else near
        log.append(f"filament {slot}: hotend {position}, {rack.volume_types[position - 1]} ({why})")
    return replace(rack, filaments=placed, by_spool=by_spool)


# --- the filament map (§8, §9) -------------------------------------------------------------


@dataclass(frozen=True)
class MapDecision:
    #: The map sent (slicer extruder per filament), None = nothing sent.
    sent: tuple[int, ...] | None
    #: Which steps decided a side: person, plate, size, spool.
    steps: frozenset[str]
    #: The sides (slicer extruders) a printer has at another nozzle size.
    closed: frozenset[int]
    #: What step 5 would send had step 4 decided nothing (§9.1); None = nothing.
    retry: tuple[int, ...] | None
    #: A refused slice may be retried with ``retry``.
    retry_allowed: bool
    #: A failed slice may be retried with the file's own settings (no side of a person or size lost).
    embedded_retry_allowed: bool
    log: tuple[str, ...]
    #: Per filament: the step that placed it (``person`` / ``plate`` / ``size`` / ``spool``), None when none did.
    reasons: tuple[str | None, ...] = ()
    #: A plate's own manual map is in play (§8 step 2; plate 0: any manual plate).
    own_plate_map: bool = False


def _plain_dual(profile: ProfileExtruders | None) -> bool:
    return profile is not None and profile.count == 2 and profile.rack_extruder is None


def _rack_dual(profile: ProfileExtruders | None) -> bool:
    """An H2C: the fixed hotend on the left, the rack on the right."""
    return profile is not None and profile.count == 2 and profile.rack_extruder is not None


def _closed_sides(profile: ProfileExtruders, printers: Sequence[PrinterNozzles]) -> frozenset[int]:
    """A side any printer has a nozzle on of a read diameter other than the profile's."""
    closed = set()
    for extruder in (1, 2):
        want = profile.diameters[extruder - 1]
        for printer in printers:
            head = printer.heads.get(profile.physical_map[extruder - 1])
            if head is not None and head.diameter is not None and not same_size(head.diameter, want):
                closed.add(extruder)
    return frozenset(closed)


def _manual_base(
    manual: dict[int, list[int]], plate: int, used: dict[int, set[int] | None], count: int, pinnable: int
) -> tuple[list[int | None], list[bool], bool]:
    """Per slot: the manual entry (None = none) and whether step 2 pins it; and whether a plate's
    own map is in play. Plate 0: the manual plates printing the slot, when they agree (§9); plates
    that disagree leave None, which the map sends as 1, as it does a slot no manual plate prints.
    Only the first ``pinnable`` slots – the file's own – are read from a plate's map."""
    base: list[int | None] = [None] * count
    pinned = [False] * count
    if plate:
        own = manual.get(plate)
        if own is None:
            return base, pinned, False
        for i in range(pinnable):
            if i < len(own) and own[i] in (1, 2):
                base[i], pinned[i] = own[i], True
        return base, pinned, True
    if not manual:
        return base, pinned, False
    for i in range(pinnable):
        entries = {
            own[i]
            for plate_id, own in manual.items()
            if i < len(own) and own[i] in (1, 2) and (used.get(plate_id) is None or (i + 1) in used[plate_id])
        }
        if len(entries) == 1:
            base[i], pinned[i] = entries.pop(), True
    return base, pinned, True


def _spool_sides(
    profile: ProfileExtruders, filament: SpoolFilament, printers: Sequence[PrinterNozzles]
) -> set[int] | None:
    """The sides the matching spools sit on, on every printer; None when a matching spool names no nozzle."""
    side_of = {mqtt: extruder for extruder, mqtt in enumerate(profile.physical_map, start=1)}
    matching = [
        source
        for printer in printers
        for source in printer.sources
        if filament_types_compatible(source.material, filament.material) and _is_its_colour(filament, source.rule_color)
    ]
    # The very same colour first, on whichever printer: the router ranks the printers by it too.
    same = [source for source in matching if color_match_key(source.rule_color) == filament.colour_key]
    sides: set[int] = set()
    for source in same or matching:
        if not source.nozzles:
            return None
        sides.update(side_of.get(n, -1) for n in source.nozzles)
    return sides


def _of_another_size(profile: ProfileExtruders, printer: PrinterNozzles, extruder: int) -> bool:
    """Whether everything on a side of an H2C is read and of another size than the profile's."""
    if extruder == profile.rack_extruder:
        hotends = list(printer.rack)
    else:
        head = printer.heads.get(profile.physical_map[extruder - 1])
        hotends = [head] if head is not None else []
    sizes = [h.diameter for h in hotends]
    want = profile.diameters[extruder - 1]
    return bool(sizes) and all(size is not None and not same_size(size, want) for size in sizes)


def _one_filament_side(
    profile: ProfileExtruders,
    filaments: list[SpoolFilament],
    manual: dict[int, list[int]],
    plate: int,
    used: dict[int, set[int] | None],
    printers: Sequence[PrinterNozzles],
) -> tuple[int, int] | None:
    """(slot, side) of the only filament an H2C slice prints, when its spools sit on one side on
    every printer (upstream #4074); None leaves the slicer's own choice, the left hotend.

    One filament takes one rack hotend, which the dispatch names; several would need a hotend
    each, which the print command cannot say, so they are not placed. A plate with a filament
    map of its own keeps it."""
    if manual if plate == 0 else plate in manual:
        return None
    every = set(range(1, len(filaments) + 1))
    plates = [used.get(plate)] if plate else list(used.values()) or [None]
    printed = set().union(*(every if slots is None else slots & every for slots in plates))
    if len(printed) != 1:
        return None
    slot = next(iter(printed))
    filament = filaments[slot - 1]
    if filament.material is None or not filament.colour_key:
        return None
    sides = _spool_sides(profile, filament, printers)
    if sides is None or len(sides) != 1:
        return None
    side = next(iter(sides))
    if side not in (1, 2) or any(_of_another_size(profile, printer, side) for printer in printers):
        return None
    return slot, side


def plan_filament_map(
    profile: ProfileExtruders | None,
    filaments: list[SpoolFilament],
    requested: list[int] | None,
    manual: dict[int, list[int]],
    plate: int,
    used: dict[int, set[int] | None],
    printers: list[PrinterNozzles],
    file_slots: int | None = None,
) -> MapDecision:
    """The filament map of one slice (§8; plate 0 as §9). ``used``: plate → its printed slots
    (None = every slot); plate 0 reads every plate's, for the manual maps' agreement.

    ``file_slots``: the file's own physical slots (G01·Н §13). A slot past them was added in the
    Slice dialog: a plate map's entry for it is there only for the length the CLI reads, never a
    pin, so it is placed as a filament of an automatic plate (person → size → spool → default).
    None: every slot is the file's."""
    count = len(filaments)
    pinnable = count if file_slots is None else max(0, min(count, file_slots))
    picks = list(requested or [])
    if picks and len(picks) != count:
        raise HTTPException(422, MAP_LENGTH_REFUSAL)
    if not _plain_dual(profile):
        if any(pick for pick in picks):
            raise HTTPException(422, MAP_PROFILE_REFUSAL)
        placed = _one_filament_side(profile, filaments, manual, plate, used, printers) if _rack_dual(profile) else None
        if placed is None:
            return MapDecision(None, frozenset(), frozenset(), None, False, True, (), (None,) * count)
        slot, side = placed
        return MapDecision(
            sent=tuple(side if i == slot else 1 for i in range(1, count + 1)),
            steps=frozenset({"spool"}),
            closed=frozenset(),
            retry=None,
            retry_allowed=True,
            embedded_retry_allowed=True,
            log=(f"filament {slot}: {_side(profile, side)} (its spool sits on that side on every printer)",),
            reasons=tuple("spool" if i == slot else None for i in range(1, count + 1)),
        )

    log: list[str] = []
    printed_slots = used.get(plate) if plate else None
    printed = [printed_slots is None or (i + 1) in printed_slots for i in range(count)]
    base, pinned, has_manual = _manual_base(manual, plate, used, count, pinnable)
    closed = _closed_sides(profile, printers)
    decided: list[int | None] = [None] * count
    reasons: list[str | None] = [None] * count

    def place(i: int, side: int, reason: str, why: str) -> None:
        decided[i], reasons[i] = side, reason
        log.append(f"filament {i + 1}: {_side(profile, side)} ({why})")

    for i in range(count):
        if printed[i] and i < len(picks) and picks[i] in (1, 2):
            place(i, picks[i], "person", "picked by the person")
    open_sides = [side for side in (1, 2) if side not in closed]
    for i in range(count):
        if not printed[i] or decided[i] is not None:
            continue
        if len(open_sides) == 1:
            place(i, open_sides[0], "size", "the other side's nozzle is not the profile's size")
        elif pinned[i]:
            place(i, base[i], "plate", "the plate's own map")
    if not closed:
        for i in range(count):
            if not printed[i] or decided[i] is not None or filaments[i].material is None:
                continue
            if not filaments[i].colour_key:
                continue
            sides = _spool_sides(profile, filaments[i], printers)
            if sides is not None and len(sides) == 1:
                side = next(iter(sides))
                if side in (1, 2):
                    place(i, side, "spool", "its spool sits on that side on every printer")

    steps = frozenset(r for r, p in zip(reasons, printed, strict=True) if r is not None and p) | (
        frozenset({"size"}) if closed else frozenset()
    )
    retry = tuple(b or 1 for b in base) if has_manual else None
    decided_any = any(r in ("person", "size", "spool") for r in reasons)
    if has_manual or closed or decided_any:
        sent = tuple(d if d is not None else (b or 1) for d, b in zip(decided, base, strict=True))
    else:
        sent = None
    if closed:
        log.append(f"closed by the nozzle size: {', '.join(_side(profile, s) for s in sorted(closed))}")
    if plate == 0 and sent is not None:
        lost = sorted(
            plate_id
            for plate_id, own in manual.items()
            if any(
                i < len(own) and own[i] != sent[i] and (used.get(plate_id) is None or (i + 1) in used[plate_id])
                for i in range(pinnable)
            )
        )
        auto = sorted(plate_id for plate_id in used if plate_id not in manual)
        if lost or auto:
            log.append(
                f"all plates take the sent map: plates {lost or '-'} lost their own filament map; "
                f"Auto plates {auto or '-'} follow it"
            )
    person_or_size = bool(closed) or "person" in steps
    return MapDecision(
        sent=sent,
        steps=steps,
        closed=closed,
        retry=retry,
        retry_allowed=not person_or_size and retry != sent,
        embedded_retry_allowed=not person_or_size,
        log=tuple(log),
        reasons=tuple(reasons),
        own_plate_map=has_manual,
    )


def used_extruders(decision: MapDecision, profile: ProfileExtruders, printed: set[int]) -> frozenset[int]:
    """The extruders a slice prints with (§6): a sent map's sides of the printed filaments;
    without one, every extruder of the profile."""
    if decision.sent is not None and profile.count == 2:
        return frozenset(decision.sent[s - 1] for s in printed if 1 <= s <= len(decision.sent))
    return frozenset(range(1, profile.count + 1))


# --- the plan of one slice (§4, §5, §6 the older sidecar) ------------------------------------


async def _target_refusal(db, printer_manager, printer_id: int, scope, model: str) -> str:
    from backend.app.models.printer import Printer
    from backend.app.services.slice_loaded_filaments import has_known_state

    row = await db.get(Printer, printer_id)
    if row is None:
        return "no such printer"
    if not row.is_active or row.archived:
        return "not active"
    if not printer_scope.allows(scope, row.id):
        return "outside the printers the slice may read"
    if normalize_model_name(row.model) != model:
        return f"a {row.model}, not a {model}"
    if not has_known_state(printer_manager, row.id):
        return "its state is not known"
    return "not available"


async def printers_for_slice(
    db,
    printer_manager,
    *,
    model: str | None,
    authority,
    target_printer_id: int | None,
    log: list[str] | None = None,
    names: dict[int, str] | None = None,
) -> list[PrinterNozzles]:
    """The printers one slice plans from (§4): the profile's model, within the scope of the
    authority the slice door captured (read now), with a known state, by id — or the archive's
    own printer when it is one of them. A printer whose client left meanwhile is skipped."""
    from backend.app.services.slice_loaded_filaments import known_printers

    log = log if log is not None else []
    if model is None:
        log.append("the printer profile names no known model: no printer is read")
        return []
    scope = await printer_scope.writer_scope(db, authority)
    if scope is not None and not scope:
        log.append("the slice's authority reaches no printer: no printer is read")
        return []
    known = [p for p in await known_printers(db, printer_manager, scope) if normalize_model_name(p.model) == model]
    chosen = known
    if target_printer_id is not None:
        target = next((p for p in known if p.id == target_printer_id), None)
        if target is not None:
            chosen = [target]
        else:
            reason = await _target_refusal(db, printer_manager, target_printer_id, scope, model)
            log.append(f"target printer {target_printer_id} not taken ({reason}): the {model} printers are read by id")
    printers = []
    for printer in chosen:
        nozzles = read_printer_nozzles(printer_manager, printer.id)
        if nozzles is None:
            log.append(f"printer {printer.id} has no client any more: skipped")
            continue
        printers.append(nozzles)
        if names is not None:
            names[printer.id] = printer.name
    if not printers:
        log.append(f"no {model} printer with a known state is read")
    return printers


@dataclass(frozen=True)
class NozzlePlan:
    """What one slice sends: the flow (one for the slice) and the map per plate (0 – one for
    every plate of a slice-all), and the facts the slice dialog's preview shows."""

    flow: tuple[str, ...] | None
    maps: dict[int, MapDecision]
    log: tuple[str, ...]
    flow_sources: tuple[tuple[str, int | None], ...] = ()
    #: A direct rack's hotends, sent in place of the flow.
    rack: HotendRack | None = None
    explicit_flow: bool = False
    #: The names of the printers the plan read, for the preview.
    printer_names: dict[int, str] = field(default_factory=dict)
    profile: ProfileExtruders | None = None
    #: The resolved printer profile's values, for the variant a slot's filament settings go to (G01·Н §12).
    printer_values: dict | None = None

    def map_for(self, plate: int) -> list[int] | None:
        decision = self.maps.get(plate)
        return list(decision.sent) if decision is not None and decision.sent is not None else None

    def retry_map(self, plate: int) -> list[int] | None:
        decision = self.maps.get(plate)
        return list(decision.retry) if decision is not None and decision.retry is not None else None

    def retry_allowed(self, plate: int) -> bool:
        decision = self.maps.get(plate)
        return decision is not None and decision.retry_allowed

    @property
    def embedded_retry_allowed(self) -> bool:
        """A failed slice may be retried with the file's own settings: no side a person picked or
        a nozzle size closed, and no flow a person named, would be lost (§9)."""
        return not self.explicit_flow and all(d.embedded_retry_allowed for d in self.maps.values())


_SUPPORT_WORD = re.compile(r"\bSUPPORT\b", re.IGNORECASE)


def _first(value):
    return value[0] if isinstance(value, list) and value else value


def _project_flow(source_3mf: bytes | None) -> tuple[str, ...] | None:
    """The source project's own ``nozzle_volume_type`` (what the CLI keeps without a list)."""
    if not source_3mf:
        return None
    try:
        with zipfile.ZipFile(BytesIO(source_3mf), "r") as zf:
            data = json.loads(zf.read("Metadata/project_settings.config"))
    except (KeyError, ValueError, zipfile.BadZipFile, OSError):
        return None
    value = data.get("nozzle_volume_type") if isinstance(data, dict) else None
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return tuple(v.strip() for v in value)
    return None


def _plate_slots(
    source_3mf: bytes | None, plates: list[int], slot_map: SlotMap | None = None
) -> dict[int, set[int] | None]:
    from backend.app.services.slicer_3mf_convert import count_plates_in_3mf, plate_used_slots

    if not source_3mf:
        return {plate: None for plate in plates if plate}
    wanted = set(plates) - {0}
    if 0 in plates:
        wanted |= set(range(1, count_plates_in_3mf(source_3mf) + 1))
    return {plate: plate_used_slots(source_3mf, plate, slot_map=slot_map) for plate in sorted(wanted)}


async def _spool_filament(service, filament_json: str, colour: str | None) -> SpoolFilament:
    """A filament as spools are matched against it (§8 step 4): its routing material from the
    resolved profile, else from the preset's name (never a support known by name only)."""
    from backend.app.services.slicer_api import SlicerApiUnavailableError

    try:
        data = json.loads(filament_json)
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    colour_key = color_match_key(_first(data.get("filament_colour")) or colour)
    try:
        values = (await service.resolve_profile(filament_json, "filament")).values
    except SlicerApiUnavailableError:
        values = None
    material = None
    variant = _first(values.get("filament_id")) if isinstance(values, dict) else None
    if isinstance(values, dict) and _first(values.get("filament_type")):
        material = routing_filament_type(_first(values.get("filament_type")), variant)
    else:
        name = data.get("name") or data.get("inherits")
        if isinstance(name, str) and not _SUPPORT_WORD.search(name):
            material = filament_type_in_name(name)
    return SpoolFilament(material or None, colour_key, variant or None)


async def _filament_flows(service, filament_json: str, printer_values: dict | None) -> frozenset[str]:
    """The flows a filament's profile has settings for on a direct rack's extruder
    (``filament_extruder_variant``), empty when it does not say."""
    from backend.app.services.slicer_api import SlicerApiUnavailableError

    try:
        values = (await service.resolve_profile(filament_json, "filament")).values
    except SlicerApiUnavailableError:
        values = None
    listed = values.get("filament_extruder_variant") if isinstance(values, dict) else None
    names = {str(entry).strip() for entry in listed} if isinstance(listed, list) else set()
    extruder_type = _extruder_type(printer_values or {}, 0)
    return frozenset(name for name in FLOW_NAMES if f"{extruder_type} {name}" in names)


def _sidecar_gate(
    version: SidecarVersion | None,
    answered: bool,
    flow: FlowDecision,
    maps: dict[int, MapDecision],
    profile,
    log: list[str],
) -> tuple[FlowDecision, dict[int, MapDecision]]:
    """§6 «Старіший сайдкар»: what an older sidecar, or one that did not answer, can take."""
    from backend.app.services.slicer_api import SIDECAR_ALL_FLOWS_VERSION, SIDECAR_MAP_FLOW_VERSION

    hard_map = any(d.sent is not None and {"person", "size"} & d.steps for d in maps.values())
    own_map = any(d.sent is not None and d.own_plate_map for d in maps.values())

    def dropped(reason: str):
        line = f"{reason}: the planned flow and filament map are not sent"
        logger.warning("Slice nozzle plan: %s", line)
        log.append(line)
        kept_maps = {
            p: replace(d, sent=None, retry=None, retry_allowed=False, reasons=tuple(None for _ in d.reasons))
            for p, d in maps.items()
        }
        return FlowDecision(None, False, flow.log), kept_maps

    if not answered:
        if hard_map or own_map or flow.explicit:
            raise HTTPException(503, SIDECAR_UNAVAILABLE_REFUSAL)
        return dropped("the slicer sidecar did not answer its health check")
    if version is None or version < SIDECAR_MAP_FLOW_VERSION:
        if hard_map or flow.explicit:
            raise HTTPException(409, SIDECAR_OUTDATED_REFUSAL)
        return dropped(f"the slicer sidecar (version {version or 'unknown'}) is too old for the nozzle fields")
    if version < SIDECAR_ALL_FLOWS_VERSION and flow.names is not None:
        names = list(flow.names)
        sources = list(flow.sources)
        for i, name in enumerate(names):
            if name in ("Standard", "High Flow"):
                continue
            if sources and sources[i][0] == "person":
                raise HTTPException(409, SIDECAR_OUTDATED_REFUSAL)
            names[i] = STANDARD
            if sources:
                sources[i] = ("outdated", None)
            log.append(
                f"the slicer sidecar (version {version}) knows Standard and High Flow only: "
                f"{name} on the {_side(profile, i + 1)} sliced as {STANDARD}"
            )
        flow = replace(flow, names=tuple(names), sources=tuple(sources))
    return flow, maps


async def build_plan(
    db,
    *,
    service,
    slicer: str,
    printer_json: str,
    filament_jsons: list[str],
    filament_colours: list[str],
    request,
    source_3mf: bytes | None,
    plates: list[int],
    authority,
    printer_manager,
    target_printer_id: int | None,
    plate_slots: dict[int, set[int] | None] | None = None,
    file_slots: int | None = None,
    slot_map: SlotMap | None = None,
) -> NozzlePlan:
    """Plan one slice's nozzles: the profile resolved once, the printers read once, a map per
    plate in ``plates`` (``[N]``, ``[0]`` or each plate of a per-plate loop) and one flow.

    ``plate_slots``: the slots each plate prints, when the caller knows them with the support
    slots of the settings the slice runs with; else they are read from the file. ``file_slots``:
    the file's own physical slots; the slots past them were added (:func:`plan_filament_map`).
    ``slot_map``: slots added before the file's mixes (G01·Н §13) – ``source_3mf`` is the ORIGINAL,
    and what is read of it (the plates' slots and own maps) is put in the slice's numbering."""
    from backend.app.services.slicer_3mf_convert import plate_manual_maps
    from backend.app.services.slicer_api import SIDECAR_RACK_VERSION, SlicerApiUnavailableError

    log: list[str] = []
    profile = None
    printer_values = None
    try:
        resolved = await service.resolve_profile(printer_json, "machine")
        reason = resolved.reason
        printer_values = resolved.values
        if resolved.values is not None:
            profile = profile_extruders(resolved.values)
            reason = "it names no extruder layout" if profile is None else reason
    except SlicerApiUnavailableError:
        reason = "sidecar_unavailable"
    manual = await asyncio.to_thread(plate_manual_maps, source_3mf, slot_map) if source_3mf else {}
    if profile is None:
        log.append(f"the printer profile is not resolved ({reason}): no printer is read")
        lost = sorted(p for p in manual if p in plates or 0 in plates)
        if lost:
            log.append(f"plates {lost}: the plate's own filament map is not sent (the profile is not resolved)")

    names: dict[int, str] = {}
    printers = (
        await printers_for_slice(
            db,
            printer_manager,
            model=profile.model,
            authority=authority,
            target_printer_id=target_printer_id,
            log=log,
            names=names,
        )
        if profile is not None
        else []
    )
    used = (
        plate_slots if plate_slots is not None else await asyncio.to_thread(_plate_slots, source_3mf, plates, slot_map)
    )
    count = len(filament_jsons)
    every = set(range(1, count + 1))

    def printed(plate: int) -> set[int]:
        slots = used.get(plate) if plate else None
        return every if slots is None else slots & every

    filaments = [SpoolFilament(None, "")] * count
    wanted = set().union(*(printed(p) for p in plates)) if plates else every
    if profile is not None and (profile.count == 2 or profile.direct_rack) and printers:
        for slot in sorted(wanted):
            colour = filament_colours[slot - 1] if slot - 1 < len(filament_colours) else None
            filaments[slot - 1] = await _spool_filament(service, filament_jsons[slot - 1], colour)

    requested_map = request.filament_map
    maps = {
        plate: plan_filament_map(profile, filaments, requested_map, manual, plate, used, printers, file_slots)
        for plate in plates
    }
    for decision in maps.values():
        log.extend(decision.log)
    used_sides = (
        frozenset().union(*(used_extruders(maps[p], profile, printed(p)) for p in plates))
        if profile is not None
        else frozenset()
    )
    project_flow = await asyncio.to_thread(_project_flow, source_3mf)
    flow = plan_flow(
        profile,
        request.nozzle_volume_type,
        printers,
        used_sides,
        slicer=slicer,
        project_flow=project_flow,
    )
    log.extend(flow.log)
    # A flow a person named stands: beside a rack the slicer would take the rack's hotends (measured).
    rack = None
    if profile is not None and profile.direct_rack and printers and not flow.explicit:
        needs = [
            await _filament_flows(service, filament_jsons[slot - 1], printer_values) if slot in wanted else frozenset()
            for slot in range(1, count + 1)
        ]
        printed_sets = [printed(p) for p in (sorted(used) if 0 in plates and used else plates)]
        rack = plan_rack(profile, printers, filaments, needs, printed_sets, slicer=slicer, log=log)
    if flow.names is not None or rack is not None or any(d.sent is not None for d in maps.values()):
        answered, version = await service.health_version()
        flow, maps = _sidecar_gate(version, answered, flow, maps, profile, log)
        if rack is not None and (version is None or version < SIDECAR_RACK_VERSION):
            if answered:
                log.append(f"the slicer sidecar (version {version or 'unknown'}) is too old for the rack's hotends")
            rack = None
        if rack is not None:
            # The rack says it all, the extruder's flow too.
            flow = FlowDecision(None, False, flow.log)
    return NozzlePlan(
        flow=flow.names,
        maps=maps,
        log=tuple(log),
        flow_sources=flow.sources if flow.names is not None else (),
        rack=rack,
        explicit_flow=flow.explicit,
        printer_names=names,
        profile=profile,
        printer_values=printer_values,
    )
