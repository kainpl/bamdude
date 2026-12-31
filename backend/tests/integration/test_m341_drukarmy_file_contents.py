"""m341: a database of the version before it gets the columns, the table and the tag, and keeps what it had."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import settings
from backend.app.migrations import m341_drukarmy_file_contents as m341
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyTake
from backend.app.models.library import LibraryTag

pytestmark = pytest.mark.asyncio

NEW = {
    "drukarmy_products": {"lists"},
    "drukarmy_files": {"contents", "withdrawn"},
    "drukarmy_takes": {"contents", "file_changes"},
}


@pytest.fixture
async def old_db(db_session, test_engine, monkeypatch):
    """The tables as m340 left them, with a file and a take in them."""
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))
    product = DrukArmyProduct(code="W1")
    db_session.add(product)
    await db_session.flush()
    made = datetime(2026, 12, 1, 10, 0)
    db_session.add_all(
        [
            DrukArmyProductFile(
                da_product_id=product.id,
                da_created_at=made,
                da_name="set.3mf",
                library_name="set.3mf",
                printable=True,
                counts={"": 2},
            ),
            DrukArmyTake(request_id=501, da_id=901, asked=5, files=[[1, 2]]),
        ]
    )
    await db_session.commit()
    async with test_engine.begin() as conn:
        await conn.exec_driver_sql("DROP TABLE drukarmy_file_parts")
        for table, columns in NEW.items():
            for column in columns:
                await conn.exec_driver_sql(f"ALTER TABLE {table} DROP COLUMN {column}")
    return test_engine


async def _run(engine) -> None:
    for _ in range(2):  # a second run changes nothing
        async with engine.begin() as conn:
            await m341.upgrade(conn)
        await m341.seed(async_sessionmaker(engine, class_=AsyncSession))
        async with engine.begin() as conn:
            await m341.replay(conn)


async def _tags(db) -> list[tuple]:
    db.expire_all()
    rows = await db.execute(
        select(LibraryTag.name, LibraryTag.name_key, LibraryTag.is_system, LibraryTag.code)
        .where(LibraryTag.name == "Not current")
        .order_by(LibraryTag.is_system)
    )
    return [tuple(row) for row in rows]


async def test_an_old_database_gets_the_columns_and_the_tag(old_db, db_session):
    await _run(old_db)
    async with old_db.connect() as conn:
        for table, columns in NEW.items():
            named = await conn.run_sync(lambda sync, of=table: {c["name"] for c in inspect(sync).get_columns(of)})
            assert columns <= named
        assert await conn.run_sync(lambda sync: inspect(sync).has_table("drukarmy_file_parts"))
    db_session.expire_all()
    file, take = await db_session.scalar(select(DrukArmyProductFile)), await db_session.scalar(select(DrukArmyTake))
    assert (file.counts, file.contents, file.withdrawn) == ({"": 2}, None, False)
    assert (take.files, take.contents, take.file_changes) == ([[1, 2]], None, None)
    assert (await db_session.scalar(select(DrukArmyProduct))).lists is None
    assert await _tags(db_session) == [("Not current", "drukarmy_withdrawn", True, "drukarmy_withdrawn")]


async def test_a_user_tag_of_that_name_is_no_obstacle(old_db, db_session):
    db_session.add(LibraryTag(name="Not current", name_key="drukarmy_withdrawn"))
    await db_session.commit()
    await _run(old_db)
    assert await _tags(db_session) == [
        ("Not current", "drukarmy_withdrawn", False, None),
        ("Not current", "drukarmy_withdrawn", True, "drukarmy_withdrawn"),
    ]
