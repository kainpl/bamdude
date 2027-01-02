"""Telling a person what became of their DrukArmy take (spec drukarmy-progress, §5).

One event, ``drukarmy_take``: the inbox of who took it, and the channels that opted in. The words are ours, in
the system's language, with the order's name and the numbers – never an address or a contact of a request.
What is news, and that it is told once, is decided by whoever reads the take (``drukarmy_sync``).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from backend.app.core import database
from backend.app.core.timezones import server_timezone
from backend.app.i18n import current_language, t
from backend.app.i18n.api_errors import translate_sentence
from backend.app.models.drukarmy import DrukArmyTake
from backend.app.models.project import Project
from backend.app.schemas.drukarmy import DrukArmyText
from backend.app.services.drukarmy_lists import KINDS
from backend.app.services.drukarmy_reading import in_language
from backend.app.services.notification_service import notification_service

logger = logging.getLogger(__name__)

#: What concerns its person with the order deleted as well.
_OF_NO_ORDER = ("unsent", "disconnected")


async def tell(take_id: int, what: str, **facts: Any) -> None:
    """Tell who took it, on a session of its own. Never raises: a notice is no reason to stop a reading."""
    try:
        async with database.async_session() as db:
            found = await db.execute(
                select(DrukArmyTake.user_id, DrukArmyTake.request_id, Project.id, Project.name)
                .outerjoin(Project, Project.id == DrukArmyTake.project_id)
                .where(DrukArmyTake.da_id == take_id, DrukArmyTake.user_id.is_not(None))
            )
            if (row := found.one_or_none()) is None:
                return
            user_id, request_id, project_id, order = row
            if project_id is None and what not in _OF_NO_ORDER:
                return
            headline, words = _words(what, facts)
            await notification_service.on_drukarmy_take(
                db,
                user_id=user_id,
                project_id=project_id,
                request=str(request_id),
                order=order if project_id is not None else t(current_language(), "notify_ui", "drukarmy.no_order"),
                headline=headline,
                what=words,
            )
    except Exception:
        logger.exception("DrukArmy: nobody was told of take %s: %s", take_id, what)


def here(moment: datetime) -> datetime:
    """A moment (UTC) by the farm's own clock: the day a person is told is their day."""
    return moment.replace(tzinfo=timezone.utc).astimezone(server_timezone())


def _words(what: str, facts: dict[str, Any]) -> tuple[str, str]:
    lang = current_language()

    def said(key: str, **values: Any) -> str:
        return t(lang, "notify_ui", f"drukarmy.{key}", **values)

    for name, value in facts.items():
        if isinstance(value, datetime):
            facts[name] = here(value).strftime(said("day"))
        elif isinstance(value, DrukArmyText):
            facts[name] = in_language(value, lang)
    if what in ("unsent", "sample_unsent"):
        asks, reason = facts.pop("asks", False), facts["reason"]
        waits = said(f"{what}.asks" if asks else f"{what}.waits")
        facts["reason"] = translate_sentence(reason, lang) if reason and not asks else waits
    if what == "list":
        said_of_each = [said(f"list.{kind}", number=facts[kind]) for kind in KINDS if facts.get(kind)]
        listed = ", ".join(said_of_each)
        facts = {"changes": listed[0].upper() + listed[1:]}
    if what == "rejected" and not facts["verdict"]:
        what = "rejected_plainly"
    return said(f"{what}.headline"), said(f"{what}.what", **facts)
