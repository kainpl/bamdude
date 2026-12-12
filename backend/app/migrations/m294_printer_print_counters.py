"""Maintenance intervals in prints and in grams of filament (upstream Bambuddy #3086, N47).

A task can now fall due after a number of successful prints, or after so many grams of filament
went through the printer. Upstream counts in its print log; we have none, and the owner chose the
moment a print's filament is booked to its archive, where the grams are exact (2026-12-12).

- ``printers.print_count`` / ``printers.filament_grams_total``: the printer's counters, counted
  up once per print by ``services/printer_counters.py``. They live on the printer, like print
  hours: deleting an archive takes nothing back.
- ``printer_maintenance.last_performed_prints`` / ``last_performed_grams``: the counters at the
  task's last reset.
- ``print_archives.printer_counted``: this print's end is in the counters; a repeated end counts
  nothing twice. ``print_archives.printer_counted_grams``: what the print added, so a later change
  of its weight (a late 3MF, a person's correction) moves the counter by the difference.
- ``downtime_records.prints_at_end`` / ``grams_at_end``: the counters at a downtime's end, beside
  ``hours_at_end``, for a task completed in the record later. NULL for records closed before.

Every NOT NULL column carries the model's server default, so a fresh install, a migrated and an
imported database carry the same columns. No backfill: the counters count from the upgrade on,
as upstream's do. The seed marks every archive already finished as counted, with nothing added:
the sweep that counts a print whose end was not handled (``printer_counters.count_missed_prints``)
then never reaches back before the upgrade.
"""

import logging

from sqlalchemy import column, table, update

from backend.app.migrations.helpers import add_column, table_exists

logger = logging.getLogger(__name__)

version = 294
name = "printer_print_counters"


async def upgrade(conn):
    if await table_exists(conn, "printers"):
        await add_column(conn, "printers", "print_count INTEGER NOT NULL DEFAULT 0")
        await add_column(conn, "printers", "filament_grams_total FLOAT NOT NULL DEFAULT 0")
    if await table_exists(conn, "printer_maintenance"):
        await add_column(conn, "printer_maintenance", "last_performed_prints INTEGER NOT NULL DEFAULT 0")
        await add_column(conn, "printer_maintenance", "last_performed_grams FLOAT NOT NULL DEFAULT 0")
    if await table_exists(conn, "print_archives"):
        await add_column(conn, "print_archives", "printer_counted BOOLEAN NOT NULL DEFAULT 0")
        await add_column(conn, "print_archives", "printer_counted_grams FLOAT")
    if await table_exists(conn, "downtime_records"):
        await add_column(conn, "downtime_records", "prints_at_end INTEGER")
        await add_column(conn, "downtime_records", "grams_at_end FLOAT")


# The columns the seed names, as they stood at this version.
_archives = table("print_archives", column("status"), column("printer_counted"))

# The ends of a print that ran (``printer_counters.FINISHED_STATUSES`` at this version).
_FINISHED = ("completed", "failed", "cancelled", "aborted", "stopped")


async def seed(session_factory):
    """Every archive finished before the counters is counted, with nothing added."""
    async with session_factory() as db:
        marked = await db.execute(
            update(_archives)
            .where(_archives.c.status.in_(_FINISHED), _archives.c.printer_counted.is_(False))
            .values(printer_counted=True)
        )
        await db.commit()
        if marked.rowcount:
            logger.info("m294: %d finished archive(s) predate the printer counters", marked.rowcount)
