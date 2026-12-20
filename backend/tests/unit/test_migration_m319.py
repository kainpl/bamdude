"""m319 adds the table of our files on the printers (spec reprint-from-printer-storage §2, §10)."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m319_printer_file_records as m319


def test_the_migration_declares_its_version_and_name():
    assert m319.version == 319
    assert m319.name == "printer_file_records"


async def _columns(conn) -> set[str]:
    rows = await conn.execute(text("PRAGMA table_info(printer_file_records)"))
    return {r[1] for r in rows}


@pytest.mark.asyncio
async def test_upgrade_creates_the_table_and_replay_is_repeat_safe(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm319.db'}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE printers (id INTEGER PRIMARY KEY)")
            await conn.exec_driver_sql("INSERT INTO printers (id) VALUES (1)")
            await m319.upgrade(conn)
            await m319.replay(conn)
            assert await _columns(conn) >= {
                "id",
                "printer_id",
                "storage",
                "path",
                "moving_to",
                "state",
                "archive_id",
                "archive_identity",
                "source_hash",
                "content_hash",
                "proof_size",
                "proof_mtime",
                "proof_mtime_quality",
                "proof_void",
                "superseded",
                "person_closed",
                "updated_at",
            }
            insert = (
                "INSERT INTO printer_file_records (printer_id, storage, path, state, updated_at) "
                "VALUES (1, 'external', '/A.3mf', 'staged', '2026-12-20 10:00:00')"
            )
            await conn.exec_driver_sql(insert)
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.exec_driver_sql(insert)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_deleted_records_id_is_never_issued_again(tmp_path):
    """A move compares-and-sets by row id: the next file's row must not inherit a deleted one's."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm319-ids.db'}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE printers (id INTEGER PRIMARY KEY)")
            await conn.exec_driver_sql("INSERT INTO printers (id) VALUES (1)")
            await m319.upgrade(conn)
            insert = (
                "INSERT INTO printer_file_records (printer_id, storage, path, state, updated_at) "
                "VALUES (1, 'external', '/A.3mf', 'staged', '2026-12-20 10:00:00')"
            )
            first = (await conn.exec_driver_sql(insert)).lastrowid
            await conn.exec_driver_sql("DELETE FROM printer_file_records")
            second = (await conn.exec_driver_sql(insert)).lastrowid
        assert second > first
    finally:
        await engine.dispose()
