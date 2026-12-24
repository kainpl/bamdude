"""Plate thumbnail injection for sliced 3MFs.

When the slicer CLI (Bambu Studio or OrcaSlicer in the docker sidecar)
produces a ``.gcode.3mf`` without ``Metadata/plate_N.png``, the archive
card has nothing to show. Both CLIs skip the plate-thumbnail render when
invoked with ``--slice --export-3mf`` headlessly — that render is a
GUI-side action that only fires in the desktop Studio. The
``--export-png`` flag exists but is mutually exclusive with
``--export-3mf`` and additionally needs a Wayland compositor in the
container, so we can't reach it from the sidecar's current invocation
shape.

This module fills the gap server-side: it parses the sliced 3MF, and
for every ``plate_N.gcode`` entry that doesn't have a matching
``plate_N.png`` it renders one from the embedded 3D model using the
same trimesh + matplotlib path as :mod:`backend.app.services.stl_thumbnail`,
then injects ``Metadata/plate_N.png`` (512x512) + ``Metadata/plate_N_small.png``
(128x128) into the zip. Best-effort: any failure (no model file,
trimesh can't parse, matplotlib render fails) returns the input bytes
unchanged so the slice flow itself never breaks.

BamDude layers this AFTER its own higher-fidelity STL-source preview
injection (``preview_transform.inject_source`` in the preview child): that path
renders plate_1 from the original STL when the slice came from a library
STL, so the checker here skips plate 1 and only fills the blanks it
leaves — STEP/STP sources, preview-less 3MF sources, and plates 2..N of
multi-plate slices.
"""

from __future__ import annotations

import io
import logging
import re
import time
import zipfile
from array import array
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field

from backend.app.services.preview_protocol import FACE_LIMIT
from backend.app.utils.plate_colours import single_filament_plates
from backend.app.utils.threemf_tools import repair_model_settings_xml

logger = logging.getLogger(__name__)


# Bambu Studio's plate covers. Match the dimensions BS uses on desktop so
# the rendered images flow through the same archive UI code paths without
# special-casing.
_PLATE_PNG_SIZE = 512
_PLATE_PNG_SMALL_SIZE = 128

# Mirror stl_thumbnail.py's palette so archive cards rendered through
# this path are visually consistent with the rest of BamDude's library
# thumbnails — same Bambu green on the same dark background.
_BAMBU_GREEN = "#00AE42"
_BACKGROUND_COLOR = "#1a1a1a"

# Lowest relative luminance a model colour is drawn with. Black or near-black
# filament on the dark background would leave an empty square, so such colours
# are lifted towards grey; the hue stays (upstream #4065).
_MIN_MODEL_LUMINANCE = 0.15

# A plate is redrawn only while this much of the attempt is left: the child ends
# at its deadline with nothing, and an old picture is better than none at all.
_REDRAW_RESERVE_NS = 30 * 10**9

# Past this many faces, after decimation and with every instance counted, the
# thumbnail is skipped. This renders in the preview child, whose contract caps
# a render at ``FACE_LIMIT`` faces (a failed simplification above it is a skip,
# never an unbounded fallback) under a fixed RSS limit — so the ceiling is that
# number, not upstream's in-process million (upstream 0eb083b3, #3135).
_MAX_PLACED_FACES = FACE_LIMIT

# Faces the whole plate is decimated TOWARD, every instance counted. Below the
# ceiling on purpose: the per-mesh floor and a decimation that stops short both
# land over the budget, and with no slack nearly every decimated plate would
# arrive just over the ceiling and be skipped. A 512x512 PNG resolves nothing
# finer than this anyway.
_RENDER_FACE_BUDGET = FACE_LIMIT * 3 // 4

# A mesh is never decimated below this, however many times it is placed, or a
# plate of small parts renders as a field of blobs.
_MIN_FACES_PER_MESH = 200

# Bounds on the object graph: components nest, and a file that references
# itself, or places one part a million times, must not be walked forever.
_MAX_COMPONENT_DEPTH = 16
_MAX_PLACEMENTS = 20_000

_MODEL_ROOT = "3D/3dmodel.model"

