"""An STL moved by hand, as the one-object project the slicer gets instead of it.

Both slicers put an STL in the middle of the bed by themselves. Told not to, they keep its place but lose
the object: the sliced file then names none, so a print of it has no parts to count and nothing to skip.
A project says where its object stands, and the slicers keep both.
"""

from __future__ import annotations

import io
import json
import zipfile
from xml.sax.saxutils import quoteattr

import numpy as np

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    '<Default Extension="config" ContentType="text/xml"/></Types>'
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>'
)
# What the project says of the printer: Bambu Studio crashes on a project that names none, and a bed other
# than the slice's own would have the plate moved.
_PRINTER_KEYS = (
    "printable_area",
    "printable_height",
    "bed_exclude_area",
    "extruder_printable_area",
    "extruder_printable_height",
    "printer_model",
    "printer_variant",
    "nozzle_diameter",
)


def _mesh_xml(vertices: np.ndarray, faces: np.ndarray) -> str:
    # The slicers join an STL's corners when they load it, and take a project's mesh as it is.
    points, index = np.unique(np.asarray(vertices, dtype=np.float32), axis=0, return_inverse=True)
    triangles = index.reshape(-1)[np.asarray(faces)]
    flat = (
        (triangles[:, 0] == triangles[:, 1])
        | (triangles[:, 1] == triangles[:, 2])
        | (triangles[:, 0] == triangles[:, 2])
    )
    corners = "".join(f'<vertex x="{x:.9g}" y="{y:.9g}" z="{z:.9g}"/>' for x, y, z in points.tolist())
    sides = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in triangles[~flat].tolist())
    return f"<mesh><vertices>{corners}</vertices><triangles>{sides}</triangles></mesh>"


def stl_project(
    vertices: np.ndarray, faces: np.ndarray, *, name: str, printer: dict, process: str, filaments: list[str]
) -> bytes:
    """A project of one plate with the mesh where its coordinates put it.

    ``printer``: the resolved profile of the slice; ``process`` and ``filaments``: the names of the others.
    """
    settings = {key: printer[key] for key in _PRINTER_KEYS if key in printer}
    settings |= {
        "printer_settings_id": str(printer.get("name") or printer.get("printer_settings_id") or ""),
        "print_settings_id": process,
        "filament_settings_id": filaments,
        "filament_colour": ["#FFFFFF"] * len(filaments),
    }
    title = quoteattr(name)
    model = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">\n'
        ' <metadata name="Application">BambuStudio-02.00.00.00</metadata>\n'
        ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
        f' <resources><object id="1" type="model">{_mesh_xml(vertices, faces)}</object>\n'
        '  <object id="2" type="model"><components><component objectid="1"/></components></object></resources>\n'
        ' <build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/></build>\n</model>\n'
    )
    parts = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n'
        f'  <object id="2">\n    <metadata key="name" value={title}/>\n    <metadata key="extruder" value="1"/>\n'
        f'    <part id="1" subtype="normal_part">\n      <metadata key="name" value={title}/>\n    </part>\n  </object>\n'
        '  <plate>\n    <metadata key="plater_id" value="1"/>\n    <metadata key="plater_name" value=""/>\n'
        '    <metadata key="locked" value="false"/>\n    <model_instance>\n'
        '      <metadata key="object_id" value="2"/>\n      <metadata key="instance_id" value="0"/>\n'
        '      <metadata key="identify_id" value="100"/>\n    </model_instance>\n  </plate>\n</config>\n'
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("_rels/.rels", _RELS)
        zf.writestr("3D/3dmodel.model", model)
        zf.writestr("Metadata/project_settings.config", json.dumps(settings))
        zf.writestr("Metadata/model_settings.config", parts)
    return out.getvalue()
