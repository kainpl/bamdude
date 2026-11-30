"""m277 on PostgreSQL: a K-profile row gets its rack hotend columns, nothing else changes.

``filament_calibration.nozzle_pos`` / ``nozzle_sn`` (N01 stage C) are the row's
provenance, NULL for every existing row; the partial unique index of the active
row is untouched. Destructive only to TEST_POSTGRES_URL (skipped without it).
"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import helpers, m277_kprofile_rack_hotend as m277
from backend.tests.integration.postgres_shared_target import _serialize_shared_postgres_target  # noqa: F401
from backend.tests.integration.test_postgres_scenarios import (
    _async_url,
    _pg_url,
    _wipe,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
async def engine():
    import asyncio

    url = _pg_url()
    await asyncio.to_thread(_wipe, url, all_objects=True)
    eng = create_async_engine(_async_url(url))
    yield eng
    await eng.dispose()


async def test_m277_on_postgres(engine, monkeypatch):
    # The helpers ask settings for the dialect; this engine is PostgreSQL whatever DATABASE_URL says.
    monkeypatch.setattr(helpers, "is_postgres", lambda: True)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE filament_calibration (id SERIAL PRIMARY KEY, printer_id INTEGER NOT NULL, "
                "filament_id VARCHAR(64), nozzle_diameter VARCHAR(8), is_active BOOLEAN NOT NULL DEFAULT false)"
            )
        )
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX ux_filament_cali_active ON filament_calibration "
                "(printer_id, filament_id, nozzle_diameter) WHERE is_active"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO filament_calibration (printer_id, filament_id, nozzle_diameter, is_active) "
                "VALUES (1, 'GFA00', '0.4', true)"
            )
        )
    async with engine.begin() as conn:
        await m277.upgrade(conn)
    async with engine.begin() as conn:
        await m277.replay(conn)  # a rerun changes nothing
    async with engine.connect() as conn:
        columns = {
            r.column_name: (r.data_type, r.character_maximum_length, r.is_nullable)
            for r in await conn.execute(
                text(
                    "SELECT column_name, data_type, character_maximum_length, is_nullable "
                    "FROM information_schema.columns WHERE table_name = 'filament_calibration'"
                )
            )
        }
        row = (await conn.execute(text("SELECT nozzle_pos, nozzle_sn FROM filament_calibration"))).one()
        indexes = [
            r.indexdef
            for r in await conn.execute(
                text("SELECT indexdef FROM pg_indexes WHERE tablename = 'filament_calibration'")
            )
        ]
    assert columns["nozzle_pos"] == ("integer", None, "YES")
    assert columns["nozzle_sn"] == ("character varying", 64, "YES")
    assert tuple(row) == (None, None)
    [active] = [d for d in indexes if "ux_filament_cali_active" in d]
    assert "nozzle_pos" not in active and "nozzle_sn" not in active
