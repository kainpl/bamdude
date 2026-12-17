"""Mixed filaments tuned for one slice, checked, and recoloured (G01·Н §9, §10, §11).

Pure functions over 3MF bytes: no route, no database, no slicer.

- :func:`apply_mix_edits` writes the dialog's edits into a COPY's
  ``project_settings.config`` with Bambu Studio's keys and formats; each bound
  of §10's table refuses with 422 ``mixed_filament_edit_invalid`` naming the
  mix by its slot in the file and the field.
- :func:`broken_mixes` is Studio's check of a mix before it slices one: the
  components exist and are physical, the profiles chosen for them are one
  ``filament_type``, the nozzle diameter is one where the slice sets it.
- :func:`recolour_mixes` writes a mix's colour on the colours a slice path cuts
  with, only where the mix was edited or a component's colour differs from the
  file's; otherwise the colour Studio wrote stays.
- :func:`effective_sublayer` is the ``enable_mixed_color_sublayer`` a slice
  path runs with.
"""

from __future__ import annotations

import json
import math
import re
import zipfile
from collections.abc import Iterable, Mapping
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from shutil import copyfileobj
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException

from backend.app.schemas.slicer import MixEdit
from backend.app.services.mix_colour import colour_of, same_colour
from backend.app.services.slicer_api import FilamentRemap
from backend.app.utils.mixed_filaments import (
    Mix,
    has_layer_height_profile,
    mixes_follow_physical,
    physical_slot_count,
    project_mixes,
)
from backend.app.utils.threemf_tools import MODEL_SETTINGS_PATH, PROJECT_SETTINGS_PATH, ZIP_READ_ERRORS

if TYPE_CHECKING:
    from backend.app.utils.mixed_filaments import SlotMap

#: Studio's ``MIN_COMPONENT_RATIO`` (``MixedFilamentDialog.cpp``): the least share a component keeps, in percent.
MIN_SHARE = 10
#: Studio's ``kGradientMinRatio`` / ``kGradientMaxRatio``: a gradient's ends and a curve's y stay inside.
GRADIENT_MIN, GRADIENT_MAX = 0.1, 0.9
EDIT_INVALID = "mixed_filament_edit_invalid"
#: Studio's process option that mixes within a layer; off, the shares round to simple fractions of whole layers.
SUBLAYER_KEY = "enable_mixed_color_sublayer"

CurvePoint = tuple[float, float, float | None, float | None]


def _edit_refusal(slot: int, field: str, message: str) -> HTTPException:
    return HTTPException(422, {"error": EDIT_INVALID, "message": message, "slot": slot, "field": field})


def _tangent(token: str) -> float | None:
    """A curve point's tangent: empty, ``nan`` or anything that is no finite number is the default (``None``)."""
    if not token or token.strip().lower() == "nan":
        return None
    try:
        value = float(token)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_gradient_curve(text: str) -> list[CurvePoint] | None:
    """A gradient curve by Studio's ``parse_gradient_curve``, refusing instead of clamping a y.

    Segments split by ``|`` (empty ones skipped), each ``x,y`` or
    ``x,y,m_in,m_out``; x is clamped to [0, 1] as Studio clamps it, sorted by x.
    ``None`` – a refusal – for a segment of another field count, a coordinate
    that is no number, a y outside [0.1, 0.9] (the editor never leaves it), or
    fewer than two points.
    """
    points: list[CurvePoint] = []
    for segment in text.split("|"):
        if not segment:
            continue
        fields = segment.split(",")
        if len(fields) not in (2, 4):
            return None
        try:
            x, y = float(fields[0]), float(fields[1])
        except ValueError:
            return None
        if not (math.isfinite(x) and math.isfinite(y)) or not GRADIENT_MIN <= y <= GRADIENT_MAX:
            return None
        m_in, m_out = (_tangent(fields[2]), _tangent(fields[3])) if len(fields) == 4 else (None, None)
        points.append((min(1.0, max(0.0, x)), y, m_in, m_out))
    if len(points) < 2:
        return None
    return sorted(points, key=lambda point: point[0])


