"""Wear cost of a print: the printer's depreciation, or its rate per hour, over the hours it ran.

This module is the ONE writer of the archive's wear columns -- ``wear_cost``, ``wear_printer_cost``,
``wear_stamped``, ``wear_rows_done``, ``wear_rate``, ``wear_runtime_start``, ``wear_hours``,
``wear_depreciation``, ``wear_depreciation_hours`` (``tests/unit/test_wear_cost_has_one_writer.py``
scans the tree). The figure is a fact of the run: it is stamped once, where the archive receives its
terminal status from a MEASURED end, and it is never recomputed -- a later rate change,
commissioning, revaluation or deletion of a valuation moves no stored figure, and there is no
backfill.

The stamp is a record before it is money (spec equipment-wear §5): with a measured start and a
counter noted it always marks ``wear_stamped`` and the counter's hours, even when the printer
charges nothing -- the accessories' and parts' rows read that record. The printer's money goes to
``wear_printer_cost`` and to ``wear_cost``, which is the print's TOTAL: the rows add theirs to it.

The hours are the printer's own counter (``printers.runtime_seconds``, RUNNING only -- pauses are
not wear): :func:`note_start` keeps it on the archive where the print starts, and the stamp charges
the counter's delta at the end (spec printer-depreciation, owner 2026-12-18). The hours are charged
by ``services/asset_valuations.charge``: at the rate of the printer's valuation in effect, split
at every valuation recorded during the print and where the life runs out, and the rest at the rate
WITHOUT depreciation (``printers.wear_cost_per_hour``, the rate of m246).

No figure is NULL, never 0: a print whose end was not measured (a reconciliation or cleanup close
with an estimated end, an operator's close of a stopped print, a terminal auto-repair), a print
whose start was not measured (missing, reconstructed for a print adopted mid-flight, or with no
counter noted) and a printer record that is gone leave every column empty; a counter that did not
move (no hours) and a printer with neither a valuation nor a rate (no money) leave the stamp record
with its money empty. The closers without a measured end simply
never call :func:`stamp_measured_end`.

One transition: a print already running when m317 was applied has no counter at its start; it is
marked ``LEGACY_START_KEY`` and charged once, the way it would have been before -- its wall time at
the rate without depreciation.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select

#: Decimals kept on a stored figure. A short print at a small rate is a fraction of a
#: cent; two decimals would round it to nothing before the order's total adds it up.
PRECISION = 3

#: ``extra_data`` key ``services/archive.py`` sets on a print adopted mid-flight whose
#: start was worked out from the printer's remaining time, not observed.
_RECONSTRUCTED_START = "started_at_reconstructed"

#: ``extra_data`` key m317 set on the archives that were printing at upgrade (no counter at start).
LEGACY_START_KEY = "wear_started_before_counter"

#: The archive's wear keys a Git backup carries and :func:`carry_restored` reads (a backup made
#: before m318 has no ``wear_printer_cost``).
RESTORED_KEYS = (
    "wear_cost",
    "wear_printer_cost",
    "wear_rate",
    "wear_hours",
    "wear_depreciation",
    "wear_depreciation_hours",
)


def _positive(value) -> float | None:
    """``value`` as a finite number above zero, else None (bool is not a number here)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def wear_for(duration_seconds, rate) -> float | None:
    """Wear of ``duration_seconds`` of printing at ``rate`` money per hour.

    None when the rate is empty or 0 (the feature is off for that printer) or the
    duration is unknown or not positive -- never a zero that would read as "no wear".
    """
    seconds = _positive(duration_seconds)
    per_hour = _positive(rate)
    if seconds is None or per_hour is None:
        return None
    return round(seconds / 3600.0 * per_hour, PRECISION)


def _utc(moment: datetime) -> datetime:
    """Stored timestamps are naive UTC; a fresh ``now`` is aware. Compare them as UTC."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _extra(archive) -> dict | None:
    """The archive's metadata as a dict; None when it is of another shape (nothing is trusted then)."""
    extra = getattr(archive, "extra_data", None)
    if extra is None:
        return {}
    return extra if isinstance(extra, dict) else None


