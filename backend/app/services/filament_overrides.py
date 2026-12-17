"""A slot's filament settings for one slice: the designer's carried values and the ones a person
typed, written into the slot's filament profile (G01·Н §12, upstream #3878).

The base is the profile picked for the slot, flattened by the sidecar of the slicer that
cuts; the file's values sit on top of it, a typed value wins over both. A filament profile
of a dual-nozzle printer holds one value per variant (``filament_extruder_variant``: H2D PLA
``filament_max_volumetric_speed`` 25 / 40 / 40 for Standard, High Flow and E3D High Flow). A
value goes only into the variants the slot can print with by this slice's nozzle plan
(:func:`variant_indices`), never into all of them as upstream writes it: 22 mm³/s typed
against Standard's 25 would otherwise cut High Flow's 40. Studio edits variant by variant too.

The keys are the slicer's own filament options – any the flattened profile holds – except
the ones the Filament tab only shows (:data:`READ_ONLY_KEYS`) and the ones that name a
program or plugin (``process_overrides.REFUSED_KEYS``: a request naming one is refused at
the door, a file's is dropped here). A key or value that does not fit is dropped with a
warning, as the process overrides are, so the rest still applies.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from backend.app.services.process_overrides import _KEY_RE, REFUSED_KEYS, _normalise_scalar
from backend.app.services.slice_nozzle_plan import FLOW_NAMES, NozzlePlan, profile_extruders

logger = logging.getLogger(__name__)

#: What the Filament tab shows and never changes: the filament's identity and what it is for.
READ_ONLY_KEYS = frozenset(
    {
        "filament_type",
        "filament_vendor",
        "impact_strength_z",
        "inherits",
        "name",
        "from",
        "type",
        "version",
        "include",
        "instantiation",
        "setting_id",
        "base_id",
        "filament_id",
        "filament_settings_id",
        "filament_extruder_variant",
        "filament_self_index",
        "user_id",
        "updated_time",
    }
)
_READ_ONLY_PREFIXES = ("compatible_",)

#: Options whose ``nil`` is «not overridden – the printer's value holds» (the Filament tab's
#: Setting Overrides): Bambu Studio's and OrcaSlicer's ``is_filament_extruder_override_key``.
NULLABLE_KEYS = frozenset(
    {
        "filament_retraction_length",
        "filament_retract_length_toolchange",
        "filament_retract_restart_extra_toolchange",
        "filament_z_hop",
        "filament_z_hop_types",
        "filament_retract_lift_above",
        "filament_retract_lift_below",
        "filament_retract_lift_enforce",
        "filament_retraction_speed",
        "filament_deretraction_speed",
        "filament_retract_restart_extra",
        "filament_retraction_minimum_travel",
        "filament_wipe_distance",
        "filament_retract_when_changing_layer",
        "filament_wipe",
        "filament_retract_before_wipe",
        "filament_retract_after_wipe",
        "filament_long_retractions_when_cut",
        "filament_retraction_distances_when_cut",
        "filament_retract_length_nc",
        "filament_ironing_flow",
        "filament_ironing_spacing",
        "filament_ironing_inset",
        "filament_ironing_speed",
    }
)
NIL = "nil"

REFUSED_FILAMENT_KEY = "A filament setting that names a program or plugin to run cannot be sent with a slice"


@dataclass(frozen=True)
class DesignValue:
    """A value the file's designer set for a slot: the slot's first, and each variant's by name."""

    first: object
    by_variant: Mapping[str, object] = field(default_factory=dict)


def is_read_only(key: str) -> bool:
    return key in READ_ONLY_KEYS or key.startswith(_READ_ONLY_PREFIXES)


def refused_keys(overrides) -> list[str]:
    """The keys of a request's per-slot maps that name a program or plugin to run."""
    found = []
    for slot in overrides or []:
        if isinstance(slot, Mapping):
            found.extend(key for key in slot if key in REFUSED_KEYS)
    return found


def _variant_names(values: Mapping | None) -> list[str]:
    raw = values.get("filament_extruder_variant") if isinstance(values, Mapping) else None
    return [str(name).strip() for name in raw] if isinstance(raw, list) else []


def variant_indices(
    filament_values: Mapping | None,
    printer_values: Mapping | None,
    sides: frozenset[int] | None,
    flows: Mapping[int, str | None],
) -> list[int] | None:
    """The positions in the filament's ``filament_extruder_variant`` the slot can print with.

    ``sides``: the slicer extruders (from 1) the slot may go to, ``None`` – any; ``flows``: the
    flow each side is cut with, a side absent – every flow it has a variant for. ``None`` for a
    profile of one variant (its single value is the slot's); every position when the printer
    profile is unread or nothing matches, so a typed value is never lost.
    """
    names = _variant_names(filament_values)
    if len(names) <= 1:
        return None
    every = list(range(len(names)))
    profile = profile_extruders(dict(printer_values)) if isinstance(printer_values, Mapping) else None
    if profile is None:
        return every
    types = printer_values.get("extruder_type")
    types = types if isinstance(types, list) else []
    wanted: set[str] = set()
    for side in sorted(sides) if sides else range(1, profile.count + 1):
        if not 1 <= side <= profile.count:
            continue
        kind = str(types[side - 1]).strip() if side - 1 < len(types) and types[side - 1] else "Direct Drive"
        flow = flows.get(side)
        classes = {flow} if flow else (profile.variants[side - 1] or set(FLOW_NAMES))
        wanted |= {f"{kind} {name}" for name in classes}
    hits = [index for index, name in enumerate(names) if name in wanted]
    return hits or every


