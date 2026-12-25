"""The Slice dialog's rotations and moves of single objects, for one slice (upstream #3971).

The runner (``routes/library._run_slicer_with_fallback``) asks three things here: which edits the
slice keeps (``effective_edits`` – what the slicer does by itself is not a person's any more), the
model with them applied (``apply_edits``), and, where the slicer arranges nothing, the model as it goes
to the slicer (``laid_out``): the edited objects checked against the bed and their neighbours, and the
plates put on another printer's bed. The file in the library or the archive never changes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import zipfile
from io import BytesIO
from typing import TYPE_CHECKING

from backend.app.schemas.slicer import ObjectRotation, SliceRequest
from backend.app.services.printer_bed import (
    BedShape,
    Bounds,
    bed_shape_from_profile,
    project_settings,
)

if TYPE_CHECKING:
    from backend.app.services.model_layout import BedChange

logger = logging.getLogger(__name__)


class PlacementError(ValueError):
    """An edited object the slice cannot have; the sentence is the person's answer."""


class ObjectRotationError(PlacementError):
    """An edit that cannot be applied to this model."""


class ModelLayoutError(PlacementError):
    """A placement that cannot be checked, or does not fit the selected bed."""


class ObjectOffBedError(ModelLayoutError):
    """An object that would stand beside the bed, where the slicers leave it out without a word."""


def moves(edit: ObjectRotation) -> bool:
    return edit.translate_x_mm != 0 or edit.translate_y_mm != 0


def turns(edit: ObjectRotation) -> bool:
    return edit.x != 0 or edit.y != 0 or edit.z != 0


def effective_edits(request: SliceRequest) -> list[ObjectRotation]:
    """The edits this slice keeps, by the same locks as the dialog's.

    Auto-arrange places the objects itself, and so do copies of the plate, which are always arranged.
    Auto-orient takes the turns and the moves: what room an object needs is not known before the slicer
    has turned it, so a place picked for it could not be checked, and an object off the bed is dropped
    without a word.
    """
    if request.auto_orient:
        return []
    arranged = request.auto_arrange or request.copies > 1
    kept = []
    for edit in request.object_rotations:
        if arranged:
            edit = edit.model_copy(update={"translate_x_mm": 0.0, "translate_y_mm": 0.0})
        if turns(edit) or moves(edit):
            kept.append(edit)
    return kept


async def apply_edits(model_bytes: bytes, model_filename: str, edits: list[ObjectRotation]) -> bytes:
    """A copy of the model with the edits in it; raises ``ObjectRotationError``."""
    from backend.app.services.model_orientation import apply_object_rotations

    if not edits:
        return model_bytes
    return await asyncio.to_thread(apply_object_rotations, model_bytes, model_filename, edits)


async def printer_values(service, printer_json: str) -> dict:
    """What the picked printer preset says, resolved by the sidecar that will slice where it is a stub."""
    try:
        own = json.loads(printer_json)
    except json.JSONDecodeError:
        own = None
    own = own if isinstance(own, dict) else {}
    bed = bed_shape_from_profile(own)
    complete = bed is not None and bed.height is not None and "extruder_clearance_height_to_rod" in own
    if complete or (bed is not None and not own.get("inherits")):
        return own
    resolved = (await service.resolve_profile(printer_json, "machine")).values
    return {**resolved, "name": own.get("name") or resolved.get("name")} if isinstance(resolved, dict) else own


def _named(profile_json: str) -> str:
    try:
        return str(json.loads(profile_json).get("name") or "")
    except (json.JSONDecodeError, AttributeError):
        return ""


def _process_value(key: str, process_json: str, process_values: dict | None, project: dict):
    """A process setting as the slice runs with it: the sent preset, what it resolves to, the project's own."""
    try:
        sent = json.loads(process_json)
    except json.JSONDecodeError:
        sent = None
    for source in (sent, process_values, project):
        if isinstance(source, dict) and source.get(key) not in (None, "", []):
            value = source[key]
            return value[0] if isinstance(value, list) else value
    return None


