"""The nozzles of a slice, planned once: the printer profile, the printers' nozzles, the flow
per extruder and the filament map (G01·П1, vault ``60-specs/g01-p1-dual-nozzle-flow-spec``).

Inside the planner a side is always the SLICER extruder (1, 2 — the profile's order: on an
H2D and an X2D 1 is the left). A printer's nozzles are keyed by the MQTT extruder and reached
through the profile's ``physical_extruder_map`` (index = slicer extruder − 1, value = MQTT
extruder); no MQTT number reaches a map or a flow list untranslated.

Everything here is pure except :func:`read_printer_nozzles`, which reads one printer's
state through ``peek_status`` (never ``get_status`` / ``is_connected``: both may reconnect a
stale client, and a reconnect empties the feed snapshot mid-plan).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from fastapi import HTTPException

from backend.app.utils.color_utils import color_match_key
from backend.app.utils.direct_rack import _FLOW_BY_VOLUME_TYPE
from backend.app.utils.filament_types import filament_types_compatible
from backend.app.utils.printer_models import is_nozzle_rack_model, known_printer_model

#: Bambu Studio's flow classes, in its order (``NozzleVolumeType``). Hybrid is no class to slice for.
FLOW_NAMES = ("Standard", "High Flow", "TPU High Flow", "TPU285", "E3D High Flow")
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


def _list(values: dict, key: str) -> list | None:
    value = values.get(key)
    return value if isinstance(value, list) else None


def _variants(values: dict, count: int) -> tuple[frozenset[str], ...]:
    types = _list(values, "extruder_type") or []
    per_extruder = _list(values, "extruder_variant_list")
    flat = [str(v).strip() for v in _list(values, "printer_extruder_variant") or []]
    result = []
    for i in range(count):
        extruder_type = str(types[i]).strip() if i < len(types) and types[i] else _DEFAULT_EXTRUDER_TYPE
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


def _defaults(values: dict, count: int, slots: list[int], variants: tuple[frozenset[str], ...]) -> tuple[str, ...]:
    """Bambu Studio's ``get_extruder_default_nozzle_volume_type`` (``PrintConfig.cpp`` 1490-1536)
    per extruder; a result that is no flow name, or has no variant there, is Standard."""
    given = [str(v).strip() for v in _list(values, "default_nozzle_volume_type") or []]
    total = sum(slots)
    result = []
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
        result.append(name if name in FLOW_NAMES and name in variants[i] else STANDARD)
    return tuple(result)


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
    return ProfileExtruders(
        count=count,
        physical_map=tuple(physical),
        diameters=tuple(_float(d) for d in diameters),
        variants=variants,
        defaults=_defaults(values, count, slots, variants),
        rack_extruder=rack_extruder,
        direct_rack=direct_rack,
        model=_model(values),
    )


# --- the printers' nozzles (§3) -----------------------------------------------------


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
    if getattr(layout, "direct_rack", False):
        rack = tuple(
            Hotend(h.diameter, h.flow or None)
            for h in getattr(getattr(snapshot, "rack", None), "hotends", ())
            if h.exists and h.is_hotend
        )
    elif is_nozzle_rack_model(getattr(snapshot, "model", None)):
        rack = _h2c_rack(state)
    else:
        rack = ()
    return PrinterNozzles(printer_id, heads, rack, tuple(getattr(snapshot, "sources", ()) or ()))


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


def _side(profile: ProfileExtruders | None, extruder: int) -> str:
    if profile is None or profile.count == 1:
        return f"extruder {extruder}"
    mqtt = profile.physical_map[extruder - 1]
    return "left" if mqtt == 1 else "right" if mqtt == 0 else f"extruder {extruder}"


def _usable(profile: ProfileExtruders, extruder: int, name: str | None) -> bool:
    return name in FLOW_NAMES and name in profile.variants[extruder - 1]


def _from_printer(
    profile: ProfileExtruders, printer: PrinterNozzles, fit: dict[int, str], extruder: int, log: list[str]
) -> str:
    """The class one extruder takes from the chosen printer: a used one its fitting class, an
    unused one whatever its nozzle says (upstream ``d82d5dda7``); Standard without a variant."""
    name = fit.get(extruder) or _class_on(profile, printer, extruder, sized=False)
    if name is None:
        return STANDARD
    if not _usable(profile, extruder, name):
        log.append(
            f"printer {printer.printer_id} has {name} on the {_side(profile, extruder)}; the profile has no such "
            f"variant there, sliced as {STANDARD}"
        )
        return STANDARD
    return name


def _without_printer(
    profile: ProfileExtruders, extruder: int, project_flow: tuple[str, ...] | None, log: list[str]
) -> str:
    """What the CLI takes with no list: the source project's entry when it has one per extruder,
    else the profile's default — Standard when unusable, never the next source."""
    if project_flow is not None and len(project_flow) >= profile.count:
        name = project_flow[extruder - 1]
        if _usable(profile, extruder, name):
            return name
        log.append(f"the project's flow {name!r} on the {_side(profile, extruder)} is unusable, sliced as {STANDARD}")
        return STANDARD
    return profile.defaults[extruder - 1]


