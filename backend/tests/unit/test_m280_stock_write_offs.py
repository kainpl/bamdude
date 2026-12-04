"""m280: write-off acts — two tables and the act's id on both ledgers' movements (spec
workshop-write-offs-and-manual-issue, part A); the two new part-ledger reasons."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m280_stock_write_offs as m280
from backend.app.services import part_stock


async def _columns(conn, table: str) -> list[str]:
    return [row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).all()]


async def _indexes(conn, table: str) -> list[str]:
    return [row[1] for row in (await conn.execute(text(f"PRAGMA index_list({table})"))).all()]


@pytest.mark.asyncio
async def test_m280_creates_tables_and_columns():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            for ddl in (
                "CREATE TABLE users (id INTEGER PRIMARY KEY)",
                "CREATE TABLE projects (id INTEGER PRIMARY KEY)",
                "CREATE TABLE products (id INTEGER PRIMARY KEY)",
                "CREATE TABLE stock_item_movements (id INTEGER PRIMARY KEY)",
                "CREATE TABLE product_part_stock_movements (id INTEGER PRIMARY KEY)",
            ):
                await conn.exec_driver_sql(ddl)
            await m280.upgrade(conn)
            await m280.upgrade(conn)  # repeat-safe
            acts = await _columns(conn, "stock_write_offs")
            for column in (
                "note",
                "project_id",
                "order_code",
                "order_name",
                "created_by",
                "created_by_name",
                "created_at",
                "supplier",
                "units",
            ):
                assert column in acts
            lines = await _columns(conn, "stock_write_off_lines")
            for column in (
                "write_off_id",
                "position",
                "product_id",
                "product_name",
                "sku",
                "configuration",
                "part_name",
                "quantity",
            ):
                assert column in lines
            for table in ("stock_item_movements", "product_part_stock_movements"):
                assert "write_off_id" in await _columns(conn, table)
                assert f"ix_{table}_write_off_id" in await _indexes(conn, table)
            sql = (
                await conn.execute(text("SELECT sql FROM sqlite_master WHERE name = 'stock_write_offs'"))
            ).scalar_one()
            assert "AUTOINCREMENT" in sql  # the act's code is derived from the id — never reissued
    finally:
        await engine.dispose()


def test_the_migration_is_named_and_numbered():
    assert m280.version == 280
    assert m280.name == "stock_write_offs"


def test_new_reasons_have_signs():
    assert "written_off" in part_stock.REASONS
    assert "issued" in part_stock.REASONS
    assert part_stock._REQUIRED_SIGN["written_off"] == -1
    assert part_stock._REQUIRED_SIGN["issued"] == -1
