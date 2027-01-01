"""What the administrators are told of the access from afar: in the inbox only, each thing once."""

import logging
from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.i18n import current_language, t
from backend.app.services import notification_inbox
from backend.app.services.remote_access.rules import Term

logger = logging.getLogger(__name__)

WIDENED = "remote_access_widened"
ENDING = "remote_access_ending"
UNREACHABLE = "remote_access_unreachable"
STOPPED = "remote_access_stopped"

URL = "/settings?tab=network"

_DAY = 86400.0
# How long before the end, nearest first.
_BEFORE = ((3600.0, "hour"), (_DAY, "day"), (7 * _DAY, "week"))


def ending(seconds_left: float | None, term: Term | None) -> str | None:
    """Which notice of the end is due: its name, the same for as long as it is the one due.

    None for a package no longer than that notice is early: one of a week does not begin with «a week left».
    """
    if term is None or term.until is None or not seconds_left:
        return None
    for before, name in _BEFORE:
        if seconds_left <= before:
            long = term.since is None or (term.until - term.since).total_seconds() > before
            return f"{term.until.isoformat(timespec='seconds')}/{name}" if long else None
    return None


def groups_of(keys: Sequence[str]) -> str:
    return ", ".join(t(current_language(), "notify_ui", f"remote_access.groups.{key}") for key in keys)


def problem(reason: str) -> str:
    return t(current_language(), "notify_ui", f"remote_access.problem.{reason}")


def farm_time(moment: datetime) -> str:
    """A moment of UTC on the farm's clock."""
    return moment.replace(tzinfo=timezone.utc).astimezone().strftime("%d.%m.%Y %H:%M")


async def stage(db: AsyncSession, event: str, episode: str, *, mandatory: bool = False, **values: str):
    """In the caller's transaction. ``mandatory`` reaches every administrator, whatever they subscribed to."""
    from backend.app.services.notification_service import render_internal_event

    title, message = await render_internal_event(db, event, values)
    return await notification_inbox.stage_admin_event(
        db,
        event_type=event,
        episode_id=episode,
        title=title,
        message=message,
        extra_data={"url": URL},
        mandatory=mandatory,
    )
