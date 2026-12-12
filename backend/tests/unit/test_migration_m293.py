"""m293 lets a plug's temperature auto-off wait for the bed – once; an existing plug keeps the nozzle."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m293_smart_plug_off_temp_source as m293


@pytest.mark.asyncio
async def test_adds_the_source_once_and_keeps_existing_plugs_on_the_nozzle(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/m293.db")
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "CREATE TABLE smart_plugs (id INTEGER PRIMARY KEY, name VARCHAR(100), off_temp_threshold INTEGER)"
        )
        await conn.exec_driver_sql("INSERT INTO smart_plugs (id, name, off_temp_threshold) VALUES (1, 'P1S', 60)")
    async with engine.begin() as conn:
        await m293.upgrade(conn)
        await m293.upgrade(conn)  # a re-run (DEBUG=true) must not fail
        cols = {row[1] for row in (await conn.exec_driver_sql("PRAGMA table_info(smart_plugs)")).all()}
        row = (
            await conn.exec_driver_sql(
                "SELECT off_temp_source, off_bed_temp_threshold, off_temp_threshold FROM smart_plugs"
            )
        ).one()
    await engine.dispose()
    assert {"off_temp_source", "off_bed_temp_threshold"} <= cols
    assert tuple(row) == ("nozzle", 35, 60)
    assert (m293.version, m293.name) == (293, "smart_plug_off_temp_source")


@pytest.mark.asyncio
async def test_a_database_without_plugs_is_left_alone(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/m293-empty.db")
    async with engine.begin() as conn:
        await m293.upgrade(conn)
        tables = (await conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'")).all()
    await engine.dispose()
    assert tables == []
