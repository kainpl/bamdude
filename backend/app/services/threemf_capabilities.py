"""3MF capabilities probe shared by archive + library viewer endpoints.

Both ``GET /api/v1/archives/{id}/capabilities`` and the library-side
``GET /api/v1/library/files/{id}/capabilities`` answer the same set of
questions before opening the 3D / G-code viewer:

- Does the file carry a viewable mesh?
- Does it carry G-code?
- What's the bed size to draw under the model?
- What filament colours should toolchanger segments paint with?

The archive route grew this logic inline in 2024 and the library route
went without it (defaulting bed size to 256x256x256, wrong for A1 mini /
H2D). Pulling it into a service so the two routes share a single
extractor — fewer surfaces to keep in sync when Bambu adds a new printer
config field.
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import defusedxml.ElementTree as ET

from backend.app.services.library_helpers import names_carry_sliced_gcode
from backend.app.utils.mixed_filaments import plate_mix_components, slice_info_mix_colours
from backend.app.utils.threemf_tools import ZIP_READ_ERRORS, extract_build_volume_from_3mf, slice_filament_is_used

# X1/P1/A1 family default. Matches the slicer's curr_bed_type fallback —
# a sensible "if we couldn't read it, assume the most common Bambu" guess.
_DEFAULT_VOLUME = {"x": 256, "y": 256, "z": 256}


@dataclass
class ThreeMfCapabilities:
    """Probe result for a 3MF (and optional paired source 3MF).

    Mesh presence is reported as two granular flags rather than a
    single ``has_model`` boolean so callers can apply their own policy:
    the archive route only wants to show the 3D-model tab when an
    unsliced source 3MF is available (``has_mesh_in_source``), because
    a sliced container's embedded mesh is already rasterised into the
    G-code preview and re-rendering it under "3D Model" is misleading.
    The legacy ``has_model`` property keeps the OR-combined signal for
    callers that don't care.
    """

    has_mesh_in_primary: bool = False
    # Only set when a source path was supplied AND was a readable 3MF.
    # ``False`` for both "no source supplied" and "source supplied but
    # no mesh found inside" — callers needing to distinguish should
    # combine with their own ``source_path is not None`` check.
    has_mesh_in_source: bool = False
    has_gcode: bool = False
    build_volume: dict = field(default_factory=lambda: dict(_DEFAULT_VOLUME))
    filament_colors: list[str] = field(default_factory=list)

    @property
    def has_model(self) -> bool:
        """Combined OR — mesh present anywhere. Use the granular flags
        when the policy is stricter than "any mesh anywhere"."""
        return self.has_mesh_in_primary or self.has_mesh_in_source


PRINTED_3MF_WITHOUT_MODEL_DETAIL = (
    "This file is a print file without a 3D model: the slicer that made it kept only the G-code. "
    "It cannot be sliced again. Slice the original project file instead."
)
PRINTED_ARCHIVE_WITHOUT_MODEL_DETAIL = (
    "This archive has only the printed file, which has no 3D model: the slicer that made it kept only the "
    "G-code. Attach the original project file with Upload Source 3MF, then slice again."
)


def _part_has_mesh(zf: zipfile.ZipFile, name: str) -> bool:
    """Whether one ``.model`` entry carries geometry: read up to the first vertex, never held whole."""
    with zf.open(name) as part:
        tail = b""
        while chunk := part.read(256 * 1024):
            window = tail + chunk
            if b"<vertex" in window or b"<mesh" in window:
                return True
            tail = chunk[-8:]
    return False


def _file_has_mesh_data(zf: zipfile.ZipFile, names: list[str]) -> bool:
    """Look for any ``.model`` entry that carries actual geometry."""
    for name in names:
        if not name.endswith(".model"):
            continue
        try:
            if _part_has_mesh(zf, name):
                return True
        except Exception:  # noqa: BLE001 — corrupt entries shouldn't break the probe
            continue
    return False


def printed_3mf_without_model(source: bytes | Path) -> bool:
    """Whether ``source`` is a sliced 3MF that carries no 3D model (upstream #4065).

    A print file saved by Bambu Studio or downloaded from a printer keeps the
    plate G-code but empties ``3D/3dmodel.model`` (no objects, an empty
    ``<build/>``). The slicer reports such a file as "empty", so it cannot be
    sliced again; only the original project file can. False for anything that
    is not a sliced 3MF, that still has a mesh in any model part, or that
    cannot be read: the slicer answers for those, as it always did.

    The slice doors refuse by it, and the archive's capabilities tell the
    Slice dialog the same (``sliceable``).
    """
    try:
        with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source) as zf:
            names = zf.namelist()
            return names_carry_sliced_gcode(names) and not any(
                _part_has_mesh(zf, name) for name in names if name.endswith(".model")
            )
    except (*ZIP_READ_ERRORS, KeyError, RuntimeError):
        return False


def _parse_project_settings(zf: zipfile.ZipFile, names: list[str]) -> tuple[dict, list[str]]:
    """Read ``Metadata/project_settings.config`` for build volume + colours.

    Returns ``(volume, colors)``. Either field may be empty / default
    when the config isn't present or the relevant key is missing —
    callers fall back to the previous best signal.
    """
    # The bed: its size, decimals and an origin below 0 included, read by the one helper
    # the plates answers use too (upstream #3813).
    volume = extract_build_volume_from_3mf(zf) or dict(_DEFAULT_VOLUME)
    colors: list[str] = []
    if "Metadata/project_settings.config" not in names:
        return volume, colors

    try:
        config_data = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
    except Exception:  # noqa: BLE001 — malformed JSON, treat as missing
        return volume, colors
    if not isinstance(config_data, dict):
        return volume, colors

    raw_colors = config_data.get("filament_colour") or []
    if isinstance(raw_colors, list):
        colors = [c for c in raw_colors if isinstance(c, str) and c]

    return volume, colors


def _parse_slice_info_colors(zf: zipfile.ZipFile, names: list[str]) -> list[str]:
    """Read tool/extruder colours from ``Metadata/slice_info.config``.

    These are the actual filaments used in the print, indexed by tool
    ID (1-based in the file, returned 0-based). Used for G-code preview
    where toolchanger segments need consistent colours per extruder slot.
    """
    if "Metadata/slice_info.config" not in names:
        return []
    try:
        root = ET.fromstring(zf.read("Metadata/slice_info.config").decode("utf-8"))
    except Exception:  # noqa: BLE001 — malformed XML, treat as missing
        return []

    filament_map: dict[int, str] = {}
    components = plate_mix_components(root)
    for f in root.findall(".//filament"):
        fid = f.get("id")
        fcolor = f.get("color")
        try:
            used_amount = float(f.get("used_g", "0"))
        except (ValueError, TypeError):
            used_amount = 0
        # The preview colours of what the G-code switches to: a support filament the slicer
        # weighs at 0.00 g and marks used keeps its colour (upstream #3939).
        if fid is None or not fcolor or not slice_filament_is_used(f, used_amount, mix_components=components):
            continue
        try:
            tool_id = int(fid) - 1
        except ValueError:
            continue
        if tool_id >= 0:
            filament_map[tool_id] = fcolor
    # An object on a mix is drawn in the mix's colour, never the default green (G01·Н §8).
    for slot, colour in slice_info_mix_colours(root).items():
        filament_map.setdefault(slot - 1, colour)

    if not filament_map:
        return []
    max_tool = max(filament_map.keys())
    return [filament_map.get(i, "#00AE42") for i in range(max_tool + 1)]


def extract_3mf_capabilities(
    *,
    primary_path: Path,
    source_path: Path | None = None,
) -> ThreeMfCapabilities:
    """Inspect a 3MF (and optionally a paired source 3MF) for viewer capabilities.

    ``primary_path`` is the file the user actually opened — usually a
    sliced ``.gcode.3mf`` for archives or a library-stored 3MF.
    ``source_path`` (archive-only) points at the unsliced upstream 3MF
    when one is preserved alongside; mesh data + per-toolhead colours
    are preferred from there because the source contains the cleanest
    geometry and the original colour assignments.

    Returns a populated :class:`ThreeMfCapabilities`. Bad zips don't
    raise — the caller gets the default volume + empty colour list,
    which is the same behaviour as a 3MF without the relevant metadata.
    """
    caps = ThreeMfCapabilities()

    # 1. Source 3MF first (if supplied + readable). Mesh + colours +
    # volume from here win over the sliced container's metadata.
    if source_path is not None and source_path.exists():
        try:
            with zipfile.ZipFile(source_path, "r") as zf:
                names = zf.namelist()
                if _file_has_mesh_data(zf, names):
                    caps.has_mesh_in_source = True
                src_volume, src_colors = _parse_project_settings(zf, names)
                if src_colors:
                    caps.filament_colors = src_colors
                if src_volume != _DEFAULT_VOLUME:
                    caps.build_volume = src_volume
        except zipfile.BadZipFile:
            pass

    # 2. Primary 3MF for G-code presence + mesh / volume / colours.
    try:
        with zipfile.ZipFile(primary_path, "r") as zf:
            names = zf.namelist()

            caps.has_gcode = names_carry_sliced_gcode(names)
            caps.has_mesh_in_primary = _file_has_mesh_data(zf, names)

            slice_colors = _parse_slice_info_colors(zf, names)

            # Build volume + project colours fallback if the source pass
            # didn't supply them.
            if caps.build_volume == _DEFAULT_VOLUME:
                pri_volume, pri_colors = _parse_project_settings(zf, names)
                if pri_volume != _DEFAULT_VOLUME:
                    caps.build_volume = pri_volume
                if not caps.filament_colors and pri_colors:
                    caps.filament_colors = pri_colors

            if not caps.filament_colors and slice_colors:
                caps.filament_colors = slice_colors
    except zipfile.BadZipFile:
        # Surface a clear error to the caller — the route handler
        # decides whether to 4xx or fall back.
        raise

    return caps