# Plate-gcode entries look like ``Metadata/plate_1.gcode``,
# ``Metadata/plate_12.gcode`` — anything else is a md5 / json sidecar.
_PLATE_GCODE_RE = re.compile(r"^Metadata/plate_(\d+)\.gcode$")


def inject_plate_thumbnails_if_missing(
    threemf_bytes: bytes, *, redraw: Collection[int] = (), deadline: int | None = None
) -> bytes:
    """Return ``threemf_bytes`` with ``plate_N.png`` injected for every
    plate that's missing one, and drawn anew for every plate of ``redraw``.

    No-op fast path when every plate already has a thumbnail and none is to be
    redrawn — the input bytes are returned verbatim (same object identity), so
    the common case of a desktop-Studio-sliced 3MF flowing through this
    function is essentially free.

    ``redraw`` names the plates whose picture, carried over from the source,
    shows what this slice changed: an object that was moved or copied, or the
    colour of the plate's one filament (upstream #3978, #4065). Each is drawn
    from its own objects, and a plate whose objects cannot be told from
    ``model_settings.config`` keeps the picture it has. A plate printed with
    one filament is drawn in that filament's colour, any other in Bambu green.

    On any failure the input bytes are returned unchanged. A missing
    thumbnail is a visual degradation; failing the slice would be worse.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(threemf_bytes), "r") as zf:
            names = set(zf.namelist())
            missing = _missing_plate_ids(names)
            wanted = [plate for plate in _plate_ids(names) if plate in redraw]
            if not missing and not wanted:
                return threemf_bytes
            colours = {plate: colour for plate, (_slot, colour) in single_filament_plates(zf).items()}
            if _MODEL_ROOT not in names:
                logger.debug(
                    "plate_thumbnail: sliced 3MF has no 3D/3dmodel.model — skipping (plates %s)",
                    sorted(missing),
                )
                return threemf_bytes
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning("plate_thumbnail: input is not a readable zip: %s", exc)
        return threemf_bytes

    drawn = _render_plates(threemf_bytes, wanted, colours, deadline)
    missing = [plate for plate in missing if plate not in drawn]
    if not drawn and not missing:
        return threemf_bytes
    try:
        if missing:
            drawn |= _render_missing(threemf_bytes, missing, colours)
    except Exception as exc:
        logger.warning(
            "plate_thumbnail: render failed, returning sliced 3MF without injected thumbs: %s",
            exc,
            exc_info=True,
        )

    if not drawn:
        return threemf_bytes

    try:
        return _inject_pngs(threemf_bytes, drawn, replace=set(wanted))
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning("plate_thumbnail: zip re-pack failed: %s", exc)
        return threemf_bytes


def _render_missing(
    threemf_bytes: bytes, missing: list[int], colours: dict[int, str]
) -> dict[int, tuple[bytes, bytes]]:
    """One render for every plate without a picture.

    The whole model, in the plates' colour when they all share one: a render
    per plate would cost a whole-model parse each. A single one is drawn from
    its own objects when they are known — a file sliced for one plate still
    holds every plate's model.
    """
    shared = {colours.get(plate, _BAMBU_GREEN) for plate in missing}
    colour = shared.pop() if len(shared) == 1 else _BAMBU_GREEN
    own = _plate_instance_indices(threemf_bytes).get(missing[0]) if len(missing) == 1 else None
    large, small = _render_model_thumbnails(threemf_bytes, instance_indexes=own or None, colour=colour)
    return dict.fromkeys(missing, (large, small)) if large is not None and small is not None else {}


def _render_plates(
    threemf_bytes: bytes, plates: list[int], colours: dict[int, str], deadline: int | None
) -> dict[int, tuple[bytes, bytes]]:
    """Each plate of ``plates`` from its own objects; one that cannot be drawn is left out."""
    assignments = _plate_instance_indices(threemf_bytes) if plates else {}
    drawn: dict[int, tuple[bytes, bytes]] = {}
    for plate in plates:
        indexes = assignments.get(plate)
        if not indexes:
            logger.debug("plate_thumbnail: the objects of plate %s are not known; keeping its image", plate)
            continue
        if deadline is not None and deadline - time.monotonic_ns() < _REDRAW_RESERVE_NS:
            logger.warning("plate_thumbnail: no time left to redraw plate %s and the ones after it", plate)
            break
        try:
            large, small = _render_model_thumbnails(
                threemf_bytes, instance_indexes=indexes, colour=colours.get(plate, _BAMBU_GREEN)
            )
        except Exception as exc:
            logger.warning("plate_thumbnail: redraw of plate %s failed, keeping its image: %s", plate, exc)
            continue
        if large is not None and small is not None:
            drawn[plate] = (large, small)
    return drawn


def _plate_ids(names: set[str]) -> list[int]:
    """Every plate that has a G-code payload."""
    return sorted(int(match.group(1)) for name in names if (match := _PLATE_GCODE_RE.match(name)))


def _plate_instance_indices(threemf_bytes: bytes) -> dict[int, set[int]]:
    """``plate → build item positions``, from ``model_settings.config``.

    ``instance_id`` counts the build items of one object id. A plate with an
    instance that names no build item is left out: an ambiguous map must never
    draw one plate's objects on another's picture. A file without the config
    has no plates of its own – every build item is its one plate.
    """
    from lxml import etree

    try:
        with zipfile.ZipFile(io.BytesIO(threemf_bytes)) as zf:
            build = _parse_model_file(zf, _MODEL_ROOT)[1]
            if "Metadata/model_settings.config" not in zf.namelist():
                return {plate: set(range(len(build))) for plate in _plate_ids(set(zf.namelist()))}
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
            root = etree.fromstring(repair_model_settings_xml(zf.read("Metadata/model_settings.config")), parser)

        seen: dict[str, int] = defaultdict(int)
        positions: dict[tuple[str, int], int] = {}
        for index, (_ref, object_id, _matrix) in enumerate(build):
            positions[(object_id, seen[object_id])] = index
            seen[object_id] += 1

        plates: dict[int, set[int]] = {}
        for plate in root.iter("plate"):
            values = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
            try:
                plate_id = int(values.get("plater_id") or values.get("plate_id") or "")
                indexes = set()
                for instance in plate.findall("model_instance"):
                    pair = {m.get("key"): m.get("value") for m in instance.findall("metadata")}
                    indexes.add(positions[(pair["object_id"], int(pair["instance_id"]))])
            except (KeyError, TypeError, ValueError):
                continue
            plates[plate_id] = indexes
        return plates
    except (zipfile.BadZipFile, OSError, KeyError, ValueError, etree.Error) as exc:
        logger.debug("plate_thumbnail: could not map plates to model instances: %s", exc)
        return {}


def _missing_plate_ids(names: set[str]) -> list[int]:
    """Plate IDs that have a ``plate_N.gcode`` but no ``plate_N.png``.

    Multi-plate slices produce one gcode per plate; we render the model
    once and reuse it for every missing plate. The visual is identical
    across plates of the same model, which matches what users see today
    for desktop-Studio-sliced multi-plate projects — Studio also reuses
    the model render across plates that share geometry.
    """
    plate_ids: list[int] = []
    for name in names:
        m = _PLATE_GCODE_RE.match(name)
        if not m:
            continue
        n = int(m.group(1))
        if f"Metadata/plate_{n}.png" not in names:
            plate_ids.append(n)
    return sorted(plate_ids)


def _render_model_thumbnails(
    threemf_bytes: bytes, *, instance_indexes: set[int] | None = None, colour: str = _BAMBU_GREEN
) -> tuple[bytes | None, bytes | None]:
    """Render an isometric view of the 3MF's model at both plate sizes.

    ``instance_indexes`` limits it to those build items. Returns (large, small)
    PNG bytes, or (None, None) if the model couldn't be loaded or is over the
    face ceiling. On a dark background, from stl_thumbnail's camera and light,
    so this output blends into BamDude's existing library/archive cards.
    """
    # Local imports so a `import backend.app.services.plate_thumbnail` from
    # an environment without matplotlib/trimesh doesn't fail at import time —
    # the function will simply degrade to no-op via the exception branch.
    #
    # The light, the winding repair and (in ``_render_figure``) the camera are
    # IMPORTED rather than mirrored like the palette above (upstream ed856779).
    # "A plate card and a library thumbnail of the same model look alike" is the
    # whole reason these two renderers share a look — plate 1 of a slice from a
    # library STL is drawn by stl_thumbnail, plates 2..N here — and a second
    # copy of an angle is exactly how that silently stops being true.
    from backend.app.services.stl_thumbnail import (
        _configure_matplotlib_cache,
        _repair_winding,
        _shade_kwargs,
    )

    _configure_matplotlib_cache()

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import trimesh
    from matplotlib.colors import LightSource
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    with zipfile.ZipFile(io.BytesIO(threemf_bytes), "r") as zf:
        placed = _load_plate_geometry(zf, trimesh, _repair_winding, instance_indexes=instance_indexes)
    if placed is None:
        return None, None
    vertices, faces = placed
    bounds_min = vertices.min(axis=0)
    bounds_max = vertices.max(axis=0)
    centered = vertices - (bounds_min + bounds_max) / 2
    max_extent = (bounds_max - bounds_min).max()
    scaled = centered / max_extent if max_extent > 0 else centered

    # ndarray, not a list of lists — shading walks this to build normals, and the
    # list form is ~30x slower to construct. Paid twice per plate: once per size.
    poly3d = scaled[faces]

    # Resolved once and shared: both sizes must be lit identically or the 128px
    # card and the 512px view disagree. Empty for a mesh matplotlib cannot shade,
    # which keeps such a plate rendering flat instead of failing.
    shade_kw = _shade_kwargs(poly3d, LightSource)

    colour = _visible_colour(colour)
    large = _render_at_size(poly3d, _PLATE_PNG_SIZE, plt, Poly3DCollection, shade_kw, colour)
    small = _render_at_size(poly3d, _PLATE_PNG_SMALL_SIZE, plt, Poly3DCollection, shade_kw, colour)
    return large, small


@dataclass
class _Object3MF:
    """One ``<object>``: its own mesh, and the objects it places as components."""

    vertices: object = None  # np.ndarray (n, 3) or None
    faces: object = None  # np.ndarray (m, 3) or None
    # (model path or None for "same file", object id, 4x4 transform)
    components: list = field(default_factory=list)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _path_attr(elem) -> str | None:
    """The production extension's ``p:path`` on ``elem``, without its leading slash."""
    ref = next((val for key, val in elem.attrib.items() if _local(key) == "path"), None)
    return ref.lstrip("/") if ref else None


