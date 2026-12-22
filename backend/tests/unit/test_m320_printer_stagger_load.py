"""m320: a printer's own staggered-start load; nobody has one after the upgrade."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m320_printer_stagger_load as m320


@pytest.mark.asyncio
async def test_the_upgrade_adds_a_nullable_load_and_runs_twice():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE printers (id INTEGER PRIMARY KEY)")
            await conn.exec_driver_sql("INSERT INTO printers (id) VALUES (1)")
            await m320.upgrade(conn)
            await m320.upgrade(conn)  # repeat-safe
            assert (await conn.execute(text("SELECT stagger_load FROM printers"))).scalar_one() is None
    finally:
        await engine.dispose()


def test_the_migration_is_named_and_numbered():
    assert (m320.version, m320.name) == (320, "printer_stagger_load")
