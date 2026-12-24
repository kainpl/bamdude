"""Two DYMO LabelWriter label sizes among the shipped designs (upstream #4032).

- ``dymo_11352`` (54 × 25 mm, return address) and ``dymo_99012`` (89 × 36 mm, large address,
  white, or the transparent 99013). Matched by ``builtin_key`` and inserted through a
  lightweight table; a design deleted later falls back to the definition BamDude ships.
- The hint of the 62 × 29 design said it fits "Dymo small labels". It is the size of Brother's
  DK-11209 and of no DYMO label, so the hint is corrected where nobody has changed it.

They are not added to ``label_seed.BUILTIN_TEMPLATES``: m146's seed inserts that list.
"""

import logging
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Float, String, column, select, table, update

logger = logging.getLogger(__name__)

version = 323
name = "dymo_label_designs"

#: What m146 wrote for the 62 × 29 design before this migration.
OLD_BOX_DESCRIPTION = "Single label per page; sized for Brother PT/QL and Dymo small labels."
NEW_BOX_DESCRIPTION = "Single label per page; the size of Brother DK-11209 labels."

_templates = table(
    "label_templates",
    column("name", String),
    column("description", String),
    column("width_mm", Float),
    column("height_mm", Float),
    column("shape", String),
    column("target", String),
    column("subject", String),
    column("elements", JSON),
    column("builtin_key", String),
    column("created_at", DateTime),
)


async def upgrade(conn):
    """No schema change: the designs are rows, see :func:`seed`."""


async def seed(session_factory):
    from backend.app.services.label_seed import DYMO_TEMPLATES

    async with session_factory() as db:
        await db.execute(
            update(_templates)
            .where(_templates.c.builtin_key == "box_62x29", _templates.c.description == OLD_BOX_DESCRIPTION)
            .values(description=NEW_BOX_DESCRIPTION)
        )
        keys = [row["builtin_key"] for row in DYMO_TEMPLATES]
        taken = set(
            (await db.execute(select(_templates.c.builtin_key).where(_templates.c.builtin_key.in_(keys)))).scalars()
        )
        for row in DYMO_TEMPLATES:
            if row["builtin_key"] in taken:
                continue
            await db.execute(
                _templates.insert().values(
                    name=row["name"],
                    description=row["description"],
                    width_mm=row["width_mm"],
                    height_mm=row["height_mm"],
                    shape=row["shape"],
                    target="driver",
                    subject="spool",
                    elements=row["elements"],
                    builtin_key=row["builtin_key"],
                    created_at=datetime.now(UTC).replace(tzinfo=None),
                )
            )
            logger.info("m323: seeded the label design %r", row["name"])
        await db.commit()
