"""Read-side helpers shared by every route that shows the stock ledger.

Two routes render a ledger row — the product page's shelf and the farm-wide
Stock tab — and they must render it the SAME way: the order a reservation
belongs to is resolved here, once per page, and the note stays the token the
writer wrote (the frontend translates it). Nothing here writes: the ledger's
single writer is ``services/part_stock.py``.
"""

from collections.abc import Iterable, Mapping, Sequence
from typing import Literal

from sqlalchemy import Row, exists, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.finished_stock import StockItem, StockItemMovement
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.schemas.product import KitsByOptionOut, OwnCountOut, ProductPartVariantOut, StockMovementOut
from backend.app.schemas.stock_batches import PickablePage, PickableProduct, PickableRow
from backend.app.services import part_stock, product_skus
from backend.app.services.entity_codes import id_from_query
from backend.app.services.finished_stock_views import configuration_refs
from backend.app.services.line_composition import composition
from backend.app.services.list_paging import like_contains, page_meta


async def kits_by_option(
    db: AsyncSession, products: Sequence[Product], balances: Mapping[int, Mapping[int, int]]
) -> dict[int, list[KitsByOptionOut]]:
    """``product_id → the kits of each option`` (WS-13 E1 ST4 / ST5, Q12): for every
    option of every group, the kits the free shelf makes with THAT option and every other
    group at its standard — ``line_composition.composition`` + ``part_stock.kits_of``,
    the same arithmetic as the row's own ``kits_available``. One statement for all the
    products given (``parts`` loaded); a product without groups gets ``[]``. The stock
    page asks it for its page's rows only, the product page for its one product."""
    out: dict[int, list[KitsByOptionOut]] = {p.id: [] for p in products}
    if not out:
        return out
    rows = (
        await db.execute(
            select(
                ProductVariantGroup.product_id,
                ProductVariantGroup.id,
                ProductVariantGroup.name,
                ProductVariantGroup.default_option_id,
                ProductVariantOption.id,
                ProductVariantOption.name,
            )
            .join(ProductVariantOption, ProductVariantOption.group_id == ProductVariantGroup.id)
            .where(ProductVariantGroup.product_id.in_(list(out)))
            .order_by(
                ProductVariantGroup.product_id,
                ProductVariantGroup.position,
                ProductVariantGroup.id,
                ProductVariantOption.position,
                ProductVariantOption.id,
            )
        )
    ).all()
    standard: dict[int, dict[int, int]] = {}
    for product_id, group_id, _gname, default_id, _oid, _oname in rows:
        if default_id is not None:
            standard.setdefault(product_id, {})[group_id] = default_id
    by_id = {p.id: p for p in products}
    for product_id, group_id, group_name, default_id, option_id, option_name in rows:
        others = {oid for gid, oid in standard.get(product_id, {}).items() if gid != group_id}
        kit = composition(list(by_id[product_id].parts), "product", others | {option_id}, {})
        out[product_id].append(
            KitsByOptionOut(
                group_id=group_id,
                group_name=group_name,
                option_id=option_id,
                option_name=option_name,
                is_default=option_id == default_id,
                kits=part_stock.kits_of(balances.get(product_id, {}), kit),
            )
        )
    return out


async def _options_in_order(db: AsyncSession, option_ids: set[int]) -> Sequence[Row]:
    """``(option id, group id, group name, option name)`` of the options asked for: the groups
    in their position order, the values in their group's."""
    if not option_ids:
        return []
    return (
        await db.execute(
            select(ProductVariantOption.id, ProductVariantGroup.id, ProductVariantGroup.name, ProductVariantOption.name)
            .join(ProductVariantGroup, ProductVariantGroup.id == ProductVariantOption.group_id)
            .where(ProductVariantOption.id.in_(option_ids))
            .order_by(
                ProductVariantGroup.position,
                ProductVariantGroup.id,
                ProductVariantOption.position,
                ProductVariantOption.id,
            )
        )
    ).all()


