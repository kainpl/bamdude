"""Dispatch keeps which nozzle each slot went to on the print's archive (spec equipment-wear §5)."""

import pytest

from backend.app.models.archive import PrintArchive
from backend.app.services.background_dispatch import _keep_nozzle_plan
from backend.app.services.print_feeds import stored_nozzle_plan

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def test_the_sent_mapping_is_kept_beside_the_archives_metadata(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id, extra_data={"kept": 1})

    await _keep_nozzle_plan(db_session, archive.id, [1, 16, -1])
    await db_session.commit()

    stored = await db_session.get(PrintArchive, archive.id, populate_existing=True)
    assert stored.extra_data["kept"] == 1
    assert stored_nozzle_plan(stored.extra_data) == {1: "extruder:1", 2: "rack:1"}


async def test_no_mapping_keeps_no_plan(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(printer.id)

    await _keep_nozzle_plan(db_session, archive.id, None)
    await db_session.commit()

    stored = await db_session.get(PrintArchive, archive.id, populate_existing=True)
    assert stored_nozzle_plan(stored.extra_data) is None
