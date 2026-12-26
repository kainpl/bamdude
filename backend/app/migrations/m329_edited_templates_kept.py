"""A notification template a person edited since the last start is marked as theirs (#164).

Saving a template never cleared ``is_default``, so the locale sync of every start wrote the shipped text over it.
The route now clears it, but the update that brings the route is itself such a start: whatever was edited since the
last one would be lost to the sync that follows this migration.

The sync rewrites every default row in one go, so the moment of the last start is the ``updated_at`` most of them
share, and a default row changed after it was changed by a person. Three things are left alone: a row with a shipped
text (a reset), a row made after that moment (another migration of the same update adds new events that way), and a
text that differs from today's shipped one but was not touched since the start (an older version's own).

Repeat-safe: the route marks its own edits, and after a sync no default row is newer than the rest.
"""

import json
import logging
import statistics
from datetime import timedelta
from pathlib import Path

from sqlalchemy import Boolean, DateTime, Integer, Text, column, select, table, update

logger = logging.getLogger(__name__)

version = 329
name = "edited_templates_kept"

# One sync takes well under this; SQLite stamps each of its rows with its own second.
_SYNC_TAKES = timedelta(seconds=30)

_templates = table(
    "notification_templates",
    column("id", Integer),
    column("event_type", Text),
    column("title_template", Text),
    column("body_template", Text),
    column("is_default", Boolean),
    column("created_at", DateTime),
    column("updated_at", DateTime),
)


def _shipped_texts() -> set[tuple[str, str, str]]:
    from backend.app.models.notification_template import DEFAULT_TEMPLATES

    texts = {(t["event_type"], t["title_template"], t["body_template"]) for t in DEFAULT_TEMPLATES}
    for lang in ("en", "uk"):
        path = Path(__file__).parent.parent / "data" / f"notification_templates_{lang}.json"
        for event_type, data in json.loads(path.read_text(encoding="utf-8")).items():
            texts.add((event_type, data["title_template"], data["body_template"]))
    return texts


async def upgrade(conn):
    """No DDL."""


async def seed(session_factory):
    async with session_factory() as db:
        rows = (await db.execute(select(_templates).where(_templates.c.is_default.is_(True)))).all()
        rows = [row for row in rows if row.created_at is not None and row.updated_at is not None]
        if not rows:
            return
        synced = statistics.median_low(row.updated_at for row in rows) + _SYNC_TAKES
        shipped = _shipped_texts()
        edited = [
            row
            for row in rows
            if row.updated_at > synced
            and row.created_at <= synced
            and (row.event_type, row.title_template, row.body_template) not in shipped
        ]
        if not edited:
            return
        await db.execute(
            update(_templates).where(_templates.c.id.in_([row.id for row in edited])).values(is_default=False)
        )
        await db.commit()
        logger.info("m329: kept the edited notification templates: %s", ", ".join(sorted(r.event_type for r in edited)))
