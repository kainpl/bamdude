"""The switch of «Extended maintenance»: its routers answer 404 while the farm keeps no journal."""

from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import get_db
from backend.app.services import downtime_records


async def require_extended_maintenance(db: AsyncSession = Depends(get_db)) -> None:
    """A router dependency: off, every route of the module is absent (404 ``extended_maintenance_off``)."""
    if not await downtime_records.is_enabled(db):
        raise HTTPException(
            status_code=404,
            detail={"error": "extended_maintenance_off", "message": "Extended maintenance is switched off"},
        )
