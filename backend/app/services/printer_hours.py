"""A printer's hours: its runtime plus the offset a person sets — the one writer of the offset.

The maintenance page and the bot set the printer's total, a printer edit may send the offset
itself; every door comes here. A person's edit moves the frame of the printer's hours, not the
time a part ran: the spare parts on the printer keep the hours they have
(:func:`spare_parts_stock.follow_hours_edit`, owner 2026-12-10). The caller commits.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.printer import Printer
from backend.app.services import spare_parts_stock


async def set_offset(db: AsyncSession, printer: Printer, offset: float) -> None:
    """Set the hours ``printer`` adds to its runtime."""
    offset = float(offset)
    await spare_parts_stock.follow_hours_edit(db, printer.id, offset)
    printer.print_hours_offset = offset
    await db.flush()


async def set_total(db: AsyncSession, printer: Printer, total_hours: float) -> float:
    """Set the printer's total hours: the offset that brings its runtime to ``total_hours``, never
    below zero. Returns the offset."""
    runtime_hours = (printer.runtime_seconds or 0) / 3600.0
    offset = max(0.0, float(total_hours) - runtime_hours)
    await set_offset(db, printer, offset)
    return offset
