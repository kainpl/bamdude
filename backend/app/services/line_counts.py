"""The counts of order lines changed together, by whatever asks for it: a part deleted from the catalog
(``order_part_removal``), a file of DrukArmy's (``drukarmy_unpack``, ``drukarmy_changes``).

Each line takes its counts through its one writer, ``line_config.set_configuration``, exactly as «Edit line» would:
a new composition revision, the reservation following the new kit, and finished units following the line. A line
whose stock has moved (assembled, received, issued or written off – spec workshop-product-variants, rule 13) takes
none.

The caller holds the product's gate and the orders (``order_fulfilment.lock_orders``). :func:`lock` then takes the
stock positions of every line and of the configuration it moves to, ascending, and the lines, ascending (WS-13 E1
BL0); :func:`write` comes after it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.product import Product
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import finished_stock, line_config, order_fulfilment, order_journal
from backend.app.services.entity_codes import code_for

#: Why an order's line does not take other counts.
Blocked = Literal["stock_moved", "parts_alone"]
#: Line → part → how many of it a unit takes from now on; what is not named stays.
type Edits = Mapping[ProjectLine, Mapping[int, int]]


class LineNotChangeable(Exception):
    """A line of the order coded ``order`` refuses, for ``reason``."""

    def __init__(self, order: str, reason: Blocked) -> None:
        super().__init__(order, reason)
        self.order = order
        self.reason = reason


async def lock(db: AsyncSession, edits: Edits) -> None:
    """Before a byte is written: a line whose stock moved refuses."""
    moves = [
        (line, await line_config.target_key(db, line, choices={}, counts={}, edits=counts))
        for line, counts in edits.items()
    ]
    await finished_stock.lock_lines_for_reconfiguration(db, moves)
    moved = await order_fulfilment.moved_line_ids(db, list(edits))
    if moved:
        first = min(line.project_id for line in edits if line.id in moved)
        raise LineNotChangeable(code_for("order", first), "stock_moved")


async def write(
    db: AsyncSession, edits: Edits, *, actor: User | None, said_as: tuple[str, dict[str, Any]] | None = None
) -> None:
    """Call after :func:`lock`. ``said_as`` – what the journal of every order that changes says, once, in place of
    a word for each line."""
    changed = set()
    for line in sorted(edits, key=lambda line: line.id):
        old_key, old_revision = line.config_key, len(line.composition_revisions or [])
        finished_before = await finished_stock.held_for_line(db, line.id)
        await line_config.set_configuration(
            db,
            line,
            choices={},
            counts={},
            actor=actor,
            edits=edits[line],
            expected_revision=old_revision,
            journal=said_as is None,
        )
        if len(line.composition_revisions or []) != old_revision:
            changed.add(line.project_id)
        await follow_finished_stock(
            db, line, old_key=old_key, old_revision=old_revision, finished_before=finished_before, actor=actor
        )
    for project_id in sorted(changed) if said_as else ():
        await order_journal.record(db, project_id, *said_as, actor=actor)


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
