"""Bambu Studio's newer automatic Flow Dynamics method — the sliced ``auto_pa_line`` print.

On a printer that advertises ``fun`` bit 40, Studio's Auto PA is not the classic
``extrusion_cali`` command but a print the printer measures
(``CALI_METHOD_NEW_AUTO`` → ``CalibUtils::calib_generic_auto_pa_cali``). This module
ports what Studio does to the model and the configuration before slicing:

- ``set_for_auto_pa_model_and_config``: the process gets
  ``SuggestedConfigCalibPAPattern`` (float, floats, nozzle-ratio and int pairs,
  ``brim_type = no_brim``), ``wall_generator = arachne``, no prime tower, no
  wrapping detection; every calibrated object its own ``outer_wall_speed``
  (``CalibPressureAdvance::find_optimal_PA_speed``) and ``extruder`` (its 1-based
  filament in index order); every other object of the template is not printable;
  ``filament_map_mode = Manual`` with ``nozzle_volume_type``, ``filament_colour``
  and ``filament_ids`` for the calibrated filaments.
- ``process_and_store_3mf``: a multi-object model is shifted so the centre of its
  bounding box sits on the centre of the plate.

The flush volume matrix is NOT computed here: Studio's own CLI recomputes it with
the same ``FlushVolCalculator`` when the 3MF carries none (``BambuStudio.cpp``), so
the template's matrix is dropped instead.

⚠️ **The template's ``project_settings.config`` is not used.** It is an 8-filament
A1 / H2D project; Studio discards it too (``construct_full_config`` builds the
config from the presets). Its per-filament lists (``filament_is_support`` and
eighty-odd others) disagree with the calibrated filament count, and the CLI refuses
such a file (``filament_is_support's count 8 not equal to filament_colour's size 1``,
seen on the owner's X2D). The project base is the writer's single-filament default
(the ``pa_pattern`` scaffold, as for the bare Flow Rate templates); with more than
one filament, every list whose key is a filament preset option is repeated per filament.
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from backend.app.services.calib_3mf_writer import ObjectOverride, write_calibration_3mf

#: ``SuggestedConfigCalibPAPattern``.
_GENERAL_SUGGESTED_MIN_SPEED = 100.0

#: BS ``s_keys_names_NozzleVolumeType`` for our volume types; Hybrid is matched as Standard
#: (``DynamicPrintConfig::get_index_for_extruder``).
_VOLUME_NAMES = {
    "standard": "Standard",
    "high_flow": "High Flow",
    "tpu_high_flow": "TPU High Flow",
    "e3d_high_flow": "E3D High Flow",
    "tpu285": "TPU285",
    "hybrid": "Standard",
}


@dataclass(frozen=True)
class AutoPaFilament:
    """One calibrated filament: the template object it prints on and what it needs."""

    model_index: int
    extruder_id: int  # physical
    color: str
    filament_id: str
    max_volumetric_speed: float


def nozzle_volume_name(volume_type: str) -> str:
    return _VOLUME_NAMES.get(volume_type, "Standard")


def mm3_per_mm(width: float, height: float) -> float:
    """BS ``Flow::mm3_per_mm`` of a plain extrusion: a rectangle with round ends."""
    return height * (width - height * (1.0 - math.pi / 4.0))


def find_optimal_pa_speed(
    outer_wall_speed: float, max_volumetric_speed: float, line_width: float, layer_height: float
) -> float:
    """BS ``CalibPressureAdvance::find_optimal_PA_speed``."""
    speed = min(
        max(_GENERAL_SUGGESTED_MIN_SPEED, outer_wall_speed),
        max_volumetric_speed / mm3_per_mm(line_width, layer_height),
    )
    return float(math.floor(speed))


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def process_variant_index(process: dict, *, logic_extruder_id: int, extruder_type: str, volume_type: str) -> int:
    """BS ``get_index_for_extruder_parameter`` for a print option: the position whose
    ``print_extruder_variant`` is ``"<extruder type> <volume type>"`` and whose
    ``print_extruder_id`` is ``logic + 1``; 0 for a preset without variants."""
    variants = _as_list(process.get("print_extruder_variant"))
    ids = _as_list(process.get("print_extruder_id"))
    wanted = f"{extruder_type} {nozzle_volume_name(volume_type)}"
    for index, variant in enumerate(variants):
        if variant != wanted:
            continue
        if ids:
            try:
                if int(ids[index]) != logic_extruder_id + 1:
                    continue
            except (ValueError, IndexError):
                continue
        return index
    return 0


def filament_max_volumetric_speed(filament: dict, *, extruder_type: str, volume_type: str) -> float | None:
    """The filament preset's ``filament_max_volumetric_speed`` for this extruder variant
    (Studio's ``get_preset_info``; filament options match ``filament_extruder_variant``
    alone), the first value for a preset without variants, None when absent."""
    values = _as_list(filament.get("filament_max_volumetric_speed"))
    if not values:
        return None
    variants = _as_list(filament.get("filament_extruder_variant"))
    wanted = f"{extruder_type} {nozzle_volume_name(volume_type)}"
    index = variants.index(wanted) if wanted in variants else 0
    try:
        return float(values[min(index, len(values) - 1)])
    except ValueError:
        return None


def apply_auto_pa_process_overrides(process_json: str, *, nozzle_diameter: float) -> str:
    """The process part of ``set_for_auto_pa_model_and_config``."""
    try:
        data = json.loads(process_json)
    except (ValueError, TypeError):
        return process_json
    if not isinstance(data, dict):
        return process_json
    first_layer = 0.2 if abs(nozzle_diameter - 0.2) < 1e-6 else 0.25
    data["initial_layer_print_height"] = f"{first_layer:g}"
    data["layer_height"] = "0.2"
    data["initial_layer_speed"] = ["30"]
    data["line_width"] = f"{nozzle_diameter * 112.5 / 100:g}"
    data["initial_layer_line_width"] = f"{nozzle_diameter * 140 / 100:g}"
    data["skirt_loops"] = "0"
    data["wall_loops"] = "3"
    data["brim_type"] = "no_brim"
    data["wall_generator"] = "arachne"
    data["enable_prime_tower"] = "0"
    data["enable_wrapping_detection"] = "0"
    return json.dumps(data)


def object_outer_wall_speeds(
    process: dict,
    *,
    logic_extruder_id: int,
    extruder_type: str,
    volume_type: str,
    max_volumetric_speed: float,
    line_width: float,
    layer_height: float,
) -> list[str]:
    """``outer_wall_speed`` for one object: the process's list with its own variant set to
    the optimal PA speed. ``outer_wall_speed`` is read from the preset before Studio's
    overrides, the line width and layer height after them, as Studio does."""
    speeds = [str(v) for v in _as_list(process.get("outer_wall_speed"))] or ["200"]
    index = process_variant_index(
        process, logic_extruder_id=logic_extruder_id, extruder_type=extruder_type, volume_type=volume_type
    )
    index = min(index, len(speeds) - 1)
    # Studio reads the full config's value for the extruder — the same variant.
    try:
        current = float(speeds[index])
    except ValueError:
        current = 200.0
    speeds[index] = f"{find_optimal_pa_speed(current, max_volumetric_speed, line_width, layer_height):g}"
    return speeds


# -- the template -------------------------------------------------------------

_ITEM = re.compile(r"<item\b([^>]*)/>")
_COMPONENT = re.compile(r"<component\b([^>]*)/>")
_ATTR = re.compile(r'([\w:]+)="([^"]*)"')
_VERTEX = re.compile(r'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"')


def _attrs(text: str) -> dict[str, str]:
    return dict(_ATTR.findall(text))


def _matrix(transform: str | None) -> list[float]:
    vals = [float(v) for v in (transform or "1 0 0 0 1 0 0 0 1 0 0 0").split()]
    return vals if len(vals) == 12 else [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]


def _apply(m: list[float], p: tuple[float, float, float]) -> tuple[float, float, float]:
    """3MF row-vector transform: p' = p · M (3×3) + t."""
    x, y, z = p
    return (
        x * m[0] + y * m[3] + z * m[6] + m[9],
        x * m[1] + y * m[4] + z * m[7] + m[10],
        x * m[2] + y * m[5] + z * m[8] + m[11],
    )


