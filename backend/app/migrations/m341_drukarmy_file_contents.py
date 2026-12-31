"""Ready 3MFs by their parts, and lists that change after the take (spec drukarmy-files).

- ``drukarmy_files.contents`` -- what stands on the plates of a ready 3MF, by the file's version there. It belongs to
  the version, not to one person's copy: read once, it is known for everybody who has the same one.
  ``withdrawn`` -- DrukArmy took the file off. BamDude keeps every copy and only marks it.
- ``drukarmy_file_parts`` -- which part an object of a 3MF is, and how many DrukArmy last meant by it, per variant:
  ``drukarmy_files.part_id`` and ``counts`` say it of a file that is one part.
- ``drukarmy_products.lists`` -- each variant's list as it was said last: its files, when each was said, and what has
  left it.
- ``drukarmy_takes.contents`` -- the version of each 3MF an order was made of, and what became of its parts there.
  ``file_changes`` -- how the list differs from the order's now, which changes its person was told of and which ones
  they left as they are.

The catalogue of system tags gets «Not current», the mark of a withdrawn file.

Nothing is converted: the 3MFs that are in the library already are read by the server once it runs.
"""

from sqlalchemy import Boolean, String, column, select, table

from backend.app.migrations.helpers import add_column, json_column_type, table_exists

version = 341
name = "drukarmy_file_contents"

_TAG = "drukarmy_withdrawn"
_tags = table(
    "library_tags",
    column("name", String),
    column("name_key", String),
    column("is_system", Boolean),
    column("code", String),
)


async def upgrade(conn):
    json = json_column_type()
    await add_column(conn, "drukarmy_products", f"lists {json}")
    await add_column(conn, "drukarmy_files", f"contents {json}")
    await add_column(conn, "drukarmy_files", "withdrawn BOOLEAN NOT NULL DEFAULT 0")
    await add_column(conn, "drukarmy_takes", f"contents {json}")
    await add_column(conn, "drukarmy_takes", f"file_changes {json}")
    if not await table_exists(conn, "drukarmy_file_parts"):
        # AUTOINCREMENT: a reissued number would hand one object's part to another's row.
        pk = "INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT" if conn.dialect.name == "sqlite" else "SERIAL PRIMARY KEY"
        await conn.exec_driver_sql(f"""
            CREATE TABLE drukarmy_file_parts (
                id {pk},
                file_id INTEGER NOT NULL REFERENCES drukarmy_files(id) ON DELETE CASCADE,
                key VARCHAR(512) NOT NULL,
                part_id INTEGER REFERENCES product_parts(id) ON DELETE SET NULL,
                counts {json},
                CONSTRAINT uq_drukarmy_file_parts_key UNIQUE (file_id, key)
            )""")
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_drukarmy_file_parts_part_id ON drukarmy_file_parts (part_id)"
    )


async def seed(session_factory):
    async with session_factory() as db:
        if (await db.execute(select(_tags.c.code).where(_tags.c.code == _TAG))).first() is None:
            await db.execute(_tags.insert().values(name="Not current", name_key=_TAG, is_system=True, code=_TAG))
            await db.commit()


async def replay(conn):
    """Repeat-safe: the columns, the table and the index are made only when missing."""
    await upgrade(conn)
