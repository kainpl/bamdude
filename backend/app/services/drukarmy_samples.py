"""The one writer of ``drukarmy_samples``: a test print for the take's curator (spec drukarmy-quality)."""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmySample


async def forget_project(db: AsyncSession, project_id: int) -> None:
    """The order is about to go, and its test prints with it: nobody has to be told of a parcel here, and what
    was not sent is not. After its photos, in the deleting transaction."""
    await db.execute(delete(DrukArmySample).where(DrukArmySample.project_id == project_id))