def template_objects(zf: zipfile.ZipFile) -> list[str]:
    """The template's model object ids in order — Studio's ``model.objects`` index."""
    top = zf.read("3D/3dmodel.model").decode("utf-8")
    return [m.group(1) for m in re.finditer(r'<object id="(\d+)"[^>]*type="model"', top)]


def _model_bbox_xy(zf: zipfile.ZipFile) -> tuple[float, float, float, float]:
    """``Model::bounding_box`` in x/y over every build item (printable or not)."""
    top = zf.read("3D/3dmodel.model").decode("utf-8")
    components: dict[str, list[dict]] = {}
    for m in re.finditer(r'<object id="(\d+)"[^>]*>(.*?)</object>', top, re.S):
        components[m.group(1)] = [_attrs(c) for c in _COMPONENT.findall(m.group(2))]
    mesh_cache: dict[tuple[str, str], list[tuple[float, float, float]]] = {}

    def vertices(path: str, object_id: str) -> list[tuple[float, float, float]]:
        key = (path, object_id)
        if key not in mesh_cache:
            text = zf.read(path.lstrip("/")).decode("utf-8")
            body = re.search(rf'<object id="{object_id}"[^>]*>(.*?)</object>', text, re.S)
            mesh_cache[key] = [
                (float(x), float(y), float(z)) for x, y, z in _VERTEX.findall(body.group(1) if body else "")
            ]
        return mesh_cache[key]

    xs: list[float] = []
    ys: list[float] = []
    for item in _ITEM.findall(top):
        a = _attrs(item)
        item_m = _matrix(a.get("transform"))
        for comp in components.get(a.get("objectid", ""), []):
            comp_m = _matrix(comp.get("transform"))
            for v in vertices(comp.get("p:path", ""), comp.get("objectid", "")):
                x, y, _ = _apply(item_m, _apply(comp_m, v))
                xs.append(x)
                ys.append(y)
    if not xs:
        raise ValueError("auto_pa_line template has no geometry")
    return min(xs), max(xs), min(ys), max(ys)


