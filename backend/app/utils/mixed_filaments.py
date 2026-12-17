"""Bambu Studio's mixed filaments – the one reader (G01·Н, upstream #3901 / #3919).

Bambu Studio 02.09.02.62 added colour mixing: a project can define "mixed"
slots that the slicer prints by alternating thin sub-layers of two or more
physical filaments of one type. A mix is a project slot number like any other,
but nothing is ever loaded for it, and **mixes always come after the physical
slots** (Studio never writes it otherwise).

Where it lives in a 3MF:

- ``Metadata/project_settings.config`` – the recipe, one entry per project slot
  (index = slot − 1): ``filament_is_mixed`` (``"1"``), ``filament_mixed_components``
  (``"1,3"``), ``filament_mixed_sublayer_ratios`` (``"0.7000,0.3000"``),
  ``filament_mixed_gradient`` (two components only), ``filament_mixed_gradient_range``
  (the first component's share at the bottom and the top), ``filament_mixed_gradient_curve``,
  ``filament_mixed_gradient_per_part``, ``filament_colour_type``. Every
  per-slot list – mixes included – is as long as ``filament_settings_id``;
  ``filament_colour`` of a project the CLI exported from an STL is not (M8).
- ``Metadata/slice_info.config`` of a sliced file – per ``<plate>``, the
  physical slots as ``<filament>`` (a mix's weight lies on its components, a
  component may show 0 g and no flags) and each mix the plate prints as
  ``<mixed_filament id type color components>``, without ratios.

The rule this module carries: **a mix is not a slot to fill, match or charge;
its components print.** Dialog rows and filament requirements are physical
slots only; a mix expands to its components on the plate's final slot set.

Nothing here raises for a damaged file and nothing here writes: an unreadable
member, a JSON or XML the parsers refuse, a malformed entry – all read as "no
mixes" (or the entry as far as it reads), because the dispatcher reads this on
its way to the printer.
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from xml.etree.ElementTree import Element as XmlElement

import defusedxml.ElementTree as ET
from defusedxml import DefusedXmlException

from backend.app.utils.threemf_tools import PROJECT_SETTINGS_PATH, ZIP_READ_ERRORS, empty_plates

logger = logging.getLogger(__name__)

SLICE_INFO_PATH = "Metadata/slice_info.config"
LAYER_HEIGHTS_PROFILE_PATH = "Metadata/layer_heights_profile.txt"

# A member can fail to read in more ways than a missing file: a corrupt deflate
# stream, an encrypted member (RuntimeError), an unsupported compression, a
# name the archive lacks (KeyError), a value that does not decode or parse
# (ValueError covers UnicodeDecodeError, JSONDecodeError and defusedxml's
# refusals), an XML that does not parse.
_READ_ERRORS = (*ZIP_READ_ERRORS, KeyError, RuntimeError, ValueError, ET.ParseError, DefusedXmlException)

# Bambu Studio's gradient when a gradient slot has no usable range
# (``ToolOrdering.cpp``, ``GradientInfo``: start 0.10, end 0.90).
_DEFAULT_GRADIENT = (0.1, 0.9)


@dataclass(frozen=True)
class Mix:
    """One mixed slot of a project, as far as the file says it.

    ``components`` are 1-based project slots, as written (a damaged file may
    name one out of range or a mix – the broken-mix check names it);
    ``ratios`` one per component, or ``()`` when the file does not give a
    usable set; ``gradient`` the first component's share (bottom, top) for a
    two-component gradient, else ``None``; ``curve`` as written (empty = none).
    """

    slot: int
    type: str
    colour: str
    components: tuple[int, ...]
    ratios: tuple[float, ...]
    gradient: tuple[float, float] | None
    curve: str
    per_part: bool
    colour_type: str


def _project(zf: zipfile.ZipFile) -> dict:
    try:
        data = json.loads(zf.read(PROJECT_SETTINGS_PATH).decode("utf-8"))
    except _READ_ERRORS:
        return {}
    return data if isinstance(data, dict) else {}


def _slice_info(zf: zipfile.ZipFile) -> XmlElement | None:
    try:
        return ET.fromstring(zf.read(SLICE_INFO_PATH))
    except _READ_ERRORS:
        return None


def _per_slot(project: dict, key: str, slot: int) -> str:
    values = project.get(key)
    if not isinstance(values, list) or not 0 < slot <= len(values):
        return ""
    value = values[slot - 1]
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value) if isinstance(value, (str, int, float)) else ""


def _flag(value: object) -> bool:
    return str(value).strip() in {"1", "true", "True"}


def _ints(text: str | None) -> tuple[int, ...]:
    parts = [part.strip() for part in (text or "").split(",")]
    if not any(parts):
        return ()
    try:
        return tuple(int(part) for part in parts)
    except ValueError:
        return ()


def _floats(text: str | None) -> tuple[float, ...] | None:
    parts = [part.strip() for part in (text or "").split(",")]
    if not any(parts):
        return None
    try:
        return tuple(float(part) for part in parts)
    except ValueError:
        return None


def _gradient(project: dict, slot: int, components: tuple[int, ...]) -> tuple[float, float] | None:
    if len(components) != 2 or not _flag(_per_slot(project, "filament_mixed_gradient", slot)):
        return None
    span = _floats(_per_slot(project, "filament_mixed_gradient_range", slot))
    if span is not None and len(span) == 2 and all(0.0 < value < 1.0 for value in span):
        return (span[0], span[1])
    return _DEFAULT_GRADIENT


def _mix(project: dict, slot: int, components: tuple[int, ...], *, type_: str, colour: str) -> Mix:
    ratios = _floats(_per_slot(project, "filament_mixed_sublayer_ratios", slot))
    usable = ratios is not None and len(ratios) == len(components) and all(value > 0 for value in ratios)
    return Mix(
        slot=slot,
        type=type_,
        colour=colour,
        components=components,
        ratios=ratios if usable and ratios is not None else (),
        gradient=_gradient(project, slot, components),
        curve=_per_slot(project, "filament_mixed_gradient_curve", slot).strip(),
        per_part=_flag(_per_slot(project, "filament_mixed_gradient_per_part", slot)),
        colour_type=_per_slot(project, "filament_colour_type", slot),
    )


def _mixed_slots(project: dict) -> frozenset[int]:
    flags = project.get("filament_is_mixed")
    if not isinstance(flags, list):
        return frozenset()
    return frozenset(index + 1 for index, flag in enumerate(flags) if _flag(flag))


def mixed_slots(zf: zipfile.ZipFile) -> frozenset[int]:
    """Project slots that are mixes (``filament_is_mixed == "1"``)."""
    return _mixed_slots(_project(zf))


def _slot_count(project: dict) -> int | None:
    ids = project.get("filament_settings_id")
    return len(ids) if isinstance(ids, list) and ids else None


def project_slot_count(zf: zipfile.ZipFile) -> int | None:
    """Slots of the project, physical and mixed: the length of ``filament_settings_id`` (M8)."""
    return _slot_count(_project(zf))


def physical_slot_count(zf: zipfile.ZipFile) -> int | None:
    """The project's slots that are not mixes; ``None`` when the project does not read."""
    project = _project(zf)
    total = _slot_count(project)
    if total is None:
        return None
    return total - sum(1 for slot in _mixed_slots(project) if slot <= total)


