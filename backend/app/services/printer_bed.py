"""Absolute build-plate bounds for pre-slice manual-placement validation."""

from __future__ import annotations

import json
import math
import re
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO

_BED_POINT = re.compile(r"^\s*(\S+)x(\S+)\s*$")


Bounds = tuple[float, float, float, float]

# What a printer's profile, and a project made for it, say of the bed.
BED_KEYS = (
    "printable_area",
    "printable_height",
    "bed_exclude_area",
    "extruder_printable_area",
    "extruder_printable_height",
)

# What they say of the room the head needs (Bambu Studio's names, then OrcaSlicer's own). A plate printed object
# by object is laid out anew by both slicers when the file's numbers are not the preset's, and they compare a
# float with a double: 47.4 mm is never itself. A file that says none of it is left as it lies.
HEAD_KEYS = (
    "extruder_clearance_height_to_rod",
    "extruder_clearance_height_to_lid",
    "extruder_clearance_max_radius",
    "extruder_clearance_dist_to_rod",
    "extruder_clearance_radius",
)


@dataclass(frozen=True)
class BedShape:
    """What of a printer's bed decides where a slicer puts a project made for another printer.

    ``exclude_area``: the points as the profile lists them; both slicers compare the lists.
    ``shared_centre``: of the area every extruder reaches, for a printer with several.
    """

    bounds: Bounds
    height: float | None = None
    exclude_area: tuple[str, ...] = ()
    shared_centre: tuple[float, float] | None = None

    @property
    def size(self) -> tuple[float, float]:
        return self.bounds[2] - self.bounds[0], self.bounds[3] - self.bounds[1]

    @property
    def exclude_size(self) -> tuple[float, float]:
        points = _points(self.exclude_area)
        if points is None or len(points) < 4:
            return 0.0, 0.0
        return points[2][0] - points[0][0], points[2][1] - points[0][1]


def _points(value: object) -> list[tuple[float, float]] | None:
    points = []
    for point in _point_strings(value):
        match = _BED_POINT.fullmatch(point)
        try:
            x, y = (float(number) for number in match.groups()) if match else (math.nan, math.nan)
        except ValueError:
            return None
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        points.append((x, y))
    return points


def _shared_centre(areas: object, size: tuple[float, float]) -> tuple[float, float] | None:
    """The centre of what every extruder reaches (``extruder_printable_area``: one polygon per extruder)."""
    if not isinstance(areas, list) or len(areas) < 2:
        return None
    low, high = [0.0, 0.0], list(size)
    for area in areas:
        points = _points(area)
        if not points:
            return None
        for axis in (0, 1):
            low[axis] = max(low[axis], min(point[axis] for point in points))
            high[axis] = min(high[axis], max(point[axis] for point in points))
    return ((low[0] + high[0]) / 2, (low[1] + high[1]) / 2) if low[0] < high[0] and low[1] < high[1] else None


def bed_shape_from_profile(profile: object) -> BedShape | None:
    """The bed of a resolved profile or a project's settings; ``None`` where the size is not said."""
    bounds = bed_bounds_from_profile(profile)
    if bounds is None or not isinstance(profile, dict):
        return None
    raw_height = profile.get("printable_height")
    try:
        height = float(raw_height[0] if isinstance(raw_height, list) and raw_height else raw_height)
    except (TypeError, ValueError):
        height = None
    return BedShape(
        bounds,
        height if height and math.isfinite(height) else None,
        tuple(point.strip() for point in _point_strings(profile.get("bed_exclude_area")) if point.strip()),
        _shared_centre(profile.get("extruder_printable_area"), (bounds[2] - bounds[0], bounds[3] - bounds[1])),
    )


def _point_strings(value: object) -> Iterator[str]:
    """Accept both Bambu's list and Orca's comma-separated bed_shape."""
    if isinstance(value, str):
        yield from value.split(",")
    elif isinstance(value, list | tuple):
        for entry in value:
            yield from _point_strings(entry)


def bed_bounds_from_profile(profile: object) -> tuple[float, float, float, float] | None:
    """Return finite absolute ``minX,minY,maxX,maxY`` in millimetres.

    No build-volume default is invented here: a missing or malformed profile
    must not approve placement against a bed other than the selected printer's.
    """
    if isinstance(profile, str):
        try:
            profile = json.loads(profile)
        except (json.JSONDecodeError, TypeError):
            return None
    if not isinstance(profile, dict):
        return None
    for key in ("printable_area", "bed_shape"):
        points: list[tuple[float, float]] = []
        for point in _point_strings(profile.get(key)):
            match = _BED_POINT.fullmatch(point)
            if not match:
                return None
            try:
                x, y = (float(value) for value in match.groups())
            except ValueError:
                return None
            if not math.isfinite(x) or not math.isfinite(y):
                return None
            points.append((x, y))
        if len(points) >= 3:
            min_x = min(point[0] for point in points)
            max_x = max(point[0] for point in points)
            min_y = min(point[1] for point in points)
            max_y = max(point[1] for point in points)
            if max_x > min_x and max_y > min_y:
                return min_x, min_y, max_x, max_y
    return None


def project_settings(model_bytes: bytes) -> dict:
    """A 3MF's own slicing settings; empty when it has none that can be read."""
    try:
        with zipfile.ZipFile(BytesIO(model_bytes)) as archive:
            settings = json.loads(archive.read("Metadata/project_settings.config"))
    except (zipfile.BadZipFile, KeyError, json.JSONDecodeError, UnicodeDecodeError, zlib.error, OSError, RuntimeError):
        return {}
    return settings if isinstance(settings, dict) else {}


def bed_bounds_from_3mf(model_bytes: bytes) -> tuple[float, float, float, float] | None:
    """Read the bed selected by a 3MF's embedded slicing settings."""
    return bed_bounds_from_profile(project_settings(model_bytes))
