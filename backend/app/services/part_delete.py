"""A catalog part about to go, with everything that is only its own (``DELETE /products/{id}/parts/{id}``, and the
part that stood for a ready 3MF of DrukArmy's until its parts were known).

The caller holds the product's gate and the part's footprint (``product_gate.lock_part_edit``) and has asked whether
it may go: ``line_config.ensure_no_extra_snapshot``, and for a person the rights of what goes with it.
"""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.product import ProductPart
from backend.app.models.project_line import ProjectProcurement
from backend.app.services import drukarmy_catalog, line_config, part_images, part_stock


async def delete_part(db: AsyncSession, part: ProductPart) -> None:
    """``LineConfigError`` – a line or a stock position cannot do without it. Never commits."""
    # ``project_procurement.product_part_id`` is ON DELETE CASCADE, which
    # PostgreSQL honours and SQLite does not — this codebase never sets
    # ``PRAGMA foreign_keys = ON``. Left behind, the row counts acquisitions
    # towards a part nothing can name any more.
    await db.execute(delete(ProjectProcurement).where(ProjectProcurement.product_part_id == part.id))
    # Same story for the stock ledger, whose FK is the same kind of cascade —
    # and ``part_stock`` is its only writer, so the deletion goes through it.
    await part_stock.delete_for_part(db, part.id)
    # Lines and stock positions that changed this part's count lose that row
    # (spec workshop-product-variants; workshop-finished-goods, rule 14).
    await line_config.forget_part(db, part.id)
    await drukarmy_catalog.detach_part(db, part.id)
    part_images.forget_part(db, part)  # its photo goes after the commit (spec part-thumbnails §10.3)
    await db.delete(part)
