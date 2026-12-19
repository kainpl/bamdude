"""A printer's depreciation: its valuations, and what a print's hours cost (spec printer-depreciation).

A printer is commissioned with the price of a new one, its full life in hours, the hours it had
already worked and, optionally, what was actually paid; later it may be revalued. Each is a row of
``printer_valuations``, and this module is that table's ONE writer
(``tests/unit/test_printer_valuations_have_one_writer.py``).

Three rules everything here follows:

* the residual value and the life left are read from the newest row and the printer's
  ``runtime_seconds`` -- straight-line over the counter's hours (pauses are not wear) -- never from
  the sum of the figures stamped on prints;
* a row's anchor is ``runtime_seconds`` at the record, so a person's edit of the hours offset moves
  no residual;
* nothing already stamped is recomputed: a commission, a revaluation, a deletion of the newest row
  or a change of the rate without depreciation applies to the hours that come after it.

A print's charge (:func:`charge`) walks the counter from the print's start to its measured end:
hours before any valuation, and hours past the life of the valuation in effect, are charged at the
rate without depreciation (``printers.wear_cost_per_hour``); the rest at the valuation's rate.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import take_write_lock
from backend.app.models.asset_valuation import AssetValuation
from backend.app.models.printer import Printer
from backend.app.services.maintenance_reset import Performer
from backend.app.services.wear_cost import PRECISION, _positive

_HOUR = 3600.0


@dataclass(frozen=True)
class Standing:
    """Where a valuation stands at a counter reading."""

    valuation_id: int
    rate: float
    residual_now: float
    remaining_hours_now: float
    hours_since: float
    fully_depreciated: bool


@dataclass(frozen=True)
class Charge:
    """What a print's counter hours cost: the total, and the part that was depreciation.

    ``depreciation`` / ``depreciation_hours`` are None when no hour of the print fell under a
    valuation; ``flat_rate`` is the rate without depreciation applied, None when no hour was
    charged at it.
    """

    cost: float
    hours: float
    depreciation: float | None
    depreciation_hours: float | None
    flat_rate: float | None


def _number(value) -> float:
    """A stored figure as a finite number >= 0 (anything else reads as 0)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def commissioning_values(
    *, new_price: float, full_life_hours: float, worked_hours: float, paid_price: float | None
) -> tuple[float, float]:
    """``(residual_value, remaining_hours)`` of a printer commissioned with these inputs.

    The life left is the full life less the hours worked. The residual is what was paid, when it
    was given, else the new price in proportion to the life left (owner, 2026-12-18). A printer
    with no life left is commissioned fully depreciated: nothing is left to spread a value over.
    """
    full = _number(full_life_hours)
    remaining = max(0.0, full - _number(worked_hours))
    if remaining <= 0 or full <= 0:
        return 0.0, 0.0
    if paid_price is not None:
        return _number(paid_price), remaining
    return _number(new_price) * remaining / full, remaining


def standing_at(valuation, runtime_seconds: int) -> Standing:
    """The rate of ``valuation`` and what is left of it at ``runtime_seconds``."""
    residual = _number(valuation.residual_value)
    remaining = _number(valuation.remaining_life)
    hours_since = max(0.0, runtime_seconds / _HOUR - valuation.anchor)
    rate = residual / remaining if remaining > 0 else 0.0
    # A valuation worth nothing (a gift, a price paid of 0) has no value to spread: it reads as
    # fully depreciated, so the rate without depreciation applies, never a silent rate of 0.
    remaining_now = max(0.0, remaining - hours_since) if residual > 0 else 0.0
    residual_now = residual * remaining_now / remaining if remaining > 0 else 0.0
    return Standing(
        valuation_id=valuation.id,
        rate=rate,
        residual_now=residual_now,
        remaining_hours_now=remaining_now,
        hours_since=hours_since,
        fully_depreciated=remaining_now <= 0,
    )


