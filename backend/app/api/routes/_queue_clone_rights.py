"""Who may copy queue work: one rule for the printer queues' Clone and the AutoQueue's (G02 N11)."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._workshop_rights import ensure_may_file_future
from backend.app.core.auth import RequestCredentials, require_permission
from backend.app.core.permissions import Permission
from backend.app.models.user import User

_QUEUE_READ_ALL = require_permission(Permission.QUEUE_READ_ALL)


async def ensure_may_clone(
    db: AsyncSession,
    creds: RequestCredentials,
    user: User | None,
    rows: list,
    keep_order: bool,
) -> None:
    """A clone is new work made from someone's rows (WS-13 E13 Q-02): the rows must be the
    caller's own or readable with ``queue:read_all`` (404 otherwise — like a missing id), and an
    inherited order asks the Workshop's filing right and an open order. ``keep_order=false`` is
    the explicit choice to clone without it."""
    if not await creds.allows(_QUEUE_READ_ALL) and any(user is None or row.created_by_id != user.id for row in rows):
        raise HTTPException(404, not_found(rows))
    links = {(row.project_id, row.project_line_id) for row in rows} - {(None, None)}
    if keep_order and links:
        from backend.app.services.order_filing import resolve_link

        await ensure_may_file_future(creds)
        for project_id, project_line_id in sorted(links, key=str):
            await resolve_link(db, project_id, project_line_id)


def not_found(rows: list) -> str:
    """The 404's sentence for the rows' kind: an AutoQueue job or a printer-queue job."""
    from backend.app.models.auto_queue import AutoQueueItem

    return "Auto-queue item not found" if rows and isinstance(rows[0], AutoQueueItem) else "Queue item not found"
