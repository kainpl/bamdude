"""A calibration print's charge is in the spool's history, marked — not linked to an archive.

Step 8 of vault ``60-specs/calibration-print-not-an-archive-entry-spec`` (agreed r4): the
filament is charged, so the usage entry exists; every usage answer keeps its ``archive_id``
and adds ``is_calibration`` (one query per page, ``archive_listing.calibration_archive_ids``).
"""

from __future__ import annotations

import pytest

from backend.app.models.spool import Spool
from backend.app.models.spool_usage_history import SpoolUsageHistory

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def test_the_spool_and_farm_histories_mark_a_calibration_charge(
    async_client, db_session, archive_factory, printer_factory
):
    printer = await printer_factory()
    calibration = await archive_factory(printer.id, is_calibration=True, print_name="calibration")
    regular = await archive_factory(printer.id, print_name="part")
    spool = Spool(material="PETG")
    db_session.add(spool)
    await db_session.flush()
    for archive in (calibration, regular):
        db_session.add(
            SpoolUsageHistory(
                spool_id=spool.id, printer_id=printer.id, archive_id=archive.id, weight_used=3.0, percent_used=1
            )
        )
    await db_session.commit()

    own = (await async_client.get(f"/api/v1/inventory/spools/{spool.id}/usage")).json()
    assert {row["archive_id"]: row["is_calibration"] for row in own} == {calibration.id: True, regular.id: False}

    flat = (await async_client.get("/api/v1/inventory/usage")).json()
    assert {row["archive_id"]: row["is_calibration"] for row in flat} == {calibration.id: True, regular.id: False}

    paged = (await async_client.get("/api/v1/inventory/usage?page=1")).json()
    assert {row["archive_id"]: row["is_calibration"] for row in paged["items"]} == {
        calibration.id: True,
        regular.id: False,
    }
