"""TA29 (G03 B): the historical upgrade through m041 with a pending upload.

m041 drained ``pending_uploads`` into the library by constructing ``LibraryFile`` through the CURRENT model, on
a database still at m040: the INSERT named columns later migrations added (``skip_objects_supported`` m114,
``recovery_identity`` m250, ...), and the upgrade stopped there. Fixed as an owner-approved exception to the
frozen-migration rule (2026-12-01): the row goes in through a lightweight table of the columns the database has.
The drain now completes on a database at m040, with or without the later columns.
"""

import pytest
from sqlalchemy import Column, MetaData, Table, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateTable

from backend.app.core.config import settings
from backend.app.migrations import m041_drain_pending_and_purge_archived as m041
from backend.app.models.library import LibraryFile

# Columns of the current model that a database at m040 does not have yet, with the migration that added each.
AFTER_M040 = {
    "skip_objects_supported": 114,
    "fs_modified_at": 129,
    "swap_source_declaration": 203,
    "swap_declaration_identity": 203,
    "external_url": 232,
    "recovery_identity": 250,
}


def _library_files_without(names: set[str]) -> str:
    metadata = MetaData()
    columns = [
        Column(c.name, c.type, primary_key=c.primary_key, nullable=c.nullable, server_default=c.server_default)
        for c in LibraryFile.__table__.columns
        if c.name not in names
    ]
    return str(CreateTable(Table("library_files", metadata, *columns)).compile(dialect=_sqlite_dialect()))


def _sqlite_dialect():
    from sqlalchemy.dialects import sqlite

    return sqlite.dialect()


async def _drain(tmp_path, monkeypatch, missing: set[str]):
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "library_dir", tmp_path / "library")
    (tmp_path / "library" / "files").mkdir(parents=True)
    (tmp_path / "library" / "thumbnails").mkdir(parents=True)
    upload = tmp_path / "pending" / "cube.stl"
    upload.parent.mkdir()
    upload.write_bytes(b"solid cube\nendsolid\n")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm040.db'}")
    async with engine.begin() as conn:
        await conn.execute(text(_library_files_without(missing)))
        await conn.execute(
            text(
                "CREATE TABLE pending_uploads (id INTEGER PRIMARY KEY, filename VARCHAR(255), file_path VARCHAR(500), "
                "file_size INTEGER, status VARCHAR(20), archived_at DATETIME)"
            )
        )
        # Part B (the legacy archived purge) reads it; no archived rows, so it has nothing to do.
        await conn.execute(
            text(
                "CREATE TABLE print_archives (id INTEGER PRIMARY KEY, file_path VARCHAR(500), "
                "thumbnail_path VARCHAR(500), status VARCHAR(20))"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO pending_uploads (id, filename, file_path, file_size, status) "
                "VALUES (1, 'cube.stl', :path, 20, 'pending')"
            ),
            {"path": str(upload)},
        )
        await m041.upgrade(conn)
    try:
        await m041.seed(async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False))
        async with engine.connect() as conn:
            library = (await conn.execute(text("SELECT id, filename, file_size, file_tags FROM library_files"))).all()
            pending = (
                await conn.execute(text("SELECT status, archived_to_library_id FROM pending_uploads WHERE id = 1"))
            ).one()
        return library, pending, upload
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing",
    [set(AFTER_M040), set(AFTER_M040) - {"recovery_identity"}, set()],
    ids=["at-m040", "recovery-identity-present", "every-column-present"],
)
async def test_a_pending_upload_drains_into_the_library_on_a_database_at_m040(tmp_path, monkeypatch, missing):
    library, pending, upload = await _drain(tmp_path, monkeypatch, missing)
    assert len(library) == 1
    library_id, filename, size, _tags = library[0]
    assert (filename, size) == ("cube.stl", 20)
    assert pending == ("archived", library_id)
    assert not upload.exists()
