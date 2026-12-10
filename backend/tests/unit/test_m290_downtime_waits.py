"""m290: the downtime waits journal — its table and the one-open rule.

A wait is a stretch a printer that had work stood waiting for a person (spec downtime-waits).
At most one OPEN per printer is a partial unique index, as the records'.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m290_downtime_waits as m290

COLUMNS = {
    "id",
    "printer_id",
    "printer_name",
    "started_at",
    "ended_at",
    "reason",
    "hms_code",
    "hms_text",
    "archive_id",
    "print_name",
    "start_approximate",
    "end_approximate",
    "not_counted",
    "note",
    "created_at",
    "updated_at",
}
INDEXES = {"ix_downtime_waits_one_open", "ix_downtime_waits_printer_id", "ix_downtime_waits_started_at"}


@pytest.fixture
async def engine(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm290.db'}")
    async with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE printers (id INTEGER PRIMARY KEY, name VARCHAR(255))",
            "CREATE TABLE print_archives (id INTEGER PRIMARY KEY)",
            "INSERT INTO printers (id, name) VALUES (1, 'X1C')",
        ):
            await conn.exec_driver_sql(ddl)
        await m290.upgrade(conn)
    try:
        yield engine
    finally:
        await engine.dispose()


_INSERT = text(
    "INSERT INTO downtime_waits (printer_id, printer_name, started_at, ended_at, reason, created_at, updated_at)"
    " VALUES (:printer, 'X1C', '2026-12-10 10:00:00', :ended, 'person_pause', '2026-12-10 10:00:00',"
    " '2026-12-10 10:00:00')"
)


@pytest.mark.asyncio
async def test_upgrade_builds_the_waits_table(engine):
    async with engine.connect() as conn:
        columns = {row[1] for row in (await conn.execute(text("PRAGMA table_info(downtime_waits)"))).all()}
        indexes = set(
            (
                await conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'downtime_waits'")
                )
            )
            .scalars()
            .all()
        )
    assert columns == COLUMNS
    assert indexes >= INDEXES


@pytest.mark.asyncio
async def test_one_open_wait_per_printer(engine):
    async with engine.begin() as conn:
        await conn.execute(_INSERT, {"printer": 1, "ended": None})
        await conn.execute(_INSERT, {"printer": 1, "ended": "2026-12-10 10:05:00"})
        await conn.execute(_INSERT, {"printer": None, "ended": None})
        await conn.execute(_INSERT, {"printer": None, "ended": None})
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(_INSERT, {"printer": 1, "ended": None})


@pytest.mark.asyncio
async def test_replay_is_repeat_safe(engine):
    async with engine.begin() as conn:
        await m290.replay(conn)
        await m290.replay(conn)