def prime_towers(
    project: dict, slots: dict[int, set[int] | None], process_json: str, process_values: dict | None
) -> dict[int, Bounds]:
    """Where the plates' prime towers stand: the plates that print more than one filament.

    The depth is the slicer's to work out; a tower with ribs is about as deep as it is wide.
    """
    if str(_process_value("enable_prime_tower", process_json, process_values, project)) not in ("1", "true", "True"):
        return {}
    towers: dict[int, Bounds] = {}
    try:
        width = float(_process_value("prime_tower_width", process_json, process_values, project) or 35)
        for plate, used in slots.items():
            if used is None or len(used) < 2:
                continue
            # A plate past the list has the first one's place.
            x, y = (
                float(places[plate - 1] if plate <= len(places) else places[0])
                for places in (project["wipe_tower_x"], project["wipe_tower_y"])
            )
            towers[plate] = (x, y, x + width, y + width)
    except (KeyError, IndexError, TypeError, ValueError):
        return {}
    return towers


def _slicer_keeps_places(model_bytes: bytes, slicer: str) -> bool:
    from backend.app.services.design_settings import slicers_keeping_places

    with zipfile.ZipFile(BytesIO(model_bytes)) as archive:
        return slicer in slicers_keeping_places(archive)


async def laid_out(
    model_bytes: bytes,
    *,
    source_bytes: bytes,
    service,
    slicer: str,
    model_filename: str,
    edits: list[ObjectRotation],
    plate: int | None,
    printer_json: str | None,
    process_json: str,
    process_values: dict | None,
    filament_jsons: list[str],
    slots: dict[int, set[int] | None],
    other_printer: bool,
) -> tuple[bytes, str]:
    """The model and its name as they go to a slicer that arranges nothing.

    ``model_bytes`` has the edits, ``source_bytes`` is the file. ``printer_json`` None: a slice as
    designed, on the file's own bed. ``other_printer``: the project was made for another model, whose bed
    may differ. A moved STL goes as a project (``stl_project``), or the slicer would centre it.

    Raises ``PlacementError``.
    """
    from backend.app.services.model_layout import BedChange, lay_out_for_bed, validate_model_layout

    is_3mf = model_filename.lower().endswith(".3mf")
    if not edits and not other_printer:
        return model_bytes, model_filename
    if is_3mf and not await asyncio.to_thread(_slicer_keeps_places, model_bytes, slicer):
        # The slicer lays the objects out by itself: no place in the file means anything to it.
        if any(moves(edit) for edit in edits):
            raise ModelLayoutError(
                "This 3MF is not a project of the chosen slicer, so the slicer places its objects itself and a move "
                "would be lost. Reset the moves, or save the file as a project in the slicer first."
            )
        return model_bytes, model_filename
    project = await asyncio.to_thread(project_settings, model_bytes) if is_3mf else {}
    # The bed the objects were laid out on: the copy with renumbered filaments already names the new printer's.
    source_project = await asyncio.to_thread(project_settings, source_bytes) if is_3mf else {}
    source_bed = bed_shape_from_profile(source_project)
    printer = project if printer_json is None else await printer_values(service, printer_json)
    bed = bed_shape_from_profile(printer)
    if edits and bed is None:
        # Never a default size: a guess would approve a place off the real bed.
        raise ModelLayoutError(
            "The bed size of the selected printer is not known, so the placement cannot be checked. "
            "Pick a complete printer preset or turn on auto-arrange."
        )
    if not is_3mf:
        return await _placed_stl(
            model_bytes, source_bytes, model_filename, edits, plate, bed, printer, process_json, filament_jsons
        )
    if edits and other_printer and source_bed is None:
        raise ModelLayoutError(
            "The file does not say what bed it was laid out on, so the placement cannot be checked for another "
            "printer. Turn on auto-arrange or slice for the file's own printer."
        )

    change: BedChange | None = None
    # A copy that already names the new bed gives no slicer a reason to move its plates.
    slicer_moves = slicer != "bambu_studio" and bed_shape_from_profile(project) == source_bed
    if other_printer and bed is not None and source_bed is not None:
        change = BedChange(
            source_bed,
            bed,
            prime_towers(project, slots, process_json, process_values),
            by_reach=slicer == "bambu_studio",
        )
        if not slicer_moves and not change.resizes:
            change = None  # Bambu Studio leaves the plate as it is, and it is on the bed
    if edits:
        await asyncio.to_thread(
            validate_model_layout,
            model_bytes,
            source_bytes,
            model_filename,
            bed_bounds=bed.bounds,
            plate=plate,
            change=change,
            source_bed_bounds=source_bed.bounds if source_bed else None,
            edited_instance_indices={edit.instance_index for edit in edits},
        )
    if change is not None and change.resizes:
        try:
            model_bytes = await asyncio.to_thread(
                lay_out_for_bed, model_bytes, change, plate=plate, printer=None if slicer_moves else printer
            )
        except ObjectOffBedError:
            raise
        except ModelLayoutError as exc:
            if not slicer_moves:
                raise ModelLayoutError(
                    "The project was laid out for another printer's bed and could not be moved onto the selected "
                    "printer's. Turn on auto-arrange."
                ) from exc
            logger.warning("The plates of %s are not checked against the new bed: %s", model_filename, exc)
    else:
        model_bytes = await moves_kept(model_bytes, edits, as_designed=printer_json is None)
    return model_bytes, model_filename


