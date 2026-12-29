"""Write-off acts — the ONE writer of ``stock_write_offs`` and ``stock_write_off_lines`` (spec
workshop-write-offs-and-manual-issue, item 7).

A write-off is stock that leaves for good — broken, scrapped, given away for parts — and every
one is a document, the act ``WO-<id>``. :func:`create` opens the act in the writing transaction;
the stock writers then take the units off, each movement naming the act (``write_off_id``);
:func:`seal` writes the act's snapshot from those movements — lines, organisation, basis,
performer, units — once. After that the act never changes: a product delete takes the movements
with it and names change, the act says what it was.

``tests/unit/test_stock_write_offs_have_one_writer.py`` keeps every other module out.
Never commits. Refusals are :class:`StockWriteOffError` — an English sentence the route forwards
verbatim (translated at the boundary) with its HTTP status.
"""

from __future__ import annotations

from sqlalchemy import func, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.finished_stock import StockItem, StockItemMovement
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.models.stock_write_off import StockWriteOff, StockWriteOffLine
from backend.app.models.user import User
from backend.app.services import product_skus
from backend.app.services.entity_codes import code_for
from backend.app.services.finished_stock_views import configuration_refs
from backend.app.services.stock_issues import supplier_snapshot

#: The part-ledger reasons an act's lines are read from: free parts and an order's held parts.
PART_REASONS = ("written_off", "written_off_for_order")
NOTE_MAX = 500


class StockWriteOffError(Exception):
    """An act the writer refuses; ``status`` is the HTTP answer."""

    def __init__(self, detail: str, status: int = 409) -> None:
        super().__init__(detail)
        self.status = status


def clean_note(note: str | None) -> str:
    """The act's reason — required, one for the whole act (owner decision 3)."""
    text = (note or "").strip()
    if not text:
        raise StockWriteOffError("A write-off needs a note", 422)
    if len(text) > NOTE_MAX:
        raise StockWriteOffError("A note is at most 500 characters", 422)
    return text


async def create(
    db: AsyncSession, *, note: str | None, actor: User | None, project: Project | None = None
) -> StockWriteOff:
    """A new act. Under an order (spec item 14) it keeps the order's code, name and external ID
    as they are now."""
    act = StockWriteOff(
        note=clean_note(note),
        project_id=project.id if project is not None else None,
        order_code=code_for("order", project.id) if project is not None else None,
        order_name=project.name if project is not None else None,
        order_external_id=project.external_id if project is not None else None,
        created_by=actor.id if actor is not None else None,
    )
    db.add(act)
    await db.flush()
    return act


async def _by_id(db: AsyncSession, model, ids) -> dict:
    ids = sorted(set(ids))
    if not ids:
        return {}
    return {row.id: row for row in (await db.execute(select(model).where(model.id.in_(ids)))).scalars()}


async def seal(db: AsyncSession, act: StockWriteOff, *, actor: User | None) -> list[StockWriteOffLine]:
    """Write the act's snapshot from its movements — once.

    Finished units first, one line per stock position in the order they moved; then parts,
    one line per part. The configuration, the names and the SKU are copied as they are now;
    the document never reads them again.
    """
    if await db.scalar(select(func.count(StockWriteOffLine.id)).where(StockWriteOffLine.write_off_id == act.id)):
        raise StockWriteOffError("This write-off already has its act")
    finished = (
        await db.execute(
            select(StockItemMovement.item_id, func.sum(StockItemMovement.delta_on_hand))
            .where(StockItemMovement.write_off_id == act.id)
            .group_by(StockItemMovement.item_id)
            .order_by(func.min(StockItemMovement.id))
        )
    ).all()
    parts = (
        await db.execute(
            select(ProductPartStockMovement.product_part_id, func.sum(ProductPartStockMovement.delta))
            .where(
                ProductPartStockMovement.write_off_id == act.id,
                ProductPartStockMovement.reason.in_(PART_REASONS),
            )
            .group_by(ProductPartStockMovement.product_part_id)
            .order_by(func.min(ProductPartStockMovement.id))
        )
    ).all()
    items = await _by_id(db, StockItem, [item_id for item_id, _ in finished])
    part_rows = await _by_id(db, ProductPart, [part_id for part_id, _ in parts])
    products = await _by_id(
        db, Product, [i.product_id for i in items.values()] + [p.product_id for p in part_rows.values()]
    )
    configurations = await configuration_refs(db, list(items.values()))
    # The SKU of what left (spec workshop-variant-skus, rule 11): a position's by its
    # configuration, a part's the product's own.
    skus = await product_skus.load(db, products.keys())

    lines: list[StockWriteOffLine] = []
    for item_id, delta in finished:
        quantity = -int(delta or 0)
        if quantity <= 0:
            continue
        product = products[items[item_id].product_id]
        lines.append(
            StockWriteOffLine(
                product_id=product.id,
                product_name=product.name,
                sku=product_skus.resolve(skus[product.id], product_skus.chosen_in(configurations[item_id][1])),
                configuration=configurations[item_id][1].model_dump(include={"choices", "changed_parts"}),
                quantity=quantity,
            )
        )
    for part_id, delta in parts:
        quantity = -int(delta or 0)
        if quantity <= 0:
            continue
        part = part_rows[part_id]
        product = products[part.product_id]
        lines.append(
            StockWriteOffLine(
                product_id=product.id,
                product_name=product.name,
                sku=product_skus.base(skus[product.id]),
                configuration={},
                part_name=part.name,
                quantity=quantity,
            )
        )
    if not lines:
        raise StockWriteOffError("A write-off that takes nothing off has no act")
    for position, line in enumerate(lines, start=1):
        line.write_off_id = act.id
        line.position = position
    db.add_all(lines)
    act.units = sum(line.quantity for line in lines)
    act.supplier = await supplier_snapshot(db)
    act.created_by_name = actor.username if actor is not None else None
    await db.flush()
    return lines


async def move_product(db: AsyncSession, source_id: int, target_id: int) -> None:
    """A product went into another one: the act lines link to that one, their text stays
    (spec workshop-product-merge)."""
    await db.execute(
        sa_update(StockWriteOffLine).where(StockWriteOffLine.product_id == source_id).values(product_id=target_id)
    )


async def detach_product(db: AsyncSession, product_id: int) -> None:
    """A deleted product leaves its act lines with their text (SQLite runs no FK actions)."""
    await db.execute(
        sa_update(StockWriteOffLine).where(StockWriteOffLine.product_id == product_id).values(product_id=None)
    )


async def detach_project(db: AsyncSession, project_id: int) -> None:
    """A deleted order leaves its acts with the snapshot of its code and name."""
    await db.execute(sa_update(StockWriteOff).where(StockWriteOff.project_id == project_id).values(project_id=None))


async def detach_user(db: AsyncSession, user_id: int) -> None:
    """A deleted user leaves the acts it wrote without a performer link; the name stays."""
    await db.execute(sa_update(StockWriteOff).where(StockWriteOff.created_by == user_id).values(created_by=None))