async def own_count_labels(db: AsyncSession, parts: Iterable[ProductPart]) -> dict[int, list[OwnCountOut]]:
    """``part_id → [{option, qty}]`` for the parts that have their own count beside an option
    (spec drukarmy-orders, §3), in the group's order — one statement. A part without one is
    absent (the caller's ``[]``)."""
    own = {part.id: counts for part in parts if (counts := part.own_counts)}
    rows = await _options_in_order(db, {option_id for counts in own.values() for option_id in counts})
    return {
        part_id: [OwnCountOut(option=name, qty=counts[oid]) for oid, _gid, _group, name in rows if oid in counts]
        for part_id, counts in own.items()
    }


async def binding_labels(db: AsyncSession, parts: Iterable[ProductPart]) -> dict[int, list[ProductPartVariantOut]]:
    """``part_id → [{group, options}]`` for the parts a page shows — one statement.

    A part bound across several groups names each group once, with the values it takes
    there (spec product-part-variant-combinations): groups in their position order, the
    values in their group's. A part with no binding is absent (the caller's ``[]``). The
    parts' ``option_links`` must be loaded (any query of ``ProductPart`` loads them)."""
    bound = {part.id: {link.option_id for link in part.option_links} for part in parts}
    rows = await _options_in_order(db, set().union(*bound.values()))
    out: dict[int, list[ProductPartVariantOut]] = {}
    for part_id, options in bound.items():
        names: dict[tuple[int, str], list[str]] = {}  # insertion order = the groups' order
        for option_id, group_id, group_name, option_name in rows:
            if option_id in options:
                names.setdefault((group_id, group_name), []).append(option_name)
        if names:
            out[part_id] = [
                ProductPartVariantOut(group=group, options=values) for (_gid, group), values in names.items()
            ]
    return out


async def orders_of_lines(db: AsyncSession, line_ids: set[int]) -> dict[int, tuple[int, str]]:
    """``line_id → (order id, order name)`` for a whole page of movements, in ONE join.

    A reservation names an order LINE and nothing else — the ledger has no
    order column, because a line already has one and two would be able to
    disagree. The page still has to show the order the operator recognises, so
    the hop is made here, once for every line on the page rather than once per
    movement.

    A line id that resolves to nothing is simply absent: the caller reads
    ``.get(...)`` and sends ``None``. That is a deleted line whose rows
    ``part_stock.detach_line`` has not reached (PostgreSQL's ``SET NULL`` and
    SQLite's silence differ here), and a movement with no order left is still a
    movement that happened.
    """
    if not line_ids:
        return {}
    rows = await db.execute(
        select(ProjectLine.id, Project.id, Project.name)
        .join(Project, Project.id == ProjectLine.project_id)
        .where(ProjectLine.id.in_(line_ids))
    )
    return {line_id: (order_id, name) for line_id, order_id, name in rows.all()}


def movement_out(
    row: ProductPartStockMovement, names: dict[int, str], orders: dict[int, tuple[int, str]]
) -> StockMovementOut:
    """One ledger row on the wire, with its part named and its order resolved.

    Both maps are the caller's — built once for a whole page — so this stays a
    pure formatter with no query hidden in it.
    """
    order = orders.get(row.project_line_id) if row.project_line_id is not None else None
    return StockMovementOut(
        id=row.id,
        part_id=row.product_part_id,
        part_name=names[row.product_part_id],
        delta=row.delta,
        reason=row.reason,
        project_line_id=row.project_line_id,
        order_id=order[0] if order else None,
        order_name=order[1] if order else None,
        archive_id=row.archive_id,
        note=row.note,
        created_by=row.created_by,
        created_at=row.created_at,
    )


# ---------- the dialogs' picker (spec workshop-write-offs-and-manual-issue, item 23) ----------


def _held_by_lines():
    """``item_id → Σ delta_reserved`` of order lines — what the column holds for orders."""
    return (
        select(StockItemMovement.item_id, func.sum(StockItemMovement.delta_reserved).label("held"))
        .where(StockItemMovement.project_line_id.is_not(None))
        .group_by(StockItemMovement.item_id)
        .subquery()
    )


