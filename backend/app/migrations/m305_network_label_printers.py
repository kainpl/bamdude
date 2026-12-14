"""A label printer on the farm's network (upstream #3612): its resolution, its medium, a design for it.

- ``label_devices.dots_per_mm`` -- the resolution a device prints at. Every bridge device so far
  is a 203 dpi Niimbot (8 dots per mm, the old ``label_dispatch.DOTS_PER_MM``); a network Brother
  QL prints at 300 dpi. A label is drawn at the device's own resolution.
- ``label_devices.media`` -- a network printer's tape (``label_printers.brother_ql_media.TAPES``);
  a bridge device reports its cassette instead and leaves it NULL.
- One starter design, ``Spool label 58 × 22``: 62 mm tape prints 696 dots = 58.9 mm across, so
  the built-in 62 × 29 design goes along continuous tape only turned and onto the die-cut DK-11209
  (58.9 × 22.9 mm) not at all, and a design is never scaled. Matched by name like the m146
  starters, inserted through a lightweight table.

A network printer is a ``label_devices`` row a person creates (``transport='network'``,
``installation_id='net:<uuid>'``); no table is added for it.
"""

import logging
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Float, String, column, select, table

from backend.app.migrations.helpers import add_column

logger = logging.getLogger(__name__)

version = 305
name = "network_label_printers"

_templates = table(
    "label_templates",
    column("name", String),
    column("description", String),
    column("width_mm", Float),
    column("height_mm", Float),
    column("shape", String),
    column("target", String),
    column("elements", JSON),
    column("builtin_key", String),
    column("created_at", DateTime),
)


async def upgrade(conn):
    await add_column(conn, "label_devices", "dots_per_mm FLOAT NOT NULL DEFAULT 8")
    await add_column(conn, "label_devices", "media VARCHAR(16)")


async def seed(session_factory):
    from backend.app.services.label_seed import NETWORK_STARTER_TEMPLATE

    row = NETWORK_STARTER_TEMPLATE
    async with session_factory() as db:
        taken = (await db.execute(select(_templates.c.name).where(_templates.c.name == row["name"]))).first()
        if taken is not None:
            return
        await db.execute(
            _templates.insert().values(
                name=row["name"],
                description=row["description"],
                width_mm=row["width_mm"],
                height_mm=row["height_mm"],
                shape=row["shape"],
                target=row["target"],
                elements=row["elements"],
                builtin_key=None,
                created_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        await db.commit()
        logger.info("m305: seeded the label design %r", row["name"])
