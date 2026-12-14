"""The ``filament_out_of_stock`` notification template: a queued job waits for a filament the inventory has none of (G02 N16).

Upstream Bambuddy #3590 (``cfacb3581``). A provider subscribes with ``on_filament_out_of_stock``, off by default;
since m157 an event is a registry row (``PROVIDER_EVENT_DEFAULTS``) and a schema field, so there is no column
here, where upstream adds one. The queues send it only while ``filament_override_inventory`` is on, once for each
channel a job newly waits for with none left.

The seed adds the row for databases that predate it, in the system language, by named columns, never twice; a fresh
install gets it from m001's seed of ``DEFAULT_TEMPLATES``. An existing row is the operator's and stays as it is.
No DDL.
"""

import json
import logging
from pathlib import Path

from sqlalchemy import text

logger = logging.getLogger(__name__)

version = 312
name = "filament_out_of_stock_template"

_EVENT = "filament_out_of_stock"


async def upgrade(conn):
    """No DDL."""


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
        logger.info("m312: seeded the %s notification template (%s)", _EVENT, lang or "en")
