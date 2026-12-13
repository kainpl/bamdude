"""A print of a multi-plate file shows its own plate, even when the file is shared.

⚠️ Reported from the farm (2026-12-13): a five-plate container printed plate by
plate on one P1S showed plate 1's picture for plates 2-5 – on the printer card
while printing and in the archive afterwards – while the queue showed each
plate right.

Every print of the same unpatched source shares one on-disk 3MF (the chain's
``effective_hash`` dedup), and the reuse branch took the donor row's
``thumbnail_path`` along with the file. The donor was the plate-1 print, so its
picture became every later plate's. The parser had already read the right
plate's picture; the reuse threw it away.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest

# ⚠️ Side effect, not the name: Printer declares its PrinterLocation
# relationship by string and SQLAlchemy cannot resolve it unless this module has
# been imported.
import backend.app.models.printer_location  # noqa: F401
from backend.app.models.archive import PrintArchive
from backend.app.services.archive import ArchiveService

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

#: Pinned so the same payload always zips to the same bytes (see
#: ``test_archive_dispatched_file._FIXED_ZIP_DATE``): the dedup under test keys
#: on the file's hash.
_FIXED_ZIP_DATE = (2026, 1, 1, 0, 0, 0)

PICTURES = {n: f"picture-of-plate-{n}".encode() for n in (1, 2, 3)}


def _multi_plate_3mf(path: Path) -> str:
    """A three-plate container: every plate's picture and G-code, as Bambu Studio exports it."""
    with zipfile.ZipFile(path, "w") as zf:
        for n, picture in PICTURES.items():
            zf.writestr(zipfile.ZipInfo(f"Metadata/plate_{n}.png", date_time=_FIXED_ZIP_DATE), picture)
            zf.writestr(zipfile.ZipInfo(f"Metadata/plate_{n}.gcode", date_time=_FIXED_ZIP_DATE), f"; plate {n}\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def archive_root(tmp_path, monkeypatch):
    from backend.app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "base_dir", tmp_path)
    monkeypatch.setattr(app_settings, "archive_dir", tmp_path / "archive")
    (tmp_path / "archive").mkdir(parents=True, exist_ok=True)
    return tmp_path


def _picture(root: Path, archive: PrintArchive) -> bytes:
    assert archive.thumbnail_path, "the print has no picture at all"
    return (root / archive.thumbnail_path).read_bytes()


async def _print_plate(service: ArchiveService, printer_id: int, src: Path, plate: int) -> PrintArchive:
    archive = await service.archive_print(
        printer_id=printer_id,
        source_file=src,
        original_filename="Respooler.gcode.3mf",
        plate_index=plate,
        print_data={"status": "printing"},
    )
    assert archive is not None
    return archive


async def test_each_plate_of_a_shared_file_keeps_its_own_picture(db_session, printer_factory, archive_root):
    src = archive_root / "Respooler.gcode.3mf"
    _multi_plate_3mf(src)
    printer = await printer_factory()
    service = ArchiveService(db_session)

    first = await _print_plate(service, printer.id, src, 1)
    third = await _print_plate(service, printer.id, src, 3)

    assert third.file_path == first.file_path, "test setup: the second print must reuse the shared file"
    assert _picture(archive_root, first) == PICTURES[1]
    assert _picture(archive_root, third) == PICTURES[3]


async def test_a_repeat_of_the_same_plate_names_the_same_picture(db_session, printer_factory, archive_root):
    """The picture is shared like the file: one copy per plate, not one per print."""
    src = archive_root / "Respooler.gcode.3mf"
    _multi_plate_3mf(src)
    printer = await printer_factory()
    service = ArchiveService(db_session)

    first = await _print_plate(service, printer.id, src, 1)
    again = await _print_plate(service, printer.id, src, 1)
    third = await _print_plate(service, printer.id, src, 3)
    third_again = await _print_plate(service, printer.id, src, 3)

    assert again.thumbnail_path == first.thumbnail_path
    assert third_again.thumbnail_path == third.thumbnail_path
    assert third.thumbnail_path != first.thumbnail_path
    folder = (archive_root / first.file_path).parent
    assert sorted(p.name for p in folder.iterdir() if p.suffix == ".png") == sorted(
        {Path(first.thumbnail_path).name, Path(third.thumbnail_path).name}
    )


async def test_a_late_file_of_another_plate_gets_that_plates_picture(db_session, printer_factory, archive_root):
    """The attach path – every external print's – reuses the shared file the same way."""
    src = archive_root / "Respooler.gcode.3mf"
    _multi_plate_3mf(src)
    printer = await printer_factory()
    service = ArchiveService(db_session)
    first = await _print_plate(service, printer.id, src, 1)

    picked_up = PrintArchive(
        printer_id=printer.id,
        filename="Respooler.gcode.3mf",
        file_path="",
        file_size=0,
        content_hash=None,
        status="printing",
        plate_index=2,
    )
    db_session.add(picked_up)
    await db_session.commit()
    await db_session.refresh(picked_up)

    assert await service.attach_3mf_to_archive(picked_up.id, src, original_filename="Respooler.gcode.3mf") is True

    await db_session.refresh(picked_up)
    assert picked_up.file_path == first.file_path, "test setup: the attach must reuse the shared file"
    assert _picture(archive_root, picked_up) == PICTURES[2]
    await db_session.refresh(first)
    assert _picture(archive_root, first) == PICTURES[1], "the donor's own picture is never touched"