def _plate_filament_maps(text: str, filament_map: list[str]) -> str:
    """The plate's own filament map, set to the calibrated one.

    Studio slices on a fresh plate, so the map comes from its full config alone. The
    CLI instead reads the plate's ``filament_maps`` from ``model_settings.config``
    and prefers it in Manual mode — the dual template ships ``1 1 1 1 2 2 2 2``,
    which would send a right-extruder filament to the left one.
    """

    def plate(m: re.Match) -> str:
        body = m.group(0)
        body = re.sub(r'\n\s*<metadata key="filament_maps?" value="[^"]*"/>', "", body)
        body = re.sub(r'\n\s*<metadata key="filament_map_mode" value="[^"]*"/>', "", body)
        anchor = re.search(r'\n(\s*)<metadata key="plater_id"[^>]*/>', body)
        if anchor is None:
            return body
        indent = anchor.group(1)
        rows = (
            f'\n{indent}<metadata key="filament_map_mode" value="Manual"/>'
            f'\n{indent}<metadata key="filament_maps" value="{" ".join(filament_map)}"/>'
        )
        return body[: anchor.end()] + rows + body[anchor.end() :]

    return re.sub(r"<plate>.*?</plate>", plate, text, flags=re.DOTALL)


def _prepare_template(
    template: bytes, *, printable_ids: set[str], shift: tuple[float, float], filament_map: list[str]
) -> bytes:
    """Per-item ``printable`` and the plate-centring shift; every ``extruder`` row
    removed (objects' re-set per calibrated object); the plate's filament map set to ours."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(template)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "3D/3dmodel.model":
                text = data.decode("utf-8")

                def item(m: re.Match) -> str:
                    a = _attrs(m.group(1))
                    t = _matrix(a.get("transform"))
                    t[9] += shift[0]
                    t[10] += shift[1]
                    body = re.sub(r'\stransform="[^"]*"', "", m.group(1))
                    body = re.sub(r'\sprintable="[^"]*"', "", body)
                    printable = "1" if a.get("objectid") in printable_ids else "0"
                    return f'<item{body} transform="{" ".join(f"{v:.9g}" for v in t)}" printable="{printable}"/>'

                data = _ITEM.sub(item, text).encode("utf-8")
            elif name == "Metadata/model_settings.config":
                text = data.decode("utf-8")
                # Studio sets each calibrated object's extruder and erases its parts' own
                # (the template's parts name 1 / 2); the object rows are re-set by override.
                text = re.sub(r'\n\s*<metadata key="extruder" value="[^"]*"/>', "", text)
                data = _plate_filament_maps(text, filament_map).encode("utf-8")
            elif name == "Metadata/project_settings.config":
                # Not carried: the writer composes the single-filament default base.
                continue
            dst.writestr(name, data)
    return out.getvalue()


def _repeat_filament_lists(count: int, filament_option_keys) -> dict:
    """The single-filament base's filament-option lists, one block per filament."""
    from backend.app.services.calib_3mf_writer import _read_pa_pattern_project_settings

    base = json.loads(_read_pa_pattern_project_settings())
    return {
        key: list(value) * count
        for key, value in base.items()
        if key in filament_option_keys and isinstance(value, list)
    }


