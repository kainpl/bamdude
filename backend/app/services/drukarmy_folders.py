"""Where DrukArmy's files lie: a person's setting and the folders of the products (spec drukarmy-orders, §2).

The one writer of ``drukarmy_settings`` and ``drukarmy_folders``.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import delete, or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import DrukArmyFolder, DrukArmySettings


async def detach_folders(db: AsyncSession, folder_ids: Iterable[int]) -> None:
    """Folders about to go: the next file makes its place anew, and whoever had picked one of
    them is back to their own folder – never in the farm's shared one without a word."""
    ids = sorted(set(folder_ids))
    if not ids:
        return
    await db.execute(
        delete(DrukArmyFolder).where(or_(DrukArmyFolder.folder_id.in_(ids), DrukArmyFolder.root_folder_id.in_(ids)))
    )
    await db.execute(
        update(DrukArmySettings).where(DrukArmySettings.folder_id.in_(ids)).values(folder_kind="own", folder_id=None)
    )