async def moves_kept(model_bytes: bytes, edits: list[ObjectRotation], *, as_designed: bool) -> bytes:
    """A project whose bed stays, so that the slicer leaves a moved object on a plate printed by object."""
    from backend.app.services.model_layout import level_the_head

    if not any(moves(edit) for edit in edits):
        return model_bytes
    return await asyncio.to_thread(level_the_head, model_bytes, as_designed=as_designed)


async def _placed_stl(
    model_bytes: bytes,
    source_bytes: bytes,
    model_filename: str,
    edits: list[ObjectRotation],
    plate: int | None,
    bed: BedShape,
    printer: dict,
    process_json: str,
    filament_jsons: list[str],
) -> tuple[bytes, str]:
    from backend.app.services.model_layout import read_stl, stl_bed_import_offset, validate_model_layout
    from backend.app.services.stl_project import stl_project

    moved = any(moves(edit) for edit in edits)
    placed = model_bytes
    if moved:
        # The slicer's own centring, with the move on top.
        dx, dy, _ = await asyncio.to_thread(stl_bed_import_offset, source_bytes, bed.bounds)
        centring = [ObjectRotation(instance_index=0, translate_x_mm=dx, translate_y_mm=dy)]
        placed = await apply_edits(placed, model_filename, centring)
        source_bytes = await apply_edits(source_bytes, model_filename, centring)
    await asyncio.to_thread(
        validate_model_layout,
        placed,
        source_bytes,
        model_filename,
        bed_bounds=bed.bounds,
        plate=plate,
        stl_import_normalized=moved,
    )
    if not moved:
        return model_bytes, model_filename

    def project() -> bytes:
        vertices, faces = read_stl(placed, "placed")
        return stl_project(
            vertices,
            faces,
            name=model_filename,
            printer=printer,
            process=_named(process_json),
            filaments=[_named(filament) for filament in filament_jsons],
        )

    return await asyncio.to_thread(project), f"{model_filename[: -len('.stl')]}.3mf"


def edited_plates(model_bytes: bytes, edits: list[ObjectRotation]) -> set[int]:
    """The plates of the file the edited objects stand on – their pictures show the old place."""
    from backend.app.services.plate_thumbnail import _plate_instance_indices

    if not zipfile.is_zipfile(BytesIO(model_bytes)):
        return set()  # an STL has no plates, and no picture to carry over
    edited = {edit.instance_index for edit in edits}
    return {plate for plate, indexes in _plate_instance_indices(model_bytes).items() if indexes & edited}
