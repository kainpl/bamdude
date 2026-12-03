"""A calibration print's row is not an archive entry — the archive's own readers and doors.

Step 2 of vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4): the
list, search, tags, filter options, duplicates, the last print per printer, the
"no 3MF" banner, every ``/archives/{archive_id}`` route and the print-from-archive
doors treat the row as missing. The row itself stays (the run's identity).
"""

from __future__ import annotations

import pytest

from backend.app.services.archive import ArchiveService, find_archive_for_sd_file

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _pair(archive_factory, printer_factory):
    printer = await printer_factory()
    regular = await archive_factory(
        printer.id, print_name="Regular part", tags="widget", content_hash="h-regular", filament_color="#FF0000"
    )
    calibration = await archive_factory(
        printer.id,
        print_name="Regular part",  # the same name: no duplicate badge either way
        filename="auto_pa_line_calib_mode.gcode.3mf",
        tags="widget,calibration-only",
        content_hash="h-regular",
        filament_type="PETG-CALIB",
        filament_color="#00FF00",
        is_calibration=True,
    )
    return printer, regular, calibration


async def test_the_list_search_tags_and_filters_skip_it(async_client, archive_factory, printer_factory):
    printer, regular, calibration = await _pair(archive_factory, printer_factory)

    listed = (await async_client.get("/api/v1/archives/?per_page=200")).json()
    assert [row["id"] for row in listed["data"]] == [regular.id]
    assert listed["meta"]["total"] == 1

    found = (await async_client.get("/api/v1/archives/search?q=Regular")).json()
    assert [row["id"] for row in found] == [regular.id]

    tags = {tag["name"]: tag["count"] for tag in (await async_client.get("/api/v1/archives/tags")).json()}
    assert tags == {"widget": 1}

    options = (await async_client.get("/api/v1/archives/filter-options")).json()
    assert "PETG-CALIB" not in options["materials"]
    assert "calibration-only" not in options["tags"]


async def test_no_duplicate_no_similar_and_no_last_print_from_it(
    async_client, db_session, archive_factory, printer_factory
):
    printer, regular, calibration = await _pair(archive_factory, printer_factory)

    duplicates = (await async_client.get(f"/api/v1/archives/{regular.id}/duplicates")).json()
    assert calibration.id not in {row["id"] for row in duplicates.get("duplicates", duplicates)}
    hashes, _ = await ArchiveService(db_session).get_duplicate_hashes_and_names()
    assert "h-regular" not in hashes

    last = (await async_client.get(f"/api/v1/archives/last-by-printer?ids={printer.id}")).json()
    assert last[str(printer.id)]["id"] == regular.id

    similar = (await async_client.get(f"/api/v1/archives/{regular.id}/similar")).json()
    assert calibration.id not in {row["archive"]["id"] for row in similar}


async def test_its_own_routes_answer_404(async_client, archive_factory, printer_factory):
    _, regular, calibration = await _pair(archive_factory, printer_factory)

    assert (await async_client.get(f"/api/v1/archives/{regular.id}")).status_code == 200
    assert (await async_client.get(f"/api/v1/archives/{calibration.id}")).status_code == 404
    assert (await async_client.patch(f"/api/v1/archives/{calibration.id}", json={"notes": "x"})).status_code == 404
    assert (await async_client.delete(f"/api/v1/archives/{calibration.id}")).status_code == 404
    assert (await async_client.post(f"/api/v1/archives/{calibration.id}/favorite")).status_code == 404
    compare = await async_client.get(f"/api/v1/archives/compare?archive_ids={regular.id},{calibration.id}")
    assert compare.status_code == 404


async def test_nothing_prints_from_it(async_client, db_session, archive_factory, printer_factory):
    from backend.app.services.printer_queues import ensure_printer_queue

    printer, _, calibration = await _pair(archive_factory, printer_factory)
    await ensure_printer_queue(db_session, printer.id)
    await db_session.commit()
    # A printer's queue is the one with the printer's own id.
    queued = await async_client.post(
        "/api/v1/queue/", json={"queue_id": printer.id, "printer_id": printer.id, "archive_id": calibration.id}
    )
    assert queued.status_code == 404 and "Archive not found" in queued.text, queued.text


async def test_a_card_file_shows_no_calibration_archive(db_session, archive_factory, printer_factory):
    printer, _, calibration = await _pair(archive_factory, printer_factory)

    assert await find_archive_for_sd_file(db_session, printer.id, "auto_pa_line_calib_mode.gcode.3mf") is None
