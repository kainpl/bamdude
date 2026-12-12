"""m292: a group of people can be limited to some filaments (N52)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m292_group_filament_scope as m292

COLUMNS = {"restrict_filaments", "filament_rule_mode", "filament_rules"}


async def _columns(conn) -> set[str]:
    return {row[1] for row in (await conn.execute(text("PRAGMA table_info(groups)"))).fetchall()}


async def test_m292_adds_the_three_columns_and_every_group_stays_unrestricted():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE groups (id INTEGER PRIMARY KEY, name VARCHAR(100))")
            await conn.exec_driver_sql("INSERT INTO groups (id, name) VALUES (1, 'Operators')")
            await m292.upgrade(conn)
            assert await _columns(conn) >= COLUMNS
            row = (
                await conn.execute(
                    text("SELECT restrict_filaments, filament_rule_mode, filament_rules FROM groups WHERE id = 1")
                )
            ).one()
            assert (bool(row[0]), row[1], row[2]) == (False, "block", None)
    finally:
        await engine.dispose()


async def test_m292_is_repeat_safe_and_skips_a_database_without_groups():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await m292.upgrade(conn)  # no groups table: nothing to do
            await conn.exec_driver_sql("CREATE TABLE groups (id INTEGER PRIMARY KEY)")
            await m292.upgrade(conn)
            await m292.upgrade(conn)
            assert await _columns(conn) >= COLUMNS
    finally:
        await engine.dispose()