def _serialise_curve(points: list[CurvePoint]) -> str:
    """Studio's ``serialize_gradient_curve``: two fields a point, four when a tangent is set."""
    out = []
    for x, y, m_in, m_out in points:
        if m_in is None and m_out is None:
            out.append(f"{x:.4f},{y:.4f}")
        else:
            tangent_in = f"{m_in:.4f}" if m_in is not None else ""
            tangent_out = f"{m_out:.4f}" if m_out is not None else ""
            out.append(f"{x:.4f},{y:.4f},{tangent_in},{tangent_out}")
    return "|".join(out)


def _read(data: bytes) -> tuple[dict, tuple[Mix, ...]] | None:
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            project = json.loads(zf.read(PROJECT_SETTINGS_PATH).decode("utf-8"))
            mixes = project_mixes(zf)
    except (*ZIP_READ_ERRORS, KeyError, UnicodeDecodeError, ValueError):
        return None
    return (project, mixes) if isinstance(project, dict) else None


def _with_project(data: bytes, project: dict) -> bytes:
    """A copy of ``data`` with ``project`` as its ``project_settings.config``; every other member as it was."""
    buffer = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as source, zipfile.ZipFile(buffer, "w") as output:
        output.comment = source.comment
        for member in source.infolist():
            if member.filename == PROJECT_SETTINGS_PATH:
                output.writestr(copy(member), json.dumps(project, indent=4, ensure_ascii=False).encode("utf-8"))
            else:
                with source.open(member) as original, output.open(copy(member), "w") as target:
                    copyfileobj(original, target)
    return buffer.getvalue()


def _set(project: dict, key: str, slot: int, value: str, fill: str) -> None:
    """``project[key][slot - 1] = value``, the list made or padded (with ``fill``) to the project's slots."""
    count = max(slot, len(project.get("filament_settings_id") or []))
    values = project.get(key)
    values = list(values) if isinstance(values, list) else []
    values.extend([fill] * (count - len(values)))
    values[slot - 1] = value
    project[key] = values


def apply_mix_edits(data: bytes, edits: list[MixEdit]) -> tuple[bytes, frozenset[int]]:
    """``data`` with ``edits`` written into a copy's project settings, and the slots they touched.

    Studio's formats: shares ``%.4f`` of 1, a gradient's flag ``"1"`` and its
    range ``%.4f,%.4f``, the curve as Studio serialises it, ``per_part``
    ``"1"``/``"0"``. The input bytes are never changed; no edits give them back.
    """
    if not edits:
        return data, frozenset()
    read = _read(data)
    if read is None:
        raise _edit_refusal(edits[0].slot, "slot", f"Filament {edits[0].slot} is not a mixed filament in this file.")
    project, mixes = read
    by_slot = {mix.slot: mix for mix in mixes}
    changed: set[int] = set()
    for edit in edits:
        slot = edit.slot
        mix = by_slot.get(slot)
        if mix is None:
            raise _edit_refusal(slot, "slot", f"Filament {slot} is not a mixed filament in this file.")
        gradient = mix.gradient is not None
        if edit.ratios is not None:
            ratios = edit.ratios
            if len(ratios) != len(mix.components) or any(r < MIN_SHARE for r in ratios) or sum(ratios) != 100:
                raise _edit_refusal(
                    slot,
                    "ratios",
                    f"Mixed filament {slot}: give one whole percentage per component, each at least 10, "
                    "adding up to 100.",
                )
            _set(project, "filament_mixed_sublayer_ratios", slot, ",".join(f"{r / 100:.4f}" for r in ratios), "")
        if edit.gradient is not None:
            if len(mix.components) != 2:
                raise _edit_refusal(
                    slot, "gradient", f"Mixed filament {slot}: only a mix of two filaments can be a gradient."
                )
            if not all(GRADIENT_MIN <= end <= GRADIENT_MAX for end in edit.gradient):
                raise _edit_refusal(
                    slot, "gradient", f"Mixed filament {slot}: both ends of the gradient must be between 0.1 and 0.9."
                )
            _set(project, "filament_mixed_gradient", slot, "1", "0")
            _set(project, "filament_mixed_gradient_range", slot, "{:.4f},{:.4f}".format(*edit.gradient), "")
            gradient = True
        if edit.curve is not None:
            points = parse_gradient_curve(edit.curve) if edit.curve else []
            if points is None:
                raise _edit_refusal(
                    slot,
                    "curve",
                    f"Mixed filament {slot}: the gradient curve needs at least two points, each x,y or "
                    "x,y,in,out, with y between 0.1 and 0.9.",
                )
            _set(project, "filament_mixed_gradient_curve", slot, _serialise_curve(points), "")
        if edit.per_part is not None:
            if edit.per_part and not gradient:
                raise _edit_refusal(slot, "per_part", f"Mixed filament {slot}: a gradient per part needs a gradient.")
            _set(project, "filament_mixed_gradient_per_part", slot, "1" if edit.per_part else "0", "0")
        if any(value is not None for value in (edit.ratios, edit.gradient, edit.curve, edit.per_part)):
            changed.add(slot)
    if not changed:
        return data, frozenset()
    return _with_project(data, project), frozenset(changed)


