"""m285: an order's external ID, and its snapshot on dispatch notes and write-off acts."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m285_order_external_id as m285

TABLES = {"projects": "external_id", "stock_issues": "order_external_id", "stock_write_offs": "order_external_id"}


async def _base(conn) -> None:
    for table in TABLES:
        await conn.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")


async def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


async def test_m285_adds_the_three_columns():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await _base(conn)
            await m285.upgrade(conn)
            for table, column in TABLES.items():
                assert column in await _columns(conn, table), table
    finally:
        await engine.dispose()


async def test_m285_upgrade_is_repeat_safe():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await _base(conn)
            await m285.upgrade(conn)
            await m285.upgrade(conn)
            await m285.replay(conn)
    finally:
        await engine.dispose()
