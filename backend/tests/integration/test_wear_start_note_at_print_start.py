"""A print's wear starts at the hour counter where the printer is seen running it (spec printer-depreciation).

Our dispatch creates the archive as ``printing`` before the upload, so the counter it notes is the
dispatch's; the start the printer reports replaces it, as it replaces ``started_at``. An external
start notes the counter on the row it creates. Driven through the real ``on_print_start``.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.tests.integration.test_post_rebuild_review_fixes import (  # noqa: F401 -- the fixture
    clear_print_registries,
    print_starts,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

AT_DISPATCH = 100
AT_START = 500


async def _counter_at(db_session, printer_id: int, seconds: int) -> None:
    await db_session.execute(update(Printer).where(Printer.id == printer_id).values(runtime_seconds=seconds))
    await db_session.commit()


@pytest.fixture(autouse=True)
def _no_ftp(monkeypatch):
    # An external start fetches its 3MF off the printer; none here.
    from unittest.mock import AsyncMock

    monkeypatch.setattr("backend.app.services.archive_download.try_download_3mf", AsyncMock(return_value=None))


async def test_the_observed_start_replaces_the_dispatch_note(
    db_session,
    test_engine,
    monkeypatch,
    printer_factory,
    clear_print_registries,  # noqa: F811
):
    from backend.app import main as main_module
    from backend.app.services.print_run_binding import bind_prepared_print_run

    printer = await printer_factory()
    printer_id = printer.id
    archive = PrintArchive(
        printer_id=printer_id,
        filename="widget.gcode.3mf",
        file_path="",
        file_size=0,
        print_name="widget",
        status="printing",
        subtask_id="77",
        extra_data={"dispatch_intent": {"version": 1, "submission_id": "77"}},
        dispatch_phase="sent",
        dispatch_boot_id="this-boot",
        wear_runtime_start=AT_DISPATCH,
    )
    db_session.add(archive)
    await db_session.commit()
    archive_id, identity = archive.id, archive.recovery_identity
    await _counter_at(db_session, printer_id, AT_START)
    main_module._expected_prints[(printer_id, "widget")] = archive_id
    bind_prepared_print_run(
        main_module.printer_manager,
        printer_id=printer_id,
        archive_id=archive_id,
        archive_identity=identity,
        expected_submission_id="77",
        listed=True,
    )

    await print_starts(test_engine, monkeypatch, printer_id)

    db_session.expire_all()
    noted = await db_session.scalar(select(PrintArchive.wear_runtime_start).where(PrintArchive.id == archive_id))
    assert noted == AT_START


async def test_an_external_start_notes_the_counter(
    db_session,
    test_engine,
    monkeypatch,
    printer_factory,
    clear_print_registries,  # noqa: F811
):
    printer = await printer_factory()
    printer_id = printer.id
    await _counter_at(db_session, printer_id, AT_START)

    await print_starts(test_engine, monkeypatch, printer_id)

    db_session.expire_all()
    rows = (await db_session.execute(select(PrintArchive).where(PrintArchive.printer_id == printer_id))).scalars().all()
    assert [row.wear_runtime_start for row in rows] == [AT_START]
