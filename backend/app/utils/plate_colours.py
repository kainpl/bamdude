"""The one colour a sliced plate prints in, and whether a slice changed it (upstream #4065).

A plate that prints a single filament is pictured in that filament's colour,
and a picture carried over from the source file is stale once the slice gave
that filament another one. Read by main (which names the plates to redraw in
the preview command) and by the preview child (which draws them); no renderer
is imported here.
"""

from __future__ import annotations

import io
import json
import re
import zipfile

import defusedxml.ElementTree as ET

from backend.app.utils.mixed_filaments import plate_mix_components
from backend.app.utils.threemf_tools import slice_filament_is_used

_HEX_COLOUR = re.compile(r"#?([0-9A-Fa-f]{6})(?:[0-9A-Fa-f]{2})?")


def _normalised(value: object) -> str | None:
    """``#RRGGBB`` (upper case) of a ``#RRGGBB`` / ``#RRGGBBAA`` string, else None."""
    match = _HEX_COLOUR.fullmatch(value.strip()) if isinstance(value, str) else None
    return f"#{match.group(1).upper()}" if match else None


def single_filament_plates(zf: zipfile.ZipFile) -> dict[int, tuple[int, str]]:
    """``plate → (slot, #RRGGBB)`` of every plate ``slice_info.config`` says prints exactly one filament.

    A plate that prints a mix is never among them: its components are used
    whatever they weigh, so it counts as the several filaments it is.
    """
    try:
        root = ET.fromstring(zf.read("Metadata/slice_info.config"))
    except (KeyError, ET.ParseError, ValueError):
        return {}
    plates: dict[int, tuple[int, str]] = {}
    for plate in root.iter("plate"):
        components = plate_mix_components(plate)
        if components:
            continue
        index = next((m.get("value") for m in plate.findall("metadata") if m.get("key") == "index"), None)
        used: list[tuple[int, str | None]] = []
        try:
            plate_id = int(index or "")
            for filament in plate.findall("filament"):
                if slice_filament_is_used(filament, float(filament.get("used_g") or 0), mix_components=components):
                    used.append((int(filament.get("id") or ""), _normalised(filament.get("color"))))
        except ValueError:
            continue
        if len(used) == 1 and used[0][1] is not None:
            plates[plate_id] = (used[0][0], used[0][1])
    return plates


def _project_colours(threemf: bytes) -> list[str | None]:
    """``filament_colour`` of the sliced file's project settings, by slot (0-based); [] when unknown."""
    try:
        with zipfile.ZipFile(io.BytesIO(threemf)) as zf:
            settings = json.loads(zf.read("Metadata/project_settings.config"))
    except (KeyError, zipfile.BadZipFile, OSError, ValueError):
        return []
    colours = settings.get("filament_colour") if isinstance(settings, dict) else None
    return [_normalised(c) for c in colours] if isinstance(colours, list) else []


def recoloured_plates(sliced: bytes, source: bytes) -> list[int]:
    """The plates of ``sliced`` whose one filament the slice gave a colour other than ``source``'s.

    A source without a colour for that slot (an STL, a plain 3MF) says nothing
    either way and names no plate: a slicer's own render is better than ours.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(sliced)) as zf:
            plates = single_filament_plates(zf)
    except (zipfile.BadZipFile, OSError):
        return []
    before = _project_colours(source) if plates else []
    return sorted(
        plate
        for plate, (slot, colour) in plates.items()
        if 0 < slot <= len(before) and before[slot - 1] not in (None, colour)
    )
