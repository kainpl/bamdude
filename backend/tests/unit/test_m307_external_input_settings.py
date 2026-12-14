"""m307: a printer's external input names and links (upstream #3874) – the table, its key, its index."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m307_external_input_settings as m307

COLUMNS = {"id", "printer_id", "ext_index", "name", "link", "created_at", "updated_at"}


@pytest.fixture
async def engine(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm307.db'}")
    async with engine.begin() as conn:
        await conn.exec_driver_sql("CREATE TABLE printers (id INTEGER PRIMARY KEY, name VARCHAR(255))")
        await conn.exec_driver_sql("INSERT INTO printers (id, name) VALUES (1, 'H2D')")
        await m307.upgrade(conn)
    try:
        yield engine
    finally:
        await engine.dispose()


_INSERT = text("INSERT INTO external_input_settings (printer_id, ext_index, name) VALUES (1, :index, 'Dryer')")


@pytest.mark.asyncio
async def test_upgrade_builds_the_table(engine):
    async with engine.connect() as conn:
        columns = {row[1] for row in (await conn.execute(text("PRAGMA table_info(external_input_settings)"))).all()}
        indexes = set(
            (
                await conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'external_input_settings'")
                )
            )
            .scalars()
            .all()
        )
    assert columns == COLUMNS
    assert "ix_external_input_settings_printer_id" in indexes


@pytest.mark.asyncio
async def test_one_row_per_input(engine):
    async with engine.begin() as conn:
        await conn.execute(_INSERT, {"index": 0})
        await conn.execute(_INSERT, {"index": 1})
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(_INSERT, {"index": 0})


@pytest.mark.asyncio
async def test_replay_is_repeat_safe(engine):
    async with engine.begin() as conn:
        await m307.replay(conn)
        await m307.replay(conn)
