"""Hand-built 3MFs with Bambu Studio's mixed filaments (G01·Н).

A mix is a project slot whose ``filament_is_mixed`` is ``"1"``; its recipe is
one entry per slot in ``Metadata/project_settings.config`` (index = slot − 1),
the keys and value formats as Bambu Studio 02.09.02.62 writes them (and as the
package's measurements wrote them, ``measure_mixed.py``). A sliced file also
lists, per plate, the physical slots as ``<filament>`` and the mixes the plate
prints as ``<mixed_filament id type color components>`` in
``Metadata/slice_info.config``, and carries ``Metadata/plate_N.gcode``.

No slicer runs here: the readers are checked against the format, not against
themselves.
"""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from io import BytesIO


@dataclass
class MixSpec:
    """A mix in slot ``slot`` of ``components``; strings exactly as written."""

    slot: int
    components: str
    ratios: str = ""
    gradient: bool = False
    gradient_range: str = ""
    curve: str = ""
    per_part: bool = False
    colour_type: str = ""


@dataclass
class SlicedPlate:
    """One ``<plate>`` of ``slice_info.config``."""

    index: int
    filaments: list[tuple[int, float]] = field(default_factory=list)  # (slot, used grams)
    mixes: list[tuple[int, str, str, str]] = field(default_factory=list)  # (id, type, color, components)


def project_settings(
    *,
    slots: int,
    mixes: list[MixSpec] = (),
    colours: list[str] | None = None,
    types: list[str] | None = None,
    extra: dict | None = None,
) -> dict:
    """``project_settings.config`` of a ``slots``-slot project with ``mixes``."""
    by_slot = {mix.slot: mix for mix in mixes}
    project: dict = {
        "filament_settings_id": [f"Generic PLA @slot{n}" for n in range(1, slots + 1)],
        "filament_type": types or ["PLA"] * slots,
        "filament_colour": colours or [f"#{n:02X}{n:02X}{n:02X}" for n in range(1, slots + 1)],
    }
    if mixes:
        project["filament_is_mixed"] = ["1" if n in by_slot else "0" for n in range(1, slots + 1)]
        project["filament_mixed_components"] = [
            by_slot[n].components if n in by_slot else "" for n in range(1, slots + 1)
        ]
        project["filament_mixed_sublayer_ratios"] = [
            by_slot[n].ratios if n in by_slot else "" for n in range(1, slots + 1)
        ]
        project["filament_mixed_gradient"] = [
            "1" if n in by_slot and by_slot[n].gradient else "0" for n in range(1, slots + 1)
        ]
        project["filament_mixed_gradient_range"] = [
            by_slot[n].gradient_range if n in by_slot else "" for n in range(1, slots + 1)
        ]
        project["filament_mixed_gradient_curve"] = [
            by_slot[n].curve if n in by_slot else "" for n in range(1, slots + 1)
        ]
        project["filament_mixed_gradient_per_part"] = [
            "1" if n in by_slot and by_slot[n].per_part else "0" for n in range(1, slots + 1)
        ]
        project["filament_colour_type"] = [by_slot[n].colour_type if n in by_slot else "0" for n in range(1, slots + 1)]
    project.update(extra or {})
    return project


def model_settings(
    objects: dict[int, int], plates: dict[int, list[int]], parts: dict[int, list[int]] | None = None
) -> str:
    """``objects``: object id → its extruder; ``plates``: plater id → object ids."""
    xml = ["<config>"]
    for oid, extruder in objects.items():
        xml.append(f'<object id="{oid}"><metadata key="extruder" value="{extruder}"/>')
        for index, part_extruder in enumerate((parts or {}).get(oid, []), start=1):
            xml.append(f'<part id="{index}"><metadata key="extruder" value="{part_extruder}"/></part>')
        xml.append("</object>")
    for plater_id, object_ids in plates.items():
        xml.append(f'<plate><metadata key="plater_id" value="{plater_id}"/>')
        for oid in object_ids:
            xml.append(f'<model_instance><metadata key="object_id" value="{oid}"/></model_instance>')
        xml.append("</plate>")
    xml.append("</config>")
    return "".join(xml)


def slice_info(plates: list[SlicedPlate]) -> str:
    xml = ['<?xml version="1.0" encoding="UTF-8"?><config><header/>']
    for plate in plates:
        xml.append(f'<plate><metadata key="index" value="{plate.index}"/>')
        for slot, grams in plate.filaments:
            xml.append(f'<filament id="{slot}" type="PLA" color="#FFFFFF" used_m="0" used_g="{grams}"/>')
        for mix_id, mix_type, colour, components in plate.mixes:
            xml.append(f'<mixed_filament id="{mix_id}" type="{mix_type}" color="{colour}" components="{components}"/>')
        xml.append("</plate>")
    xml.append("</config>")
    return "".join(xml)


def build(
    *,
    project: dict | None = None,
    objects: dict[int, int] | None = None,
    plates: dict[int, list[int]] | None = None,
    parts: dict[int, list[int]] | None = None,
    sliced: list[SlicedPlate] | None = None,
    extra_members: dict[str, str | bytes] | None = None,
) -> bytes:
    """A 3MF of these members; ``sliced`` adds ``slice_info.config`` and a G-code per plate."""
    members: dict[str, str | bytes] = {}
    if project is not None:
        members["Metadata/project_settings.config"] = json.dumps(project, indent=4)
    if objects is not None:
        members["Metadata/model_settings.config"] = model_settings(objects, plates or {1: list(objects)}, parts)
    if sliced is not None:
        members["Metadata/slice_info.config"] = slice_info(sliced)
        for plate in sliced:
            members[f"Metadata/plate_{plate.index}.gcode"] = "; sliced\n"
    members.update(extra_members or {})
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def open_zip(data: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(BytesIO(data))
