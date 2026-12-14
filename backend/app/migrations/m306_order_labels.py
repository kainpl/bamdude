"""An order label (upstream #3655): what a design is about, the order a queued label is for, a design.

- ``label_templates.subject`` -- ``spool`` (every design so far) or ``order``. A design's text
  resolves in its subject's vocabulary, and only that subject's print dialog offers it.
- ``label_jobs.project_id`` -- the order a queued device label was drawn for. No foreign key,
  like ``spool_id``: the picture is drawn at enqueue, and deleting the order neither takes it
  away nor changes it.
- One seeded design, ``Order label 58 × 22`` (``builtin_key = 'order_58x22'``): it fits a cell
  of both seeded sheets and both 62 mm Brother tapes. Matched by its key, inserted through a
  lightweight table; deleting it later falls back to the definition BamDude ships.
"""

import logging
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Float, String, column, select, table

from backend.app.migrations.helpers import add_column

logger = logging.getLogger(__name__)

version = 306
name = "order_labels"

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
    await add_column(conn, "label_templates", "subject VARCHAR(16) NOT NULL DEFAULT 'spool'")
    await add_column(conn, "label_jobs", "project_id INTEGER")


async def seed(session_factory):
    from backend.app.services.label_seed import ORDER_TEMPLATE

    row = ORDER_TEMPLATE
    async with session_factory() as db:
        taken = (
            await db.execute(select(_templates.c.builtin_key).where(_templates.c.builtin_key == row["builtin_key"]))
        ).first()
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
                subject=row["subject"],
                elements=row["elements"],
                builtin_key=row["builtin_key"],
                created_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        await db.commit()
        logger.info("m306: seeded the order label design %r", row["name"])
