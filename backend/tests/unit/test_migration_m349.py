"""An upgrade does not touch dispatch notes or replace documents on replay."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m349_parcel_documents as documents


@pytest.mark.asyncio
async def test_parcel_documents_replay():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            await conn.exec_driver_sql("CREATE TABLE stock_issues (id INTEGER PRIMARY KEY)")
            await conn.exec_driver_sql("INSERT INTO stock_issues VALUES (1)")
            await documents.upgrade(conn)
            assert not (await conn.exec_driver_sql("SELECT id FROM parcel_documents")).all()
            await conn.exec_driver_sql(
                "INSERT INTO parcel_documents (issue_id, kind, place, version, waybill, created_at, content) "
                "VALUES (1, 'drukarmy', 0, 1, '20450012345678', CURRENT_TIMESTAMP, ?)",
                (b"test",),
            )
            await documents.replay(conn)
            assert (await conn.exec_driver_sql("SELECT content FROM parcel_documents")).scalar_one() == b"test"
            await conn.exec_driver_sql("DELETE FROM stock_issues WHERE id = 1")
            assert not (await conn.exec_driver_sql("SELECT id FROM parcel_documents")).all()
    finally:
        await engine.dispose()
