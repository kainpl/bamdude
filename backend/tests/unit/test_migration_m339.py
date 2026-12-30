"""m339: a take there already gets its product from what it knows, and one that knows nothing gets none."""

import json

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.app.migrations import m339_drukarmy_take_product as m339

pytestmark = pytest.mark.asyncio

TABLES = """
CREATE TABLE drukarmy_products (id INTEGER PRIMARY KEY, product_id INTEGER);
CREATE TABLE drukarmy_files (id INTEGER PRIMARY KEY, da_product_id INTEGER);
CREATE TABLE drukarmy_variants (id INTEGER PRIMARY KEY, da_product_id INTEGER);
CREATE TABLE project_lines (id INTEGER PRIMARY KEY, product_id INTEGER);
CREATE TABLE drukarmy_takes (id INTEGER PRIMARY KEY, files JSON, da_variant_id INTEGER, line_id INTEGER);
INSERT INTO drukarmy_products VALUES (1, 10), (2, 20), (3, 20), (4, NULL), (5, 50);
INSERT INTO drukarmy_files VALUES (7, 2);
INSERT INTO drukarmy_variants VALUES (8, 4);
INSERT INTO project_lines VALUES (100, 10), (200, 20), (300, 30), (500, 50)
"""

TAKES = {
    1: ([[7, 2]], 8, 100, 2),  # its files say it before anything else
    2: ([[9, 1]], None, 100, 1),  # of a file that is gone: the line's product has one code
    3: (None, 8, 100, 4),
    4: ([], None, 100, 1),
    5: (None, None, 200, None),  # two codes
    6: (None, None, 300, None),  # not DrukArmy's
    7: (None, None, None, None),
}


async def test_the_takes_there_are_get_their_product():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine)
    async with engine.begin() as conn:
        for statement in TABLES.strip().split(";\n"):
            await conn.execute(text(statement))
        for number, (files, variant, line, _) in TAKES.items():
            row = {"id": number, "files": json.dumps(files), "variant": variant, "line": line}
            await conn.execute(text("INSERT INTO drukarmy_takes VALUES (:id, :files, :variant, :line)"), row)
        await m339.upgrade(conn)
    known = text("SELECT id, da_product_id FROM drukarmy_takes")
    for _ in range(2):  # a second run changes nothing
        await m339.seed(sessions)
        async with sessions() as db:
            assert dict((await db.execute(known)).all()) == {number: take[3] for number, take in TAKES.items()}
            await db.execute(text("UPDATE drukarmy_products SET product_id = 60 WHERE id = 1"))
            await db.commit()
        async with engine.begin() as conn:
            await m339.upgrade(conn)
    await engine.dispose()
