"""m287 on PostgreSQL: the DDL a PostgreSQL install upgrades through, and the one-open rule.

A SQLite→PostgreSQL move imports the file at its migration level and resumes the chain there,
so m287's own DDL — not ``create_all`` — builds these tables on an upgraded PostgreSQL. What it
builds has the indexes ``create_all`` builds, and on a fresh install it changes nothing.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.app.migrations import m287_downtime_and_spare_parts as m287
from backend.app.models.printer import Printer
from backend.tests import embedded_pg_cluster

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")

TABLES = (
    "downtime_record_parts",
    "downtime_events",
    "downtime_photos",
    "downtime_records",
    "downtime_hms_exclusions",
    "downtime_causes",
    "spare_part_item_models",
    "spare_part_item_values",
    "spare_part_items",
    "spare_part_characteristics",
    "spare_part_groups",
)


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


async def _indexes(conn) -> set[tuple[str, str]]:
    rows = await conn.execute(
        text(
            "SELECT tablename, indexname FROM pg_indexes WHERE schemaname = 'public'"
            " AND (tablename = ANY(:tables) OR indexname = 'ix_maintenance_history_downtime_record_id')"
        ),
        {"tables": list(TABLES)},
    )
    return {tuple(row) for row in rows.all()}


async def test_upgrade_builds_what_create_all_builds(pg_engine):
    async with pg_engine.begin() as conn:
        expected = await _indexes(conn)
        # A fresh install: create_all made everything; the upgrade changes nothing.
        await m287.upgrade(conn)
        assert await _indexes(conn) == expected
    async with pg_engine.begin() as conn:
        await conn.exec_driver_sql("ALTER TABLE maintenance_history DROP COLUMN downtime_record_id")
        for table in TABLES:
            await conn.exec_driver_sql(f"DROP TABLE {table} CASCADE")
    async with pg_engine.begin() as conn:
        await m287.upgrade(conn)
        await m287.replay(conn)
        assert await _indexes(conn) == expected


async def test_a_printer_has_one_open_record_on_postgres(pg_engine):
    async with AsyncSession(pg_engine, expire_on_commit=False) as db:
        printer = Printer(name="X1C", serial_number="S1", ip_address="10.0.0.1", access_code="12345678")
        db.add(printer)
        await db.commit()
        printer_id = printer.id
    insert = text(
        "INSERT INTO downtime_records (printer_id, printer_name, started_at, ended_at, opened_by, created_at,"
        " updated_at) VALUES (:printer, 'X1C', now(), :ended, 'system', now(), now())"
    )
    async with pg_engine.begin() as conn:
        await conn.execute(insert, {"printer": printer_id, "ended": None})
        await conn.execute(insert, {"printer": None, "ended": None})
        await conn.execute(insert, {"printer": None, "ended": None})
    with pytest.raises(IntegrityError):
        async with pg_engine.begin() as conn:
            await conn.execute(insert, {"printer": printer_id, "ended": None})
