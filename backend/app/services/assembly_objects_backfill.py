"""Projects assembled before BamDude read what is on their plates are read once, in the background
(spec drukarmy-prepare §2).

The rules are ``library_objects_backfill``'s, whose neighbour in the start-up this is: the worklist query is the
marker, the disk is read in a thread with no session open, a file that cannot be reached waits for the next start.
One that can be reached and not read is answered ``{}`` and is not opened again.

⚠️ No part comes of it, of a one-off product either: a part an operator deleted would come back.
"""

from __future__ import annotations

import asyncio
import logging
import zipfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select

from backend.app.models.library import LibraryFile
from backend.app.services.library_delete_scope import lock_library
from backend.app.services.library_file_preparation import ASSEMBLY_OBJECTS_KEY, assembled_objects
from backend.app.services.product_composition import is_assembled
from backend.app.services.product_sync import _linked_product_ids, sync_product_for_file

logger = logging.getLogger(__name__)


@dataclass
class AssembledSummary:
    scanned: int = 0
    filled: int = 0
    unreachable: int = 0
    unreadable: int = 0


def _unasked(meta: dict | None) -> bool:
    return is_assembled(meta) and ASSEMBLY_OBJECTS_KEY not in meta


async def _earlier(session_factory) -> list[tuple[int, str, str | None]]:
    """``(id, path, hash)`` of every file still to be asked."""
    async with session_factory() as db:
        rows = await db.execute(
            select(LibraryFile.id, LibraryFile.file_path, LibraryFile.file_hash, LibraryFile.file_metadata)
            .where(LibraryFile.deleted_at.is_(None), func.lower(LibraryFile.filename).like("%.3mf"))
            .order_by(LibraryFile.id)
        )
        return [(file_id, path, digest) for file_id, path, digest, meta in rows if path and _unasked(meta)]


def _read(file_path: str) -> dict[str, int] | None:
    """What the file says is on its plates, or None when it cannot be reached. Blocking."""
    from backend.app.api.routes.library import to_absolute_path

    try:
        path = to_absolute_path(file_path)
        if path is None or not Path(path).is_file():
            return None
        with zipfile.ZipFile(path) as archive:
            return assembled_objects(archive)
    except zipfile.BadZipFile:
        return {}
    except OSError:
        return None


async def _write(session_factory, file_id: int, read_from: tuple[str, str | None], objects: dict[str, int]) -> bool:
    async with session_factory() as db:
        file = (await lock_library(db, [file_id])).get(file_id)
        if file is None or (file.file_path, file.file_hash) != read_from or not _unasked(file.file_metadata):
            return False  # other bytes by now: whoever wrote them read them
        file.file_metadata = {**file.file_metadata, ASSEMBLY_OBJECTS_KEY: objects}
        await db.flush()
        if linked := await _linked_product_ids(db, file_id):
            await sync_product_for_file(db, library_file_id=file_id, product_ids=sorted(linked), seed_parts_for=set())
        await db.commit()
        return True


async def backfill_assembly_objects(session_factory) -> AssembledSummary:
    """Read every earlier assembled project once. One file's trouble is logged and stops nobody else's."""
    summary = AssembledSummary()
    for file_id, path, digest in await _earlier(session_factory):
        summary.scanned += 1
        try:
            objects = await asyncio.to_thread(_read, path)
            if objects is None:
                summary.unreachable += 1
            elif await _write(session_factory, file_id, (path, digest), objects):
                if objects:
                    summary.filled += 1
                else:
                    summary.unreadable += 1
        except Exception:  # noqa: BLE001 – asked again at the next start
            logger.warning("assembled project %s: its contents could not be written", file_id, exc_info=True)
    return summary