def _transform(attr: str | None):
    """A 3MF ``transform`` attribute as a 4x4 matrix for column vectors.

    3MF lists the 3x4 matrix row by row for ROW vectors (``m00 m01 m02 m10 ...
    m32``, the last three being the translation); transposing it gives the usual
    column-vector form. Same reading as trimesh's ``_attrib_to_transform``.
    """
    import numpy as np

    matrix = np.eye(4)
    if attr:
        try:
            values = [float(x) for x in attr.split()]
        except ValueError:
            return matrix
        if len(values) == 12:
            matrix[:3, :4] = np.array(values).reshape(4, 3).T
    return matrix


def _parse_model_file(zf: zipfile.ZipFile, path: str, xml: bytes | None = None) -> tuple[dict[str, _Object3MF], list]:
    """Every object in one model file, and its build items (root file only). ``xml``: read this in its place.

    Streamed straight out of the zip and each element dropped as soon as it is
    read, so memory holds the numbers collected rather than the file or an XML
    tree — one Bambu model file seen in the wild is a single 163 MB mesh, and
    this runs under the preview child's RSS cap. The numbers go into typed
    arrays, not tuples: ~24 bytes a vertex instead of well over a hundred.
    lxml rather than the stdlib parser (ElementTree builds a Python object per
    vertex and took ~3x as long upstream). The input is untrusted, so entities,
    DTDs and network access are all off — and a part that DECLARES a DTD is
    refused outright: ``resolve_entities=False`` does not reach attribute values,
    where libxml2 still expands an internal entity, and OPC forbids a DTD in
    package XML anyway. libxml2's own amplification guard stops a
    billion-laughs body before this check could matter.
    """
    import numpy as np
    from lxml import etree

    objects: dict[str, _Object3MF] = {}
    build: list = []
    vertices = array("d")
    triangles = array("q")
    components: list = []
    checked_doctype = False

    with zf.open(path) if xml is None else io.BytesIO(xml) as source:
        parse = etree.iterparse(
            source,
            events=("end",),
            resolve_entities=False,
            no_network=True,
            load_dtd=False,
        )
        for _event, elem in parse:
            if not checked_doctype:
                # At the first element to END — before anything is collected, and
                # the prolog, internal subset included, has been read by then.
                docinfo = elem.getroottree().docinfo
                if docinfo.doctype or docinfo.internalDTD is not None:
                    raise ValueError(f"{path}: a 3MF model part must not declare a DTD")
                checked_doctype = True
            name = _local(elem.tag) if isinstance(elem.tag, str) else ""
            if name == "vertex":
                try:
                    point = (float(elem.get("x")), float(elem.get("y")), float(elem.get("z")))
                except (TypeError, ValueError):
                    point = (0.0, 0.0, 0.0)  # keeps the indices of later vertices right
                vertices.extend(point)
            elif name == "triangle":
                try:
                    triangles.extend((int(elem.get("v1")), int(elem.get("v2")), int(elem.get("v3"))))
                except (TypeError, ValueError):
                    pass
            elif name == "component" and elem.get("objectid") is not None:
                # ``p:path`` (production extension): the object lives in another
                # model file. Bambu Studio and OrcaSlicer put every mesh in
                # ``3D/Objects/`` and place it this way.
                components.append((_path_attr(elem), elem.get("objectid"), _transform(elem.get("transform"))))
            elif name == "object":
                obj = _Object3MF(components=components)
                if triangles:
                    v = np.frombuffer(vertices, dtype=np.float64).reshape(-1, 3).copy()
                    f = np.frombuffer(triangles, dtype=np.int64).reshape(-1, 3).copy()
                    # A triangle naming a vertex that isn't there would index past
                    # the array at render time; drop it here instead.
                    obj.vertices, obj.faces = v, f[(f >= 0).all(axis=1) & (f < len(v)).all(axis=1)]
                if elem.get("id") is not None:
                    objects[elem.get("id")] = obj
                vertices, triangles, components = array("d"), array("q"), []
            elif name == "item" and elem.get("objectid") is not None:
                # The production extension allows ``p:path`` here too, naming the
                # file the object lives in; the root file when absent.
                build.append((_path_attr(elem), elem.get("objectid"), _transform(elem.get("transform"))))
            else:
                continue
            # Free what has been read: the element, and the siblings before it
            # that lxml would otherwise keep attached to the parent.
            elem.clear()
            while elem.getprevious() is not None:
                del elem.getparent()[0]
    return objects, build