def _first_fitting(
    profile: ProfileExtruders, printers: Sequence[PrinterNozzles], extruders: Iterable[int]
) -> tuple[PrinterNozzles, dict[int, str]] | None:
    wanted = sorted(extruders)
    for printer in printers:
        fit = printer_fits(profile, printer, wanted)
        if fit is not None:
            return printer, fit
    return None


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
        return FlowDecision(tuple(entry or STANDARD for entry in requested), True, tuple(log))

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
        names = []
        for i, entry in zip(extruders, requested, strict=True):
            if entry is not None:
                names.append(entry)
            elif chosen is not None:
                names.append(_from_printer(profile, chosen[0], chosen[1], i, log))
            else:
                names.append(_without_printer(profile, i, project_flow, log))
        if chosen is not None and unnamed:
            log.append(f"unnamed extruders planned from printer {chosen[0].printer_id}")
        return FlowDecision(tuple(names), True, tuple(log))

    used_here = [i for i in extruders if i in used]
    if not used_here:
        log.append("the slice uses no extruder of the profile: the flow is not planned")
        return FlowDecision(None, False, tuple(log))
    chosen = _first_fitting(profile, printers, used_here)
    if chosen is None:
        log.append("no printer reads a flow at the profile's diameter on every used extruder: the flow is not sent")
        return FlowDecision(None, False, tuple(log))
    printer, fit = chosen
    names = tuple(_from_printer(profile, printer, fit, i, log) for i in extruders)
    log.append(f"flow planned from printer {printer.printer_id}: {', '.join(names)}")
    return FlowDecision(names, False, tuple(log))


# --- the filament map (§8, §9) -------------------------------------------------------------


@dataclass(frozen=True)
class SpoolFilament:
    """One filament of the slice as a spool is matched against it."""

    #: The material as routing types a slot (``routing_filament_type``), None when unread.
    material: str | None
    #: ``color_match_key`` of the slot's colour after the request's and the 3MF's colours.
    colour_key: str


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


def _plain_dual(profile: ProfileExtruders | None) -> bool:
    return profile is not None and profile.count == 2 and profile.rack_extruder is None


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
    manual: dict[int, list[int]], plate: int, used: dict[int, set[int] | None], count: int
) -> tuple[list[int | None], list[bool], bool]:
    """Per slot: the manual entry (None = none) and whether step 2 pins it; and whether a plate's
    own map is in play. Plate 0: the manual plates printing the slot, when they agree (§9)."""
    base: list[int | None] = [None] * count
    pinned = [False] * count
    if plate:
        own = manual.get(plate)
        if own is None:
            return base, pinned, False
        for i in range(count):
            if i < len(own) and own[i] in (1, 2):
                base[i], pinned[i] = own[i], True
        return base, pinned, True
    if not manual:
        return base, pinned, False
    for i in range(count):
        entries = {
            own[i]
            for plate_id, own in manual.items()
            if i < len(own) and own[i] in (1, 2) and (used.get(plate_id) is None or (i + 1) in used[plate_id])
        }
        if len(entries) == 1:
            base[i], pinned[i] = entries.pop(), True
        elif entries:
            base[i] = 1
    return base, pinned, True


def _spool_sides(
    profile: ProfileExtruders, filament: SpoolFilament, printers: Sequence[PrinterNozzles]
) -> set[int] | None:
    """The sides the matching spools sit on, on every printer; None when a matching spool names no nozzle."""
    side_of = {mqtt: extruder for extruder, mqtt in enumerate(profile.physical_map, start=1)}
    sides: set[int] = set()
    for printer in printers:
        for source in printer.sources:
            if not filament_types_compatible(source.material, filament.material):
                continue
            if color_match_key(source.rule_color) != filament.colour_key:
                continue
            if not source.nozzles:
                return None
            sides.update(side_of.get(n, -1) for n in source.nozzles)
    return sides


def plan_filament_map(
    profile: ProfileExtruders | None,
    filaments: list[SpoolFilament],
    requested: list[int] | None,
    manual: dict[int, list[int]],
    plate: int,
    used: dict[int, set[int] | None],
    printers: list[PrinterNozzles],
) -> MapDecision:
    """The filament map of one slice (§8; plate 0 as §9). ``used``: plate → its printed slots
    (None = every slot); plate 0 reads every plate's, for the manual maps' agreement."""
    count = len(filaments)
    picks = list(requested or [])
    if picks and len(picks) != count:
        raise HTTPException(422, MAP_LENGTH_REFUSAL)
    if not _plain_dual(profile):
        if any(pick for pick in picks):
            raise HTTPException(422, MAP_PROFILE_REFUSAL)
        return MapDecision(None, frozenset(), frozenset(), None, False, True, (), (None,) * count)

    log: list[str] = []
    printed_slots = used.get(plate) if plate else None
    printed = [printed_slots is None or (i + 1) in printed_slots for i in range(count)]
    base, pinned, has_manual = _manual_base(manual, plate, used, count)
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
                for i in range(count)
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
    )


def used_extruders(decision: MapDecision, profile: ProfileExtruders, printed: set[int]) -> frozenset[int]:
    """The extruders a slice prints with (§6): a sent map's sides of the printed filaments;
    without one, every extruder of the profile."""
    if decision.sent is not None and _plain_dual(profile):
        return frozenset(decision.sent[s - 1] for s in printed if 1 <= s <= len(decision.sent))
    return frozenset(range(1, profile.count + 1))
