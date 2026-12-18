"""A catalog part taken out of the active orders that still want it (spec part-delete-removes-from-orders).

An order line's kit is a document: a catalog edit — a deleted part included — never
moves it (spec order-line-composition-snapshot, п. 2). So a part deleted from the
product stays wanted by every saved line that had it, and no plate makes it any more:
the order's plan reports it unplanned for good. Deleting the part therefore asks the
person, and only on their explicit choice (``remove_from_orders``) does each line of an
ACTIVE order that wants it take a count of 0 — through ``line_config.set_configuration``,
the line's one writer, exactly as «Edit line» → 0 would: a new composition revision,
the reservation following the new kit, finished units following the line, and the
order's journal. Completed and cancelled orders are history and keep their kits.

Lock order (WS-13 E1 BL0), after the caller's product gate: the orders, ascending; the
stock positions of every line and of the configuration it moves to, ascending; the
lines, ascending. The caller takes the part-delete NOWAIT footprint only afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import (
    finished_stock,
    line_composition,
    line_config,
    order_fulfilment,
    order_journal,
    part_stock,
)
from backend.app.services.entity_codes import code_for


class LineStockMoved(Exception):
    """A line of ``order_code`` has assembled, received or issued goods: its kit is no
    longer the removal's to change (spec workshop-product-variants, rule 13)."""

    def __init__(self, order_code: str) -> None:
        super().__init__(order_code)
        self.order_code = order_code


@dataclass(frozen=True)
class Wanting:
    """A line of an active order whose kit holds the part, ``per`` of it a unit."""

    line: ProjectLine
    per: int


@dataclass(frozen=True)
class WantingOrder:
    project_id: int
    code: str
    name: str
    #: Of the part, over the order's lines: per unit × the line's quantity.
    quantity: int


async def lines_wanting(db: AsyncSession, part: ProductPart) -> list[Wanting]:
    """The lines of active orders whose current kit holds ``part`` — by its composition
    identity, read through the line composition's one reader."""
    lines = list(
        (
            await db.execute(
                select(ProjectLine)
                .join(Project, Project.id == ProjectLine.project_id)
                .where(ProjectLine.product_id == part.product_id, Project.status == "active")
                .order_by(ProjectLine.id)
            )
        )
        .scalars()
        .all()
    )
    if not lines:
        return []
    catalog = (await db.execute(select(ProductPart).where(ProductPart.product_id == part.product_id))).scalars().all()
    compositions = await line_composition.compositions_for_lines(db, lines, {part.product_id: catalog})
    identity = line_composition.part_identity(part)
    out = []
    for line in lines:
        per = sum(n for p, n in compositions.get(line.id, []) if line_composition.part_identity(p) == identity)
        if per > 0:
            out.append(Wanting(line, per))
    return out


async def orders_wanting(db: AsyncSession, part: ProductPart) -> list[WantingOrder]:
    """The active orders that want ``part``, oldest first — what the delete dialog names."""
    wanting = await lines_wanting(db, part)
    if not wanting:
        return []
    totals: dict[int, int] = {}
    for w in wanting:
        totals[w.line.project_id] = totals.get(w.line.project_id, 0) + w.per * w.line.quantity
    names = dict((await db.execute(select(Project.id, Project.name).where(Project.id.in_(totals)))).all())
    return [
        WantingOrder(project_id=pid, code=code_for("order", pid), name=names.get(pid) or "", quantity=qty)
        for pid, qty in sorted(totals.items())
    ]


async def lock(db: AsyncSession, part: ProductPart, wanting: list[Wanting]) -> None:
    """The orders, then the positions and the lines — before a byte is written."""
    await order_fulfilment.lock_orders(db, {w.line.project_id for w in wanting})
    moves = [
        (w.line, await line_config.target_key(db, w.line, choices={}, counts={}, edits={part.id: 0})) for w in wanting
    ]
    await finished_stock.lock_lines_for_reconfiguration(db, moves)
    moved = await order_fulfilment.moved_line_ids(db, [w.line for w in wanting])
    if moved:
        first = min(w.line.project_id for w in wanting if w.line.id in moved)
        raise LineStockMoved(code_for("order", first))


async def holds_stock(db: AsyncSession, wanting: list[Wanting]) -> bool:
    """Does a line hold finished units or reserved parts — which then move (``stock:move``)?"""
    for w in wanting:
        if await finished_stock.held_for_line(db, w.line.id) or await part_stock.reserved_parts_for_line(db, w.line):
            return True
    return False


async def remove(db: AsyncSession, part: ProductPart, wanting: list[Wanting], *, actor: User | None) -> int:
    """Each line takes 0 of the part, through the line's one writer. Call after :func:`lock`."""
    for w in sorted(wanting, key=lambda w: w.line.id):
        line = w.line
        old_key = line.config_key
        old_revision = len(line.composition_revisions or [])
        finished_before = await finished_stock.held_for_line(db, line.id)
        await line_config.set_configuration(
            db, line, choices={}, counts={}, actor=actor, edits={part.id: 0}, expected_revision=old_revision
        )
        await follow_finished_stock(
            db, line, old_key=old_key, old_revision=old_revision, finished_before=finished_before, actor=actor
        )
    return len(wanting)


async def follow_finished_stock(
    db: AsyncSession, line: ProjectLine, *, old_key: str | None, old_revision: int, finished_before: int, actor
) -> None:
    """The ready units follow a reconfigured line into the position of its new
    configuration (spec workshop-add-to-order, rule 8), in the same transaction."""
    if not finished_before or (line.config_key == old_key and len(line.composition_revisions or []) == old_revision):
        return
    before, after = await finished_stock.move_for_line(db, line, actor=actor)
    product = await db.get(Product, line.product_id)
    await order_journal.record(
        db,
        line.project_id,
        "line_changed",
        {
            "line_id": line.id,
            "product": product.name if product else None,
            "changes": {"from_finished": [before, after]},
        },
        actor=actor,
    )
