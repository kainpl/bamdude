"""A swap printer's plate changer: its capacity and the plates it has left (upstream #3575, G02 N14).

- ``printers.plate_capacity`` -- how many plates the changer holds; NULL counts nothing, so every printer
  that exists keeps working as before.
- ``printers.plates_remaining`` -- the plates left. One writer (``services/plate_changer.py``): a plate
  change spends one, a refill puts the capacity back. Counted and shown only while the printer is in Swap
  mode (owner, 2026-12-14); at zero the printer takes no work until a person refills the changer.
- ``printers.plate_changer_show_count`` -- the count on the printer card; on by default, so nothing changes
  on upgrade. An empty changer shows regardless.

The ``plate_changer_empty`` notification template is seeded for databases that predate it, in the system
language, by named columns, never twice; a fresh install gets it from m001's seed of ``DEFAULT_TEMPLATES``.
The provider subscribes with ``on_plate_changer_empty`` -- since m157 a registry row, no column.
"""

import json
import logging
from pathlib import Path

from sqlalchemy import text

from backend.app.migrations.helpers import add_column

logger = logging.getLogger(__name__)

version = 310
name = "plate_changer"

_EVENT = "plate_changer_empty"


async def upgrade(conn):
    await add_column(conn, "printers", "plate_capacity INTEGER")
    await add_column(conn, "printers", "plates_remaining INTEGER")
    await add_column(conn, "printers", "plate_changer_show_count BOOLEAN NOT NULL DEFAULT TRUE")


async def seed(session_factory):
    from backend.app.models.notification_template import DEFAULT_TEMPLATES

    async with session_factory() as db:
        present = (
            await db.execute(text("SELECT 1 FROM notification_templates WHERE event_type = :e"), {"e": _EVENT})
        ).first()
        if present is not None:
            return
        lang = (await db.execute(text("SELECT value FROM settings WHERE key = 'language'"))).scalar()
        data = next(t for t in DEFAULT_TEMPLATES if t["event_type"] == _EVENT)
        if lang == "uk":
            path = Path(__file__).parent.parent / "data" / "notification_templates_uk.json"
            data = json.loads(path.read_text(encoding="utf-8")).get(_EVENT, data)
        await db.execute(
            text(
                "INSERT INTO notification_templates (event_type, name, title_template, body_template, is_default) "
                "VALUES (:e, :n, :t, :b, :d)"
            ),
            {"e": _EVENT, "n": data["name"], "t": data["title_template"], "b": data["body_template"], "d": True},
        )
        await db.commit()
        logger.info("m310: seeded the %s notification template (%s)", _EVENT, lang or "en")
