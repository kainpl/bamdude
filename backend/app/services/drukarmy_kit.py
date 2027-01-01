"""One kit of what a take is of (spec drukarmy-quality, §1, §4): the plates the planner would cover it with, and how
long it prints. PrintArmy asks for a test print of one kit before the batch, and its maker writes the time there.

How much of the order is printed does not matter: a returned kit counts as printed until its defects are written
down, and a new one is needed all the same. Read only: what is made of the plates is an ordinary edit of the plan.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyTake
from backend.app.models.library import LibraryFile
from backend.app.services import order_metrics, plan_engine
from backend.app.services.drukarmy_sampling import minutes
from backend.app.services.product_composition import recipes_for_products


@dataclass
class Kit:
    #: The take's line; None – it is gone.
    line_id: int | None = None
    #: The order's other lines of the same product.
    others: list[int] = field(default_factory=list)
    #: Nothing when a part of it has no sliced plate for this line.
    rows: list[plan_engine.PlanRow] = field(default_factory=list)
    minutes: int | None = None
    #: Something of the line is queued or printing already.
    busy: bool = False
    part_names: dict[int, str] = field(default_factory=dict)


async def of_order(db: AsyncSession, row: DrukArmyTake, sees: Callable[[LibraryFile], bool]) -> Kit:
    """``sees`` – whether the reader may open a library file: a plate of another one is not offered."""
    ctx = await order_metrics.load_order_context(db, row.project_id)
    line = next((line for line in ctx.lines if line.id == row.line_id), None) if ctx is not None else None
    if line is None:
        return Kit()
    figures = order_metrics.attribute(ctx)[0]
    parts = [part for part in figures[line.id].parts if part.per > 0]
    one = {part.part_id: part.per for part in parts}
    # Every line and every product of the order: a job that names no line is told from the others by them.
    recipes = await recipes_for_products(db, list(ctx.products_by_id.values()))
    counted = plan_engine.counted_parts_by_line({row.project_id: figures})
    queued = await plan_engine.queued_yield_by_line(db, recipes, ctx.lines, counted)
    resources = ctx.project.printer_resources
    capacity = await plan_engine.order_capacity(db, resources)
    candidates = plan_engine.line_candidates(
        line, [plate for plate in recipes.get(line.product_id, ()) if sees(plate[1])], resources, capacity
    )
    rows, over, _ = plan_engine.cover(one, candidates, set(one), None, capacity, compact_equivalent=False)
    made = {part_id: sum(row.useful.get(part_id, 0) for row in rows) for part_id in one}
    kit = Kit(
        line_id=line.id,
        others=[other.id for other in ctx.lines if other.product_id == line.product_id and other.id != line.id],
        busy=any(queued[line.id].values()) or any(part.in_progress for part in parts),
        part_names={part.part_id: part.name for part in parts},
    )
    if one and made == one:
        kits = min((count + over.get(part_id, 0)) // count for part_id, count in one.items())
        kit.rows, kit.minutes = rows, minutes([(row.print_time_seconds, row.count) for row in rows], kits)
    return kit
