"""m318 on PostgreSQL: one valuation table, wear rows and the accessory columns an upgraded install gets.

A SQLite→PostgreSQL move resumes the chain at the file's level, so m318's own DDL — not
``create_all`` — builds these on an upgraded PostgreSQL. It builds the indexes and the named checks
``create_all`` builds, moves a printer's valuations into the one table with their ids, continues the
id sequence after them, and changes nothing on a fresh install.
"""

from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.app.core.config import settings
from backend.app.migrations import m317_printer_depreciation as m317, m318_equipment_wear as m318
from backend.app.models.printer import Printer
from backend.tests import embedded_pg_cluster

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")

NEW_TABLES = ("asset_valuations", "print_wear_rows", "pending_carrier_prices")
TABLES = (*NEW_TABLES, "spare_part_instances", "spare_part_installations")
ADDED = {
    "spare_part_groups": ("kind", "wear_basis"),
    "spare_part_items": ("life_units", "depreciate_separately"),
    "spare_part_instances": (
        "serial",
        "serial_reported",
        "price_to_carrier",
        "usage_seed",
        "usage_basis",
        "life_notice",
    ),
    "spare_part_installations": ("carrier_instance_id", "ams_unit", "nozzle", "reported_here"),
    "spare_part_act_lines": ("value_amount", "value_state", "value_printer_id", "value_instance_id", "usage_at"),
    "print_archives": ("wear_stamped", "wear_printer_cost", "wear_rows_done"),
    "printers": ("life_notice",),
}


@pytest.fixture
async def pg_engine(monkeypatch):
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    # The migration helpers ask the configured dialect, as in a running install (the setting, not a
    # patched ``is_postgres``: a module that bound the check at import would keep the patch).
    monkeypatch.setattr(settings, "database_url", url.render_as_string(hide_password=False))
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


async def _shape(conn) -> tuple[set, set, set]:
    indexes = await conn.execute(
        text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = ANY(:t)"),
        {"t": list(TABLES)},
    )
    checks = await conn.execute(
        text(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE contype IN ('c', 'u') AND conrelid::regclass::text = ANY(:t)"
        ),
        {"t": list(NEW_TABLES)},
    )
    columns = await conn.execute(
        text(
            "SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_schema = 'public' AND (table_name = ANY(:new) OR (table_name || '.' || column_name) = ANY(:c))"
        ),
        {"new": list(NEW_TABLES), "c": [f"{t}.{c}" for t, names in ADDED.items() for c in names]},
    )
    return set(indexes.all()), set(checks.all()), set(columns.all())


async def _back_to_m317(pg_engine) -> int:
    """The database as m317 left it, with one printer and its commission (id 4)."""
    async with AsyncSession(pg_engine, expire_on_commit=False) as db:
        printer = Printer(name="X1C", serial_number="S1", ip_address="10.0.0.1", access_code="12345678")
        db.add(printer)
        await db.commit()
        printer_id = printer.id
    async with pg_engine.begin() as conn:
        for table in NEW_TABLES:
            await conn.exec_driver_sql(f"DROP TABLE {table} CASCADE")
        await conn.exec_driver_sql("DROP INDEX ux_spare_part_instances_serial")
        await conn.exec_driver_sql("DROP INDEX ix_spare_part_installations_carrier")
        for table, names in ADDED.items():
            for column in names:
                await conn.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {column}")
        await m317.upgrade(conn)
        await conn.execute(
            text(
                "INSERT INTO printer_valuations (id, printer_id, kind, recorded_at, runtime_anchor, hours_at,"
                " new_price, full_life_hours, paid_price, residual_value, remaining_hours)"
                " VALUES (4, :p, 'commission', :at, 36000, 1000, 5000, 5000, NULL, 4000, 4000)"
            ),
            {"p": printer_id, "at": datetime(2026, 1, 1)},
        )
    return printer_id


async def test_upgrade_builds_what_create_all_builds(pg_engine):
    async with pg_engine.begin() as conn:
        expected = await _shape(conn)
        assert {"ux_spare_part_instances_serial", "ix_asset_valuations_instance", "ix_print_wear_rows_archive_id"} <= {
            name for name, _ in expected[0]
        }
        # A fresh install: create_all made everything; the upgrade changes nothing.
        await m318.upgrade(conn)
        assert await _shape(conn) == expected
    printer_id = await _back_to_m317(pg_engine)
    async with pg_engine.begin() as conn:
        await m318.upgrade(conn)
        await m318.replay(conn)
        assert await _shape(conn) == expected
        rows = await conn.execute(
            text("SELECT id, printer_id, basis, anchor, worked, full_life, remaining_life FROM asset_valuations")
        )
        assert rows.all() == [(4, printer_id, "hours", 10.0, 1000.0, 5000.0, 4000.0)]
        # The sequence goes on after the copied ids.
        new_id = await conn.scalar(
            text(
                "INSERT INTO asset_valuations (printer_id, kind, recorded_at, basis, anchor, residual_value,"
                " remaining_life) VALUES (:p, 'revaluation', now(), 'hours', 20, 1, 1) RETURNING id"
            ),
            {"p": printer_id},
        )
        assert new_id == 5


async def test_a_valuation_names_one_subject_on_postgres(pg_engine):
    printer_id = await _back_to_m317(pg_engine)
    async with pg_engine.begin() as conn:
        await m318.upgrade(conn)
    insert = text(
        "INSERT INTO asset_valuations (printer_id, instance_id, kind, recorded_at, basis, anchor, residual_value,"
        " remaining_life) VALUES (:p, NULL, 'revaluation', now(), 'hours', 0, 0, 0)"
    )
    with pytest.raises(IntegrityError):
        async with pg_engine.begin() as conn:
            await conn.execute(insert, {"p": None})
    async with pg_engine.begin() as conn:
        await conn.execute(insert, {"p": printer_id})
