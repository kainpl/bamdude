"""A printer's print and filament counters have one writer (upstream Bambuddy #3086, N47).

``Printer.print_count`` counts successful prints and ``Printer.filament_grams_total`` the grams of
filament every print used. A maintenance task counted in prints or grams falls due from them, as a
task counted in print hours does from the printer's hours: they live on the printer, so deleting an
archive, or a spool's usage row, takes nothing back.

A print is counted once, when its filament has been booked to its archive (owner 2026-12-12: the
grams are exact there): by the live completion after the usage tracker or Spoolman, by the
reconcile of a print that completed while BamDude was down, and after a person's close of a stopped
print as completed (``print_state_recovery_store``). ``PrintArchive.printer_counted`` makes a
second end of the same print (a repeated completion, a reconcile after the live end) count nothing.
A completed print whose end BamDude did not finish handling -- the process stopped, or the count
failed -- is counted when its printer first connects after a restart (``count_missed_prints``); a
stop is passed over.

The archive remembers what it added (``printer_counted_grams``): when the print's weight changes
later -- its 3MF lands after the end, a person corrects it -- the counter moves by the difference
(``follow_weight``). Deleting the archive takes nothing back.

What a print adds:

- grams: the archive's ``filament_used_grams`` -- the print's own weight, never the inventory's
  (``printed_weight``) -- whatever the outcome: filament through the nozzle wears it either way;
- one print: only a completed print that is an archive entry. A calibration print is no print for a
  person (``archive_listing``); its filament still counts.

A stop nobody measured -- closed by the reconcile, found unhandled after a restart, or one the live
end could not locate -- adds nothing: its weight is the plate's estimate, not what it used
(``pass_over_print``). An archive a Git restore brings back is history: its end, if it had one, was
this printer's or another installation's long before, and it adds nothing (``restored_history``).

Every statement here is a Core-style UPDATE with ``synchronize_session=False``: a caller's ORM
archive is never touched, so a failed count rolled back to its savepoint expires nothing the caller
still reads.
"""

from __future__ import annotations

import functools
import logging
from datetime import datetime, timezone

from sqlalchemy import case, select, update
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
    if not await _take(db, archive_id, printer_id):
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
        update(PrintArchive)
        .where(PrintArchive.id == archive_id)
        .values(printer_counted_grams=grams)
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        update(Printer)
        .where(Printer.id == printer_id)
        .values(
            print_count=Printer.print_count + prints,
            filament_grams_total=Printer.filament_grams_total + grams,
        )
        .execution_options(synchronize_session=False)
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


async def _take(db: AsyncSession, archive_id: int, printer_id: int) -> bool:
    """Mark a finished, uncounted archive of ``printer_id`` counted; True when this call took it."""
    taken = await db.execute(
        update(PrintArchive)
        .where(
            PrintArchive.id == archive_id,
            PrintArchive.printer_id == printer_id,
            PrintArchive.printer_counted.is_(False),
            PrintArchive.status.in_(FINISHED_STATUSES),
        )
        .values(printer_counted=True)
        .execution_options(synchronize_session=False)
    )
    return taken.rowcount == 1


async def pass_over_print(db: AsyncSession, archive_id: int, *, printer_id: int) -> bool:
    """Mark a stop nobody measured counted, adding nothing; True when this call marked it. Flushes."""
    if not await _take(db, archive_id, printer_id):
        return False
    await db.flush()
    logger.info("Printer %s counters: archive %s stopped unmeasured -- adds nothing", printer_id, archive_id)
    return True


async def restored_history(db: AsyncSession, archive_id: int) -> None:
    """Mark an archive a restore inserted counted, adding nothing: no sweep takes its end in. Flushes."""
    await db.execute(
        update(PrintArchive)
        .where(PrintArchive.id == archive_id)
        .values(printer_counted=True)
        .execution_options(synchronize_session=False)
    )
    await db.flush()


async def follow_weight(db: AsyncSession, archive_id: int, grams: float | None) -> None:
    """A counted print's weight is now ``grams``: move its printer's grams by the difference. Flushes.

    Only a print that added grams follows (``printer_counted_grams``); one not counted yet adds its
    weight when it is, and one that added nothing stays at nothing. The total never goes below 0.
    """
    row = (
        await db.execute(
            select(PrintArchive.printer_id, PrintArchive.printer_counted_grams)
            .where(PrintArchive.id == archive_id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if row is None or row[0] is None or row[1] is None:
        return
    printer_id, counted = row
    now = max(0.0, float(grams or 0.0))
    delta = now - float(counted)
    if delta == 0:
        return
    total = Printer.filament_grams_total + delta
    await db.execute(
        update(Printer)
        .where(Printer.id == printer_id)
        .values(filament_grams_total=case((total < 0, 0.0), else_=total))
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        update(PrintArchive)
        .where(PrintArchive.id == archive_id)
        .values(printer_counted_grams=now)
        .execution_options(synchronize_session=False)
    )
    await db.flush()
    logger.info("Printer %s counters: archive %s now weighs %.1f g (%+.1f g)", printer_id, archive_id, now, delta)


@functools.cache
def process_started_at() -> datetime:
    """When this process started, in UTC; the first time it was asked, should the system not say."""
    import psutil

    try:
        return datetime.fromtimestamp(psutil.Process().create_time(), tz=timezone.utc)
    except (psutil.Error, OSError):
        return datetime.now(timezone.utc)


async def count_missed_prints(printer_id: int, *, ended_before: datetime) -> int:
    """Count the printer's finished prints whose end was not handled; how many were taken.

    Runs when the printer connects (the reconcile's sweep), for prints that ended before this process
    started (``ended_before``): no live end of this process can still be booking them. A completed
    print is counted at its archive's weight; a stop is passed over -- nothing says whether its
    weight was settled. Each print in its own transaction.
    """
    from backend.app.core.database import async_session

    async with async_session() as db:
        missed = (
            await db.execute(
                select(PrintArchive.id, PrintArchive.status)
                .where(
                    PrintArchive.printer_id == printer_id,
                    PrintArchive.printer_counted.is_(False),
                    PrintArchive.status.in_(FINISHED_STATUSES),
                    PrintArchive.completed_at.is_not(None),
                    PrintArchive.completed_at < ended_before.replace(tzinfo=None),
                )
                .order_by(PrintArchive.id)
            )
        ).all()
    taken = 0
    for archive_id, status in missed:
        try:
            async with async_session() as db:
                if status == "completed":
                    counted = await count_finished_print(db, archive_id, printer_id=printer_id)
                else:
                    counted = await pass_over_print(db, archive_id, printer_id=printer_id)
                await db.commit()
            taken += int(counted)
        except Exception:
            logger.exception("Printer %s counters: missed archive %s not counted", printer_id, archive_id)
    if taken:
        logger.info("Printer %s counters: %d print(s) whose end was not handled taken in", printer_id, taken)
    return taken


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
