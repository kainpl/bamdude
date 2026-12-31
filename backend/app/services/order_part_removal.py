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

Two lines are not the removal's to change, and refuse it with the order's code: a line
whose stock has moved (assembled, received, issued or written off — spec
workshop-product-variants, rule 13), and a parts line of this part alone (a parts line
needs at least one part). The dialog names both before the person sends.

Lock order (WS-13 E1 BL0), after the caller's product gate: every order, whatever its
status, with a line whose kit holds the part, ascending — BEFORE the active set is read,
so a cancel or a reactivation (which take the order's lock) is either wholly before the
read or wholly after the commit. Behind the product gate no line of the product is added
or reconfigured, so the kits read before those locks hold; then the stock positions of every line and of the configuration it moves to,
ascending; the lines, ascending. The caller takes the part-delete NOWAIT footprint only
afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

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

#: Why an order's line is not the removal's to change.
Blocked = Literal["stock_moved", "parts_alone"]


class LineNotChangeable(Exception):
    """A line of the order coded ``order`` refuses the removal, for ``reason``."""

    def __init__(self, order: str, reason: Blocked) -> None:
        super().__init__(order, reason)
        self.order = order
        self.reason = reason


@dataclass(frozen=True)
class Wanting:
    """A line of an active order whose kit holds the part, ``per`` of it a unit."""

    line: ProjectLine
    per: int
    #: A parts line with no other counted part: 0 of this one would leave it empty.
    alone: bool


@dataclass(frozen=True)
class WantingOrder:
    project_id: int
    code: str
    name: str
    #: Of the part, over the order's lines: per unit × the line's quantity.
    quantity: int
    #: Why a line of this order refuses the removal, or ``None``.
    blocked: Blocked | None


async def lock_holding_orders(db: AsyncSession, part: ProductPart) -> None:
    """Every order whose line's kit holds ``part``, ascending — whatever its status, since
    the status is what :func:`lines_wanting` asks next. Call behind the product gate."""
    await order_fulfilment.lock_orders(db, {w.line.project_id for w in await _lines_holding(db, part, active=False)})


async def lines_wanting(db: AsyncSession, part: ProductPart) -> list[Wanting]:
    """The lines of active orders whose current kit holds ``part`` — by its composition
    identity, read through the line composition's one reader."""
    return await _lines_holding(db, part, active=True)


async def _lines_holding(db: AsyncSession, part: ProductPart, *, active: bool) -> list[Wanting]:
    query = select(ProjectLine).where(ProjectLine.product_id == part.product_id).order_by(ProjectLine.id)
    if active:
        query = query.join(Project, Project.id == ProjectLine.project_id).where(Project.status == "active")
    lines = list((await db.execute(query)).scalars().all())
    if not lines:
        return []
    catalog = (await db.execute(select(ProductPart).where(ProductPart.product_id == part.product_id))).scalars().all()
    compositions = await line_composition.compositions_for_lines(db, lines, {part.product_id: catalog})
    identity = line_composition.part_identity(part)
    out = []
    for line in lines:
        kit = compositions.get(line.id, [])
        per = sum(n for p, n in kit if line_composition.part_identity(p) == identity)
        if per > 0:
            others = any(n > 0 and not p.ignored and line_composition.part_identity(p) != identity for p, n in kit)
            out.append(Wanting(line, per, alone=line.mode == "parts" and not others))
    return out


async def is_held_for_good(db: AsyncSession, part: ProductPart) -> bool:
    """Does a kit nobody changes any more hold ``part``: of an order that is over, of a line whose stock has
    moved, of a stock position?"""
    holding = await _lines_holding(db, part, active=False)
    open_lines = {w.line.id for w in await lines_wanting(db, part)}
    if any(w.line.id not in open_lines for w in holding) or await _blocked(db, holding):
        return True
    return await line_config.part_on_shelf(db, part)


async def _blocked(db: AsyncSession, wanting: list[Wanting]) -> dict[int, Blocked]:
    """Per line that refuses the removal, why."""
    out: dict[int, Blocked] = {w.line.id: "parts_alone" for w in wanting if w.alone}
    for line_id in await order_fulfilment.moved_line_ids(db, [w.line for w in wanting]):
        out.setdefault(line_id, "stock_moved")
    return out


async def orders_wanting(db: AsyncSession, part: ProductPart) -> list[WantingOrder]:
    """The active orders that want ``part``, oldest first — what the delete dialog names,
    each with why it would refuse the removal, if it would."""
    wanting = await lines_wanting(db, part)
    if not wanting:
        return []
    blocked = await _blocked(db, wanting)
    totals: dict[int, int] = {}
    reasons: dict[int, Blocked] = {}
    for w in wanting:
        totals[w.line.project_id] = totals.get(w.line.project_id, 0) + w.per * w.line.quantity
        if w.line.id in blocked:
            reasons.setdefault(w.line.project_id, blocked[w.line.id])
    names = dict((await db.execute(select(Project.id, Project.name).where(Project.id.in_(totals)))).all())
    return [
        WantingOrder(
            project_id=pid,
            code=code_for("order", pid),
            name=names.get(pid) or "",
            quantity=qty,
            blocked=reasons.get(pid),
        )
        for pid, qty in sorted(totals.items())
    ]


async def lock(db: AsyncSession, part: ProductPart, wanting: list[Wanting]) -> None:
    """Before a byte is written: a parts line of this part alone refuses at once; then the
    positions and the lines are locked and a line whose stock moved refuses. The caller holds
    the orders (:func:`lock_holding_orders`) and read ``wanting`` behind them."""
    alone = [w for w in wanting if w.alone]
    if alone:
        raise LineNotChangeable(code_for("order", min(w.line.project_id for w in alone)), "parts_alone")
    moves = [
        (w.line, await line_config.target_key(db, w.line, choices={}, counts={}, edits={part.id: 0})) for w in wanting
    ]
    await finished_stock.lock_lines_for_reconfiguration(db, moves)
    moved = await order_fulfilment.moved_line_ids(db, [w.line for w in wanting])
    if moved:
        first = min(w.line.project_id for w in wanting if w.line.id in moved)
        raise LineNotChangeable(code_for("order", first), "stock_moved")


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