@dataclass(frozen=True)
class ProjectMixes:
    """What a slice reads of a project's mixes, from the file in its own numbering."""

    mixes: tuple[Mix, ...]
    physical: int
    follow_physical: bool
    #: The file's ``filament_type`` / ``filament_colour`` per physical slot.
    types: dict[int, str]
    colours: dict[int, str]
    #: The project's ``enable_mixed_color_sublayer``, as written (``None``: not set).
    sublayer: str | None
    #: Each slot's nozzle diameter where the project sets one (``multi_nozzle_diameter_mode``), else ``None``.
    diameters: dict[int, float] | None
    variable_layer_height: bool
    #: The project's slots, physical and mixed (``filament_settings_id``), and how many colours it lists:
    #: the slicer's renumbering counts the old slots by the colours (§2), the farm's map by the slots (§13).
    slots: int = 0
    colour_slots: int | None = None


def _diameters(project: dict) -> dict[int, float] | None:
    """Studio's ``filament_diameter_map``, read only in ``multi_nozzle_diameter_mode`` as its CLI reads it."""
    if str(project.get("multi_nozzle_diameter_mode", "")).strip().lower() not in ("1", "true"):
        return None
    values = project.get("filament_diameter_map")
    if not isinstance(values, list):
        return None
    out: dict[int, float] = {}
    for index, value in enumerate(values):
        try:
            out[index + 1] = float(str(value).strip())
        except ValueError:
            continue
    return out