def _start_measured(archive) -> bool:
    """Whether the archive's start was observed: present and not reconstructed for an adopted print."""
    extra = _extra(archive)
    return (
        isinstance(getattr(archive, "started_at", None), datetime)
        and extra is not None
        and not extra.get(_RECONSTRUCTED_START)
    )


def measured_seconds(archive, ended_at) -> float | None:
    """Wall time from the archive's MEASURED start to ``ended_at``; None when either is not measured.

    A start that is missing, or that was reconstructed for a print adopted mid-flight,
    is not a measurement, and neither is an end that does not lie after the start.
    """
    if not _start_measured(archive) or not isinstance(ended_at, datetime):
        return None
    return _positive((_utc(ended_at) - _utc(archive.started_at)).total_seconds())


async def note_start(db, archive, *, printer_id: int, observed: bool = False) -> None:
    """Keep the printer's hour counter on ``archive`` where its print starts.

    Called by the starts of a live print alone (``test_only_print_starts_note_the_counter``), right
    where they set ``started_at`` to now: the archive our dispatch creates as ``printing`` before
    the upload, and the moment the printer is seen running that archive (``observed``) -- which
    sets ``started_at`` again and so replaces the dispatch's note. Otherwise never over a counter
    already noted; never on an archive of another printer or a start reconstructed for an adopted
    print. No commit.
    """
    from backend.app.models.printer import Printer

    if archive.printer_id != printer_id or (archive.wear_runtime_start is not None and not observed):
        return
    if (_extra(archive) or {}).get(_RECONSTRUCTED_START):
        return
    runtime = await db.scalar(
        select(Printer.runtime_seconds).where(Printer.id == printer_id).execution_options(autoflush=False)
    )
    if isinstance(runtime, int) and not isinstance(runtime, bool) and runtime >= 0:
        archive.wear_runtime_start = runtime


