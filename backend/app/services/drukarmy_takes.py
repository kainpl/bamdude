"""Taking a DrukArmy request: the intent, the take, the order made of it (spec drukarmy-orders, §1).

The one writer of ``drukarmy_takes``.
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyTake


async def detach_project(db: AsyncSession, project_id: int) -> None:
    """An order about to go leaves its take: at DrukArmy it is still taken."""
    await db.execute(
        update(DrukArmyTake).where(DrukArmyTake.project_id == project_id).values(project_id=None, line_id=None)
    )


async def detach_line(db: AsyncSession, line_id: int) -> None:
    await db.execute(update(DrukArmyTake).where(DrukArmyTake.line_id == line_id).values(line_id=None))
