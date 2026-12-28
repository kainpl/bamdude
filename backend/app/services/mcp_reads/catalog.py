"""Products for reports: the catalog's identity, composition, plates and SKUs.

A product is found by its name, a SKU or its code (``PR-…``); the description is the farm's own
text, not personal data. The list is the catalogue's: a product made for one job or one plate
(``adhoc_*``) shows only on ``include_adhoc``, which is the orders screen's right, as on the
products page. Plate counts are the catalog's (``product_listing.plates_count``: a plate
of a trashed file is not one a printer could still be sent).
"""

from datetime import UTC, datetime

from pydantic import Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from backend.app.mcp_server.contracts import EmptyInput
from backend.app.models.product import Product, ProductOrigin, ProductPart, ProductSku
from backend.app.models.product_variant import ProductVariantGroup
from backend.app.services import product_listing, product_skus
from backend.app.services.entity_codes import code_for, id_from_query
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.farm_diagnostics.contracts import PositiveId
from backend.app.services.line_composition import standard_per
from backend.app.services.list_paging import like_contains
from backend.app.services.mcp_reads import common
from backend.app.services.product_composition import recipes_for_product

TOOL = "reports.products"


class ProductsInput(common.RowsPage):
    query: str = Field(default="", max_length=255)
    category_id: PositiveId | None = None
    include_adhoc: bool = False


class ProductIdInput(EmptyInput):
    product_id: PositiveId


def _category(product) -> dict | None:
    category = product.category
    return None if category is None else {"id": category.id, "name": category.name}


def _matches(word: str):
    needle = like_contains(word)
    fields = [Product.name.ilike(needle, escape="\\"), product_skus.matches(needle)]
    if (product_id := id_from_query("product", word)) is not None:
        fields.append(Product.id == product_id)
    return or_(*fields)


async def list_products(db, access, args: ProductsInput, request_id):
    started = datetime.now(UTC)
    words = args.query.split()
    if args.include_adhoc and not access.permits("orders:read"):
        raise DiagnosticError("forbidden")
    filters = {"query": " ".join(words), "category_id": args.category_id, "include_adhoc": args.include_adhoc}
    conditions = [_matches(word) for word in words]
    if not args.include_adhoc:
        conditions.append(Product.origin == ProductOrigin.CATALOG.value)
    if args.category_id is not None:
        conditions.append(Product.category_id == args.category_id)
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, TOOL, filters)
    else:
        last, upper = 0, await db.scalar(select(func.max(Product.id))) or 0
    found = list(
        await db.scalars(
            select(Product)
            .where(*conditions, Product.id > last, Product.id <= upper)
            .order_by(Product.id)
            .limit(args.limit + 1)
        )
    )
    shown = found[: args.limit]
    ids = [product.id for product in shown]
    parts = dict(
        (
            await db.execute(
                select(ProductPart.product_id, func.count(ProductPart.id))
                .where(ProductPart.product_id.in_(ids))
                .group_by(ProductPart.product_id)
            )
        ).all()
    )
    plates = await product_listing.plates_count(db, ids)
    skus = await product_skus.load(db, ids)
    rows = [
        {
            "id": product.id,
            "code": code_for("product", product.id),
            "name": product.name,
            "category": _category(product),
            "origin": product.origin,
            "status": product.status,
            "is_active": product.is_active,
            "version": product.version,
            "sku": product_skus.base(skus.get(product.id, [])),
            "parts_count": parts.get(product.id, 0),
            "plates_count": plates.get(product.id, 0),
            "skus_count": len(skus.get(product.id, [])),
        }
        for product in shown
    ]
    count = common.fit(rows)
    page = rows[:count]
    cursor = paging.encode(access, TOOL, filters, last=page[-1]["id"], upper=upper) if len(found) > count else None
    return common.result(request_id, started, {"products": page}, cursor=cursor)


async def get_product(db, access, args: ProductIdInput, request_id):
    started = datetime.now(UTC)
    product = await db.scalar(
        select(Product)
        .where(Product.id == args.product_id)
        .options(
            selectinload(Product.parts),
            selectinload(Product.plates),
            selectinload(Product.variant_groups).selectinload(ProductVariantGroup.options),
            selectinload(Product.skus).selectinload(ProductSku.choices),
        )
    )
    if product is None:
        raise DiagnosticError("not_found")
    # The plates the product page lists (``GET /products/{id}/plates``): a trashed file's are not.
    recipes = await recipes_for_product(db, product)
    rows = await product_skus.load(db, [product.id])
    data = {
        "id": product.id,
        "code": code_for("product", product.id),
        "name": product.name,
        "description": product.description,
        "category": _category(product),
        "origin": product.origin,
        "status": product.status,
        "is_active": product.is_active,
        "version": product.version,
        "designer": product.designer,
        "sku": product_skus.base(rows.get(product.id, [])),
        "parts": [
            {
                "id": part.id,
                "name": part.name,
                "kind": part.kind,
                "qty_per_unit": standard_per(part),
                "own_counts": [
                    {"option_id": option_id, "qty": qty} for option_id, qty in sorted(part.own_counts.items())
                ],
                "extra_percent": part.extra_percent,
                "unit_price": part.unit_price,
                "ignored": part.ignored,
            }
            for part in sorted(product.parts, key=lambda part: (part.sort_order, part.id))
        ],
        "plates": [
            {
                "library_file_id": plate.library_file_id,
                "plate_index": plate.plate_index,
                "file": library_file.filename,
                "sliced": recipe.sliced,
                "parts": [
                    {"part_id": part_id, "count": count} for part_id, count in sorted(recipe.yield_by_part.items())
                ],
                "print_time_seconds": recipe.print_time_seconds,
                "filament_grams": recipe.filament_used_grams,
                "materials": sorted(recipe.materials),
            }
            for plate, library_file, recipe in sorted(
                recipes, key=lambda item: (item[0].library_file_id, item[0].plate_index)
            )
        ],
        "variants": [
            {
                "id": group.id,
                "name": group.name,
                "options": [
                    {"id": option.id, "name": option.name}
                    for option in sorted(group.options, key=lambda option: (option.position, option.id))
                ],
            }
            for group in sorted(product.variant_groups, key=lambda group: (group.position, group.id))
        ],
        "skus": [
            {"id": sku.id, "sku": sku.sku, "option_ids": sorted(choice.option_id for choice in sku.choices)}
            for sku in sorted(product.skus, key=lambda sku: sku.id)
        ],
    }
    return common.result(request_id, started, {"product": data})
