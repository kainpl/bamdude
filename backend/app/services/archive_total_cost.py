"""A print's whole cost: filament, energy and wear, as much of it as is known (spec archive-total-cost).

The archive shows this one figure where it showed three and opens the parts on a click; its «cost»
sort orders by the same sum. All three live here: the figure the answer carries, its «≈» mark and
the SQL expression the sort runs, so what a person sees and the order the list takes are one sum.

⚠️ **A missing part is left out, never read as zero and never a reason to show nothing.** No part at
all is no total (``None``, never 0) and sorts last. Whether the figure is exact is said by
``total_cost_is_estimate`` from what the parts ARE, never read off the number: a running print, a
filament figure of the whole plate, an estimated, approximate or unknown energy, a wear whose
accessory and part rows are not written yet. A part that will
never come — a printer with no plug has no energy, one with no valuation no wear — marks nothing.

The statistics' «costliest print» record adds the same three columns for its own ranking.
"""

from sqlalchemy import and_, case, func

from backend.app.models.archive import PrintArchive

#: Energy whose figure is not the measured one, or that has no figure where one was expected.
_INEXACT_ENERGY = frozenset({"estimated", "approximate", "unavailable"})


def total_cost(cost: float | None, energy_cost: float | None, wear_cost: float | None) -> float | None:
    """The known parts added, in cents; ``None`` when no part is known."""
    parts = [part for part in (cost, energy_cost, wear_cost) if part is not None]
    if not parts:
        return None
    return round(sum(parts), 2)


def total_cost_is_estimate(
    *,
    total: float | None,
    status: str | None,
    cost_is_full_print: bool,
    energy_status: str | None,
    wear_pending: bool,
) -> bool:
    """Whether the total is not yet, or not exactly, what the print cost («≈»).

    ``wear_pending``: the printer's wear is stamped but the accessories' and parts' rows are not
    written yet (``wear_stamped`` and not ``wear_rows_done``), so the wear will still grow.
    """
    if total is None:
        return False
    return status == "printing" or cost_is_full_print or energy_status in _INEXACT_ENERGY or wear_pending


#: The total for the list's sort, in SQL: NULL when no part is known, so it sorts with the empties.
TOTAL_COST_SQL = case(
    (
        and_(PrintArchive.cost.is_(None), PrintArchive.energy_cost.is_(None), PrintArchive.wear_cost.is_(None)),
        None,
    ),
    else_=func.coalesce(PrintArchive.cost, 0.0)
    + func.coalesce(PrintArchive.energy_cost, 0.0)
    + func.coalesce(PrintArchive.wear_cost, 0.0),
)