def slot_sides(plan: NozzlePlan | None, slot: int) -> frozenset[int] | None:
    """The sides the plan may put ``slot`` (from 1) on: each plate's sent map, and its retry's
    when the plan allows one; ``None`` when a map it may slice with is none (the slicer picks)."""
    if plan is None or not plan.maps:
        return None
    sides: set[int] = set()
    for decision in plan.maps.values():
        maps = [decision.sent, *([decision.retry] if decision.retry_allowed else [])]
        for sent in maps:
            if sent is None or slot - 1 >= len(sent):
                return None
            sides.add(sent[slot - 1])
    return frozenset(sides)


def slot_flows(plan: NozzlePlan | None) -> dict[int, str]:
    """The flow the plan cuts each side with; empty when it sends none (any variant may be taken)."""
    if plan is None or plan.flow is None:
        return {}
    return {side: name for side, name in enumerate(plan.flow, start=1) if name}


def _value(key: str, raw: object) -> tuple[str | list[str] | None, str | None]:
    """The stored form of a typed or carried value, or why it is none."""
    if raw is None or raw == NIL:
        return (NIL, None) if key in NULLABLE_KEYS else (None, "not a value of this setting")
    if isinstance(raw, list):
        parts = [_normalise_scalar(item) for item in raw]
        if not parts or any(part is None for part in parts):
            return None, "not a value of this setting"
        return [part for part in parts if part is not None], None
    scalar = _normalise_scalar(raw)
    if scalar is None:
        return None, "not a value of this setting"
    return scalar, None


def _entries(base: object, variants: list[int] | None, variant_count: int, pick) -> object:
    """The key's new value: ``pick(position, current)`` into each chosen variant of a per-variant
    list, the whole value otherwise (one entry for every variant)."""
    if isinstance(base, list) and base and len(base) == variant_count and variants is not None:
        entries = list(base)
        for position in variants:
            if position < len(entries):
                entries[position] = pick(position, entries[position])
        return entries
    if isinstance(base, list) and base:
        return [pick(None, None)] * len(base)
    if isinstance(base, str):
        return pick(None, None)
    return [pick(None, None)]


def apply_filament_overrides(
    filament_json: str,
    values: Mapping[str, object],
    variants: list[int] | None,
    schema_keys: frozenset[str] | None,
    base: Mapping | None = None,
) -> tuple[str, list[str]]:
    """Write ``values`` into one slot's filament profile JSON; returns it and the warnings.

    ``base``: the profile flattened by the sidecar (the JSON itself when unresolved – a stub
    of a bundled preset then holds no lists). A per-variant key is written whole, from the base,
    with only ``variants`` changed; another key whole. ``schema_keys``: the slicer's filament
    options (``None`` – unknown, any config key passes). A :class:`DesignValue` goes into each
    chosen variant by its name, the file's first where it names none; ``nil`` on an override
    option is «not overridden».
    """
    try:
        profile = json.loads(filament_json)
    except json.JSONDecodeError:
        return filament_json, [f"the profile is not JSON; {len(values)} setting(s) not applied"]
    if not isinstance(profile, dict):
        return filament_json, [f"the profile is not an object; {len(values)} setting(s) not applied"]
    base = base if isinstance(base, Mapping) else profile
    names = _variant_names(base)
    warnings: list[str] = []
    changed = False
    for key, raw in values.items():
        if not isinstance(key, str) or not _KEY_RE.match(key):
            warnings.append(f"{key!r}: unknown setting")
            continue
        if key in REFUSED_KEYS:
            warnings.append(f"{key}: names a program or plugin to run, not a setting")
            continue
        if is_read_only(key):
            warnings.append(f"{key}: read only")
            continue
        if schema_keys is not None and key not in schema_keys:
            warnings.append(f"{key}: unknown setting of this slicer")
            continue
        current = base.get(key, profile.get(key))
        if isinstance(raw, DesignValue):
            first, reason = _value(key, raw.first)
            if reason is not None:
                warnings.append(f"{key}: {reason}")
                continue
            by_name = {name: _value(key, value)[0] for name, value in raw.by_variant.items()}

            def pick(position, _current, first=first, by_name=by_name):
                if position is not None and position < len(names) and by_name.get(names[position]) is not None:
                    return by_name[names[position]]
                return first

            profile[key] = _entries(current, variants, len(names), pick)
        else:
            value, reason = _value(key, raw)
            if reason is not None:
                warnings.append(f"{key}: {reason}")
                continue
            if isinstance(value, list):
                profile[key] = value
            else:
                profile[key] = _entries(current, variants, len(names), lambda _p, _c, v=value: v)
        changed = True
    return (json.dumps(profile) if changed else filament_json), warnings
