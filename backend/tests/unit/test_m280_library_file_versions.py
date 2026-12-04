"""m280: a library file keeps one previous version; a queue source and a product learn what they need for it."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.migrations import m280_library_file_versions as m280


async def _base(conn) -> None:
    await conn.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    await conn.exec_driver_sql("CREATE TABLE library_files (id INTEGER PRIMARY KEY)")
    await conn.exec_driver_sql("CREATE TABLE queue_sources (id INTEGER PRIMARY KEY, sha256 VARCHAR(64))")
    await conn.exec_driver_sql("CREATE TABLE products (id INTEGER PRIMARY KEY)")


async def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


async def test_m280_creates_versions_table_and_columns():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await _base(conn)
            await m280.upgrade(conn)
            assert {
                "id",
                "library_file_id",
                "file_hash",
                "file_size",
                "file_type",
                "relative_path",
                "file_metadata",
                "plate_pairs",
                "origin",
                "created_at",
                "created_by_id",
            } <= await _columns(conn, "library_file_versions")
            assert {"plate_metadata", "metadata_version"} <= await _columns(conn, "queue_sources")
            assert "version_notice" in await _columns(conn, "products")
    finally:
        await engine.dispose()


async def test_m280_upgrade_is_repeat_safe():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await _base(conn)
            await m280.upgrade(conn)
            await m280.upgrade(conn)
            await m280.replay(conn)
    finally:
        await engine.dispose()


async def test_m280_versions_unique_per_file():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await _base(conn)
            await m280.upgrade(conn)
            await conn.exec_driver_sql("INSERT INTO library_files (id) VALUES (1)")
            insert = (
                "INSERT INTO library_file_versions (library_file_id, file_hash, file_size, origin, created_at) "
                "VALUES (1, '" + "a" * 64 + "', 10, 'upload', CURRENT_TIMESTAMP)"
            )
            await conn.exec_driver_sql(insert)
            with pytest.raises(IntegrityError):
                await conn.exec_driver_sql(insert)
    finally:
        await engine.dispose()


async def test_m280_refuses_an_unknown_origin():
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await _base(conn)
            await m280.upgrade(conn)
            await conn.exec_driver_sql("INSERT INTO library_files (id) VALUES (1)")
            with pytest.raises(IntegrityError):
                await conn.exec_driver_sql(
                    "INSERT INTO library_file_versions (library_file_id, file_hash, file_size, origin, created_at) "
                    "VALUES (1, '" + "a" * 64 + "', 10, 'sidecar', CURRENT_TIMESTAMP)"
                )
    finally:
        await engine.dispose()


def test_the_migration_is_named_and_numbered():
    assert m280.version == 280
    assert m280.name == "library_file_versions"


def test_the_models_declare_what_the_migration_adds():
    from backend.app.models.library_file_version import LibraryFileVersion
    from backend.app.models.product import Product
    from backend.app.models.queue_source import QueueSource

    assert LibraryFileVersion.__tablename__ == "library_file_versions"
    assert {"plate_metadata", "metadata_version"} <= set(QueueSource.__table__.columns.keys())
    assert "version_notice" in Product.__table__.columns
