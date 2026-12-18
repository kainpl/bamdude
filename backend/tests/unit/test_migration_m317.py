"""m317 adds the printer valuations and the archive's wear split, and marks the prints running at upgrade."""

import json

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.migrations import helpers, m317_printer_depreciation as m317


def test_the_migration_declares_its_version_and_name():
    assert m317.version == 317
    assert m317.name == "printer_depreciation"


async def _columns(conn, table: str) -> dict[str, tuple[str, int]]:
    rows = await conn.execute(text(f"PRAGMA table_info({table})"))
    return {r[1]: (r[2].upper(), r[3]) for r in rows}


async def test_upgrade_and_seed_are_safe_to_run_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(helpers, "is_sqlite", lambda: True, raising=False)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm317.db'}")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        await conn.execute(text("CREATE TABLE printers (id INTEGER PRIMARY KEY, runtime_seconds INTEGER)"))
        await conn.execute(text("CREATE TABLE print_archives (id INTEGER PRIMARY KEY, status TEXT, extra_data JSON)"))
        await conn.execute(text("INSERT INTO print_archives VALUES (1, 'printing', :x)"), {"x": json.dumps({"x": 1})})
        await conn.execute(text("INSERT INTO print_archives VALUES (2, 'completed', :x)"), {"x": json.dumps({"y": 2})})
        await conn.execute(text("INSERT INTO print_archives VALUES (3, 'printing', NULL)"))
        await m317.upgrade(conn)
        await m317.upgrade(conn)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    await m317.seed(factory)
    await m317.seed(factory)

    async with engine.connect() as conn:
        valuations = await _columns(conn, "printer_valuations")
        archives = await _columns(conn, "print_archives")
        rows = {
            r[0]: (json.loads(r[1]) if r[1] is not None else None)
            for r in await conn.execute(text("SELECT id, extra_data FROM print_archives"))
        }
    await engine.dispose()

    assert set(valuations) == {
        "id",
        "printer_id",
        "kind",
        "recorded_at",
        "runtime_anchor",
        "hours_at",
        "new_price",
        "full_life_hours",
        "paid_price",
        "residual_value",
        "remaining_hours",
        "note",
        "created_by_user_id",
        "created_by_name",
    }
    for column in ("wear_runtime_start", "wear_hours", "wear_depreciation", "wear_depreciation_hours"):
        assert archives[column][1] == 0, column  # nullable
    assert archives["wear_runtime_start"][0] == "INTEGER"
    # A print running at upgrade keeps the wall-time rule; a finished one is left alone.
    assert rows[1] == {"x": 1, "wear_started_before_counter": True}
    assert rows[2] == {"y": 2}
    assert rows[3] == {"wear_started_before_counter": True}