def mixes_follow_physical(zf: zipfile.ZipFile) -> bool:
    """Every mix stands after every physical slot, as Studio writes it.

    A project with a physical slot after a mix (M7: the CLI slices it, Studio
    never writes it) cannot be sliced with profiles or have a slot added: the
    dialog's positional rows and the remap stand on this order.
    """
    project = _project(zf)
    mixes = _mixed_slots(project)
    if not mixes:
        return True
    total = _slot_count(project) or max(mixes)
    first_mix = min(mixes)
    return all(slot in mixes for slot in range(first_mix, total + 1))


def project_mixes(zf: zipfile.ZipFile) -> tuple[Mix, ...]:
    """Every mix the project defines, by slot, from ``project_settings.config``."""
    project = _project(zf)
    out: list[Mix] = []
    for slot in sorted(_mixed_slots(project)):
        out.append(
            _mix(
                project,
                slot,
                _ints(_per_slot(project, "filament_mixed_components", slot)),
                type_=_per_slot(project, "filament_type", slot),
                colour=_per_slot(project, "filament_colour", slot),
            )
        )
    return tuple(out)


def _plate_index(plate: XmlElement) -> int | None:
    for metadata in plate.findall("metadata"):
        if metadata.get("key") == "index":
            try:
                return int(metadata.get("value") or "")
            except ValueError:
                return None
    return None


def _is_sliced(zf: zipfile.ZipFile) -> bool:
    from backend.app.services.library_helpers import names_carry_sliced_gcode

    try:
        return names_carry_sliced_gcode(zf.namelist())
    except _READ_ERRORS:
        return False