def read_project_mixes(data: bytes) -> ProjectMixes | None:
    """The project's mixes and what a slice checks them against; ``None`` without mixes or a readable project."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            project = json.loads(zf.read(PROJECT_SETTINGS_PATH).decode("utf-8"))
            mixes = project_mixes(zf)
            if not mixes or not isinstance(project, dict):
                return None
            physical = physical_slot_count(zf)
            follow = mixes_follow_physical(zf)
            variable = has_layer_height_profile(zf)
    except (*ZIP_READ_ERRORS, KeyError, UnicodeDecodeError, ValueError):
        return None
    if physical is None:
        return None
    mix_slots = {mix.slot for mix in mixes}

    def _per_slot(key: str) -> dict[int, str]:
        values = project.get(key)
        if not isinstance(values, list):
            return {}
        return {
            index + 1: value.strip()
            for index, value in enumerate(values)
            if index + 1 not in mix_slots and isinstance(value, str) and value.strip()
        }

    sublayer = project.get("enable_mixed_color_sublayer")
    ids, colours = project.get("filament_settings_id"), project.get("filament_colour")
    return ProjectMixes(
        mixes=mixes,
        physical=physical,
        follow_physical=follow,
        types=_per_slot("filament_type"),
        colours=_per_slot("filament_colour"),
        sublayer=sublayer if isinstance(sublayer, str) else None,
        diameters=_diameters(project),
        variable_layer_height=variable,
        slots=len(ids) if isinstance(ids, list) else 0,
        colour_slots=len(colours) if isinstance(colours, list) else None,
    )


@dataclass(frozen=True)
class BrokenMix:
    """A mix Studio would not slice, by its slot in the file, and why."""

    slot: int
    reason: Literal["component_missing", "component_not_physical", "types_differ", "diameters_differ"]


class MixRefusal(HTTPException):
    """A slice refused for its mixes: a sentence for the slice job, a code and facts for the dialog.

    The job's channel carries the sentence only, so it names a mix by its slot
    IN THE FILE; the slice door answers :meth:`as_json`, from which the dialog
    says it again with the number it shows (§9).
    """

    def __init__(self, code: str, sentence: str, **facts: object) -> None:
        super().__init__(422, sentence)
        self.code = code
        self.facts = facts

    def as_json(self) -> HTTPException:
        return HTTPException(422, {"error": self.code, "message": self.detail, **self.facts})


def order_refusal() -> MixRefusal:
    """A physical slot after a mix (M7): the dialog's positional rows and the slot remap stand on Studio's order."""
    return MixRefusal(
        "mixed_filament_order",
        "A filament of this file stands after a mix, so it cannot be sliced with profiles or given another "
        "filament; slice it as designed, or move its mixes after its filaments in Bambu Studio.",
    )


def broken_refusal(broken: BrokenMix) -> MixRefusal:
    """A broken mix the slice prints, named by its slot IN THE FILE."""
    slot, reason = broken.slot, broken.reason
    if reason == "component_missing":
        return MixRefusal(
            "mixed_filament_broken",
            f"The mix in slot {slot} of the file is made of a filament the file does not have.",
            slot=slot,
            reason=reason,
        )
    if reason == "component_not_physical":
        return MixRefusal(
            "mixed_filament_broken",
            f"The mix in slot {slot} of the file is made of another mix; only filaments can be mixed.",
            slot=slot,
            reason=reason,
        )
    if reason == "types_differ":
        return MixRefusal(
            "mixed_filament_broken",
            f"The mix in slot {slot} of the file mixes filaments of different types; pick profiles of one type "
            "for the filaments it is made of.",
            slot=slot,
            reason=reason,
        )
    return MixRefusal(
        "mixed_filament_broken",
        f"The mix in slot {slot} of the file mixes filaments on nozzles of different diameters.",
        slot=slot,
        reason=reason,
    )


def broken_mixes(
    mixes: Iterable[Mix],
    physical: int,
    types: Mapping[int, str],
    diameters: Mapping[int, float] | None,
) -> list[BrokenMix]:
    """Studio's check of each mix (``validate_mixed_filament_params``, the type and diameter consistency checks).

    ``types`` are the ``filament_type`` of the profiles a slice path chose for
    the physical slots, ``diameters`` the nozzle diameter of each physical
    slot where the slice sets one (``None``: it sets none). The project's
    slots are its ``physical`` ones and its mixes, in any order (a physical
    slot after a mix slices as designed). A slot a component names that is a
    mix – the mix itself among them – is not physical; one below 1 or past the
    project's slots does not exist; a mix of fewer than two components is
    missing one.
    """
    mixes = list(mixes)
    mix_slots = {mix.slot for mix in mixes}
    total = physical + len(mix_slots)
    out: list[BrokenMix] = []
    for mix in mixes:
        components = mix.components
        if len(components) < 2 or any(c < 1 or c > total for c in components):
            out.append(BrokenMix(mix.slot, "component_missing"))
        elif any(c in mix_slots for c in components):
            out.append(BrokenMix(mix.slot, "component_not_physical"))
        elif len({t for c in components if (t := types.get(c))}) > 1:
            out.append(BrokenMix(mix.slot, "types_differ"))
        elif diameters and len({round(d, 3) for c in components if (d := diameters.get(c)) is not None}) > 1:
            out.append(BrokenMix(mix.slot, "diameters_differ"))
    return out


#: A filament added to a project with mixes that the slicer's own renumbering cannot take (§13, §14).
REMAP_UNAVAILABLE = "mixed_filament_remap_unavailable"
RemapReason = Literal["orca", "sidecar_outdated", "colour_count", "remap_result"]


def remap_refusal(reason: RemapReason) -> MixRefusal:
    """Why a filament cannot be added to this project with mixes, with what to do instead."""
    if reason == "orca":
        return MixRefusal(
            REMAP_UNAVAILABLE,
            "OrcaSlicer cannot add a filament to a project with mixed filaments; slice it with Bambu Studio, "
            "or without the added filament.",
            reason=reason,
        )
    if reason == "sidecar_outdated":
        return MixRefusal(
            REMAP_UNAVAILABLE,
            "The Bambu Studio slicer sidecar is too old to add a filament to a project with mixed filaments – "
            "rebuild the slicer containers, or slice without the added filament.",
            reason=reason,
        )
    if reason == "colour_count":
        return MixRefusal(
            REMAP_UNAVAILABLE,
            "This project lists a different number of filament colours than filaments, so no filament can be "
            "added to it; slice it without the added filament.",
            reason=reason,
        )
    return MixRefusal(
        REMAP_UNAVAILABLE,
        "The slicer sidecar did not renumber the project's filaments – rebuild the slicer containers, or "
        "slice without the added filament.",
        reason=reason,
    )


def _flags(values: object, count: int) -> list[bool]:
    values = values if isinstance(values, list) else []
    return [_flag(values[i]) if i < len(values) else False for i in range(count)]


def _texts(values: object, count: int) -> list[str]:
    values = values if isinstance(values, list) else []
    return [str(values[i]).strip() if i < len(values) and values[i] is not None else "" for i in range(count)]


def _flag(value: object) -> bool:
    return str(value).strip().lower() in ("1", "true")


def remap_for_slice(path_bytes: bytes, slot_map: SlotMap, colours: Mapping[int, str]) -> FilamentRemap:
    """The slicer's renumbering of the project ``path_bytes`` holds, for ``slot_map`` (§13, §14).

    ``path_bytes`` is the copy this path slices, after the dialog's edits (§10) and the mixes'
    colours (§11), in the file's numbering. ``colours`` are the physical and added slots' colours by
    their number in the slice; a mix keeps the colour the copy has. Each new slot takes the lists of
    the file's slot the map puts there – its components through the map too – and an added slot is a
    plain filament. A colour the slicer would not read (``#RRGGBB`` / ``#RRGGBBAA``) is white.
    """
    read = _read(path_bytes)
    project = read[0] if read is not None else {}
    total = len(project.get("filament_settings_id") or [])
    count = total + slot_map.added
    file_colours = _texts(project.get("filament_colour"), total)
    is_mixed = _flags(project.get("filament_is_mixed"), total)
    components = _texts(project.get("filament_mixed_components"), total)
    ratios = _texts(project.get("filament_mixed_sublayer_ratios"), total)
    gradient = _flags(project.get("filament_mixed_gradient"), total)
    ranges = _texts(project.get("filament_mixed_gradient_range"), total)
    curves = _texts(project.get("filament_mixed_gradient_curve"), total)
    new_colours, new_mixed, new_components, new_ratios = [], [], [], []
    new_gradient, new_ranges, new_curves = [], [], []
    for slot in range(1, count + 1):
        old = slot_map.old(slot)
        mixed = old is not None and is_mixed[old - 1]
        colour = file_colours[old - 1] if mixed else (colours.get(slot) or (file_colours[old - 1] if old else ""))
        new_colours.append(colour if _HEX_COLOUR.fullmatch(colour or "") else "#FFFFFF")
        new_mixed.append(mixed)
        if not mixed:
            new_components.append("")
            new_ratios.append("")
            new_gradient.append(False)
            new_ranges.append("")
            new_curves.append("")
            continue
        parts = [part.strip() for part in components[old - 1].split(",") if part.strip()]
        new_components.append(",".join(str(slot_map.new(int(part))) if part.isdigit() else part for part in parts))
        new_ratios.append(ratios[old - 1])
        new_gradient.append(gradient[old - 1])
        new_ranges.append(ranges[old - 1])
        new_curves.append(curves[old - 1])
    return FilamentRemap(
        old_to_new=tuple(slot_map.old_to_new(total)),
        colours=tuple(new_colours),
        is_mixed=tuple(new_mixed),
        components=tuple(new_components),
        ratios=tuple(new_ratios),
        gradient=tuple(new_gradient),
        gradient_range=tuple(new_ranges),
        gradient_curve=tuple(new_curves),
    )


#: The colour forms the slicer sidecar takes for a renumbering.
_HEX_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?")
#: Bambu Studio's ``filament_colour_type`` of a slot it has not been told about (``PrintConfig.cpp``).
_DEFAULT_COLOUR_TYPE = "1"


def remapped_slot_count(data: bytes) -> int | None:
    """The slots of a renumbered copy as the slicer counts them (its colours), or ``None`` unreadable."""
    read = _read(data)
    colours = read[0].get("filament_colour") if read is not None else None
    return len(colours) if isinstance(colours, list) else None


def restore_after_remap(copy_bytes: bytes, source: bytes, slot_map: SlotMap) -> bytes:
    """The renumbered copy with what the renumbering resets put back by the same map (§13).

    ``filament_mixed_gradient_per_part`` and ``filament_colour_type`` come from ``source`` (the bytes
    sent to the renumbering, in the file's numbering); an added slot takes ``"0"`` and Studio's
    default colour type. A key the source does not have is not left in the copy. Each plate's
    ``filament_maps`` grows by the map (:func:`renumbered_plate_maps`), which the slicer leaves as it was.
    """
    from backend.app.services.slicer_3mf_convert import renumbered_plate_maps

    copy_read, source_read = _read(copy_bytes), _read(source)
    if copy_read is None or source_read is None:
        return copy_bytes
    project, original = copy_read[0], source_read[0]
    total = len(original.get("filament_settings_id") or [])
    count = total + slot_map.added
    for key, added in (("filament_mixed_gradient_per_part", "0"), ("filament_colour_type", _DEFAULT_COLOUR_TYPE)):
        values = original.get(key)
        if not isinstance(values, list):
            project.pop(key, None)
            continue
        grown = []
        for slot in range(1, count + 1):
            old = slot_map.old(slot)
            grown.append(added if old is None else (values[old - 1] if old <= len(values) else added))
        project[key] = grown
    buffer = BytesIO()
    with zipfile.ZipFile(BytesIO(copy_bytes)) as zf, zipfile.ZipFile(buffer, "w") as output:
        output.comment = zf.comment
        for member in zf.infolist():
            if member.filename == PROJECT_SETTINGS_PATH:
                output.writestr(copy(member), json.dumps(project, indent=4, ensure_ascii=False).encode("utf-8"))
            elif member.filename == MODEL_SETTINGS_PATH:
                text = zf.read(member).decode("utf-8")
                output.writestr(copy(member), renumbered_plate_maps(text, slot_map).encode("utf-8"))
            else:
                with zf.open(member) as original_member, output.open(copy(member), "w") as target:
                    copyfileobj(original_member, target)
    return buffer.getvalue()


@dataclass(frozen=True)
class MixPlate:
    """One sliced plate of the mix preview: the mixes it prints on this path, each with its check."""

    plate: int
    #: Each mix with the colour, shares and gradient of this path (after the dialog's edits), and why it is broken.
    mixes: tuple[tuple[Mix, BrokenMix | None], ...]
    #: ``enable_mixed_color_sublayer`` the slice runs with; ``None`` when nobody can know it.
    sublayer: bool | None
    variable_layer_height: bool


@dataclass(frozen=True)
class MixFacts:
    """What the slice of this body would do with the file's mixes, per sliced plate (§11)."""

    plates: tuple[MixPlate, ...]


def mix_facts(
    path_bytes: bytes,
    plates_printed: Mapping[int, set[int] | None],
    broken: Mapping[int, BrokenMix],
    sublayer: bool | None,
    variable_layer_height: bool,
) -> MixFacts:
    """The preview's answer from the bytes a path slices: per plate the mixes it prints (all of them when unknown)."""
    try:
        with zipfile.ZipFile(BytesIO(path_bytes)) as zf:
            mixes = project_mixes(zf)
    except (*ZIP_READ_ERRORS, KeyError, ValueError):
        mixes = ()
    plates = []
    for plate, printed in sorted(plates_printed.items()):
        printed_mixes = tuple((mix, broken.get(mix.slot)) for mix in mixes if printed is None or mix.slot in printed)
        plates.append(MixPlate(plate, printed_mixes, sublayer if printed_mixes else None, variable_layer_height))
    return MixFacts(tuple(plates))


def recolour_mixes(
    data: bytes,
    slot_colours: Mapping[int, str],
    *,
    edited: frozenset[int],
    broken: frozenset[int],
) -> bytes:
    """``data`` with each mix's colour on the colours this slice path cuts with (§11).

    ``slot_colours`` are the physical slots' colours on the path (a slot it
    does not name keeps the file's). A mix is recoloured when it was
    ``edited`` or a component's colour differs from that slot's colour in the
    file (normalised RGBA: ``#ff0000`` = ``#FF0000FF``); otherwise Studio's
    colour stays. A ``broken`` mix keeps its own. Written to
    ``filament_colour``, and to ``filament_multi_colour`` when the project has
    it. Nothing to change gives the same bytes back.
    """
    read = _read(data)
    if read is None:
        return data
    project, mixes = read
    file_colours = project.get("filament_colour") if isinstance(project.get("filament_colour"), list) else []
    changed = False
    for mix in mixes:
        if mix.slot in broken:
            continue
        colours: dict[int, str | None] = {}
        differs = False
        for component in mix.components:
            in_file = file_colours[component - 1] if 0 < component <= len(file_colours) else None
            on_path = slot_colours.get(component) or in_file
            colours[component] = on_path
            if isinstance(on_path, str) and isinstance(in_file, str):
                differs |= not same_colour(on_path, in_file)
            elif on_path != in_file:
                differs = True
        if mix.slot not in edited and not differs:
            continue
        colour = colour_of(mix, colours)
        _set(project, "filament_colour", mix.slot, colour, "")
        if isinstance(project.get("filament_multi_colour"), list):
            _set(project, "filament_multi_colour", mix.slot, colour, "")
        changed = True
    return _with_project(data, project) if changed else data


def _sublayer(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true"):
            return True
        if text in ("0", "false"):
            return False
    return None


def effective_sublayer(
    *,
    typed: str | None,
    designer: str | None,
    chain: str | None,
    chain_resolved: bool,
    project: str | None,
    as_designed: bool,
) -> bool | None:
    """The ``enable_mixed_color_sublayer`` a slice runs with (§10), ``None`` when nobody can know it.

    With profiles: what the process panel typed, else the designer's key when
    taken, else the process preset's chain, else the slicer's default (off) –
    the farm writes it, so the project's unmarked value never applies (M4b). A
    chain nobody could resolve is unknown, never a guessed off. As designed:
    the project's value, else off (M4c).
    """
    if as_designed:
        value = _sublayer(project)
        return value if value is not None else False
    for value in (_sublayer(typed), _sublayer(designer)):
        if value is not None:
            return value
    if not chain_resolved:
        return None
    value = _sublayer(chain)
    return value if value is not None else False
