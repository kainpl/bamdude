"""m297 gives every print of a shared multi-plate file its own plate's picture.

The rows it repairs are the ones the old reuse branch wrote: a later plate of a
container whose 3MF it shares with an earlier print, naming that print's
picture (``test_shared_file_keeps_the_plate_picture`` has the story). The rows it
must leave alone matter as much: nothing it cannot read the plate's picture
from loses the picture it has.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import backend.app.models.printer_location  # noqa: F401 - resolves Printer's string relationship
from backend.app.migrations.m297_shared_file_plate_pictures import seed
from backend.app.models.archive import PrintArchive

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

PICTURES = {n: f"picture-of-plate-{n}".encode() for n in (1, 2, 3)}


@pytest.fixture
def archive_root(tmp_path, monkeypatch):
    from backend.app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "base_dir", tmp_path)
    monkeypatch.setattr(app_settings, "archive_dir", tmp_path / "archive")
    return tmp_path


def _shared_folder(root: Path, *, plates=(1, 2, 3)) -> tuple[str, str]:
    """A chain's folder as the old code left it: the 3MF and the first print's picture."""
    folder = root / "archive" / "1" / "20261211_224011_Respooler"
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "Respooler.gcode.3mf", "w") as zf:
        for n in plates:
            zf.writestr(f"Metadata/plate_{n}.png", PICTURES[n])
            zf.writestr(f"Metadata/plate_{n}.gcode", f"; plate {n}\n")
    (folder / "thumbnail.png").write_bytes(PICTURES[1])
    return (
        str((folder / "Respooler.gcode.3mf").relative_to(root)),
        str((folder / "thumbnail.png").relative_to(root)),
    )


async def _row(db_session, printer_id, *, file_path, thumbnail_path, plate, deleted=False) -> int:
    from datetime import datetime, timezone

    row = PrintArchive(
        printer_id=printer_id,
        filename="Respooler.gcode.3mf",
        file_path=file_path,
        file_size=1,
        thumbnail_path=thumbnail_path,
        plate_index=plate,
        status="completed",
        deleted_at=datetime.now(timezone.utc) if deleted else None,
    )
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return row.id


async def _run(test_engine):
    await seed(async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False))


async def _picture_of(db_session, root: Path, row_id: int) -> tuple[str | None, bytes | None]:
    db_session.expire_all()
    row = await db_session.get(PrintArchive, row_id)
    if not row.thumbnail_path:
        return None, None
    return row.thumbnail_path, (root / row.thumbnail_path).read_bytes()


async def test_later_plates_get_their_own_picture_and_the_first_keeps_its(
    db_session, test_engine, printer_factory, archive_root
):
    printer = await printer_factory()
    file_path, first_picture = _shared_folder(archive_root)
    first = await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=1)
    second = await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=2)
    third = await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=3)
    third_trashed = await _row(
        db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=3, deleted=True
    )

    await _run(test_engine)

    assert await _picture_of(db_session, archive_root, first) == (first_picture, PICTURES[1])
    assert (await _picture_of(db_session, archive_root, second))[1] == PICTURES[2]
    third_path, third_bytes = await _picture_of(db_session, archive_root, third)
    assert third_bytes == PICTURES[3]
    # A trashed print can be restored: it is repaired too, and to the same copy.
    assert await _picture_of(db_session, archive_root, third_trashed) == (third_path, PICTURES[3])
    assert (archive_root / first_picture).read_bytes() == PICTURES[1], "the first print's picture is untouched"


async def test_a_rerun_changes_nothing(db_session, test_engine, printer_factory, archive_root):
    printer = await printer_factory()
    file_path, first_picture = _shared_folder(archive_root)
    await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=1)
    second = await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=2)

    await _run(test_engine)
    repaired = await _picture_of(db_session, archive_root, second)
    folder = (archive_root / file_path).parent
    files_after_first_run = sorted(p.name for p in folder.iterdir())

    await _run(test_engine)

    assert await _picture_of(db_session, archive_root, second) == repaired
    assert sorted(p.name for p in folder.iterdir()) == files_after_first_run


async def test_what_it_cannot_read_the_plate_from_keeps_its_picture(
    db_session, test_engine, printer_factory, archive_root
):
    """Never erases: a plate the file holds no picture of, an unknown plate, a
    missing 3MF – each row keeps the picture it has."""
    printer = await printer_factory()
    file_path, first_picture = _shared_folder(archive_root, plates=(1, 2))
    await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=1)
    no_picture_of_plate = await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=3)
    unknown_plate = await _row(db_session, printer.id, file_path=file_path, thumbnail_path=first_picture, plate=None)

    gone = "archive/1/20261101_000000_Gone/Gone.gcode.3mf"
    gone_picture = "archive/1/20261101_000000_Gone/thumbnail.png"
    (archive_root / gone_picture).parent.mkdir(parents=True)
    (archive_root / gone_picture).write_bytes(PICTURES[1])
    await _row(db_session, printer.id, file_path=gone, thumbnail_path=gone_picture, plate=1)
    missing_file = await _row(db_session, printer.id, file_path=gone, thumbnail_path=gone_picture, plate=2)

    await _run(test_engine)

    for row_id, expected in (
        (no_picture_of_plate, first_picture),
        (unknown_plate, first_picture),
        (missing_file, gone_picture),
    ):
        assert (await _picture_of(db_session, archive_root, row_id))[0] == expected
