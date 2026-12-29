"""How many of its purchased parts an order has acquired (``project_procurement``) – the moves that are no
person's.

A person writes the number on the order's page (``PATCH /projects/{id}/procurement/{part}``); a part that is
deleted takes its rows with it.
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.project_line import ProjectProcurement


async def repoint(db: AsyncSession, parts: Mapping[int, int]) -> None:
    """Parts that became others take what the orders acquired of them along: an order that has both the two
    numbers for one part now has their sum (spec workshop-product-merge)."""
    moved = {theirs: ours for theirs, ours in parts.items() if theirs != ours}
    if not moved:
        return
    found = select(ProjectProcurement).where(ProjectProcurement.product_part_id.in_([*moved, *moved.values()]))
    rows = {(row.project_id, row.product_part_id): row for row in await db.scalars(found)}
    for (project_id, part_id), row in rows.items():
        if part_id not in moved:
            continue
        if (there := rows.get((project_id, moved[part_id]))) is None:
            row.product_part_id = moved[part_id]
        else:
            there.quantity_acquired += row.quantity_acquired
            await db.delete(row)
    await db.flush()
