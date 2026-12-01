"""Integration tests for the /auto-queue REST endpoints.

Regression coverage for the response builder. The original feature commit
(81ae73f) accessed ``item.archive.original_filename`` / ``item.library_file
.original_filename`` — neither model has that attribute. Every successful
POST therefore committed the rows, then raised ``AttributeError`` while
serialising the response, so the client got 500 even though the items had
already landed in the table. Operators retried, items duplicated, and the
auto-queue scheduler picked up more rows than the user expected.

These tests round-trip a POST → GET so the builder runs against rows with
both an ``archive`` relationship and a ``library_file`` relationship
populated. A latent ``AttributeError`` would surface as 500 on POST or as
the GET list collapsing on the first row.
"""

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.unit.services.test_product_composition import counting_statements


@pytest.mark.asyncio
@pytest.mark.integration
async def test_pending_summary_counts_only_unassigned_rows(async_client: AsyncClient, db_session):
    """Stopped jobs are counted apart: they are not waiting work, and they must not vanish from the menu."""
    from backend.app.models.auto_queue import AutoQueueItem

    db_session.add_all(
        [
            AutoQueueItem(status="pending"),
            AutoQueueItem(status="pending"),
            AutoQueueItem(status="assigned"),
            AutoQueueItem(status="failed"),
        ]
    )
    await db_session.commit()

    response = await async_client.get("/api/v1/auto-queue/summary")
    assert response.status_code == 200, response.text
    assert response.json() == {"pending_count": 2, "failed_count": 1}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_post_auto_queue_with_archive_returns_200_and_includes_archive_name(
    async_client: AsyncClient, db_session, tmp_path
):
    from backend.app.models.archive import PrintArchive

    archive = PrintArchive(
        filename="multi_plate.3mf",
        print_name="Multi Plate Project",
        file_path=str(
            write_routing_3mf(
                tmp_path / "multi_plate.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
            )
        ),
        file_size=1024,
        content_hash="aq_archive_hash_0001",
        status="completed",
    )
    db_session.add(archive)
    await db_session.commit()
    await db_session.refresh(archive)

    response = await async_client.post("/api/v1/auto-queue/", json={"archive_id": archive.id})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["archive_id"] == archive.id
    assert payload["library_file_id"] is None
    # ``print_name`` wins over ``filename`` for archive surface.
    assert payload["archive_name"] == "Multi Plate Project"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_post_auto_queue_with_library_file_returns_200_and_includes_filename(
    async_client: AsyncClient, db_session, tmp_path, monkeypatch
):
    from backend.app.models.library import LibraryFile

    library_file = LibraryFile(
        filename="part_x5.gcode.3mf",
        file_path=str(
            write_routing_3mf(
                tmp_path / "aq_libfile_hash_0001.3mf",
                {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]},
            )
        ),
        file_type="gcode",
        file_size=2048,
        file_hash="aq_libfile_hash_0001",
    )
    db_session.add(library_file)
    await db_session.commit()
    await db_session.refresh(library_file)

    from sqlalchemy import func

    from backend.app.core import database
    from backend.app.models.auto_queue import AutoQueueItem

    announced = []

    async def observe(*, job_name, target, **_):
        async with database.async_session() as reader:
            count = await reader.scalar(select(func.count()).select_from(AutoQueueItem))
        announced.append((job_name, target, count))

    monkeypatch.setattr("backend.app.services.notification_service.notification_service.on_queue_job_added", observe)
    response = await async_client.post(
        "/api/v1/auto-queue/",
        json={"library_file_id": library_file.id, "force_color_match": True, "quantity": 2},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["library_file_id"] == library_file.id
    assert payload["archive_id"] is None
    # No ``file_metadata['print_name']`` present → falls back to ``filename``.
    assert payload["library_file_name"] == "part_x5.gcode.3mf"
    assert payload["required_filament_types"] == ["PLA"]
    assert payload["forced_filament_colors"] == {"1": "#FFFFFF"}
    assert announced == [("part_x5", "AutoQueue", 2)]

    refused = await async_client.post("/api/v1/auto-queue/", json={"library_file_id": 987654})
    assert 400 <= refused.status_code < 500
    assert announced == [("part_x5", "AutoQueue", 2)]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_get_auto_queue_list_renders_with_loaded_relationships(async_client: AsyncClient, db_session, tmp_path):
    """GET /auto-queue/ must serialise every row's relationships without
    raising. The original AttributeError would surface on the first row
    that had a non-null archive / library_file."""
    from backend.app.models.archive import PrintArchive
    from backend.app.models.library import LibraryFile

    archive = PrintArchive(
        filename="aq_get_archive.3mf",
        print_name="Archive Row",
        file_path=str(
            write_routing_3mf(
                tmp_path / "aq_get_archive.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
            )
        ),
        file_size=1024,
        content_hash="aq_archive_hash_0002",
        status="completed",
    )
    library_file = LibraryFile(
        filename="aq_get_libfile.gcode.3mf",
        file_path=str(
            write_routing_3mf(
                tmp_path / "aq_get_libfile.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
            )
        ),
        file_type="gcode",
        file_size=2048,
        file_hash="aq_libfile_hash_0002",
        file_metadata={"print_name": "Library Print Name"},
    )
    db_session.add_all([archive, library_file])
    await db_session.commit()
    await db_session.refresh(archive)
    await db_session.refresh(library_file)

    for body in (
        {"archive_id": archive.id},
        {"library_file_id": library_file.id},
    ):
        post_resp = await async_client.post("/api/v1/auto-queue/", json=body)
        assert post_resp.status_code == 200, post_resp.text

    list_resp = await async_client.get("/api/v1/auto-queue/")
    assert list_resp.status_code == 200, list_resp.text
    payload = list_resp.json()
    assert len(payload) >= 2
    archive_row = next(item for item in payload if item["archive_id"] == archive.id)
    library_row = next(item for item in payload if item["library_file_id"] == library_file.id)
    assert archive_row["archive_name"] == "Archive Row"
    # ``file_metadata['print_name']`` wins over the bare filename for library files.
    assert library_row["library_file_name"] == "Library Print Name"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancelling_an_unrouted_item_deletes_the_row(async_client: AsyncClient, db_session, tmp_path):
    """Cancel before dispatch is a hard delete, not ``status='cancelled'``.

    A row that never reached a printer has no ``print_queue`` partner, and
    ``queue_counters.detach_print_queue_refs`` — the only delete this table has
    — starts from exactly that partner. Parked as ``cancelled`` the row was
    therefore unreachable by every reader (the scheduler selects
    ``status='pending'``, the UI asks for ``?status=pending``, the counters come
    off ``print_archives.from_auto_queue``) *and* undeletable, accumulating one
    per cancel.

    Also covers the response: it is built while the row still exists, and it
    reads the relationships, which an ``AsyncSession`` cannot lazy-load — so a
    plain ``select()`` here would 500 after having already committed.
    """
    from backend.app.models.archive import PrintArchive
    from backend.app.models.auto_queue import AutoQueueItem

    archive = PrintArchive(
        filename="aq_cancel.3mf",
        print_name="Cancel Me",
        file_path=str(
            write_routing_3mf(
                tmp_path / "aq_cancel.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
            )
        ),
        file_size=1024,
        content_hash="aq_archive_hash_0003",
        status="completed",
    )
    db_session.add(archive)
    await db_session.commit()
    await db_session.refresh(archive)

    created = await async_client.post("/api/v1/auto-queue/", json={"archive_id": archive.id})
    assert created.status_code == 200, created.text
    item_id = created.json()["id"]

    response = await async_client.delete(f"/api/v1/auto-queue/{item_id}")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "cancelled"
    assert payload["cancelled_at"] is not None
    assert payload["archive_name"] == "Cancel Me"

    row = (await db_session.execute(select(AutoQueueItem).where(AutoQueueItem.id == item_id))).scalar_one_or_none()
    assert row is None, "an un-routed cancel must delete the row, not park it as cancelled"

    # The row is gone, so a repeat cancel is a 404 rather than a ghost 200.
    repeat = await async_client.delete(f"/api/v1/auto-queue/{item_id}")
    assert repeat.status_code == 404


@pytest.mark.asyncio
@pytest.mark.integration
async def test_batch_edit_reaches_every_pending_copy_but_not_their_positions(
    async_client: AsyncClient, db_session, tmp_path
):
    """One edit for N identical copies; positions stay per-copy (a group edit
    that stacked the batch onto one slot would undo any manual reorder)."""
    from backend.app.models.auto_queue import AutoQueueItem
    from backend.app.models.library import LibraryFile

    library_file = LibraryFile(
        filename="aq_batch_edit.gcode.3mf",
        file_path=str(
            write_routing_3mf(
                tmp_path / "aq_batch_edit.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
            )
        ),
        file_type="gcode",
        file_size=2048,
        file_hash="aq_libfile_hash_edit",
    )
    db_session.add(library_file)
    await db_session.commit()
    await db_session.refresh(library_file)

    created = await async_client.post("/api/v1/auto-queue/", json={"library_file_id": library_file.id, "quantity": 3})
    assert created.status_code == 200, created.text
    batch_id = created.json()["batch_id"]

    response = await async_client.put(
        f"/api/v1/auto-queue/batch/{batch_id}",
        json={"timelapse": True, "target_model": "P1S", "position": 999},
    )
    assert response.status_code == 200, response.text
    assert response.json()["affected"] == 3

    rows = (await db_session.execute(select(AutoQueueItem).where(AutoQueueItem.batch_id == batch_id))).scalars().all()
    assert len(rows) == 3
    assert all(r.timelapse is True for r in rows)
    assert all(r.target_model == "P1S" for r in rows)
    # Positions untouched — still three distinct slots.
    assert len({r.position for r in rows}) == 3

    missing = await async_client.put(
        "/api/v1/auto-queue/batch/00000000-0000-0000-0000-000000000000",
        json={"timelapse": True},
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancelling_a_batch_deletes_its_unrouted_rows(async_client: AsyncClient, db_session, tmp_path):
    """Batch cancel follows the same rule as the single-item cancel."""
    from backend.app.models.auto_queue import AutoQueueItem
    from backend.app.models.library import LibraryFile

    library_file = LibraryFile(
        filename="aq_batch_cancel.gcode.3mf",
        file_path=str(
            write_routing_3mf(
                tmp_path / "aq_batch_cancel.3mf", {1: [{"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"}]}
            )
        ),
        file_type="gcode",
        file_size=2048,
        file_hash="aq_libfile_hash_0003",
    )
    db_session.add(library_file)
    await db_session.commit()
    await db_session.refresh(library_file)

    created = await async_client.post("/api/v1/auto-queue/", json={"library_file_id": library_file.id, "quantity": 3})
    assert created.status_code == 200, created.text
    batch_id = created.json()["batch_id"]
    assert batch_id

    response = await async_client.delete(f"/api/v1/auto-queue/batch/{batch_id}")
    assert response.status_code == 200, response.text
    assert response.json()["affected"] == 3

    rows = (await db_session.execute(select(AutoQueueItem).where(AutoQueueItem.batch_id == batch_id))).scalars().all()
    assert list(rows) == [], "batch cancel must delete un-routed rows"


async def _promoted(db_session, *, auto_status: str, batch_id: str | None = None, assigned: bool = True):
    """A router row and the printer row its promotion wrote, the printer's counter at a sentinel."""
    from backend.app.models.auto_queue import AutoQueueItem
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer import Printer
    from backend.app.models.printer_queue import PrinterQueue

    printer = Printer(name="AQ cascade", ip_address="192.168.66.1", serial_number="AQCASCADE1", access_code="12345678")
    db_session.add(printer)
    await db_session.flush()
    queue = PrinterQueue(id=printer.id, printer_id=printer.id, pending_count=99)
    auto = AutoQueueItem(status=auto_status, batch_id=batch_id)
    db_session.add_all([queue, auto])
    await db_session.flush()
    row = PrintQueueItem(queue_id=queue.id, status="pending", position=1, source_auto_item_id=auto.id)
    db_session.add(row)
    await db_session.flush()
    if assigned:
        auto.assigned_to_item_id = row.id
    await db_session.commit()
    return auto, row, queue


async def _reread(db_session, model, row_id):
    return await db_session.get(model, row_id, populate_existing=True)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancelling_a_routed_item_dates_its_printer_row(async_client: AsyncClient, db_session):
    """G03 E3a: the cascade onto the promoted printer row stamps its end (the previous-success gate orders
    finished rows by it; an undated cancel sorted first on PostgreSQL) and recounts that queue."""
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer_queue import PrinterQueue

    auto, row, queue = await _promoted(db_session, auto_status="assigned")

    response = await async_client.delete(f"/api/v1/auto-queue/{auto.id}")

    assert response.status_code == 200, response.text
    row = await _reread(db_session, PrintQueueItem, row.id)
    assert row.status == "cancelled" and row.completed_at is not None
    assert (await _reread(db_session, PrinterQueue, queue.id)).pending_count == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancelling_a_batch_dates_the_printer_rows_it_reaches(async_client: AsyncClient, db_session):
    """The batch cancel's second cascade -- a copy the scheduler routed between the read and the write."""
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer_queue import PrinterQueue

    _auto, row, queue = await _promoted(db_session, auto_status="pending", batch_id="aq-cascade", assigned=False)

    response = await async_client.delete("/api/v1/auto-queue/batch/aq-cascade")

    assert response.status_code == 200, response.text
    row = await _reread(db_session, PrintQueueItem, row.id)
    assert row.status == "cancelled" and row.completed_at is not None
    assert (await _reread(db_session, PrinterQueue, queue.id)).pending_count == 0


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    "body",
    [
        {"archive_id": 0, "library_file_id": 5},
        {"archive_id": 5, "library_file_id": 0},
        # G03 D6: both at once -- the archive's bytes were captured while the row kept the library id.
        {"archive_id": 5, "library_file_id": 6},
    ],
)
async def test_the_auto_queue_door_takes_exactly_one_real_source(async_client: AsyncClient, body):
    response = await async_client.post("/api/v1/auto-queue/", json=body)

    assert response.status_code == 422, response.text


# ======================================================================
# Filing an auto-queue row under its order line (spec pass 7, Decision 4a)
# ======================================================================


async def _order_catalog(db_session, tmp_path, *, materials, plates=((1, "PETG", "shade"),)):
    """A product whose plates come from ``plates`` (index, filament, object),
    and an order carrying one line per entry of ``materials``.

    Returns (library file, order, lines). Each plate gets its own
    ``ProductPlate`` at that exact index, so a multi-plate file can be asked
    about plate by plate.
    """
    from backend.app.models.library import LibraryFile
    from backend.app.models.product import Product, ProductPart, ProductPlate
    from backend.app.models.project import Project
    from backend.app.models.project_line import ProjectLine

    lib_file = LibraryFile(
        filename="lamp.gcode.3mf",
        file_path=str(
            write_routing_3mf(
                tmp_path / "lamp.gcode.3mf",
                {
                    index: [{"id": 1, "type": filament, "color": "#FFFFFF", "used_g": "1"}]
                    for index, filament, _ in plates
                },
            )
        ),
        file_type="gcode",
        file_size=1,
        file_metadata={
            "plates": [
                {
                    "index": index,
                    "printable_objects": {"1": obj},
                    "print_time_seconds": 100,
                    "filaments": [{"slot_id": 1, "type": filament}],
                }
                for index, filament, obj in plates
            ]
        },
    )
    product = Product(name="Lamp")
    db_session.add_all([lib_file, product])
    await db_session.flush()
    db_session.add_all(
        [
            ProductPart(product_id=product.id, kind="printed", name=obj, name_key=obj, qty_per_unit=1, aliases=[obj])
            for _index, _filament, obj in plates
        ]
        + [
            ProductPlate(product_id=product.id, library_file_id=lib_file.id, plate_index=index)
            for index, _f, _o in plates
        ]
    )
    order = Project(name="O", status="active", priority="normal")
    db_session.add(order)
    await db_session.flush()
    lines = [
        ProjectLine(project_id=order.id, product_id=product.id, quantity=2, material=material, sort_order=i)
        for i, material in enumerate(materials)
    ]
    db_session.add_all(lines)
    await db_session.commit()
    return lib_file, order, lines


@pytest.mark.asyncio
@pytest.mark.integration
async def test_auto_queueing_with_only_an_order_files_the_unambiguous_line(
    async_client: AsyncClient, db_session, tmp_path
):
    from backend.app.models.auto_queue import AutoQueueItem

    lib_file, order, lines = await _order_catalog(db_session, tmp_path, materials=["PLA", "PETG"])

    r = await async_client.post(
        "/api/v1/auto-queue/",
        json={"library_file_id": lib_file.id, "project_id": order.id, "plate_id": 1},
    )
    assert r.status_code == 200, r.text

    row = (await db_session.execute(select(AutoQueueItem).where(AutoQueueItem.id == r.json()["id"]))).scalar_one()
    assert (row.project_id, row.project_line_id) == (order.id, lines[1].id)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_auto_queueing_leaves_the_line_null_when_two_lines_are_alike(
    async_client: AsyncClient, db_session, tmp_path
):
    from backend.app.models.auto_queue import AutoQueueItem

    lib_file, order, _lines = await _order_catalog(db_session, tmp_path, materials=["PETG", "PETG"])

    r = await async_client.post(
        "/api/v1/auto-queue/",
        json={"library_file_id": lib_file.id, "project_id": order.id, "plate_id": 1},
    )
    assert r.status_code == 200, r.text

    row = (await db_session.execute(select(AutoQueueItem).where(AutoQueueItem.id == r.json()["id"]))).scalar_one()
    assert row.project_id == order.id and row.project_line_id is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_line_is_resolved_per_plate_inside_the_fan_out(
    async_client: AsyncClient, db_session, test_engine, tmp_path
):
    """⚠️ One request, two plates, two different lines — read once.

    ``plate_ids`` fans out to a row per plate, and the plates of one 3MF can
    carry different filaments — so the QUESTION is asked inside the loop. Asking
    once for the whole request would file both rows under whichever plate was
    read first, and half the order would count the other half's work.

    The rows the question READS are another matter: the order's lines and the
    library file depend on the order and the file, never on the plate index, so
    they are loaded once before the loop (``order_filing.line_filer``). Calling
    ``resolve_line_id`` per plate repeated both SELECTs per plate of a
    multi-plate request, which is why the count is part of this test.
    """
    from backend.app.models.auto_queue import AutoQueueItem

    lib_file, order, lines = await _order_catalog(
        db_session, tmp_path, materials=["PLA", "PETG"], plates=((1, "PLA", "base"), (2, "PETG", "shade"))
    )

    with counting_statements(test_engine, match="FROM project_lines") as lines_read:
        r = await async_client.post(
            "/api/v1/auto-queue/",
            json={"library_file_id": lib_file.id, "project_id": order.id, "plate_ids": [1, 2]},
        )
    assert r.status_code == 200, r.text

    rows = (await db_session.execute(select(AutoQueueItem).order_by(AutoQueueItem.plate_id))).scalars().all()
    assert [(row.plate_id, row.project_line_id) for row in rows] == [(1, lines[0].id), (2, lines[1].id)]
    assert len(lines_read) == 1, lines_read


@pytest.mark.parametrize("global_exact", [True, False])
async def test_exact_colors_use_only_printed_channels_of_the_captured_plate(
    async_client, db_session, tmp_path, global_exact
):
    from backend.app.models.library import LibraryFile

    path = write_routing_3mf(
        tmp_path / "two-profiles.3mf",
        {
            1: [
                {"id": 1, "type": "PLA", "color": "#000000", "used_g": "1"},
                {"id": 2, "type": "PETG", "color": "#112233", "used_g": "0"},
                {"id": 3, "type": "PLA", "color": "#FFFFFF", "used_g": "2"},
            ],
            2: [{"id": 2, "type": "PETG", "color": "#00FF00", "used_g": "3"}],
        },
    )
    source = LibraryFile(
        filename=path.name,
        file_path=str(path),
        file_type="gcode",
        file_size=path.stat().st_size,
        file_hash="g03-c-n15-captured",
    )
    db_session.add(source)
    await db_session.commit()

    response = await async_client.post(
        "/api/v1/auto-queue/",
        json={
            "library_file_id": source.id,
            "plate_id": 1,
            "force_color_match": global_exact,
            "filament_overrides": [{"slot_id": 3, "color": "#223344", "force_color_match": True}],
        },
    )
    assert response.status_code == 200, response.text
    item_id = response.json()["id"]
    write_routing_3mf(path, {1: [{"id": 1, "type": "PLA", "color": "#FF0000", "used_g": "1"}]})

    response = await async_client.get(f"/api/v1/auto-queue/{item_id}")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["required_filament_types"] == ["PLA"]
    expected = {"1": "#000000", "3": "#223344"} if global_exact else {"3": "#223344"}
    assert payload["forced_filament_colors"] == expected