def _pickable_item_clause(held, *, issue: bool):
    """A position with free units — and, for an issue, one with a reserve held without an order."""
    free = (StockItem.on_hand - StockItem.reserved) > 0
    if not issue:
        return free
    return or_(free, (StockItem.reserved - func.coalesce(held.c.held, 0)) > 0)


async def pickable(
    db: AsyncSession, *, purpose: Literal["write_off", "issue"], q: str | None, page: int, per_page: int
) -> PickablePage:
    """Products with something to write off or issue, a page of them, each with all its rows:
    positions with free units (for an issue also those holding a reserve without an order) and
    counted parts with a balance. Paged by product, name then id, so a product's rows are never
    split; a fixed number of statements for a page of any size."""
    issue = purpose == "issue"
    held = _held_by_lines()
    with_items = (
        select(StockItem.product_id.label("product_id"))
        .outerjoin(held, held.c.item_id == StockItem.id)
        .where(_pickable_item_clause(held, issue=issue))
    )
    with_parts = (
        select(ProductPart.product_id.label("product_id"))
        .join(ProductPartStockMovement, ProductPartStockMovement.product_part_id == ProductPart.id)
        .where(part_stock.counted_part_clause())
        .group_by(ProductPart.id, ProductPart.product_id)
        .having(func.sum(ProductPartStockMovement.delta) > 0)
    )
    candidates = union(with_items, with_parts).subquery()
    query = select(Product).where(Product.id.in_(select(candidates.c.product_id)))
    if q and q.strip():
        needle = like_contains(q.strip())
        matches = [
            Product.name.ilike(needle, escape="\\"),
            product_skus.matches(needle),
            exists(
                select(ProductPart.id).where(
                    ProductPart.product_id == Product.id,
                    part_stock.counted_part_clause(),
                    ProductPart.name.ilike(needle, escape="\\"),
                )
            ),
        ]
        item_id = id_from_query("stock_item", q.strip(), require_prefix=True)
        if item_id is not None:
            matches.append(Product.id.in_(select(StockItem.product_id).where(StockItem.id == item_id)))
        query = query.where(or_(*matches))
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    products = (
        (
            await db.execute(
                query.order_by(func.lower(Product.name), Product.id).limit(per_page).offset((page - 1) * per_page)
            )
        )
        .scalars()
        .all()
    )
    product_ids = [product.id for product in products]
    rows: dict[int, list[PickableRow]] = {product_id: [] for product_id in product_ids}
    if product_ids:
        found = (
            await db.execute(
                select(StockItem, func.coalesce(held.c.held, 0))
                .outerjoin(held, held.c.item_id == StockItem.id)
                .where(StockItem.product_id.in_(product_ids), _pickable_item_clause(held, issue=issue))
                .order_by(StockItem.id)
            )
        ).all()
        refs = await configuration_refs(db, [item for item, _held in found], on_the_shelf=True)
        skus = await product_skus.load(db, product_ids)
        for item, by_lines in found:
            code, configuration = refs[item.id]
            rows[item.product_id].append(
                PickableRow(
                    kind="item",
                    id=item.id,
                    label=code,
                    configuration=configuration,
                    sku=product_skus.resolve(skus[item.product_id], product_skus.chosen_in(configuration)),
                    free=max(item.on_hand - item.reserved, 0),
                    manual_reserved=max(item.reserved - int(by_lines or 0), 0) if issue else 0,
                )
            )
        balances = await part_stock.balances_for_products(db, product_ids)
        positive = {pid: n for shelf in balances.values() for pid, n in shelf.items() if n > 0}
        if positive:
            for part in (
                await db.execute(select(ProductPart).where(ProductPart.id.in_(positive)).order_by(ProductPart.id))
            ).scalars():
                rows[part.product_id].append(
                    PickableRow(
                        kind="part",
                        id=part.id,
                        label=part.name,
                        sku=product_skus.base(skus[part.product_id]),
                        free=positive[part.id],
                    )
                )
    return PickablePage(
        items=[PickableProduct(product_id=p.id, product_name=p.name, sku=p.sku, rows=rows[p.id]) for p in products],
        meta=page_meta(total, page, per_page, False),
    )
