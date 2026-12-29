"""What an order printed and does not need, onto the product's shelf (pass 8, Decision 2;
spec drukarmy-shipping, §6): the surplus action.

It moves as PARTS, to the free stock of parts, under the reason ``surplus_banked`` and the line
that gave it – so the next reading knows it is gone. Nothing becomes a finished unit here:
receiving does that.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.schemas.project import StockMovedOut
from backend.app.services import order_fulfilment, order_journal, part_stock
from backend.app.services.order_metrics import attribute, load_order_context


async def bank(db: AsyncSession, project_id: int, *, actor: User | None) -> list[StockMovedOut]:
    """Move every part's ``bankable`` and journal it; empty when there is nothing to move.
    Raises ``part_stock.PartStockError``. The caller commits.

    ⚠️ **What moves is ``PartFigures.bankable``** – computed in ``order_metrics`` off the same
    ledger read the order page renders from (Ruling 30), never a second answer of this module.

    ⚠️ Locked before the figures are LOADED, not after (finding M5): what was given already is
    read with them, so two people at once would both see the same surplus. The order's row first:
    a print cannot leave between the reading and the move. The products are named by a plain
    column read, so no line is in the session before the lock.
    """
    await order_fulfilment.lock_order(db, project_id)
    product_ids = await db.scalars(
        select(ProjectLine.product_id).where(ProjectLine.project_id == project_id).distinct()
    )
    await part_stock.lock_parts(db, await part_stock.counted_parts_of(db, list(product_ids)))
    ctx = await load_order_context(db, project_id)
    if ctx is None:
        return []
    figures, _other = attribute(ctx)

    # Per part, not per line: two lines of the same product feed one shelf, and
    # the toast says what landed on it.
    moved: dict[int, StockMovedOut] = {}
    for line in ctx.lines:
        for pf in figures[line.id].parts:
            if pf.bankable <= 0:
                continue
            movement = await part_stock.move(
                db,
                part_id=pf.part_id,
                delta=pf.bankable,
                reason="surplus_banked",
                project_line_id=line.id,
                created_by=actor.id if actor is not None else None,
            )
            if movement is None:
                continue
            # ``movement.delta``, not the ``delta`` asked for: the operator is told what the
            # LEDGER wrote, and the toast follows the shelf, not the request.
            entry = moved.get(pf.part_id)
            if entry is None:
                moved[pf.part_id] = StockMovedOut(part_id=pf.part_id, name=pf.name, delta=movement.delta)
            else:
                entry.delta += movement.delta
    if moved:
        await order_journal.record(
            db, project_id, "surplus_banked", {"parts": sum(entry.delta for entry in moved.values())}, actor=actor
        )
    return list(moved.values())
