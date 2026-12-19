"""m288 on PostgreSQL: the stock's DDL a PostgreSQL install upgrades through.

A SQLite→PostgreSQL move imports the file at its migration level and resumes the chain there,
so m288's own DDL — not ``create_all`` — builds these tables on an upgraded PostgreSQL. What it
builds has the indexes ``create_all`` builds, a fresh install is left as it is, and an
instance has at most one current installation.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m288_spare_parts_stock as m288
from backend.tests import embedded_pg_cluster

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")

TABLES = (
    "spare_part_act_lines",
    "spare_part_installations",
    "spare_part_instances",
    "spare_part_batches",
    "spare_part_acts",
)
ITEM_COLUMNS = ("stock_new", "stock_used", "low_notified")
LATER_INDEXES = {"ux_spare_part_instances_serial", "ix_spare_part_installations_carrier"}


@pytest.fixture
async def pg_engine(monkeypatch):
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    # The migration helpers ask the configured dialect, as in a running install.
    monkeypatch.setattr("backend.app.migrations.helpers.is_postgres", lambda: True)
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


async def _indexes(conn) -> set[tuple[str, str, str]]:
    rows = await conn.execute(
        text(
            "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = ANY(:t)"
        ),
        {"t": list(TABLES)},
    )
    return {tuple(row) for row in rows.all()}


async def _item_columns(conn) -> set[tuple]:
    rows = await conn.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_name = 'spare_part_items' AND column_name = ANY(:c)"
        ),
        {"c": list(ITEM_COLUMNS)},
    )
    return {tuple(row) for row in rows.all()}


async def test_upgrade_builds_what_create_all_builds(pg_engine):
    async with pg_engine.begin() as conn:
        expected = await _indexes(conn)
        columns = await _item_columns(conn)
        assert len(columns) == 3
        # A fresh install: create_all made everything; the upgrade changes nothing.
        await m288.upgrade(conn)
        assert await _indexes(conn) == expected
    async with pg_engine.begin() as conn:
        for table in TABLES:
            await conn.exec_driver_sql(f"DROP TABLE {table} CASCADE")
        for column in ITEM_COLUMNS:
            await conn.exec_driver_sql(f"ALTER TABLE spare_part_items DROP COLUMN {column}")
    async with pg_engine.begin() as conn:
        await m288.upgrade(conn)
        await m288.replay(conn)
        # Indexes a later migration adds on these tables are that migration's (m318: an accessory's
        # serial, a part's carrier) -- m288 builds what was there when it shipped.
        assert await _indexes(conn) == {row for row in expected if row[1] not in LATER_INDEXES}
        assert await _item_columns(conn) == columns


async def test_an_instance_has_one_current_installation_on_postgres(pg_engine):
    async with pg_engine.begin() as conn:
        await conn.exec_driver_sql(
            "INSERT INTO spare_part_groups (id, name, name_key, unit, installable, is_archived, created_at)"
            " VALUES (1, 'Hotends', 'hotends', 'pcs', TRUE, FALSE, now())"
        )
        await conn.exec_driver_sql(
            "INSERT INTO spare_part_items (id, group_id, manufacturer, identity_key, is_archived, created_at,"
            " updated_at) VALUES (1, 1, 'Bambu', 'bambu', FALSE, now(), now())"
        )
        await conn.exec_driver_sql(
            "INSERT INTO spare_part_acts (id, kind, occurred_at, created_at, printer_name)"
            " VALUES (1, 'before_tracking', now(), now(), 'X1C')"
        )
        await conn.exec_driver_sql(
            "INSERT INTO spare_part_instances (id, item_id, state, prior_hours, created_at)"
            " VALUES (1, 1, 'installed', 0, now())"
        )
    insert = (
        "INSERT INTO spare_part_installations (instance_id, printer_name, installed_at, install_act_id, removed_at)"
        " VALUES (1, 'X1C', now(), 1, {removed})"
    )
    async with pg_engine.begin() as conn:
        # Removed ones are history, any number of them; one current.
        await conn.exec_driver_sql(insert.format(removed="now()"))
        await conn.exec_driver_sql(insert.format(removed="now()"))
        await conn.exec_driver_sql(insert.format(removed="NULL"))
    with pytest.raises(IntegrityError):
        async with pg_engine.begin() as conn:
            await conn.exec_driver_sql(insert.format(removed="NULL"))
