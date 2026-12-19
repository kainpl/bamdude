"""m318 moves the printer valuations into one table for every asset and adds the wear rows.

Spec equipment-wear-depreciation §9: m317 stays as it is; m318 converts its rows and the archive's
wear columns without a loss, marks every finished print's rows as written, and adds the accessory,
carrier and money-routing columns of the stock.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.migrations import m317_printer_depreciation as m317, m318_equipment_wear as m318


def test_the_migration_declares_its_version_and_name():
    assert m318.version == 318
    assert m318.name == "equipment_wear"


async def _columns(conn, table: str) -> dict[str, tuple[str, int]]:
    rows = await conn.execute(text(f"PRAGMA table_info({table})"))
    return {r[1]: (r[2].upper(), r[3]) for r in rows}


async def _tables(conn) -> set[str]:
    rows = await conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))
    return {r[0] for r in rows}


async def _indexes(conn) -> set[str]:
    rows = await conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index' AND name IS NOT NULL"))
    return {r[0] for r in rows}


_STOCK_AT_M317 = (
    "CREATE TABLE spare_part_groups (id INTEGER PRIMARY KEY, name VARCHAR(120), installable BOOLEAN)",
    "CREATE TABLE spare_part_items (id INTEGER PRIMARY KEY, group_id INTEGER)",
    "CREATE TABLE spare_part_batches (id INTEGER PRIMARY KEY, item_id INTEGER, unit_price FLOAT)",
    "CREATE TABLE spare_part_instances (id INTEGER PRIMARY KEY, item_id INTEGER, batch_id INTEGER, state VARCHAR(16))",
    "CREATE TABLE spare_part_acts (id INTEGER PRIMARY KEY, kind VARCHAR(16))",
    "CREATE TABLE spare_part_installations (id INTEGER PRIMARY KEY, instance_id INTEGER, printer_id INTEGER)",
    "CREATE TABLE spare_part_act_lines (id INTEGER PRIMARY KEY, act_id INTEGER, item_id INTEGER, amount FLOAT)",
)


@pytest.fixture
async def at_m317(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm318.db'}")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        await conn.execute(
            text("CREATE TABLE printers (id INTEGER PRIMARY KEY, runtime_seconds INTEGER, name VARCHAR(255))")
        )
        await conn.execute(
            text(
                "CREATE TABLE print_archives (id INTEGER PRIMARY KEY, status TEXT, extra_data JSON,"
                " wear_cost FLOAT, wear_rate FLOAT)"
            )
        )
        for ddl in _STOCK_AT_M317:
            await conn.execute(text(ddl))
        await m317.upgrade(conn)
        await conn.execute(text("INSERT INTO printers (id, runtime_seconds, name) VALUES (1, 90000, 'P1')"))
        await conn.execute(
            text(
                "INSERT INTO printer_valuations (id, printer_id, kind, recorded_at, runtime_anchor, hours_at,"
                " new_price, full_life_hours, paid_price, residual_value, remaining_hours, note, created_by_name)"
                " VALUES (4, 1, 'commission', '2026-12-18 10:00:00', 36000, 1000, 1000, 5000, NULL, 800, 4000,"
                " 'n', 'Owner'),"
                " (7, 1, 'revaluation', '2026-12-18 12:00:00', 72000, 1010, NULL, NULL, NULL, 500, 2000, NULL, NULL)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO print_archives (id, status, wear_cost, wear_hours) VALUES"
                " (1, 'completed', 1.5, 0.5), (2, 'completed', NULL, NULL), (3, 'printing', NULL, NULL),"
                " (4, 'stopped', 0.2, NULL), (5, 'failed', NULL, 0.25)"
            )
        )
    try:
        yield engine
    finally:
        await engine.dispose()


async def test_valuations_move_into_one_table(at_m317):
    async with at_m317.begin() as conn:
        await m318.upgrade(conn)
    async with at_m317.connect() as conn:
        assert "printer_valuations" not in await _tables(conn)
        rows = (
            await conn.execute(
                text(
                    "SELECT id, printer_id, instance_id, kind, basis, anchor, hours_at, new_price, full_life, worked,"
                    " paid_price, residual_value, remaining_life, note, created_by_name FROM asset_valuations"
                    " ORDER BY id"
                )
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        (4, 1, None, "commission", "hours", 10.0, 1000.0, 1000.0, 5000.0, 1000.0, None, 800.0, 4000.0, "n", "Owner"),
        (7, 1, None, "revaluation", "hours", 20.0, 1010.0, None, None, None, None, 500.0, 2000.0, None, None),
    ]


async def test_archive_flags_follow_what_was_stamped(at_m317):
    async with at_m317.begin() as conn:
        await m318.upgrade(conn)
    await m318.seed(async_sessionmaker(at_m317, expire_on_commit=False))
    async with at_m317.connect() as conn:
        rows = {
            r[0]: tuple(r[1:])
            for r in await conn.execute(
                text(
                    "SELECT id, wear_cost, wear_printer_cost, wear_stamped, wear_rows_done FROM print_archives"
                    " ORDER BY id"
                )
            )
        }
    assert rows == {
        1: (1.5, 1.5, 1, 1),
        2: (None, None, 0, 1),
        3: (None, None, 0, 0),
        4: (0.2, 0.2, 1, 1),
        5: (None, None, 1, 1),
    }


async def test_stock_and_printer_columns_are_added(at_m317):
    async with at_m317.begin() as conn:
        await m318.upgrade(conn)
        groups = await _columns(conn, "spare_part_groups")
        items = await _columns(conn, "spare_part_items")
        instances = await _columns(conn, "spare_part_instances")
        installations = await _columns(conn, "spare_part_installations")
        lines = await _columns(conn, "spare_part_act_lines")
        printers = await _columns(conn, "printers")
        tables = await _tables(conn)
        indexes = await _indexes(conn)
    assert {"kind", "wear_basis"} <= set(groups)
    assert {"life_units", "depreciate_separately"} <= set(items)
    assert {"serial", "serial_reported", "price_to_carrier", "usage_seed", "usage_basis", "life_notice"} <= set(
        instances
    )
    assert {"carrier_instance_id", "ams_unit", "nozzle", "reported_here"} <= set(installations)
    assert {"value_amount", "value_state", "value_printer_id", "value_instance_id", "usage_at"} <= set(lines)
    assert "life_notice" in printers
    assert {"asset_valuations", "print_wear_rows", "pending_carrier_prices"} <= tables
    assert {
        "ux_spare_part_instances_serial",
        "ix_asset_valuations_printer",
        "ix_asset_valuations_instance",
        "ix_print_wear_rows_archive_id",
        "ix_print_wear_rows_instance_basis",
    } <= indexes


async def test_a_live_serial_is_unique_and_a_retired_one_frees_it(at_m317):
    async with at_m317.begin() as conn:
        await m318.upgrade(conn)
        await conn.execute(
            text("INSERT INTO spare_part_instances (id, item_id, state, serial) VALUES (1, 1, 'new', 'A1')")
        )
        await conn.execute(
            text("INSERT INTO spare_part_instances (id, item_id, state, serial) VALUES (2, 1, 'retired', 'A1')")
        )
    with pytest.raises(IntegrityError):
        async with at_m317.begin() as conn:
            await conn.execute(
                text("INSERT INTO spare_part_instances (id, item_id, state, serial) VALUES (3, 1, 'used', 'A1')")
            )


async def test_upgrade_and_seed_are_safe_to_run_twice(at_m317):
    async with at_m317.begin() as conn:
        await m318.upgrade(conn)
    factory = async_sessionmaker(at_m317, expire_on_commit=False)
    await m318.seed(factory)
    async with at_m317.begin() as conn:
        await m318.upgrade(conn)
        await m318.replay(conn)
    await m318.seed(factory)
    async with at_m317.connect() as conn:
        count = (await conn.execute(text("SELECT COUNT(*) FROM asset_valuations"))).scalar()
        groups = await _columns(conn, "spare_part_groups")
    assert count == 2
    assert groups["kind"][1] == 1  # NOT NULL
