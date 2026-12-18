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
    remaining = _number(valuation.remaining_hours)
    hours_since = max(0.0, (runtime_seconds - valuation.runtime_anchor) / _HOUR)
    rate = residual / remaining if remaining > 0 else 0.0
    remaining_now = max(0.0, remaining - hours_since)
    residual_now = residual * remaining_now / remaining if remaining > 0 else 0.0
    return Standing(
        valuation_id=valuation.id,
        rate=rate,
        residual_now=residual_now,
        remaining_hours_now=remaining_now,
        hours_since=hours_since,
        fully_depreciated=remaining_now <= 0,
    )


def charge(valuations: Sequence, *, runtime_start: int, runtime_end: int, flat_rate) -> Charge | None:
    """What the counter hours from ``runtime_start`` to ``runtime_end`` cost.

    ``valuations`` sorted by ``runtime_anchor``. The interval is split at every anchor inside it;
    each piece is charged by the valuation in effect at its start, up to that valuation's life left,
    and the rest at ``flat_rate``. None when the interval has no positive length, or when nothing
    could be charged (no valuation in effect and the flat rate is off) -- never a zero that would
    read as "no wear".
    """
    if runtime_end <= runtime_start:
        return None
    current = None
    bounds = []
    for valuation in valuations:
        if valuation.runtime_anchor <= runtime_start:
            current = valuation
        elif valuation.runtime_anchor < runtime_end:
            bounds.append(valuation)
    segments = []
    cursor = runtime_start
    for valuation in bounds:
        segments.append((cursor, valuation.runtime_anchor, current))
        cursor, current = valuation.runtime_anchor, valuation
    segments.append((cursor, runtime_end, current))

    flat_hours = 0.0
    depreciation = depreciation_hours = None
    for start, end, valuation in segments:
        hours = (end - start) / _HOUR
        if valuation is None:
            flat_hours += hours
            continue
        standing = standing_at(valuation, start)
        charged = min(hours, standing.remaining_hours_now)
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
