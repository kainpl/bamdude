"""m288: the spare-parts stock's tables and the catalog item's stock counters.

Batches, instances, installations, acts and their lines; an instance has at most one current
installation (a partial unique index). On a database at m287 the upgrade builds them and gives
an existing item its counters at their defaults; a second run and a fresh ``create_all``
database are left as they are.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core.database import Base, import_all_models
from backend.app.migrations import m287_downtime_and_spare_parts as m287, m288_spare_parts_stock as m288

TABLES = {
    "spare_part_acts",
    "spare_part_batches",
    "spare_part_instances",
    "spare_part_installations",
    "spare_part_act_lines",
}


async def _schema_at_m287(conn) -> None:
    for ddl in (
        "CREATE TABLE users (id INTEGER PRIMARY KEY)",
        "CREATE TABLE printers (id INTEGER PRIMARY KEY, name VARCHAR(255))",
        "CREATE TABLE telegram_chats (id INTEGER PRIMARY KEY)",
        "CREATE TABLE print_archives (id INTEGER PRIMARY KEY)",
        "CREATE TABLE maintenance_history (id INTEGER PRIMARY KEY, printer_id INTEGER)",
        "INSERT INTO printers (id, name) VALUES (1, 'X1C')",
    ):
        await conn.exec_driver_sql(ddl)
    await m287.upgrade(conn)
    await conn.exec_driver_sql(
        "INSERT INTO spare_part_groups (id, name, name_key, unit, installable, is_archived, created_at)"
        " VALUES (1, 'Hotends', 'hotends', 'pcs', 1, 0, '2026-12-01 10:00:00')"
    )
    await conn.exec_driver_sql(
        "INSERT INTO spare_part_items (id, group_id, manufacturer, identity_key, is_archived, created_at, updated_at)"
        " VALUES (1, 1, 'Bambu', 'bambu', 0, '2026-12-01 10:00:00', '2026-12-01 10:00:00')"
    )


@pytest.fixture
async def migrated(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm288.db'}")
    async with engine.begin() as conn:
        await _schema_at_m287(conn)
        await m288.upgrade(conn)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _schema(conn) -> list[tuple]:
    rows = await conn.execute(
        text("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")
    )
    return [tuple(row) for row in rows.all()]


async def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).all()}


async def _indexes(conn) -> set[str]:
    rows = await conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'"))
    return set(rows.scalars().all())


@pytest.mark.asyncio
async def test_upgrade_creates_the_stock_tables_and_the_item_counters(migrated):
    async with migrated.connect() as conn:
        tables = set((await conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))).scalars())
        assert tables >= TABLES
        assert {"stock_new", "stock_used", "low_notified"} <= await _columns(conn, "spare_part_items")
        row = (
            await conn.execute(text("SELECT stock_new, stock_used, low_notified FROM spare_part_items WHERE id = 1"))
        ).one()
        assert (row[0], row[1], bool(row[2])) == (0, 0, False)
        assert {"ix_spare_part_installations_one_current", "ix_spare_part_batches_fifo"} <= await _indexes(conn)
        assert {"kind", "occurred_at", "printer_id", "printer_name", "downtime_record_id", "reverses_act_id"} <= (
            await _columns(conn, "spare_part_acts")
        )
        assert {"condition", "quantity", "amount", "batch_id", "instance_id"} <= await _columns(
            conn, "spare_part_act_lines"
        )


@pytest.mark.asyncio
async def test_an_instance_has_one_current_installation(migrated):
    async with migrated.begin() as conn:
        await conn.exec_driver_sql(
            "INSERT INTO spare_part_acts (id, kind, occurred_at, created_at, printer_name)"
            " VALUES (1, 'before_tracking', '2026-12-01 10:00:00', '2026-12-01 10:00:00', 'X1C')"
        )
        await conn.exec_driver_sql(
            "INSERT INTO spare_part_instances (id, item_id, state, prior_hours, created_at)"
            " VALUES (1, 1, 'installed', 0, '2026-12-01 10:00:00')"
        )
    insert = text(
        "INSERT INTO spare_part_installations (instance_id, printer_id, printer_name, installed_at, install_act_id,"
        " removed_at) VALUES (1, 1, 'X1C', '2026-12-01 10:00:00', 1, :removed)"
    )
    async with migrated.begin() as conn:
        await conn.execute(insert, {"removed": "2026-12-02 10:00:00"})
        await conn.execute(insert, {"removed": "2026-12-03 10:00:00"})
        await conn.execute(insert, {"removed": None})
    with pytest.raises(IntegrityError):
        async with migrated.begin() as conn:
            await conn.execute(insert, {"removed": None})


@pytest.mark.asyncio
async def test_an_act_is_reversed_at_most_once(migrated):
    insert = text(
        "INSERT INTO spare_part_acts (kind, occurred_at, created_at, printer_name, reverses_act_id)"
        " VALUES (:kind, '2026-12-01 10:00:00', '2026-12-01 10:00:00', '', :reverses)"
    )
    async with migrated.begin() as conn:
        await conn.execute(insert, {"kind": "loss", "reverses": None})
        await conn.execute(insert, {"kind": "reversal", "reverses": 1})
    with pytest.raises(IntegrityError):
        async with migrated.begin() as conn:
            await conn.execute(insert, {"kind": "reversal", "reverses": 1})


@pytest.mark.asyncio
async def test_a_second_run_changes_nothing(migrated):
    async with migrated.connect() as conn:
        before = await _schema(conn)
    async with migrated.begin() as conn:
        await m288.upgrade(conn)
        await m288.replay(conn)
    async with migrated.connect() as conn:
        assert await _schema(conn) == before


@pytest.mark.asyncio
async def test_a_fresh_install_is_left_as_create_all_built_it(tmp_path):
    import_all_models()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            before = await _schema(conn)
            await m288.upgrade(conn)
            assert await _schema(conn) == before
            assert {"ix_spare_part_installations_one_current", "ix_spare_part_batches_fifo"} <= await _indexes(conn)
    finally:
        await engine.dispose()


def test_the_migration_is_named_and_numbered():
    assert m288.version == 288
    assert m288.name == "spare_parts_stock"