def _load_plate_geometry(zf: zipfile.ZipFile, trimesh, repair_winding, *, instance_indexes: set[int] | None = None):
    """The plate as one (vertices, faces) pair, every instance placed, within budget.

    ``instance_indexes`` limits it to those build items (their positions).

    Not ``trimesh.load``: its 3MF reader re-parses a ``p:path`` component's file
    for EVERY component that references it and appends the meshes again each
    time. Bambu Studio and OrcaSlicer write each instance as its own object with
    one such component, so N copies of a part came back as one mesh holding N
    copies of every triangle — N² of them once placed. 25 bins of 10k faces
    loaded as 6.4M faces (upstream #3135): in-process upstream that OOM-killed
    the server; here the preview child hit its RSS cap and the plate simply
    never got a picture.

    Here each model file is parsed once and each mesh is kept once, decimated
    once to its share of the face budget, and only then placed per instance.
    Returns None when there is nothing to draw or the plate is over the ceiling.
    """
    import numpy as np

    files: dict[str, dict[str, _Object3MF]] = {}
    names = set(zf.namelist())

    def objects_in(path: str) -> dict[str, _Object3MF]:
        if path not in files:
            files[path] = _parse_model_file(zf, path)[0] if path in names else {}
        return files[path]

    root_objects, build = _parse_model_file(zf, _MODEL_ROOT)
    files[_MODEL_ROOT] = root_objects

    placements: dict[tuple[str, str], list] = defaultdict(list)
    count = 0

    def place(path: str, object_id: str, matrix, depth: int, trail: frozenset) -> None:
        nonlocal count
        key = (path, object_id)
        if depth > _MAX_COMPONENT_DEPTH or key in trail or count > _MAX_PLACEMENTS:
            return
        obj = objects_in(path).get(object_id)
        if obj is None:
            return
        if obj.faces is not None and len(obj.faces):
            placements[key].append(matrix)
            count += 1
        for ref, child_id, child_matrix in obj.components:
            place(ref or path, child_id, matrix @ child_matrix, depth + 1, trail | {key})

    for index, (ref, object_id, matrix) in enumerate(build):
        if instance_indexes is None or index in instance_indexes:
            place(ref or _MODEL_ROOT, object_id, matrix, 0, frozenset())

    if count > _MAX_PLACEMENTS:
        logger.info("plate_thumbnail: over %d placed parts, skipping the thumbnail", _MAX_PLACEMENTS)
        return None
    if not placements:
        logger.debug("plate_thumbnail: 3MF places no mesh")
        return None

    def faces_of(key) -> int:
        return len(files[key[0]][key[1]].faces)

    def over_ceiling(faces: int) -> bool:
        if faces <= _MAX_PLACED_FACES:
            return False
        logger.info(
            "plate_thumbnail: %d faces even after decimation (ceiling %d), skipping the thumbnail",
            faces,
            _MAX_PLACED_FACES,
        )
        return True

    total = sum(faces_of(key) * len(ms) for key, ms in placements.items())
    scale = min(1.0, _RENDER_FACE_BUDGET / total)
    targets = {key: max(_MIN_FACES_PER_MESH, int(faces_of(key) * scale)) for key in placements}
    # What decimation can actually reach: it removes at most 99% of a mesh, so a
    # part needing more keeps 1% of its faces rather than its target. Checked
    # before any mesh is built, so a hopeless plate costs nothing but the parse.
    reachable = sum(
        min(faces_of(key), max(targets[key], -(-faces_of(key) // 100))) * len(ms) for key, ms in placements.items()
    )
    if over_ceiling(reachable):
        return None

    prepared = []
    for key, matrices in placements.items():
        obj = files[key[0]][key[1]]
        mesh = trimesh.Trimesh(vertices=obj.vertices, faces=obj.faces, process=True)
        if targets[key] < len(mesh.faces):
            try:
                # ``percent`` (the share to REMOVE). ``face_count`` reaches the
                # same size, but upstream measured it leaving a real 2M-face
                # model's winding inconsistent where ``percent`` did not, which
                # costs the repair below ~14 s.
                reduction = 1.0 - targets[key] / len(mesh.faces)
                mesh = mesh.simplify_quadric_decimation(max(0.01, min(0.99, reduction)))
            except Exception as exc:
                logger.debug("plate_thumbnail: mesh simplification failed, using original: %s", exc)
        prepared.append((mesh, matrices))

    # Again on what decimation delivered: it can stop short of its target, or
    # fail and leave the mesh whole, and the render's memory follows the faces
    # it is actually handed — never an unbounded fallback.
    if over_ceiling(sum(len(mesh.faces) * len(ms) for mesh, ms in prepared)):
        return None

    all_vertices = []
    all_faces = []
    offset = 0
    for mesh, matrices in prepared:
        # Once per mesh, before it is placed: ``faces`` below index these
        # vertices, so a repair that ever moved one would leave the two out of
        # step. Shared with stl_thumbnail rather than copied.
        try:
            repair_winding(mesh, trimesh, "plate_thumbnail")
        except Exception as e:  # best-effort, as the whole module is
            logger.debug("plate_thumbnail: winding repair skipped (%s)", e)
        vertices = np.asarray(mesh.vertices, dtype=float)
        faces = np.asarray(mesh.faces, dtype=np.int64)
        for matrix in matrices:
            all_vertices.append(vertices @ matrix[:3, :3].T + matrix[:3, 3])
            # A mirroring transform turns every triangle inside out; flip the
            # winding back so shading still sees the outside.
            placed = faces[:, ::-1] if np.linalg.det(matrix[:3, :3]) < 0 else faces
            all_faces.append(placed + offset)
            offset += len(vertices)

    return np.vstack(all_vertices), np.vstack(all_faces)


def _visible_colour(colour: str) -> str:
    """``colour`` lightened just enough to stand out from the dark background."""
    rgb = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]

    def luminance(channels: list[float]) -> float:
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    if luminance(rgb) >= _MIN_MODEL_LUMINANCE:
        return colour
    low, high = 0.0, 1.0
    for _ in range(20):
        mid = (low + high) / 2
        if luminance([c + (1 - c) * mid for c in rgb]) < _MIN_MODEL_LUMINANCE:
            low = mid
        else:
            high = mid
    return "#" + "".join(f"{round((c + (1 - c) * high) * 255):02X}" for c in rgb)


def _render_at_size(poly3d, size: int, plt, Poly3DCollection, shade_kw: dict, colour: str) -> bytes:
    try:
        return _render_figure(poly3d, size, plt, Poly3DCollection, shade_kw, colour)
    finally:
        plt.close("all")


def _render_figure(poly3d, size: int, plt, Poly3DCollection, shade_kw: dict, colour: str) -> bytes:
    """Render the prepared poly3d collection to an in-memory PNG."""
    # Read at render time, not bound at import: see the note on the shared
    # camera in ``_render_model_thumbnails``.
    from backend.app.services.stl_thumbnail import VIEW_AZIM_DEG, VIEW_ELEV_DEG

    fig = plt.figure(figsize=(size / 100, size / 100), dpi=100)
    fig.patch.set_facecolor(_BACKGROUND_COLOR)
    ax = fig.add_subplot(111, projection="3d")
    ax.set_facecolor(_BACKGROUND_COLOR)
    # ``shade=True`` needs a real ``edgecolors``: matplotlib shades the edge
    # colours alongside the face colours, and an empty array (``"none"``) makes
    # it raise on the broadcast. Keep the two in step if either moves.
    ax.add_collection3d(
        Poly3DCollection(
            poly3d,
            facecolors=colour,
            edgecolors=colour,
            linewidths=0.1,
            alpha=0.9,
            **shade_kw,
        )
    )
    ax.set_xlim(-0.6, 0.6)
    ax.set_ylim(-0.6, 0.6)
    ax.set_zlim(-0.6, 0.6)
    ax.view_init(elev=VIEW_ELEV_DEG, azim=VIEW_AZIM_DEG)
    ax.set_axis_off()
    ax.grid(False)
    plt.subplots_adjust(left=0, right=1, top=1, bottom=0)

    buf = io.BytesIO()
    fig.savefig(
        buf,
        format="png",
        facecolor=_BACKGROUND_COLOR,
        edgecolor="none",
        bbox_inches="tight",
        pad_inches=0.05,
        dpi=100,
    )
    plt.close(fig)
    return buf.getvalue()


def _inject_pngs(threemf_bytes: bytes, drawn: dict[int, tuple[bytes, bytes]], *, replace: set[int]) -> bytes:
    """Copy every entry from the input zip to a new one, then append the
    plate PNGs. Re-pack rather than mutate-in-place because zipfile doesn't
    support adding entries to an existing archive read from bytes. An entry
    that is there stays, except on a plate of ``replace``."""
    pictures = {
        name: (plate, png)
        for plate, (large, small) in drawn.items()
        for name, png in ((f"Metadata/plate_{plate}.png", large), (f"Metadata/plate_{plate}_small.png", small))
    }
    out_buf = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(threemf_bytes), "r") as src,
        zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        kept = set()
        for item in src.infolist():
            if item.filename in pictures and pictures[item.filename][0] in replace:
                continue
            kept.add(item.filename)
            dst.writestr(item, src.read(item.filename))
        for name, (_plate, png) in pictures.items():
            if name not in kept:
                dst.writestr(name, png)
    return out_buf.getvalue()
