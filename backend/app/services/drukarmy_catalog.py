"""DrukArmy's product as a product of the Workshop (spec drukarmy-orders, §3).

The one writer of ``drukarmy_products``, ``drukarmy_variants`` and ``drukarmy_files``. The links to
the Workshop go by number, and SQLite may hand a number out again: whatever deletes a product, a
part, an option or a group clears them here first.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyVariant
from backend.app.models.product import ProductPart
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption


async def detach_product(db: AsyncSession, product_id: int) -> None:
    """A product about to go, with its parts, groups and options: taken again, it is made anew."""
    parts = select(ProductPart.id).where(ProductPart.product_id == product_id)
    options = (
        select(ProductVariantOption.id)
        .join(ProductVariantGroup, ProductVariantGroup.id == ProductVariantOption.group_id)
        .where(ProductVariantGroup.product_id == product_id)
    )
    await db.execute(update(DrukArmyProductFile).where(DrukArmyProductFile.part_id.in_(parts)).values(part_id=None))
    await db.execute(update(DrukArmyVariant).where(DrukArmyVariant.option_id.in_(options)).values(option_id=None))
    await db.execute(
        update(DrukArmyProduct).where(DrukArmyProduct.product_id == product_id).values(product_id=None, group_id=None)
    )


async def detach_part(db: AsyncSession, part_id: int) -> None:
    await db.execute(update(DrukArmyProductFile).where(DrukArmyProductFile.part_id == part_id).values(part_id=None))


async def repoint_part(db: AsyncSession, from_id: int, to_id: int) -> None:
    """The person says the two parts are one: the files of the merged one are the target's."""
    await db.execute(update(DrukArmyProductFile).where(DrukArmyProductFile.part_id == from_id).values(part_id=to_id))


async def detach_options(db: AsyncSession, option_ids: Iterable[int]) -> None:
    ids = sorted(set(option_ids))
    if ids:
        await db.execute(update(DrukArmyVariant).where(DrukArmyVariant.option_id.in_(ids)).values(option_id=None))


async def detach_group(db: AsyncSession, group_id: int) -> None:
    """A group about to go; its options go with it."""
    options = await db.scalars(select(ProductVariantOption.id).where(ProductVariantOption.group_id == group_id))
    await detach_options(db, options)
    await db.execute(update(DrukArmyProduct).where(DrukArmyProduct.group_id == group_id).values(group_id=None))
