"""Give every print of a shared multi-plate file its own plate's picture.

Every print of one unpatched source shares that source's archive folder and 3MF
(the chain's ``effective_hash`` dedup). Until this release the sharing took the
first print's ``thumbnail_path`` along with the file, so a container printed
plate by plate showed the first print's plate for every later one – on the
printer card while printing and in the archive afterwards (farm report,
2026-12-13). The writers now go through
``services.archive.thumbnail_beside_shared_file``; this pass repairs the rows
written before.

**Which rows.** Only rows whose 3MF is shared with another row: the reuse was
the only way a print could name another plate's picture. For each, the printed
plate's own ``Metadata/plate_{n}.png`` is read from the shared 3MF – the picture
the parser gives that plate, since ``slice_info`` settles the plate before the
picture is picked – and when the row's picture is not those bytes, the plate's
picture is written beside the shared file and the row names it. Trashed rows
are repaired too: a restore brings them back.

⚠️ **Never erases.** A row keeps the picture it has when there is nothing to read
its plate's from: no plate on the row, a 3MF that is gone or unreadable (a
retention-cleaned row has no file path at all and is not selected), or a
container without that plate's picture, where the parser's own fallback chose
what the row shows.

Importing the helper rather than copying it is deliberate, for the reason m132
gives: a picture is a derived cache of the 3MF, and the folder's picture names
must follow the one rule the writers use, so a later print of the same plate
names the copy this pass wrote.

Idempotent: a rerun finds every picture its plate's and writes nothing. Opens
only the 3MFs that more than one print shares, once each.
"""

from __future__ import annotations

import logging
import zipfile
from pathlib import Path

from sqlalchemy import text

from backend.app.core.config import settings

logger = logging.getLogger(__name__)

version = 297
name = "shared_file_plate_pictures"


async def upgrade(conn):
    """No DDL: the picture is a file the existing ``thumbnail_path`` names."""


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _plate_pictures(disk: Path, plates: set[int]) -> dict[int, bytes]:
    """The asked plates' pictures in one open of the 3MF; an unreadable file gives none."""
    pictures: dict[int, bytes] = {}
    try:
        with zipfile.ZipFile(disk, "r") as zf:
            names = set(zf.namelist())
            for plate in plates:
                member = f"Metadata/plate_{plate}.png"
                if member in names:
                    pictures[plate] = zf.read(member)
    except (OSError, zipfile.BadZipFile):
        return {}
    return pictures


async def seed(session_factory):
    from backend.app.services.archive import thumbnail_beside_shared_file

    async with session_factory() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT id, file_path, thumbnail_path, plate_index FROM print_archives "
                    "WHERE plate_index IS NOT NULL AND thumbnail_path IS NOT NULL AND file_path IN ("
                    "  SELECT file_path FROM print_archives"
                    "  WHERE file_path IS NOT NULL AND file_path != ''"
                    "  GROUP BY file_path HAVING COUNT(*) > 1"
                    ") ORDER BY file_path, id"
                )
            )
        ).fetchall()

        by_file: dict[str, list] = {}
        for row in rows:
            by_file.setdefault(row.file_path, []).append(row)

        repaired = 0
        for file_path, group in by_file.items():
            disk = settings.base_dir / file_path  # SEC-PATH-OK: server-owned column
            if not disk.is_file():
                continue
            pictures = _plate_pictures(disk, {row.plate_index for row in group})
            for row in group:
                picture = pictures.get(row.plate_index)
                if picture is None:
                    continue
                if _read(settings.base_dir / row.thumbnail_path) == picture:  # SEC-PATH-OK: server-owned column
                    continue
                own = thumbnail_beside_shared_file(disk.parent, None, picture, ".png")
                await db.execute(
                    text("UPDATE print_archives SET thumbnail_path = :t WHERE id = :id"),
                    {"t": own, "id": row.id},
                )
                repaired += 1

        if repaired:
            await db.commit()
        logger.info(
            "m297 print_archives: %d print(s) of %d shared file(s) now show their own plate",
            repaired,
            len(by_file),
        )
