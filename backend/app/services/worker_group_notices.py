"""Inbox notices of the worker group (worker group spec §5).

Two states wait for a person: a member whose old processes could not be proven gone after the broker was lost
(``worker_services_blocked``), and a broker that refused to start because an earlier copy may still hold its store
(``worker_broker_recovery_required``). Each is told to every active administrator in the inbox, whatever their
subscriptions -- no Telegram, e-mail or push -- once per state, member and process run: the episode is the run's id,
so the inbox dedupe keeps a second notice of the same run out, and a new run tells again.
"""

from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

TEMPLATE_WAIT_SECONDS = 120.0


async def deliver(
    event: str,
    member: str,
    reason_code: str,
    *,
    run_id: str,
    session_factory=None,
    wait: float = TEMPLATE_WAIT_SECONDS,
) -> bool:
    """The notice, in one transaction; True when it was staged and committed. Never raises: a notice that could
    not be written is a WARNING, and the supervision goes on without it."""
    try:
        return await _deliver(event, member, reason_code, run_id=run_id, session_factory=session_factory, wait=wait)
    except asyncio.CancelledError:
        raise
    except IntegrityError as exc:
        if "uq_user_notifications_dedupe_key" not in str(exc):
            logger.warning("Worker group notice %s for %s not written: %s", event, member, type(exc).__name__)
            return False
        logger.warning("Worker group notice %s for %s was already written by another writer", event, member)
        return False
    except Exception as exc:
        logger.warning("Worker group notice %s for %s not written: %s", event, member, type(exc).__name__)
        return False


async def _deliver(event, member, reason_code, *, run_id, session_factory, wait) -> bool:
    from backend.app.models.user import User
    from backend.app.services import notification_inbox, notification_service

    if session_factory is None:
        from backend.app.core.database import async_session as session_factory

    variables = {"service": member}
    # The shipped template reaches the database with the startup locale reconcile.
    deadline = time.monotonic() + wait
    while True:
        async with session_factory() as db:
            try:
                await notification_service.render_internal_event(db, event, variables)
                break
            except notification_service.InternalTemplateNotReady:
                pass
        if time.monotonic() >= deadline:
            logger.warning(
                "Worker group notice %s for %s postponed: the notification template is not ready", event, member
            )
            return False
        await asyncio.sleep(0.5)

    extra = {"url": "/system", "reason_code": reason_code}
    if event == "worker_services_blocked":
        extra["blocked_by"] = member
    async with session_factory() as db:
        if db.get_bind().dialect.name == "sqlite":
            # SQLite's write reservation first, as the other admin episodes take it
            await db.execute(update(User).where(User.id == -1).values(id=User.id))
        title, message = await notification_service.render_internal_event(db, event, variables)
        batch = await notification_inbox.stage_admin_event(
            db,
            event_type=event,
            episode_id=f"{run_id}:{event}:{member}",
            title=title,
            message=message,
            extra_data=extra,
            mandatory=True,
        )
        await db.commit()
    await notification_inbox.dispatch_staged(batch)
    logger.info("Worker group notice %s for %s written (%s)", event, member, reason_code)
    return True
