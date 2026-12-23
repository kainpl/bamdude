"""m322 on PostgreSQL: a print of many filaments fits its archive row."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.app.migrations import m322_archive_filament_width as m322
from backend.app.models.archive import PrintArchive
from backend.tests import embedded_pg_cluster

pytestmark = [pytest.mark.integration, pytest.mark.slow]
pytest.importorskip("embedded_postgres")

#: Every slot a project may have, each with a colour of its own and a material of its own.
COLOURS = ",".join(f"#{i:06X}" for i in range(32))
MATERIALS = ", ".join(["PLA-CF", "PETG-CF", "PA6-GF", "SUPPORT W"] * 8)


@pytest.fixture
async def pg_engine(monkeypatch):
    url, name = await embedded_pg_cluster.database_for_test(monkeypatch)
    monkeypatch.setattr(m322, "is_postgres", lambda: True)
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        await embedded_pg_cluster.drop_database(name)


def _archive() -> PrintArchive:
    return PrintArchive(
        filename="many.3mf",
        file_path="",
        file_size=0,
        status="printing",
        source_content_hash="h",
        filament_color=COLOURS,
        filament_type=MATERIALS,
    )


async def _store(engine) -> int:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        row = _archive()
        db.add(row)
        await db.commit()
        return row.id


async def test_a_fresh_install_stores_every_filament(pg_engine):
    assert await _store(pg_engine)


async def test_an_upgraded_database_stores_every_filament(pg_engine):
    async with pg_engine.begin() as conn:
        for column in ("filament_color", "filament_type"):
            await conn.execute(text(f"ALTER TABLE print_archives ALTER COLUMN {column} TYPE VARCHAR(50)"))
    with pytest.raises(DBAPIError):
        await _store(pg_engine)

    async with pg_engine.begin() as conn:
        await m322.upgrade(conn)
        await m322.upgrade(conn)  # repeat-safe
    assert await _store(pg_engine)
