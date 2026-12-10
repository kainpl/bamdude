"""«Extended maintenance»: the downtime waits journal (spec downtime-waits).

A wait is a stretch a printer that had work stood waiting for a person: paused mid-print (a
runout, an open door, a pause in the file or by a person), or holding its next job behind a plate
nobody cleared. It is no incident — the journal of incidents (m287) and its failure figures never
see it — but it is time the printer stood, which the statistics count apart.

``downtime_waits`` keeps the printer's name (a wait outlives its printer, as a record does), the
bounds and whether BamDude saw each one only later (a restart, a reconnect), the reason decided
when it opened, the HMS code that named it, the print, and a person's «not counted» and note. At
most one OPEN per printer: the partial unique index ``ix_downtime_waits_one_open``, as the records'.
Written only by ``services/downtime_waits.py``.
"""

import logging

from backend.app.migrations.helpers import table_exists

logger = logging.getLogger(__name__)

version = 290
name = "downtime_waits"


async def upgrade(conn):
    sqlite = conn.dialect.name == "sqlite"
    pk = "INTEGER PRIMARY KEY" if sqlite else "SERIAL PRIMARY KEY"
    ts = "DATETIME" if sqlite else "TIMESTAMP"

    if not await table_exists(conn, "downtime_waits"):
        await conn.exec_driver_sql(
            f"""
            CREATE TABLE downtime_waits (
                id {pk},
                printer_id INTEGER REFERENCES printers(id) ON DELETE SET NULL,
                printer_name VARCHAR(255) NOT NULL DEFAULT '',
                started_at {ts} NOT NULL,
                ended_at {ts},
                reason VARCHAR(24) NOT NULL,
                hms_code VARCHAR(16),
                hms_text VARCHAR(500),
                archive_id INTEGER REFERENCES print_archives(id) ON DELETE SET NULL,
                print_name VARCHAR(255),
                start_approximate BOOLEAN NOT NULL DEFAULT FALSE,
                end_approximate BOOLEAN NOT NULL DEFAULT FALSE,
                not_counted BOOLEAN NOT NULL DEFAULT FALSE,
                note TEXT,
                created_at {ts} NOT NULL,
                updated_at {ts} NOT NULL
            )
            """
        )

    for ddl in (
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_downtime_waits_one_open ON downtime_waits (printer_id)"
        " WHERE ended_at IS NULL AND printer_id IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS ix_downtime_waits_printer_id ON downtime_waits (printer_id)",
        "CREATE INDEX IF NOT EXISTS ix_downtime_waits_started_at ON downtime_waits (started_at)",
    ):
        await conn.exec_driver_sql(ddl)


async def replay(conn):
    """Repeat-safe: the table and its indexes are created only when missing."""
    await upgrade(conn)