def build_auto_pa_line_3mf(
    *,
    asset_path: Path,
    filaments: list[AutoPaFilament],
    outer_wall_speeds: dict[int, list[str]],
    extruder_count: int,
    physical_extruder_map: list[int],
    nozzle_volume_type: str,
    bed_bbox: tuple[float, float, float, float],
    bed_type: str | None = None,
    filament_option_keys: set[str] | frozenset[str] = frozenset(),
) -> bytes:
    """Bake the ``auto_pa_line_*`` template for the calibrated filaments.

    ``filaments`` in any order — they are numbered 1.. by ``model_index``, as Studio
    sorts them. ``outer_wall_speeds`` maps a model index to its object's list.
    ``bed_bbox`` is ``(origin_x, origin_y, size_x, size_y)``.
    """
    ordered = sorted(filaments, key=lambda f: f.model_index)
    template = asset_path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(template)) as zf:
        object_ids = template_objects(zf)
        min_x, max_x, min_y, max_y = _model_bbox_xy(zf)
    for f in ordered:
        if not 0 <= f.model_index < len(object_ids):
            raise ValueError(f"model index {f.model_index} outside the template's {len(object_ids)} objects")
    origin_x, origin_y, size_x, size_y = bed_bbox
    shift = (
        origin_x + size_x / 2 - (min_x + max_x) / 2,
        origin_y + size_y / 2 - (min_y + max_y) / 2,
    )

    def extruder_index(physical: int) -> int:
        for index, value in enumerate(physical_extruder_map):
            if value == physical:
                return index
        return 0

    volumes = ["Standard"] * max(1, extruder_count)
    filament_map = []
    for f in ordered:
        idx = extruder_index(f.extruder_id)
        filament_map.append(str(idx + 1))
        if idx < len(volumes):
            volumes[idx] = nozzle_volume_name(nozzle_volume_type)

    printable_ids = {object_ids[f.model_index] for f in ordered}
    prepared = _prepare_template(template, printable_ids=printable_ids, shift=shift, filament_map=filament_map)

    overrides = [
        ObjectOverride(
            object_id=int(object_ids[f.model_index]),
            config={
                "extruder": str(number),
                "outer_wall_speed": ",".join(outer_wall_speeds.get(f.model_index, [])) or "200",
            },
        )
        for number, f in enumerate(ordered, start=1)
    ]
    project_patch = {
        "filament_map_mode": "Manual",
        "filament_map": filament_map,
        "nozzle_volume_type": volumes,
        "filament_colour": [f.color or "#000000" for f in ordered],
        "filament_ids": [f.filament_id for f in ordered],
        "multi_nozzle_diameter_mode": "0",
        "filament_diameter_map": [""] * len(ordered),
        # The base's one-filament matrix would stand for N filaments on one extruder;
        # absent, the CLI computes it with Studio's own calculator.
        "flush_volumes_matrix": None,
    }
    if len(ordered) > 1:
        project_patch = {**_repeat_filament_lists(len(ordered), filament_option_keys), **project_patch}
    return write_calibration_3mf(
        geometry_bytes=prepared,
        geometry_kind="3mf",
        object_overrides=overrides,
        project_settings_patch=project_patch,
        bed_type=bed_type,
        output_filename="auto_pa_line.3mf",
    )