def plate_mix_components(plate_elem: XmlElement) -> frozenset[int]:
    """The physical components of every ``<mixed_filament>`` under ``plate_elem``.

    One ``slice_info`` plate, or the whole ``<config>`` for a reader that asks
    of every plate at once. A ``<filament>`` among them is used whatever it
    weighs: a 90/10 mix on a small label prints its 10 % component at 0 g, and
    a mapping without it fails on the printer.
    """
    out: set[int] = set()
    for entry in plate_elem.iter("mixed_filament"):
        out.update(_ints(entry.get("components")))
    return frozenset(out)


def slice_info_mix_colours(root: XmlElement) -> dict[int, str]:
    """``slot → colour`` of every ``<mixed_filament>`` under ``root`` (first one wins)."""
    out: dict[int, str] = {}
    for entry in root.iter("mixed_filament"):
        try:
            slot = int(entry.get("id") or "")
        except ValueError:
            continue
        colour = entry.get("color") or ""
        if slot > 0 and colour and slot not in out:
            out[slot] = colour
    return out


def plate_mixes(zf: zipfile.ZipFile, plate_id: int | None, printed_slots: set[int] | None) -> tuple[Mix, ...]:
    """The mixes ``plate_id`` prints.

    A sliced file: the ``<mixed_filament>`` entries of that plate – never
    another plate's (a mix listed for the wrong plate would claim a colour it
    never prints); ``plate_id`` ``None`` reads every plate's – with the recipe
    from ``project_settings.config`` and the colour the slice wrote. An
    unsliced project: its mixes among ``printed_slots``, every mix when that
    is ``None``.
    """
    if _is_sliced(zf):
        root = _slice_info(zf)
        if root is None:
            return ()
        project = _project(zf)
        out: dict[int, Mix] = {}
        for plate in root.iter("plate"):
            if plate_id is not None and _plate_index(plate) != plate_id:
                continue
            for entry in plate.findall("mixed_filament"):
                try:
                    slot = int(entry.get("id") or "")
                except ValueError:
                    continue
                if slot in out:
                    continue
                components = _ints(_per_slot(project, "filament_mixed_components", slot)) or _ints(
                    entry.get("components")
                )
                out[slot] = _mix(
                    project,
                    slot,
                    components,
                    type_=entry.get("type") or _per_slot(project, "filament_type", slot),
                    colour=entry.get("color") or _per_slot(project, "filament_colour", slot),
                )
        return tuple(out[slot] for slot in sorted(out))
    mixes = project_mixes(zf)
    if printed_slots is None:
        return mixes
    return tuple(mix for mix in mixes if mix.slot in printed_slots)


def with_mix_components(slots: set[int], mixes: Iterable[Mix]) -> set[int]:
    """``slots`` plus the components of every mix among them."""
    out = set(slots)
    for mix in mixes:
        if mix.slot in slots:
            out.update(mix.components)
    return out


def plates_mixes(source: bytes | Path, plate_ids: Iterable[int]) -> dict[int, list[dict]]:
    """``mixed_filaments`` of each plate in ``plate_ids``, for the plate lists (§8).

    A sliced file answers from its plates' ``<mixed_filament>``; an unsliced
    project from the slots each plate prints with
    (``slicer_3mf_convert.plate_used_slots``: its objects and the file's
    process slots; unknown – every mix; a plate with no object on it – none).
    ``{}`` for a file without mixes or one that does not read.
    """
    try:
        with zipfile.ZipFile(source if isinstance(source, Path) else io.BytesIO(source)) as zf:
            if _is_sliced(zf):
                return {plate: [mix_dict(mix) for mix in plate_mixes(zf, plate, None)] for plate in plate_ids}
            mixes = project_mixes(zf)
            empty = empty_plates(zf) if mixes else set()
    except _READ_ERRORS:
        return {}
    if not mixes:
        return {}
    from backend.app.services.slicer_3mf_convert import plate_used_slots

    out: dict[int, list[dict]] = {}
    for plate in plate_ids:
        if plate in empty:
            out[plate] = []
            continue
        used = plate_used_slots(source, plate)
        out[plate] = [mix_dict(mix) for mix in mixes if used is None or mix.slot in used]
    return out


def with_plate_mixes(plates: list[dict], source: bytes | Path | None) -> list[dict]:
    """``plates`` (a plate list's entries, keyed by ``index``) each with its ``mixed_filaments``.

    The one place the plate lists – library, archive, a printer's file – take
    their mixes from; ``source`` ``None`` (no file to read) gives every plate
    none. Reads the file: a worker thread's job.
    """
    ids = [plate.get("index") for plate in plates if isinstance(plate.get("index"), int)]
    found = plates_mixes(source, ids) if source is not None and ids else {}
    return [{**plate, "mixed_filaments": found.get(plate.get("index"), [])} for plate in plates]


