"""A queue row's filament is the filament of the plate it prints.

The card's estimate, weight and build plate were already read out of the row's
own plate, but its filament type and colour came from the whole file's
metadata — which the parser fills from the FIRST plate. Every plate of a
multi-plate project then showed plate 1's colour: four plates printing grey and
white, each queued row with plate 1's black dot (owner's report, 2026-12-11).

The type and colour now come from the same reader every other per-plate fact of
a row uses (``queue_times.filaments_for_row``): a snapshot job's frozen copy, an
archive's 3MF on disk, a library row's stored plate list. Only filaments the
plate actually uses count, as in the parser's own rule. A row that names no plate
keeps the file's description, exactly as before.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.schemas.print_queue import PrintQueueItemCreate
from backend.app.services import queue_sources, queue_times
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = pytest.mark.integration

BLACK, GREY, WHITE, RED = "#000000", "#808080", "#FFFFFF", "#FF0000"

# Plate 1 is what the file-level metadata describes; the others print something else.
# Plate 2 also lists a filament it does not use (``used_g`` 0), as Bambu Studio does.
PLATES = {
    1: [{"id": 2, "type": "PLA", "color": BLACK, "used_g": "148.5"}],
    2: [
        {"id": 1, "type": "PLA", "color": GREY, "used_g": "105.6"},
        {"id": 2, "type": "PLA", "color": BLACK, "used_g": "0"},
    ],
    5: [
        {"id": 3, "type": "PLA", "color": WHITE, "used_g": "100"},
        {"id": 4, "type": "PETG", "color": RED, "used_g": "10"},
    ],
}

# What ``ThreeMFParser`` stores for the whole file: the first plate's filament,
# and per plate only the filaments in use.
FILE_METADATA = {
    "filament_type": "PLA",
    "filament_color": BLACK,
    "plates": [
        {
            "index": index,
            "filaments": [
                {"slot_id": int(f["id"]), "type": f["type"], "color": f["color"], "used_grams": float(f["used_g"])}
                for f in filaments
                if float(f["used_g"]) > 0
            ],
        }
        for index, filaments in PLATES.items()
    ],
}


@pytest.fixture(autouse=True)
def clean_state():
    """The capture state and the plate cache are module-level; nothing may travel between tests."""
    queue_sources._reset_state()
    queue_times._PLATE_META_CACHE.clear()
    queue_times._DISPLAY_FEEDS.clear()
    yield
    deadline = time.monotonic() + 10
    while queue_sources.active_captures() and time.monotonic() < deadline:  # pragma: no cover - drain
        time.sleep(0.01)
    queue_sources._reset_state()
    queue_times._PLATE_META_CACHE.clear()
    queue_times._DISPLAY_FEEDS.clear()


@pytest.fixture
def sessions(test_engine, monkeypatch):
    """``queue_sources.publish`` owns its transaction, so it needs this engine."""
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    return factory


async def a_library_file(db, tmp_path) -> LibraryFile:
    path = write_routing_3mf(tmp_path / "respooler.gcode.3mf", PLATES, model="P1P")
    row = LibraryFile(
        filename=path.name,
        file_path=str(path),
        file_size=path.stat().st_size,
        file_type="gcode",
        file_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        file_metadata=FILE_METADATA,
    )
    db.add(row)
    await db.commit()
    return row


async def an_archive(db, printer_id: int) -> PrintArchive:
    folder = settings.archive_dir / "plates"
    folder.mkdir(parents=True, exist_ok=True)
    path = write_routing_3mf(folder / "respooler.gcode.3mf", PLATES, model="P1P")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    row = PrintArchive(
        printer_id=printer_id,
        filename=path.name,
        file_path=str(path.relative_to(settings.base_dir)),
        file_size=path.stat().st_size,
        content_hash=digest,
        source_content_hash=digest,
        status="completed",
        filament_type="PLA",
        filament_color=BLACK,
    )
    db.add(row)
    await db.commit()
    return row


async def a_legacy_row(db, queue, **source) -> PrintQueueItem:
    """A row with no captured copy: its original row answers for it."""
    item = PrintQueueItem(queue_id=queue.id, position=1, created_by_id=None, **source)
    db.add(item)
    await db.commit()
    return item


async def row_of(client, item_id: int) -> dict:
    response = await client.get("/api/v1/queue/")
    assert response.status_code == 200, response.text
    return next(row for row in response.json() if row["id"] == item_id)


async def test_a_library_row_shows_its_own_plates_filament(
    async_client, db_session, tmp_path, printer_factory, monkeypatch
):
    _unused, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await a_library_file(db_session, tmp_path)
    item = await a_legacy_row(db_session, queue, library_file_id=source.id, plate_id=2)

    row = await row_of(async_client, item.id)
    assert (row["filament_type"], row["filament_color"]) == ("PLA", GREY)


async def test_an_archive_row_shows_its_own_plates_filament_and_only_what_it_uses(
    async_client, db_session, tmp_path, printer_factory, monkeypatch
):
    _unused, printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await an_archive(db_session, printer.id)
    item = await a_legacy_row(db_session, queue, archive_id=source.id, plate_id=2)

    row = await row_of(async_client, item.id)
    # Plate 2 lists the black filament too, at 0 g: it is not what the plate prints.
    assert (row["filament_type"], row["filament_color"]) == ("PLA", GREY)
    assert row["filaments"] == [{"type": "PLA", "color": GREY}]


async def test_a_captured_job_shows_its_plates_filaments_out_of_its_own_copy(
    async_client, db_session, tmp_path, printer_factory, monkeypatch, sessions
):
    from backend.app.services.queue_add import add_items_to_printer_queue

    _unused, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await a_library_file(db_session, tmp_path)
    items, _queue = await add_items_to_printer_queue(
        db_session,
        PrintQueueItemCreate(queue_id=queue.id, library_file_id=source.id, plate_id=5),
        None,
    )
    assert items[0].queue_source_id is not None

    row = await row_of(async_client, items[0].id)
    assert (row["filament_type"], row["filament_color"]) == ("PLA, PETG", f"{WHITE},{RED}")
    # Material and colour together, as each filament is (upstream #3742): the two lines above
    # list them apart and cannot be read back into pairs.
    assert row["filaments"] == [{"type": "PLA", "color": WHITE}, {"type": "PETG", "color": RED}]


async def test_a_row_naming_no_plate_keeps_the_files_description(
    async_client, db_session, tmp_path, printer_factory, monkeypatch
):
    _unused, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await a_library_file(db_session, tmp_path)
    item = await a_legacy_row(db_session, queue, library_file_id=source.id)

    row = await row_of(async_client, item.id)
    assert (row["filament_type"], row["filament_color"]) == ("PLA", BLACK)
    assert row["filaments"] is None


async def test_a_mapped_row_names_the_tray_each_filament_takes(
    async_client, db_session, tmp_path, printer_factory, monkeypatch
):
    # The owner's report (2026-12-21): the row kept saying the file's colour after the
    # person pinned the slot to a tray. Plate 2 prints slot 1; the pin sends it to the
    # printer's external spool (254), which holds blue PLA.
    _unused, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await a_library_file(db_session, tmp_path)
    # A row written before the routing intent: its mapping is its pin.
    item = await a_legacy_row(db_session, queue, library_file_id=source.id, plate_id=2, ams_mapping="[254, -1]")

    row = await row_of(async_client, item.id)
    assert row["filaments"] == [
        {
            "type": "PLA",
            "color": GREY,
            "tray": {
                "label": "Ext",
                "type": "PLA",
                "color": "0000FF",
                "mismatch": False,
                "empty": False,
                "backup_for": None,
                "wanted": None,
            },
        }
    ]


async def test_an_automatic_row_names_no_tray(async_client, db_session, tmp_path, printer_factory, monkeypatch):
    # Its ``ams_mapping`` is the dialog's suggestion; the dispatcher plans again at the start.
    from backend.app.services.filament_policy import serialize_policy
    from backend.app.services.filament_routing import RoutingPolicy

    _unused, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    source = await a_library_file(db_session, tmp_path)
    item = await a_legacy_row(
        db_session,
        queue,
        library_file_id=source.id,
        plate_id=2,
        ams_mapping="[254, -1]",
        filament_routing=serialize_policy(RoutingPolicy(mode="auto")),
    )

    row = await row_of(async_client, item.id)
    assert row["filaments"] == [{"type": "PLA", "color": GREY}]
