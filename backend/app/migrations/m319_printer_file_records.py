"""Our files on the printers: where each lies and whether its bytes are still ours (spec reprint-from-printer-storage).

A dispatch whose bytes already lie on the printer reuses them instead of uploading again; a file
another job of the printer needs is parked in ``/cache`` instead of deleted; and our file is in the
card root only while our print runs. ``printer_file_records`` is what makes the three possible:

- the *obligation* -- a file we put on the printer and must take away (``path``, ``moving_to``
  written before every RENAME, ``state`` staged / started / ended / parked);
- the *proof* -- the listing's size and minute taken once, right after our own upload, that every
  later step must find again (``proof_*``); a void proof keeps the obligation.

``archive_id`` is provenance without a foreign key, pinned by ``archive_identity``; ``printer_id``
is an FK the printer's delete route clears explicitly. ``services/printer_file_reuse.py`` is the
table's one writer. A full or portable restore empties it: the rows describe the card as it was.
"""

from backend.app.migrations.helpers import table_exists

version = 319
name = "printer_file_records"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    # AUTOINCREMENT: a move compares-and-sets by row id, and a reissued id would match the next file's row.
    pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"
    false = "0" if sqlite else "FALSE"

    if not await table_exists(conn, "printer_file_records"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE printer_file_records (
                id {pk},
                printer_id INTEGER NOT NULL REFERENCES printers(id),
                storage VARCHAR(16) NOT NULL,
                path VARCHAR(512) NOT NULL,
                moving_to VARCHAR(512),
                state VARCHAR(16) NOT NULL,
                archive_id INTEGER,
                archive_identity VARCHAR(64),
                source_hash VARCHAR(64),
                content_hash VARCHAR(64),
                proof_size BIGINT,
                proof_mtime {ts},
                proof_mtime_quality VARCHAR(16),
                proof_void BOOLEAN NOT NULL DEFAULT {false},
                superseded BOOLEAN NOT NULL DEFAULT {false},
                person_closed BOOLEAN NOT NULL DEFAULT {false},
                updated_at {ts} NOT NULL,
                CONSTRAINT uq_printer_file_records_path UNIQUE (printer_id, storage, path)
            )
            """
        )
    await conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_printer_file_records_printer ON printer_file_records (printer_id)"
    )


async def replay(conn):
    """Repeat-safe: the table and its index are created only when missing."""
    await upgrade(conn)
