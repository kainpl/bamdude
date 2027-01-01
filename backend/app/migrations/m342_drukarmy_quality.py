"""A test print for DrukArmy's curator, sent from the order's page (spec drukarmy-quality).

- ``drukarmy_samples`` -- one row per test print pressed here: what is said of it, what stood at the take then
  (``rejected_then``, ``known``, ``words_then`` tell an answer to it from an older one), how far it is, and what
  the curator said. At most one of a take is on its way.
- ``drukarmy_photos`` -- a photo may belong to a test print (``sample_id``, ``arrived``), and a row may be a video
  (``video`` -- how its processing stands, ``seconds``, ``failure``). Every photo that is there already is a photo,
  free or its report's.
- ``drukarmy_takes.quality`` -- what was last read of the take's test print there, one added on the site included.

SQLite runs no foreign key action: the door that deletes an order takes its test prints along through their writer.
"""

from backend.app.migrations.helpers import add_column, json_column_type, table_exists

version = 342
name = "drukarmy_quality"

_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_drukarmy_samples_one ON drukarmy_samples (take_id) "
    "WHERE state IN ('waiting', 'refused')",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_samples_take_id ON drukarmy_samples (take_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_samples_project_id ON drukarmy_samples (project_id)",
    "CREATE INDEX IF NOT EXISTS ix_drukarmy_photos_sample_id ON drukarmy_photos (sample_id)",
)


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    json = json_column_type()
    if not await table_exists(conn, "drukarmy_samples"):
        # AUTOINCREMENT: a reissued number would hand one test print's photos to another.
        pk = "INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
        ts = "DATETIME" if sqlite else "TIMESTAMP"
        await conn.exec_driver_sql(f"""
            CREATE TABLE drukarmy_samples (
                id {pk},
                take_id INTEGER NOT NULL REFERENCES drukarmy_takes(id) ON DELETE CASCADE,
                project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                minutes INTEGER,
                comment TEXT NOT NULL DEFAULT '',
                created_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_at {ts} NOT NULL,
                rejected_then BOOLEAN NOT NULL DEFAULT FALSE,
                known {json},
                words_then TEXT,
                state VARCHAR(8) NOT NULL,
                fields_there BOOLEAN NOT NULL DEFAULT FALSE,
                since {ts} NOT NULL,
                sent_at {ts},
                try_after {ts},
                reason VARCHAR(500),
                told {json},
                verdict VARCHAR(8),
                reasons {json},
                words TEXT,
                answered_at {ts}
            )""")
    await add_column(conn, "drukarmy_photos", "sample_id INTEGER REFERENCES drukarmy_samples(id) ON DELETE SET NULL")
    await add_column(conn, "drukarmy_photos", "arrived BOOLEAN NOT NULL DEFAULT 0")
    await add_column(conn, "drukarmy_photos", "video VARCHAR(10)")
    await add_column(conn, "drukarmy_photos", "seconds INTEGER")
    await add_column(conn, "drukarmy_photos", "failure VARCHAR(500)")
    await add_column(conn, "drukarmy_takes", f"quality {json}")
    for index in _INDEXES:
        await conn.exec_driver_sql(index)


async def replay(conn):
    """Repeat-safe: the table, the columns and the indexes are made only when missing."""
    await upgrade(conn)
