"""Since when the models in a library file are what they are.

A plate made before a model got another version is said to be of the earlier one (``print_groups.differences``). A
project laid out again is a new file of the old models – they are inside it – so it carries their age with it.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion

#: In a re-laid project's ``file_metadata``: ISO, UTC, as the database's own times.
MODELS_AT_KEY = "models_at"
IN_CHUNK = 500


async def models_since(db: AsyncSession, file_ids: Collection[int]) -> dict[int, datetime]:
    """File → since when what is in it is what it is. A file that is gone is not in the answer."""
    ids, found = sorted(set(file_ids)), {}
    for start in range(0, len(ids), IN_CHUNK):
        rows = await db.execute(
            select(LibraryFile.id, LibraryFile.created_at, LibraryFile.file_metadata, LibraryFileVersion.created_at)
            .outerjoin(LibraryFileVersion, LibraryFileVersion.library_file_id == LibraryFile.id)
            .where(LibraryFile.id.in_(ids[start : start + IN_CHUNK]))
        )
        for file_id, created_at, meta, version_at in rows:
            found[file_id] = _said(meta) or version_at or created_at
    return found


async def replaced_at(db: AsyncSession, file_ids: Collection[int]) -> dict[int, datetime]:
    """File → when it got the version it has now. One that never had another is not in the answer: how long it is in
    the Library says nothing of what was made of the same model before."""
    ids, found = sorted(set(file_ids)), {}
    for start in range(0, len(ids), IN_CHUNK):
        rows = await db.execute(
            select(LibraryFileVersion.library_file_id, LibraryFileVersion.created_at).where(
                LibraryFileVersion.library_file_id.in_(ids[start : start + IN_CHUNK])
            )
        )
        found.update(rows.tuples().all())
    return found


def _said(meta: dict | None) -> datetime | None:
    try:
        said = datetime.fromisoformat((meta or {})[MODELS_AT_KEY])
    except (KeyError, TypeError, ValueError):
        return None
    return said.astimezone(UTC).replace(tzinfo=None) if said.tzinfo is not None else said