async def stamp_measured_end(
    db,
    archive,
    *,
    printer_id: int,
    ended_at,
    record_holds: Callable[[], bool],
) -> float | None:
    """Stamp ``archive`` with its wear and how it was reached; return the figure written.

    Called by the two terminal writes of a live completion alone, inside the
    transaction that gives the archive its terminal status, with the end that
    transaction writes. ``printer_id`` is the completion's printer; an archive of
    another printer is left alone. The printer's counter and rate are one read and its
    valuations a second on ``db`` (no lock, no flush); ``record_holds`` -- the
    completion's own record-life check -- is asked after those reads and immediately
    before the write, with no await in between, so figures read off a printer row that
    replaced a deleted one (SQLite reuses the id) are never applied.

    Always records the measured end (``wear_stamped``, and the counter's hours when it moved);
    the money only when something charged it. Never commits and never stamps twice.
    """
    from backend.app.models.printer import Printer
    from backend.app.services import asset_valuations

    if archive.wear_stamped or archive.wear_cost is not None:
        return None
    if archive.printer_id is None or archive.printer_id != printer_id:
        return None
    if not _start_measured(archive):
        return None
    start = archive.wear_runtime_start
    legacy = start is None and bool((_extra(archive) or {}).get(LEGACY_START_KEY))
    if start is None and not legacy:
        return None
    if legacy and measured_seconds(archive, ended_at) is None:
        return None

    reading = (
        await db.execute(
            select(Printer.runtime_seconds, Printer.wear_cost_per_hour)
            .where(Printer.id == printer_id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if reading is None:
        return None
    if legacy:
        seconds = measured_seconds(archive, ended_at)
        rate = _positive(reading.wear_cost_per_hour)
        figure = wear_for(seconds, rate)
        if not record_holds():
            return None
        archive.wear_stamped = True
        if figure is None:
            return None
        archive.wear_cost = archive.wear_printer_cost = figure
        archive.wear_rate = rate
        # Wall time, not the counter's hours: `wear_hours` stays empty, as on every pre-counter print.
        return figure

    end = int(reading.runtime_seconds or 0)
    valuations = await asset_valuations.valuations(db, asset_valuations.Subject.printer(printer_id))
    charged = asset_valuations.charge(
        valuations,
        runtime_start=start,
        runtime_end=end,
        flat_rate=reading.wear_cost_per_hour,
    )
    if not record_holds():
        return None
    archive.wear_stamped = True
    if end > start:
        archive.wear_hours = round((end - start) / 3600.0, PRECISION)
    if charged is None:
        return None
    archive.wear_cost = archive.wear_printer_cost = charged.cost
    archive.wear_rate = charged.flat_rate
    archive.wear_hours = charged.hours
    archive.wear_depreciation = charged.depreciation
    archive.wear_depreciation_hours = charged.depreciation_hours
    return charged.cost


def _finite(value, *, minimum: float, strict: bool) -> float | None:
    """``value`` as a real number (not bool) at or above / strictly above ``minimum``, else None."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    number = float(value)
    if not math.isfinite(number) or number < minimum or (strict and number == minimum):
        return None
    return number


def _printer_bundle(rate, depreciation, figure: float) -> bool:
    """A printer part is whole: a rate > 0 or a depreciation part, the latter within the figure."""
    return (rate is not None or depreciation is not None) and (depreciation is None or depreciation <= figure)


def carry_restored(archive, bundle: dict) -> bool:
    """Write a backup's stored wear onto a restored ``archive``; True when it was written.

    For the Git metadata restore alone, at the place it restores that archive's own cost and
    energy facts and under the same identity checks. The values are one bundle taken as recorded
    -- nothing is recomputed from a duration or a current rate. Never over a local stamp record or
    a local total, and never commits.

    A backup made before m318 has no ``wear_printer_cost``: its ``wear_cost`` is the printer's
    figure and the total at once. A newer one carries the total and the printer part apart -- a
    total with no printer part (only rows charged) is whole, and so are hours alone. The bundle is
    refused whole when a figure is not a finite number >= 0, a printer part lacks its rate or
    depreciation part or exceeds the total, a rate given is not > 0, the depreciation part is
    negative or above the printer part, or an hours value is not a finite number >= 0.
    """
    if archive.wear_stamped or archive.wear_cost is not None:
        return False
    old = "wear_printer_cost" not in bundle

    def number(name: str, *, strict: bool = False):
        value = bundle.get(name)
        if value is None:
            return None, True
        parsed = _finite(value, minimum=0, strict=strict)
        return parsed, parsed is not None

    total, ok = number("wear_cost")
    if not ok:
        return False
    if old:
        if total is None:
            return False
        printer_part = total
    else:
        printer_part, ok = number("wear_printer_cost")
        if not ok or (printer_part is not None and (total is None or printer_part > total)):
            return False
    rate, ok = number("wear_rate", strict=True)
    if not ok:
        return False
    depreciation, ok = number("wear_depreciation")
    if not ok:
        return False
    if printer_part is None:
        if rate is not None or depreciation is not None:
            return False
    elif not _printer_bundle(rate, depreciation, printer_part):
        return False
    hours = {}
    for name in ("wear_hours", "wear_depreciation_hours"):
        hours[name], ok = number(name)
        if not ok:
            return False
    if total is None and hours["wear_hours"] is None:
        return False  # nothing recorded: no stamp to carry
    archive.wear_stamped = True
    archive.wear_cost = None if total is None else round(total, PRECISION)
    archive.wear_printer_cost = None if printer_part is None else round(printer_part, PRECISION)
    archive.wear_rate = rate
    archive.wear_hours = hours["wear_hours"]
    archive.wear_depreciation = None if depreciation is None else round(depreciation, PRECISION)
    archive.wear_depreciation_hours = hours["wear_depreciation_hours"]
    return True
