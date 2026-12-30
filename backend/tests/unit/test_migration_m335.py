"""m335: of every print there is nothing is used yet."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m335_print_pieces_used as m335

pytestmark = pytest.mark.asyncio


async def test_the_prints_there_are_start_unused_and_a_second_run_changes_nothing():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE print_archive_parts (id INTEGER PRIMARY KEY)"))
        await conn.execute(text("INSERT INTO print_archive_parts (id) VALUES (1)"))
        await m335.upgrade(conn)
        await conn.execute(text("UPDATE print_archive_parts SET used = 5"))
        await conn.execute(text("INSERT INTO print_archive_parts (id) VALUES (2)"))
        await m335.upgrade(conn)
        rows = await conn.execute(text("SELECT id, used FROM print_archive_parts ORDER BY id"))
        assert rows.all() == [(1, 5), (2, 0)]
    await engine.dispose()
