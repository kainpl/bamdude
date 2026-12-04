"""Give a test product a SKU (spec workshop-variant-skus).

A product's SKU is a ``ProductSku`` row since m282 — the empty set is the product's own,
a set of options a combination's. Tests set them up here, straight into the table;
the app writes them only through ``services/product_skus.py``.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.product import Product, ProductSku, ProductSkuOption, sku_key
from backend.app.models.product_variant import ProductVariantOption


async def give_sku(db: AsyncSession, product: Product, sku: str, option_ids: Iterable[int] = ()) -> ProductSku:
    if product.id is None:
        await db.flush()
    ids = sorted(set(option_ids))
    groups = dict(
        (
            await db.execute(
                select(ProductVariantOption.id, ProductVariantOption.group_id).where(ProductVariantOption.id.in_(ids))
            )
        ).all()
    )
    row = ProductSku(
        product_id=product.id,
        sku=sku,
        sku_key=sku_key(sku),
        set_key=",".join(str(i) for i in ids),
        options=[ProductSkuOption(option_id=i, group_id=groups[i]) for i in ids],
    )
    db.add(row)
    await db.flush()
    await db.refresh(product, ["sku"])
    return row
