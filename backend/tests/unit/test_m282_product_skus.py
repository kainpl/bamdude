"""m282: a product's SKUs move into their own table (spec workshop-variant-skus, rules 1–4).

The product's own SKU becomes the row with the empty set; ``products.sku`` / ``sku_key`` and
their unique index go.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m282_product_skus as m282


async def _columns(conn, table: str) -> list[str]:
    return [row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).all()]


async def _schema_at_m281(conn) -> None:
    for ddl in (
        "CREATE TABLE products (id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL,"
        " sku VARCHAR(64), sku_key VARCHAR(255), version VARCHAR(64))",
        "CREATE UNIQUE INDEX ix_products_sku_key ON products (sku_key)",
        "CREATE TABLE product_variant_groups (id INTEGER PRIMARY KEY,"
        " product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE)",
        "CREATE TABLE product_variant_options (id INTEGER PRIMARY KEY,"
        " group_id INTEGER NOT NULL REFERENCES product_variant_groups(id) ON DELETE CASCADE)",
        "CREATE TABLE project_lines (id INTEGER PRIMARY KEY,"
        " product_id INTEGER REFERENCES products(id) ON DELETE CASCADE)",
        "CREATE TABLE stock_items (id INTEGER PRIMARY KEY,"
        " product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE)",
        "INSERT INTO products (id, name, sku, sku_key) VALUES (1, 'Lamp', 'LMP-1', 'lmp-1')",
        "INSERT INTO products (id, name, sku, sku_key) VALUES (2, 'Vase', NULL, NULL)",
        "INSERT INTO products (id, name, sku, sku_key) VALUES (3, 'Cup', '   ', NULL)",
        "INSERT INTO project_lines (id, product_id) VALUES (10, 1)",
        "INSERT INTO stock_items (id, product_id) VALUES (20, 1)",
    ):
        await conn.exec_driver_sql(ddl)


async def _run(*steps):
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            await _schema_at_m281(conn)
            for step in steps:
                await step(conn)
            skus = (
                await conn.execute(text("SELECT product_id, sku, sku_key, set_key FROM product_skus ORDER BY id"))
            ).all()
            columns = await _columns(conn, "products")
            option_columns = await _columns(conn, "product_sku_options")
            lines = (await conn.execute(text("SELECT id FROM project_lines"))).scalars().all()
            items = (await conn.execute(text("SELECT id FROM stock_items"))).scalars().all()
            names = (await conn.execute(text("SELECT name FROM products ORDER BY id"))).scalars().all()
        return skus, columns, option_columns, lines, items, names
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_moves_each_product_sku_to_an_empty_set_row():
    skus, columns, option_columns, _, _, names = await _run(m282.upgrade)
    assert [tuple(r) for r in skus] == [(1, "LMP-1", "lmp-1", "")]
    assert "sku" not in columns and "sku_key" not in columns
    assert {"sku_id", "option_id", "group_id"} <= set(option_columns)
    assert names == ["Lamp", "Vase", "Cup"]


@pytest.mark.asyncio
async def test_upgrade_and_replay_are_repeat_safe():
    skus, columns, _, _, _, _ = await _run(m282.upgrade, m282.upgrade, m282.replay)
    assert [tuple(r) for r in skus] == [(1, "LMP-1", "lmp-1", "")]
    assert "sku" not in columns


@pytest.mark.asyncio
async def test_children_survive():
    _, _, _, lines, items, _ = await _run(m282.upgrade)
    assert lines == [10]
    assert items == [20]


def test_the_migration_is_named_and_numbered():
    assert m282.version == 282
    assert m282.name == "product_skus"
