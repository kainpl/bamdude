"""``Metadata/project_settings.config`` of an assembled project, composed from three flattened presets.

No slicer takes part. The rule below was checked by slicing its output in both slicers (2026-11-13):
the Bambu Studio and OrcaSlicer command lines accept a config holding exactly the settings of the process,
filament and printer presets plus the identity keys, and fill in their own compiled-in defaults for
everything else. A config that names presets but carries no settings crashes the command line, so the
settings are always written in full.

How the slicer's window recognises the presets when the file is opened
(Bambu Studio ``PresetBundle::load_config_file_config``): by NAME — ``print_settings_id``,
``printer_settings_id``, ``filament_settings_id`` — with ``inherits_group`` naming each one's system parent
and ``different_settings_to_system`` listing the keys it changed, both in the order process, filaments,
printer. There is no cloud id in a project file.

Pure function; no I/O.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import NamedTuple

from backend.app.services.assembly.presets import META_KEYS, FlatPreset
from backend.app.services.process_overrides import normalise_process_overrides


class LayerHeightLimitsUnknown(Exception):
    """The machine preset lacks usable bounds for the selected nozzle."""


class LayerHeightOutOfRange(Exception):
    def __init__(self, minimum: float, maximum: float, value: float):
        self.minimum = minimum
        self.maximum = maximum
        self.value = value


class LayerLimits(NamedTuple):
    minimum: float
    maximum: float


class ProcessValueUnsupported(Exception):
    def __init__(self, field: str, value: str):
        self.field = field
        self.value = value


# The portable choices Bambu Studio has no way to slice, by its own enums at the
# release the sidecar runs (frontend/src/data/slicer/bambu_studio, extracted from
# its PrintConfig.cpp; test_batch_choices_mirror_the_server.py holds the two
# together). Its `brim_ears` are ears a person paints – Studio labels the choice
# "Painted" – never OrcaSlicer's automatic mouse ears, and nobody paints an assembly.
_STUDIO_UNSUPPORTED = {
    "sparse_infill_pattern": frozenset({"quartercubic", "lateral-honeycomb", "lateral-lattice", "tpmsd", "tpmsfk"}),
    "seam_position": frozenset({"aligned_back"}),
    "brim_type": frozenset({"brim_ears"}),
}
#: Studio refuses an infill of 100 % with a pattern its top surface does not take (``Print::validate``), and its own
#: tab turns such a one into Rectilinear. test_batch_choices_mirror_the_server.py holds the list to its enum.
_STUDIO_FULL_INFILL = frozenset(
    {
        "concentric",
        "zig-zag",
        "monotonic",
        "monotonicline",
        "globalmonotonicline",
        "alignedrectilinear",
        "hilbertcurve",
        "archimedeanchords",
        "octagramspiral",
    }
)


PROJECT_VERSION = "02.05.00.66"  # the project format the writer declares; the slicer rewrites it on save
_DEFAULT_COLOUR = "#FFFFFF"


def _settings(preset: FlatPreset) -> dict:
    return {key: value for key, value in preset.flat.items() if key not in META_KEYS}


def _colour(filament: FlatPreset) -> str:
    colours = filament.flat.get("default_filament_colour")
    if isinstance(colours, str):
        colours = [colours]
    for colour in colours or []:
        if isinstance(colour, str) and colour.strip():
            return colour.strip()
    return _DEFAULT_COLOUR


def _is_full(density: object) -> bool:
    try:
        return float(str(density).rstrip("%")) >= 100
    except ValueError:
        return False


def _of_nozzle(flat: Mapping, key: str, nozzle: int) -> float | None:
    """The machine preset's own number for extruder ``nozzle`` (1-based); None when it says none."""
    value = flat.get(key)
    if isinstance(value, list):
        value = value[min(nozzle - 1, len(value) - 1)] if value else None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def nozzle_diameter(flat: Mapping, nozzle: int) -> float | None:
    return _of_nozzle(flat, "nozzle_diameter", nozzle)


def layer_limits(flat: Mapping, nozzle: int) -> LayerLimits:
    """The layers extruder ``nozzle`` takes, by its machine preset and never by a guessed nozzle size."""
    minimum, maximum = (_of_nozzle(flat, key, nozzle) for key in ("min_layer_height", "max_layer_height"))
    diameter = nozzle_diameter(flat, nozzle)
    if not maximum and diameter is not None:  # 0 is the slicer's "by the nozzle"
        maximum = round(diameter * 0.8, 4)
    if minimum is None or not maximum:
        raise LayerHeightLimitsUnknown
    return LayerLimits(minimum, maximum)


def compose_project_settings(
    process: FlatPreset,
    filament: FlatPreset,
    printer: FlatPreset,
    *,
    nozzle: int,
    nozzle_count: int,
    bed_type: str | None = None,
    overrides: dict | None = None,
    slicer: str | None = None,
) -> bytes:
    """The settings of a single-filament project printed with extruder ``nozzle`` (1-based)."""
    config: dict = {}
    for preset in (process, filament, printer):  # later presets win a shared key, as in the slicer
        config.update(_settings(preset))

    clean = normalise_process_overrides(overrides or {})
    if slicer == "bambu_studio":
        for field, unsupported in _STUDIO_UNSUPPORTED.items():
            if clean.get(field) in unsupported:
                raise ProcessValueUnsupported(field, clean[field])
        # Studio serializes Rectilinear as zig-zag, distinct from its Zig Zag pattern.
        for field in ("sparse_infill_pattern", "top_surface_pattern", "bottom_surface_pattern"):
            if clean.get(field) == "rectilinear":
                clean[field] = "zig-zag"
    if "sparse_infill_density" in clean:
        clean["sparse_infill_density"] = str(clean["sparse_infill_density"]).rstrip("%") + "%"
    height = clean.get("layer_height")
    if height is not None:
        minimum, maximum = layer_limits(printer.flat, nozzle)
        if not minimum <= float(height) <= maximum:
            raise LayerHeightOutOfRange(minimum, maximum, float(height))
    if slicer == "bambu_studio" and clean.keys() & {"sparse_infill_density", "sparse_infill_pattern"}:
        made = {**config, **clean}
        if _is_full(made.get("sparse_infill_density")) and made.get("sparse_infill_pattern") not in _STUDIO_FULL_INFILL:
            clean["sparse_infill_pattern"] = "zig-zag"
    config.update(clean)

    variants = filament.flat.get("filament_extruder_variant")
    config.update(
        {
            "name": "project_settings",
            "from": "project",
            "version": PROJECT_VERSION,
            "print_settings_id": process.name,
            "printer_settings_id": printer.name,
            "filament_settings_id": [filament.name],
            "filament_ids": [str(filament.flat.get("filament_id") or "")],
            "filament_colour": [_colour(filament)],
            "inherits_group": [process.parent, filament.parent, printer.parent],
            "different_settings_to_system": [
                ";".join(sorted(set(process.changed) | clean.keys())),
                ";".join(filament.changed),
                ";".join(printer.changed),
            ],
            "filament_self_index": ["1"] * max(1, len(variants) if isinstance(variants, list) else 0),
        }
    )
    if nozzle_count > 1:
        # Without these the slicer chooses the nozzle itself ("Auto For Flush") and may pick the one whose
        # reach the layout was not made for. It keeps both keys when it saves or slices.
        config["filament_map"] = [str(nozzle)]
        config["filament_map_mode"] = "Manual"
    if bed_type is not None:
        config["curr_bed_type"] = bed_type
    return json.dumps(config, indent=4, sort_keys=True, ensure_ascii=False).encode("utf-8")
