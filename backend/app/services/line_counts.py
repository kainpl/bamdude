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

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.product import Product, ProductPart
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


async def kits(
    db: AsyncSession, lines: Mapping[int, ProjectLine], product_id: int, parts: Sequence[ProductPart]
) -> tuple[dict[int, dict[int, int]], dict[int, dict[int, int]]]:
    """What a unit of each of a product's lines takes, and what it would by the product alone: line → part → count."""
    now = await line_composition.compositions_for_lines(db, list(lines.values()), {product_id: parts})
    configs = await line_config.load_line_configs(db, list(lines))
    defaults = (await line_composition.default_options(db, [product_id])).get(product_id, {})
    standard = {
        line_id: line_composition.line_composition(
            parts, "product", line_composition.LineConfig(configs[line_id].choices, {}), defaults
        )
        for line_id in lines
    }
    return tuple(
        {line_id: {part.id: per for part, per in kit} for line_id, kit in of.items()} for of in (now, standard)
    )


def by_list(
    kit: Mapping[int, int], was: Mapping[int, int], now: Mapping[int, int], exact: Collection[int] = ()
) -> dict[int, int]:
    """The counts of a line made of a list that asked ``was`` and asks ``now``: one its person changed moves by the
    difference, one they took out stays out, and what the list asks none of goes. ``exact`` – the parts whose count is
    the list's own again, also when it asks for as many as before."""
    edits = {}
    for part_id in was.keys() | now.keys():
        old, new, has = was.get(part_id, 0), now.get(part_id, 0), kit.get(part_id, 0)
        if old != new or part_id in exact:
            asks = new if not old or not new or part_id in exact else has and max(0, has + new - old)
            edits[part_id] = min(asks, line_config.MAX_COUNT)
    return edits


async def hold_stock(db: AsyncSession, lines: Iterable[ProjectLine]) -> bool:
    """Does a line hold finished units or reserved parts – which move with its counts (``stock:move``)?"""
    for line in lines:
        if await finished_stock.held_for_line(db, line.id) or await part_stock.reserved_parts_for_line(db, line):
            return True
    return False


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
) -> set[int]:
    """Call after :func:`lock`; the orders that did change. ``said_as`` – what the journal of every one of them says,
    once, in place of a word for each line."""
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
    return changed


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
