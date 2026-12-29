"""One file per plate for a slice of all plates (upstream #2818, #3542).

A slice of all plates gives one 3MF with every plate. With ``SliceRequest.one_file_per_plate`` it stands
for as many slices as the project has plates with something on them: each asks for its own plate, runs
after the one before it, and is stored by the same door as any other slice. The doors
(``slice_and_persist``, ``slice_and_persist_as_archive``) and the nozzle preview read the plates here.
"""

from __future__ import annotations

import asyncio
import logging
import zipfile
from collections.abc import Awaitable, Callable
from io import BytesIO
from typing import Any, NamedTuple

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.services import slicer_routing
from backend.app.services.slicer_3mf_convert import count_plates_in_3mf
from backend.app.utils.filename import MAX_FILENAME_BYTES
from backend.app.utils.threemf_tools import ZIP_READ_ERRORS, empty_plates

logger = logging.getLogger(__name__)

# What the doors put around a stored name: a timestamp, "_sliced" or the extension.
_NAME_RESERVE = 24


class SlicePart(NamedTuple):
    """One slice of the request; ``plate_of``: plate N of the project's M, ``None`` for a request left whole.

    ``target``: the slicer all plates of the job are cut by; a request left whole finds its own.
    """

    name: str
    request: Any  # SliceRequest
    plate_of: tuple[int, int] | None
    target: slicer_routing.SlicerTarget | None = None


def printed_plates(source: bytes) -> tuple[list[int], int]:
    """The plates of a project with something on them, and how many plates it has."""
    count = count_plates_in_3mf(source)
    if not count:
        return [], 0
    try:
        with zipfile.ZipFile(BytesIO(source)) as zf:
            empty = empty_plates(zf)
    except ZIP_READ_ERRORS:
        return [], count
    return [plate for plate in range(1, count + 1) if plate not in empty], count


def plates_sliced_apart(source: bytes, name: str, request) -> tuple[list[int], int]:
    """The plates the request slices on their own, and how many the project has; none when it stays one slice.

    A plate with nothing on it is left out: the slicer refuses it, and there is nothing to print.
    """
    if request.plate != 0 or not request.one_file_per_plate or not name.lower().endswith(".3mf"):
        return [], 0
    plates, count = printed_plates(source)
    return ([] if count <= 1 else plates), count


def split_by_plate(source: bytes, name: str, request) -> list[SlicePart]:
    """The slices a request stands for: itself, or one per plate named "<name> - plate N"."""
    plates, count = plates_sliced_apart(source, name, request)
    if not plates:
        return [SlicePart(name, request, None)]
    stem, extension = name.rsplit(".", 1)
    parts = []
    for plate in plates:
        suffix = f" - plate {plate}.{extension}"
        # Cut here, so that the cut of a long name never takes the plate's number.
        room = MAX_FILENAME_BYTES - _NAME_RESERVE - len(suffix.encode())
        kept = stem.encode()[:room].decode(errors="ignore").rstrip()
        alone = request.model_copy(update={"plate": plate, "one_file_per_plate": False})
        parts.append(SlicePart(f"{kept}{suffix}", alone, (plate, count)))
    return parts


async def slice_each_plate(
    slice_one: Callable[[SlicePart], Awaitable[Any]], source: bytes, name: str, request, db: AsyncSession
) -> list[Any]:
    """Run ``slice_one`` for every slice the request stands for, one after another.

    The slicer is found once for all plates: a switch in Settings, or an update of the installed one, during
    the job must not cut the rest of it by another version. It is asked for anew only when its service ended.

    The files made before a plate that fails are complete slices and stay; the refusal names the plate and
    how many they are.
    """
    done: list[Any] = []
    target: slicer_routing.SlicerTarget | None = None
    for part in await asyncio.to_thread(split_by_plate, source, name, request):
        if part.plate_of is not None:
            if target is None or target.gone:
                target = await slicer_routing.resolve_slicer(db, slicer_override=request.slicer)
            part = part._replace(target=target)
        try:
            done.append(await slice_one(part))
        except Exception as exc:
            if part.plate_of is None:
                raise
            if not isinstance(exc, HTTPException):
                logger.exception("Slicing %s failed unexpectedly", part.name)
                exc = HTTPException(status_code=500, detail=f"Slicing failed unexpectedly: {exc}")
            plate, count = part.plate_of
            detail = exc.detail
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("error") or detail.get("code") or detail
            if not done:
                raise HTTPException(
                    status_code=exc.status_code, detail=f"Plate {plate} of {count} could not be sliced: {detail}"
                ) from exc
            raise HTTPException(
                status_code=exc.status_code,
                detail=f"Plate {plate} of {count} could not be sliced (files already saved: {len(done)}): {detail}",
            ) from exc
    return done
