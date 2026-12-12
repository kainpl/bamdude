"""Maintenance intervals in prints and in grams of filament (upstream Bambuddy #3086, N47).

A task can now fall due after a number of successful prints, or after so many grams of filament
went through the printer. Upstream counts in its print log; we have none, and the owner chose the
moment a print's filament is booked to its archive, where the grams are exact (2026-12-12).

- ``printers.print_count`` / ``printers.filament_grams_total``: the printer's counters, counted
  up once per print by ``services/printer_counters.py``. They live on the printer, like print
  hours: deleting an archive takes nothing back.
- ``printer_maintenance.last_performed_prints`` / ``last_performed_grams``: the counters at the
  task's last reset.
- ``print_archives.printer_counted``: this print is in the counters; a repeated end counts
  nothing twice.
- ``downtime_records.prints_at_end`` / ``grams_at_end``: the counters at a downtime's end, beside
  ``hours_at_end``, for a task completed in the record later. NULL for records closed before.

Every NOT NULL column carries the model's server default, so a fresh install, a migrated and an
imported database carry the same columns. No backfill: the counters count from the upgrade on,
as upstream's do.
"""

from backend.app.migrations.helpers import add_column, table_exists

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
    if await table_exists(conn, "downtime_records"):
        await add_column(conn, "downtime_records", "prints_at_end INTEGER")
        await add_column(conn, "downtime_records", "grams_at_end FLOAT")
