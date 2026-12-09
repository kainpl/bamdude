"""m287: the extended maintenance module's tables, its rights and its seeded causes.

The downtime journal, its events, photos and parts used; the spare-parts catalog; the
link from a maintenance reset to the downtime it was done in. One open record per printer
is a partial unique index. The rights are seeded the m286 way; the causes by their code.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.migrations import m287_downtime_and_spare_parts as m287

TABLES = {
    "downtime_causes",
    "downtime_hms_exclusions",
    "downtime_records",
    "downtime_events",
    "downtime_photos",
    "downtime_record_parts",
    "spare_part_groups",
    "spare_part_characteristics",
    "spare_part_items",
    "spare_part_item_values",
    "spare_part_item_models",
}

CAUSES = {
    "nozzle_clog": ("hotend", False),
    "hotend_replacement": ("hotend", False),
    "extruder_grinding": ("extruder", False),
    "belt_or_rod": ("motion", False),
    "bed_adhesion": ("bed", False),
    "ams_feed": ("ams", False),
    "electrical_fault": ("electrics", False),
    "firmware_or_network": ("firmware", False),
    "operator_error": ("operator", False),
    "planned_maintenance": ("planned", True),
}

GROUPS = [
    (1, "Administrators", True, []),
    (2, "Operators", True, ["maintenance:read", "maintenance:update"]),
    (3, "Viewers", True, ["maintenance:read"]),
    (4, "Packers", False, ["orders:read"]),
]


async def _schema_at_m286(conn) -> None:
    for ddl in (
        "CREATE TABLE users (id INTEGER PRIMARY KEY)",
        "CREATE TABLE printers (id INTEGER PRIMARY KEY, name VARCHAR(255))",
        "CREATE TABLE telegram_chats (id INTEGER PRIMARY KEY)",
        "CREATE TABLE print_archives (id INTEGER PRIMARY KEY)",
        "CREATE TABLE maintenance_history (id INTEGER PRIMARY KEY, printer_id INTEGER)",
        "CREATE TABLE groups (id INTEGER PRIMARY KEY, name VARCHAR(100), is_system BOOLEAN, permissions TEXT)",
        "INSERT INTO printers (id, name) VALUES (1, 'X1C'), (2, 'P1S')",
    ):
        await conn.exec_driver_sql(ddl)
    for group_id, name, system, permissions in GROUPS:
        await conn.execute(
            text("INSERT INTO groups (id, name, is_system, permissions) VALUES (:id, :name, :system, :perms)"),
            {"id": group_id, "name": name, "system": system, "perms": json.dumps(permissions)},
        )


@pytest.fixture
async def migrated(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm287.db'}")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await _schema_at_m286(conn)
        await m287.upgrade(conn)
    await m287.seed(factory)
    try:
        yield engine, factory
    finally:
        await engine.dispose()


async def _tables(conn) -> set[str]:
    return set((await conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))).scalars().all())


async def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).all()}


async def _permissions(conn) -> dict[str, set[str]]:
    rows = (await conn.execute(text("SELECT name, permissions FROM groups"))).all()
    return {name: set(json.loads(perms)) for name, perms in rows}


async def _causes(conn) -> list[tuple]:
    return [
        tuple(row)
        for row in (
            await conn.execute(text("SELECT cause_code, category, planned, name FROM downtime_causes ORDER BY id"))
        ).all()
    ]


@pytest.mark.asyncio
async def test_upgrade_creates_every_table_and_the_history_link(migrated):
    engine, _ = migrated
    async with engine.connect() as conn:
        assert await _tables(conn) >= TABLES
        assert "downtime_record_id" in await _columns(conn, "maintenance_history")
        assert {"printer_id", "started_at", "ended_at", "not_downtime", "opened_by", "cause_id"} <= await _columns(
            conn, "downtime_records"
        )


@pytest.mark.asyncio
async def test_a_printer_has_one_open_record_and_any_number_of_closed_ones(migrated):
    engine, _ = migrated
    insert = text(
        "INSERT INTO downtime_records (printer_id, printer_name, started_at, ended_at, opened_by, created_at,"
        " updated_at) VALUES (:printer, 'X1C', '2026-12-01 10:00:00', :ended, 'system',"
        " '2026-12-01 10:00:00', '2026-12-01 10:00:00')"
    )
    async with engine.begin() as conn:
        await conn.execute(insert, {"printer": 1, "ended": None})
        await conn.execute(insert, {"printer": 1, "ended": "2026-11-30 10:00:00"})
        await conn.execute(insert, {"printer": 1, "ended": "2026-11-29 10:00:00"})
        await conn.execute(insert, {"printer": 2, "ended": None})
        # A record whose printer was deleted is detached; two of them may both stay open.
        await conn.execute(insert, {"printer": None, "ended": None})
        await conn.execute(insert, {"printer": None, "ended": None})
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(insert, {"printer": 1, "ended": None})


@pytest.mark.asyncio
async def test_ten_causes_are_seeded_by_their_code(migrated):
    engine, _ = migrated
    async with engine.connect() as conn:
        causes = await _causes(conn)
    assert {code: (category, bool(planned)) for code, category, planned, _ in causes} == CAUSES
    assert all(name for *_, name in causes)


@pytest.mark.asyncio
async def test_the_rights_follow_the_maintenance_rights(migrated):
    engine, _ = migrated
    async with engine.connect() as conn:
        permissions = await _permissions(conn)
    spare = {"spare_parts:read", "spare_parts:update", "spare_parts:manage"}
    assert permissions["Administrators"] & spare == spare
    assert permissions["Operators"] & spare == {"spare_parts:read", "spare_parts:update"}
    assert permissions["Viewers"] & spare == {"spare_parts:read"}
    assert permissions["Packers"] & spare == set()
    assert {"maintenance:read", "maintenance:update"} <= permissions["Operators"]


@pytest.mark.asyncio
async def test_upgrade_and_seed_are_repeat_safe(migrated):
    engine, factory = migrated
    async with engine.connect() as conn:
        causes = await _causes(conn)
        permissions = await _permissions(conn)
    async with engine.begin() as conn:
        await m287.upgrade(conn)
        await m287.replay(conn)
    await m287.seed(factory)
    async with engine.connect() as conn:
        assert await _causes(conn) == causes
        assert await _permissions(conn) == permissions
        raw = (await conn.execute(text("SELECT permissions FROM groups WHERE name = 'Operators'"))).scalar_one()
    assert len(json.loads(raw)) == len(set(json.loads(raw)))


@pytest.mark.asyncio
async def test_an_archived_seeded_cause_is_not_brought_back(migrated):
    engine, factory = migrated
    async with engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE downtime_causes SET is_archived = 1 WHERE cause_code = 'bed_adhesion'")
    await m287.seed(factory)
    async with engine.connect() as conn:
        rows = (
            await conn.execute(text("SELECT is_archived FROM downtime_causes WHERE cause_code = 'bed_adhesion'"))
        ).all()
    assert [bool(r[0]) for r in rows] == [True]


def test_the_migration_is_named_and_numbered():
    assert m287.version == 287
    assert m287.name == "downtime_and_spare_parts"


@pytest.mark.asyncio
async def test_the_routine_hms_codes_are_seeded_once(migrated):
    engine, factory = migrated
    async with engine.begin() as conn:
        patterns = (await conn.execute(text("SELECT pattern, seeded FROM downtime_hms_exclusions"))).all()
        assert {p for p, _ in patterns} == set(m287.SEED_PATTERNS)
        assert all(bool(seeded) for _, seeded in patterns)
        await conn.exec_driver_sql("DELETE FROM downtime_hms_exclusions WHERE pattern = '05004004'")
    async with engine.connect() as conn:
        before = (await conn.execute(text("SELECT count(*) FROM downtime_hms_exclusions"))).scalar_one()
    assert before == len(m287.SEED_PATTERNS) - 1
