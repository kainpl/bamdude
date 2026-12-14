"""«Loaded filament first» (upstream #3587, G02 N12).

- ``print_queue.skip_filament_check`` -- «Print anyway»: a person let this job go past a short spool the
  queue held it for. Written only by the row's «Print anyway» door; off for every row that exists, so
  nothing changes on upgrade.

The ``queue_job_waiting`` notification now also tells a printer's followers that its queue's job waits for
filament, so its default name and title stop saying AutoQueue. A row still carrying the old default, in
either language, takes the new one in the same language; a template somebody edited keeps their words.
The values are frozen here, by named columns, never read from today's catalogue.
"""

import logging

from sqlalchemy import text

from backend.app.migrations.helpers import add_column

logger = logging.getLogger(__name__)

version = 312
name = "queue_filament_first"

_EVENT = "queue_job_waiting"

# (old, new) per field and language.
_RENAMES = (
    ("name", "AutoQueue needs attention", "Queue needs attention"),
    ("name", "Авточерга потребує уваги", "Черга потребує уваги"),
    ("title_template", "Some AutoQueue jobs need attention", "Some queued jobs need attention"),
    ("title_template", "Частина завдань авточерги потребує уваги", "Частина завдань черги потребує уваги"),
)


async def upgrade(conn):
    await add_column(conn, "print_queue", "skip_filament_check BOOLEAN NOT NULL DEFAULT FALSE")


async def seed(session_factory):
    async with session_factory() as db:
        changed = 0
        for column, old, new in _RENAMES:
            result = await db.execute(
                text(f"UPDATE notification_templates SET {column} = :new WHERE event_type = :e AND {column} = :old"),
                {"new": new, "e": _EVENT, "old": old},
            )
            changed += result.rowcount or 0
        await db.commit()
        if changed:
            logger.info("m312: the %s template no longer says AutoQueue (%d field(s))", _EVENT, changed)
