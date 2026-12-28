"""What a full restore turned off is told once, on the first start of the restored database.

The restore leaves a private marker in the copy that replaces the database; the first start tells every
active administrator in the inbox, in the one transaction that consumes the marker. A failure leaves the
marker for the next start, a start after it finds nothing to do, and another restore writes a marker of
its own.
"""

import asyncio
import json
import logging
import sqlite3
import time
from uuid import uuid4

from sqlalchemy import delete, select, update

logger = logging.getLogger(__name__)

TEMPLATE_WAIT_SECONDS = 120.0


def leave(conn: sqlite3.Connection, marker: str) -> str:
    """In the prepared copy, in its writer's transaction: this restore is still to be told of. Its id."""
    operation = uuid4().hex
    conn.execute("DELETE FROM settings WHERE key = ?", (marker,))
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)",
        (marker, json.dumps({"operation": operation}, separators=(",", ":"))),
    )
    return operation


async def deliver(
    marker: str, event: str, *, url: str, session_factory=None, wait: float = TEMPLATE_WAIT_SECONDS
) -> bool:
    """First start of a restored database: the inbox notice and the marker's end, in one transaction.

    Returns whether a notice was delivered. Every active administrator gets it, whatever their
    subscriptions; no network provider is involved.
    """
    from backend.app.models.settings import Settings
    from backend.app.services.notification_inbox import dispatch_staged, stage_admin_event
    from backend.app.services.notification_service import InternalTemplateNotReady, render_internal_event

    if session_factory is None:
        from backend.app.core.database import async_session as session_factory

    async with session_factory() as db:
        if await db.scalar(select(Settings.value).where(Settings.key == marker)) is None:
            return False

    # The shipped template reaches the database with the startup locale reconcile.
    deadline = time.monotonic() + wait
    while True:
        async with session_factory() as db:
            try:
                await render_internal_event(db, event, {})
                break
            except InternalTemplateNotReady:
                pass
        if time.monotonic() >= deadline:
            logger.warning("Restore notice %s postponed: the notification template is not ready", event)
            return False
        await asyncio.sleep(0.5)

    async with session_factory() as db:
        if db.get_bind().dialect.name == "sqlite":
            # Take SQLite's write reservation before reading the marker, as the other episodes do.
            await db.execute(update(Settings).where(Settings.key == marker).values(value=Settings.value))
        raw = await db.scalar(select(Settings.value).where(Settings.key == marker).with_for_update())
        if raw is None:
            return False
        try:
            operation = str(json.loads(raw)["operation"])
        except (ValueError, KeyError, TypeError):
            operation = "unknown"
        title, message = await render_internal_event(db, event, {})
        batch = await stage_admin_event(
            db,
            event_type=event,
            episode_id=operation,
            title=title,
            message=message,
            extra_data={"url": url},
            mandatory=True,
        )
        await db.execute(delete(Settings).where(Settings.key == marker))
        await db.commit()
    await dispatch_staged(batch)
    return True