class DepreciationRefusal(Exception):
    """A valuation write that is refused: an English sentence, translated at the API boundary."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message


#: Hours closer than this are the same reading (the form rounds to hundredths).
_SAME_HOURS = 0.005


async def _lock_printer(db: AsyncSession, printer_id: int) -> tuple[int, float]:
    """Serialise the printer's valuation writes; its ``(runtime_seconds, print_hours_offset)`` as stored now."""
    await take_write_lock(db, Printer.__table__, printer_id)
    row = (
        await db.execute(
            select(Printer.runtime_seconds, Printer.print_hours_offset)
            .where(Printer.id == printer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one()
    return int(row.runtime_seconds or 0), float(row.print_hours_offset or 0.0)


async def valuations(db: AsyncSession, printer_id: int) -> list[AssetValuation]:
    """The printer's valuations, oldest anchor first (the order :func:`charge` reads them in)."""
    return list(
        (
            await db.execute(
                select(AssetValuation)
                .where(AssetValuation.printer_id == printer_id)
                .order_by(AssetValuation.anchor, AssetValuation.id)
            )
        ).scalars()
    )


async def _latest(db: AsyncSession, printer_id: int) -> AssetValuation | None:
    return await db.scalar(
        select(AssetValuation)
        .where(AssetValuation.printer_id == printer_id)
        .order_by(AssetValuation.id.desc())
        .limit(1)
    )


def _row(printer_id: int, kind: str, runtime: int, hours: float, performer: Performer, **values) -> AssetValuation:
    return AssetValuation(
        printer_id=printer_id,
        kind=kind,
        recorded_at=datetime.now(timezone.utc).replace(tzinfo=None),
        basis="hours",
        anchor=runtime / _HOUR,
        hours_at=round(hours, 2),
        created_by_user_id=performer.user_id,
        created_by_name=performer.name,
        **values,
    )


async def commission(
    db: AsyncSession,
    printer: Printer,
    *,
    new_price: float,
    full_life_hours: float,
    worked_hours: float | None,
    paid_price: float | None,
    note: str | None,
    performer: Performer,
) -> AssetValuation:
    """Commission ``printer``. ``worked_hours`` None = the printer's hours now; a larger number sets
    them (through ``printer_hours``, the offset's one writer); a smaller one than BamDude counted is
    refused. Flushes; the caller commits."""
    runtime, offset = await _lock_printer(db, printer.id)
    if await _latest(db, printer.id) is not None:
        raise DepreciationRefusal(
            409, "already_commissioned", "This printer is already commissioned. Revalue it instead."
        )
    runtime_hours = runtime / _HOUR
    total = runtime_hours + offset
    worked = total if worked_hours is None else float(worked_hours)
    if worked < runtime_hours - _SAME_HOURS:
        raise DepreciationRefusal(
            422,
            "worked_below_counter",
            "The hours already worked cannot be fewer than the hours BamDude has counted for this printer.",
        )
    if abs(worked - total) > _SAME_HOURS:
        from backend.app.services import printer_hours

        # The offset from the counter read under the lock, not the caller's possibly older copy.
        await printer_hours.set_offset(db, printer, max(0.0, worked - runtime_hours))
    residual, remaining = commissioning_values(
        new_price=new_price, full_life_hours=full_life_hours, worked_hours=worked, paid_price=paid_price
    )
    row = _row(
        printer.id,
        "commission",
        runtime,
        worked,
        performer,
        new_price=float(new_price),
        full_life=float(full_life_hours),
        worked=round(worked, 2),
        paid_price=None if paid_price is None else float(paid_price),
        residual_value=residual,
        remaining_life=remaining,
        note=note,
    )
    db.add(row)
    await db.flush()
    return row


async def revalue(
    db: AsyncSession,
    printer: Printer,
    *,
    residual_value: float,
    remaining_hours: float,
    note: str | None,
    performer: Performer,
) -> AssetValuation:
    """A new valuation of a commissioned ``printer`` from now on. Flushes; the caller commits."""
    runtime, offset = await _lock_printer(db, printer.id)
    if await _latest(db, printer.id) is None:
        raise DepreciationRefusal(409, "not_commissioned", "This printer has not been commissioned yet.")
    residual, remaining = _number(residual_value), _number(remaining_hours)
    if residual > 0 and remaining <= 0:
        raise DepreciationRefusal(
            422, "residual_without_life", "A residual value needs hours of life left to be spread over."
        )
    row = _row(
        printer.id,
        "revaluation",
        runtime,
        runtime / _HOUR + offset,
        performer,
        residual_value=residual,
        remaining_life=remaining,
        note=note,
    )
    db.add(row)
    await db.flush()
    return row


async def delete_latest(db: AsyncSession, printer: Printer, valuation_id: int) -> None:
    """Delete ``printer``'s newest valuation (a mistaken one); the one before it applies again.
    The printer's hours stay as they are (owner, 2026-12-18) and no stamped print changes."""
    await _lock_printer(db, printer.id)
    latest = await _latest(db, printer.id)
    if latest is None or latest.id != valuation_id:
        raise DepreciationRefusal(409, "not_latest_valuation", "Only the printer's latest valuation can be deleted.")
    await db.execute(delete(AssetValuation).where(AssetValuation.id == latest.id))
    await db.flush()


async def forget_printer(db: AsyncSession, printer_id: int) -> None:
    """A deleted printer's valuations go with it (SQLite keeps foreign keys off)."""
    await db.execute(delete(AssetValuation).where(AssetValuation.printer_id == printer_id))


def charge(valuations: Sequence, *, runtime_start: int, runtime_end: int, flat_rate) -> Charge | None:
    """What the counter hours from ``runtime_start`` to ``runtime_end`` cost.

    ``valuations`` sorted by ``anchor``. The interval is split at every anchor inside it;
    each piece is charged by the valuation in effect at its start, up to that valuation's life left,
    and the rest at ``flat_rate``. None when the interval has no positive length, or when nothing
    could be charged (no valuation in effect and the flat rate is off) -- never a zero that would
    read as "no wear".
    """
    if runtime_end <= runtime_start:
        return None
    # Anchors are hours of the counter (``runtime_seconds / 3600``); the interval is read the same way.
    start_hours, end_hours = runtime_start / _HOUR, runtime_end / _HOUR
    current = None
    bounds = []
    for valuation in valuations:
        if valuation.anchor <= start_hours:
            current = valuation
        elif valuation.anchor < end_hours:
            bounds.append(valuation)
    segments = []
    cursor = start_hours
    for valuation in bounds:
        segments.append((cursor, valuation.anchor, current))
        cursor, current = valuation.anchor, valuation
    segments.append((cursor, end_hours, current))

    flat_hours = 0.0
    depreciation = depreciation_hours = None
    for start, end, valuation in segments:
        hours = end - start
        if valuation is None:
            flat_hours += hours
            continue
        standing = standing_at(valuation, start * _HOUR)
        charged = min(hours, standing.remaining_hours_now)
        if charged > 0:
            depreciation = (depreciation or 0.0) + charged * standing.rate
            depreciation_hours = (depreciation_hours or 0.0) + charged
        flat_hours += hours - charged

    rate = _positive(flat_rate)
    flat_cost = flat_hours * rate if rate is not None and flat_hours > 0 else 0.0
    if not depreciation and not flat_cost:
        # Nothing charged: no valuation, or one whose life was spent, and no flat rate.
        return None
    return Charge(
        cost=round((depreciation or 0.0) + flat_cost, PRECISION),
        hours=round((runtime_end - runtime_start) / _HOUR, PRECISION),
        depreciation=None if depreciation is None else round(depreciation, PRECISION),
        depreciation_hours=None if depreciation_hours is None else round(depreciation_hours, PRECISION),
        flat_rate=rate if flat_cost else None,
    )
