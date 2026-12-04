"""A write-off or a manual issue of many rows at once — one transaction (spec
workshop-write-offs-and-manual-issue, items 12–13, 15, 18–19).

Both flows take every row or none. In order: the request's shape is checked (exactly one
of a position or a part per row, no row twice, ``from_reserve`` only on a position of an
issue); every position is locked, lowest id first, then every part, lowest id first — the
order «Зібрати» takes too, so two batches queue instead of deadlocking; then each row that
says what the dialog saw (``expected``) is compared with what is there now, and any
difference refuses the whole request before the first write, naming the rows (an operator
must never write off units the dialog did not show). Only then is the document opened, the
writers move the stock, and the document is sealed.

This module decides nothing about the ledgers themselves: ``finished_stock``, ``part_stock``,
``stock_issues`` and ``stock_write_offs`` stay their tables' only writers. Never commits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.product import ProductPart
from backend.app.models.stock_issue import StockIssue
from backend.app.models.stock_write_off import StockWriteOff
from backend.app.models.user import User
from backend.app.services import finished_stock, part_stock, stock_issues, stock_write_offs

#: The most rows one request may carry.
MAX_LINES = 500


@dataclass(frozen=True)
class BatchLine:
    """One row: a position (``item_id``) or a part (``part_id``), how many, and what the
    dialog saw — free units, or a position's reserve without an order for ``from_reserve``.
    ``expected=None`` skips the comparison (the one-row ``POST /stock/moves`` issue, whose
    quantity is explicit and refused above what is there)."""

    item_id: int | None
    part_id: int | None
    qty: int
    expected: int | None
    from_reserve: bool = False


class StockBatchError(Exception):
    """A batch the service refuses; ``status`` is the HTTP answer and ``rows`` — set only
    for a changed shelf — names each row that no longer matches."""

    def __init__(self, detail: str, status: int, rows: list[dict] | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.rows = rows


def _check_shape(lines: Sequence[BatchLine], *, issue: bool) -> None:
    if not lines:
        raise StockBatchError("Choose at least one row", 422)
    if len(lines) > MAX_LINES:
        raise StockBatchError("At most 500 rows at once", 422)
    seen: set[tuple[str, int, bool]] = set()
    for line in lines:
        if (line.item_id is None) == (line.part_id is None):
            raise StockBatchError("A row names a stock position or a part", 422)
        if line.qty < 1:
            raise StockBatchError("Quantity must be at least 1", 422)
        if line.expected is not None and line.qty > line.expected:
            raise StockBatchError("A quantity is more than the row shows", 422)
        if line.from_reserve and (line.item_id is None or not issue):
            raise StockBatchError("Only a stock position is issued from its reserve", 422)
        key = ("item", line.item_id, line.from_reserve) if line.item_id is not None else ("part", line.part_id, False)
        if key in seen:
            raise StockBatchError("A row appears twice", 422)
        seen.add(key)


async def _lock_and_compare(db: AsyncSession, lines: Sequence[BatchLine]) -> dict[int, ProductPart]:
    """Lock every position, then every part, lowest id first; refuse unknown rows,
    uncounted parts and any row whose shelf changed since the dialog read it."""
    items = {}
    for item_id in sorted({line.item_id for line in lines if line.item_id is not None}):
        item = await finished_stock.lock_item(db, item_id)
        if item is None:
            raise StockBatchError("Stock position not found", 404)
        items[item_id] = item
    parts: dict[int, ProductPart] = {}
    for part_id in sorted({line.part_id for line in lines if line.part_id is not None}):
        part = await part_stock.lock_part(db, part_id)
        if part is None:
            raise StockBatchError("Part not found", 404)
        if not part_stock.is_counted(part):
            raise StockBatchError(f"{part.name} is not a counted printed part and has no stock", 422)
        parts[part_id] = part
    changed = []
    for line in lines:
        if line.expected is None:
            continue
        if line.item_id is not None:
            item = items[line.item_id]
            current = (
                await finished_stock.unassigned_reserved(db, item)
                if line.from_reserve
                else item.on_hand - item.reserved
            )
            kind, row_id = "item", line.item_id
        else:
            current = await part_stock.balance_of(db, line.part_id)
            kind, row_id = "part", line.part_id
        if current != line.expected:
            changed.append(
                {
                    "kind": kind,
                    "id": row_id,
                    "from_reserve": line.from_reserve,
                    "expected": line.expected,
                    "current": current,
                }
            )
    if changed:
        raise StockBatchError("Stock changed since it was read", 409, changed)
    return parts


async def write_off_batch(
    db: AsyncSession, lines: Sequence[BatchLine], *, note: str | None, actor: User | None
) -> StockWriteOff:
    """Write the rows off under one act ``WO-…`` and seal it."""
    _check_shape(lines, issue=False)
    try:
        reason = stock_write_offs.clean_note(note)
    except stock_write_offs.StockWriteOffError as e:
        raise StockBatchError(str(e), e.status) from e
    await _lock_and_compare(db, lines)
    created_by = actor.id if actor is not None else None
    try:
        act = await stock_write_offs.create(db, note=reason, actor=actor)
        for line in lines:
            if line.item_id is not None:
                item = await finished_stock.lock_item(db, line.item_id)
                await finished_stock.write_off(db, item, line.qty, note=reason, actor=actor, write_off_id=act.id)
            else:
                await part_stock.write_off(
                    db, line.part_id, line.qty, note=reason, created_by=created_by, write_off_id=act.id
                )
        await stock_write_offs.seal(db, act, actor=actor)
    except (finished_stock.FinishedStockError, stock_write_offs.StockWriteOffError) as e:
        raise StockBatchError(str(e), e.status) from e
    except part_stock.PartStockError as e:
        raise StockBatchError(str(e), 409) from e
    return act


async def issue_batch(
    db: AsyncSession,
    lines: Sequence[BatchLine],
    *,
    customer_id: int | None,
    recipient: stock_issues.Recipient | None,
    waybill: str | None,
    note: str | None,
    actor: User | None,
) -> StockIssue:
    """Hand the rows to ``customer_id`` under one issue — one dispatch note ``DN-…`` — and seal it.
    The one door of a manual issue (spec item 19)."""
    if customer_id is None:
        raise StockBatchError("An issue names its customer", 422)
    _check_shape(lines, issue=True)
    await _lock_and_compare(db, lines)
    created_by = actor.id if actor is not None else None
    try:
        if recipient is None:
            recipient = await stock_issues.default_recipient(db, project=None, customer_id=customer_id)
        issue = await stock_issues.create(
            db,
            customer_id=customer_id,
            project_id=None,
            recipient=recipient,
            waybill=waybill,
            note=note,
            actor=actor,
        )
        for line in lines:
            if line.item_id is not None:
                item = await finished_stock.lock_item(db, line.item_id)
                await finished_stock.issue(
                    db,
                    item,
                    line.qty,
                    from_reserve=line.from_reserve,
                    customer_id=customer_id,
                    note=note,
                    actor=actor,
                    stock_issue_id=issue.id,
                )
            else:
                await part_stock.issue(db, line.part_id, line.qty, created_by=created_by, stock_issue_id=issue.id)
        await stock_issues.seal(db, issue, actor=actor)
    except (finished_stock.FinishedStockError, stock_issues.StockIssueError) as e:
        raise StockBatchError(str(e), e.status) from e
    except part_stock.PartStockError as e:
        raise StockBatchError(str(e), 409) from e
    return issue
