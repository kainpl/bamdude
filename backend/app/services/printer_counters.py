"""A printer's print and filament counters have one writer (upstream Bambuddy #3086, N47).

``Printer.print_count`` counts successful prints and ``Printer.filament_grams_total`` the grams of
filament every print used. A maintenance task counted in prints or grams falls due from them, as a
task counted in print hours does from the printer's hours: they live on the printer, so deleting an
archive, or a spool's usage row, takes nothing back.

A print is counted once, when its filament has been booked to its archive (owner 2026-12-12: the
grams are exact there): by the live completion after the usage tracker or Spoolman, and by the
reconcile of a print that completed while BamDude was down. ``PrintArchive.printer_counted`` makes a
second end of the same print (a repeated completion, a reconcile after the live end) count nothing.

What a print adds:

- grams: the archive's ``filament_used_grams`` as the booking left it, whatever the outcome --
  filament through the nozzle wears it either way;
- one print: only a completed print that is an archive entry. A calibration print is no print for a
  person (``archive_listing``); its filament still counts.
"""

from __future__ import annotations

import logging

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.services import archive_listing

logger = logging.getLogger(__name__)

# The ends of a print that ran on the printer. A queue job skipped before it printed has none.
FINISHED_STATUSES = frozenset({"completed", "failed", "cancelled", "aborted", "stopped"})


async def count_finished_print(db: AsyncSession, archive_id: int, *, printer_id: int) -> bool:
    """Add one finished print to its printer's counters; True when this call counted it.

    The archive must be ``printer_id``'s and in a finished status; one already counted is left
    alone. Flushes, never commits: the caller owns the transaction, and the mark and the counters
    are written in it together.
    """
    taken = await db.execute(
        update(PrintArchive)
        .where(
            PrintArchive.id == archive_id,
            PrintArchive.printer_id == printer_id,
            PrintArchive.printer_counted.is_(False),
            PrintArchive.status.in_(FINISHED_STATUSES),
        )
        .values(printer_counted=True)
    )
    if taken.rowcount != 1:
        return False
    row = (
        await db.execute(
            select(PrintArchive.status, PrintArchive.filament_used_grams, archive_listing.unlisted_column()).where(
                PrintArchive.id == archive_id
            )
        )
    ).one()
    status, grams, unlisted = row
    prints = 1 if status == "completed" and not unlisted else 0
    grams = max(0.0, float(grams or 0.0))
    await db.execute(
        update(Printer)
        .where(Printer.id == printer_id)
        .values(
            print_count=Printer.print_count + prints,
            filament_grams_total=Printer.filament_grams_total + grams,
        )
    )
    await db.flush()
    logger.info(
        "Printer %s counters: archive %s (%s) adds %d print(s) and %.1f g",
        printer_id,
        archive_id,
        status,
        prints,
        grams,
    )
    return True


async def counters_of(db: AsyncSession, printer_id: int | None) -> tuple[int, float] | None:
    """The printer's counters now, or None when there is no such printer."""
    if printer_id is None:
        return None
    row = (
        await db.execute(
            select(Printer.print_count, Printer.filament_grams_total)
            .where(Printer.id == printer_id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if row is None:
        return None
    return int(row[0] or 0), float(row[1] or 0.0)
