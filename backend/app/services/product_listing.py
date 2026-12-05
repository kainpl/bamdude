"""Figures the product list shows, shared by the catalog screen and the MCP reports."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.library import LibraryFile
from backend.app.models.product import ProductPlate


async def plates_count(db: AsyncSession, product_ids: list[int]) -> dict[int, int]:
    """Plates per product, counting only those a printer could still be sent.

    ⚠️ NOT ``len(product.plates)``. A trashed file is restorable, so its
    ``product_plates`` rows stay — and ``recipes_for_product`` (which is what
    ``GET /plates`` lists and what the plan engine offers) drops them. Counting
    the links instead made the card promise plates the plate list did not show.
    One grouped query, so the list endpoint pays for it once.
    """
    if not product_ids:
        return {}
    rows = await db.execute(
        select(ProductPlate.product_id, func.count(ProductPlate.id))
        .join(LibraryFile, LibraryFile.id == ProductPlate.library_file_id)
        .where(ProductPlate.product_id.in_(product_ids), LibraryFile.deleted_at.is_(None))
        .group_by(ProductPlate.product_id)
    )
    return dict(rows.all())
