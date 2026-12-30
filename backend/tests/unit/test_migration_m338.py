"""m338: of which print the goods received before it came nothing says."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m338_print_pieces_taken as m338

pytestmark = pytest.mark.asyncio


async def test_the_prints_there_are_say_nothing_and_a_second_run_changes_nothing():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE print_archive_parts (id INTEGER PRIMARY KEY, quantity INTEGER)"))
        await conn.execute(text("INSERT INTO print_archive_parts (id, quantity) VALUES (1, 3)"))
        await m338.upgrade(conn)
        await conn.execute(text("INSERT INTO print_archive_parts (id, quantity, taken) VALUES (2, 3, 2)"))
        await m338.upgrade(conn)
        rows = await conn.execute(text("SELECT id, taken FROM print_archive_parts ORDER BY id"))
        assert rows.all() == [(1, 0), (2, 2)]
    await engine.dispose()
