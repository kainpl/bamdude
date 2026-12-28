"""The files of a taken request: downloaded in the background into the person's folder (spec drukarmy-orders, §4).

The one writer of ``drukarmy_file_copies``.
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyFileCopy


async def detach_library_file(db: AsyncSession, file_id: int) -> None:
    """The library's file is gone for good (a file in the trash may still come back): the order says
    so and offers to load it again."""
    await db.execute(
        update(DrukArmyFileCopy)
        .where(DrukArmyFileCopy.library_file_id == file_id)
        .values(library_file_id=None, state="failed", error="deleted")
    )
