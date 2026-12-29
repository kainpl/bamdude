"""m335: every print there is starts as one no deleted order used."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m335_print_used_by_deleted_order as m335

pytestmark = pytest.mark.asyncio


async def test_the_prints_there_are_start_unused_and_a_second_run_changes_nothing():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE print_archives (id INTEGER PRIMARY KEY)"))
        await conn.execute(text("INSERT INTO print_archives (id) VALUES (1)"))
        await m335.upgrade(conn)
        await conn.execute(text("UPDATE print_archives SET used_by_deleted_order = 1"))
        await conn.execute(text("INSERT INTO print_archives (id) VALUES (2)"))
        await m335.upgrade(conn)
        rows = await conn.execute(text("SELECT id, used_by_deleted_order FROM print_archives ORDER BY id"))
        assert rows.all() == [(1, 1), (2, 0)]
    await engine.dispose()
