"""The bytes of a project «Assemble project» writes, without the packing service."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import numpy as np
from platenest.bambu3mf import Instance, MeshObject, write_project

from backend.app.services.assembly import record as rec

_REF = {"source": "standard", "id": "X"}
_VERTICES = np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 10]], dtype=float)
_TRIANGLES = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [0, 3, 2]])


def assembled_bytes(
    plates: Sequence[Mapping[str, int]],
    *,
    whole_set: Sequence[Mapping[str, int]] | None = None,
    material: str = "PLA",
    layer: str = "0.2",
    title: str = "jar",
    set_id: str = "c" * 32,
    extra: Mapping[str, bytes] | None = None,
) -> bytes:
    """A project of these plates, each ``object name → copies``. ``whole_set`` – the plates of every file
    written together with this one («a file per plate»): its record names them all."""
    of_set = whole_set or plates
    names = list(dict.fromkeys(name for plate in of_set for name in plate))
    record = rec.AssemblyRecord(
        set_id=set_id,
        base_name=title,
        parts=tuple(rec.PartInput(name, sum(p.get(name, 0) for p in of_set), False, "as_is") for name in names),
        printer=rec.PrinterInput(_REF, _REF, _REF, 1, "X1"),
        layout=rec.LayoutInput(2.0, 90, True, whole_set is not None),
        plates=tuple(
            {"plate": n, "counts": {str(names.index(name)): count for name, count in plate.items()}, "fill": False}
            for n, plate in enumerate(of_set)
        ),
    )
    settings = {"layer_height": layer, "filament_type": [material], "filament_colour": ["#FFFFFF"]}
    return write_project(
        [MeshObject(name, _VERTICES, _TRIANGLES) for name in names],
        [
            Instance(names.index(name), number, 20.0 + 15 * copy, 20.0, 0.0)
            for number, plate in enumerate(plates)
            for name, count in plate.items()
            for copy in range(count)
        ],
        bed_size=(256.0, 256.0),
        project_settings=json.dumps(settings).encode(),
        title=title,
        extra_files={rec.RECORD_MEMBER: rec.dump(record), **(extra or {})},
    )
