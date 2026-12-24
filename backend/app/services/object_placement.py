"""The Slice dialog's rotations and moves of single objects, for one slice (upstream #3971).

The runner (``routes/library._run_slicer_with_fallback``) asks three things here: which edits the
slice keeps (``effective_edits`` – what the slicer does by itself is not a person's any more), the
model with them applied (``apply_edits``), and whether what is sent as laid out still fits the bed
and its neighbours (``place_and_check``). The file in the library or the archive never changes.
"""

from __future__ import annotations

import asyncio
import zipfile
from io import BytesIO

from backend.app.schemas.slicer import ObjectRotation, SliceRequest
from backend.app.services.printer_bed import bed_bounds_from_3mf, bed_bounds_from_profile

Bounds = tuple[float, float, float, float]


class PlacementError(ValueError):
    """An edited object the slice cannot have; the sentence is the person's answer."""


class ObjectRotationError(PlacementError):
    """An edit that cannot be applied to this model."""


class ModelLayoutError(PlacementError):
    """A placement that cannot be checked, or does not fit the selected bed."""


def moves(edit: ObjectRotation) -> bool:
    return edit.translate_x_mm != 0 or edit.translate_y_mm != 0


def turns(edit: ObjectRotation) -> bool:
    return edit.x != 0 or edit.y != 0 or edit.z != 0


def effective_edits(request: SliceRequest) -> list[ObjectRotation]:
    """The edits this slice keeps: auto-orient turns the objects itself, auto-arrange places them
    itself – and so do copies of the plate, which are always arranged. The same locks as the dialog's."""
    arranged = request.auto_arrange or request.copies > 1
    kept = []
    for edit in request.object_rotations:
        changes: dict[str, float] = {}
        if request.auto_orient:
            changes.update(x=0.0, y=0.0, z=0.0)
        if arranged:
            changes.update(translate_x_mm=0.0, translate_y_mm=0.0)
        edit = edit.model_copy(update=changes)
        if turns(edit) or moves(edit):
            kept.append(edit)
    return kept


async def apply_edits(model_bytes: bytes, model_filename: str, edits: list[ObjectRotation]) -> bytes:
    """A copy of the model with the edits in it; raises ``ObjectRotationError``."""
    from backend.app.services.model_orientation import apply_object_rotations

    if not edits:
        return model_bytes
    return await asyncio.to_thread(apply_object_rotations, model_bytes, model_filename, edits)


async def _target_bed(service, printer_json: str | None, model_bytes: bytes) -> Bounds | None:
    """The bed the slice is for: the picked printer's, or the file's own for a slice as designed.

    Never a default size: a guess would approve a place off the real bed. A standard preset is only
    an ``inherits`` stub, so the sidecar that will slice says what it resolves to.
    """
    if printer_json is None:
        return await asyncio.to_thread(bed_bounds_from_3mf, model_bytes)
    bounds = bed_bounds_from_profile(printer_json)
    if bounds is None:
        bounds = bed_bounds_from_profile((await service.resolve_profile(printer_json, "machine")).values)
    return bounds


async def place_and_check(
    *,
    service,
    source_bytes: bytes,
    placed_bytes: bytes,
    model_filename: str,
    edits: list[ObjectRotation],
    plate: int | None,
    printer_json: str | None,
    retarget: bool,
) -> bytes:
    """Refuse an edited object that left the bed or ran into a neighbour; the bytes to send.

    For a slice the slicer does not arrange. A moved STL comes back centred on the bed with the move
    on top: it is sent with the slicer's own centring off (``disable_arrange``), which would undo the
    move. ``printer_json`` None is a slice as designed. ``retarget``: another printer of the same
    nozzle class, whose bed the slicer recentres the plate on.

    Raises ``PlacementError``.
    """
    from backend.app.services.model_layout import stl_bed_import_offset, validate_model_layout

    is_3mf = model_filename.lower().endswith(".3mf")
    bed = await _target_bed(service, printer_json, placed_bytes)
    if bed is None:
        raise ModelLayoutError(
            "The bed size of the selected printer is not known, so the placement cannot be checked. "
            "Pick a complete printer preset or turn on auto-arrange."
        )
    centred = not is_3mf and any(moves(edit) for edit in edits)
    if centred:
        dx, dy, _ = await asyncio.to_thread(stl_bed_import_offset, source_bytes, bed)
        centring = [ObjectRotation(instance_index=0, translate_x_mm=dx, translate_y_mm=dy)]
        placed_bytes = await apply_edits(placed_bytes, model_filename, centring)
        source_bytes = await apply_edits(source_bytes, model_filename, centring)

    # A plate's place in the project's grid is counted from the bed the project was made for.
    source_bed = await asyncio.to_thread(bed_bounds_from_3mf, source_bytes) if is_3mf else None
    if retarget and source_bed is None:
        raise ModelLayoutError(
            "The file does not say what bed it was laid out on, so the placement cannot be checked for another "
            "printer. Turn on auto-arrange or slice for the file's own printer."
        )
    await asyncio.to_thread(
        validate_model_layout,
        placed_bytes,
        source_bytes,
        model_filename,
        bed_bounds=bed,
        plate=plate,
        retarget_source_bed_bounds=source_bed if retarget else None,
        source_bed_bounds=source_bed,
        edited_instance_indices={edit.instance_index for edit in edits},
        stl_import_normalized=centred,
    )
    return placed_bytes


def edited_plates(model_bytes: bytes, edits: list[ObjectRotation]) -> set[int]:
    """The plates of the file the edited objects stand on – their pictures show the old place."""
    from backend.app.services.plate_thumbnail import _plate_instance_indices

    if not zipfile.is_zipfile(BytesIO(model_bytes)):
        return set()  # an STL has no plates, and no picture to carry over
    edited = {edit.instance_index for edit in edits}
    return {plate for plate, indexes in _plate_instance_indices(model_bytes).items() if indexes & edited}