def has_layer_height_profile(zf: zipfile.ZipFile) -> bool:
    """Whether the project has a variable layer height (Studio writes the file only when one is set)."""
    try:
        return bool(zf.read(LAYER_HEIGHTS_PROFILE_PATH).strip())
    except _READ_ERRORS:
        return False


@dataclass(frozen=True)
class SlotMap:
    """Studio's renumbering when ``added`` physical slots go in before the mixes.

    ``Plater.cpp`` ``remap_mixed_filament_ids`` / ``FilamentRemapper.cpp``: a
    slot ≤ ``physical`` keeps its number, a later one (a mix) moves up by
    ``added``. The dialog builds the same map from the same two numbers
    (``frontend/src/utils/slotMap.ts``; shared vectors
    ``frontend/src/__tests__/fixtures/slotMapVectors.json``).
    """

    physical: int
    added: int

    def new(self, old: int) -> int:
        return old if old <= self.physical else old + self.added

    def old(self, new: int) -> int | None:
        """The file's number of slicing slot ``new``; ``None`` for an added slot."""
        if new <= self.physical:
            return new
        if new <= self.physical + self.added:
            return None
        return new - self.added

    def old_to_new(self, total: int) -> list[int]:
        """The CLI's ``--old-to-new-filament-map`` for a project of ``total`` slots."""
        return [self.new(old) for old in range(1, total + 1)]

    def renumbered(self, mix: Mix) -> Mix:
        return replace(mix, slot=self.new(mix.slot), components=tuple(self.new(c) for c in mix.components))


def _renumbered_value(value: object, slot_map: SlotMap) -> object:
    if isinstance(value, list):
        return [_renumbered_value(item, slot_map) for item in value]
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return slot_map.new(value) if value >= 1 else value
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return str(slot_map.new(number)) if number >= 1 else value
    return value


def renumbered_slot_settings(cfg: dict, slot_map: SlotMap | None) -> dict:
    """``cfg`` (a file's process or object settings) with every slot it names in the slice's numbering.

    The numbers a file names are the file's; with ``added`` slots before the
    mixes, a mix the settings name moves up as the slicer renumbers it. A
    value that names no slot (``0`` = the object's own, text) stays.
    """
    from backend.app.utils.threemf_tools import SLOT_VALUE_KEYS

    if slot_map is None or not slot_map.added:
        return cfg
    return {key: _renumbered_value(value, slot_map) if key in SLOT_VALUE_KEYS else value for key, value in cfg.items()}


def mix_dict(mix: Mix) -> dict:
    """A mix as the API returns it (slot = the file's number)."""
    return {
        "slot": mix.slot,
        "type": mix.type,
        "colour": mix.colour,
        "components": list(mix.components),
        "ratios": list(mix.ratios) if mix.ratios else None,
        "gradient": list(mix.gradient) if mix.gradient else None,
        "curve": mix.curve,
        "per_part": mix.per_part,
    }


#: The most entries a print command's mapping carries (Bambu Studio's filament limit).
COMMAND_SLOT_LIMIT = 32
_UNMAPPED_WIRE = {"ams_id": 255, "slot_id": 255}


def pad_command_mapping(
    flat: list[int], mapping2: list[dict] | None, project_slots: int | None
) -> tuple[list[int], list[dict] | None]:
    """The print command's mapping with one entry per project slot (spec §7, upstream #3901).

    Bambu Studio sends -1 (``{255, 255}`` in ``ams_mapping2``) for every mix
    after the physical slots. Padded to ``min(project_slots, 32)``, never
    shortened; ``project_slots`` ``None`` (a file without mixes) and a
    ``mapping2`` of ``None`` (a command that sends none) stay as they are.
    New lists – the caller's are never changed.
    """
    if project_slots is None:
        return flat, mapping2
    missing = min(project_slots, COMMAND_SLOT_LIMIT) - len(flat)
    if missing <= 0:
        return flat, mapping2
    padded_wire = None if mapping2 is None else [*mapping2, *(dict(_UNMAPPED_WIRE) for _ in range(missing))]
    return [*flat, *([-1] * missing)], padded_wire


def command_slot_count(path: Path) -> int | None:
    """The project's slot count of a file with mixes, for the print command; ``None`` without mixes."""
    try:
        with zipfile.ZipFile(path) as zf:
            project = _project(zf)
    except _READ_ERRORS:
        return None
    if not _mixed_slots(project):
        return None
    return _slot_count(project)
