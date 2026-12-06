"""The printer's own options get their own right, ``printers:options``.

Print options, AI detection, the camera's recording settings and the AMS settings were guarded by
``printers:update``, which also edits the printer's record — its address and access code — and its places,
tags, WLED and placement. An API key may never hold that right, so a slicer's printer agent (OrcaBamDude) could
not change what the slicer's Device tab changes (owner, 2026-12-06). The options now ask ``printers:options``,
which a key may hold under its *Control Printer* toggle; switching the AMS's firmware still asks
``printers:update``.

Seeded to every group that holds ``printers:update`` — so no person loses a button — and to the system
Administrators group (``CLAUDE.md`` › Permissions). Append-only and idempotent (the m249 shape). Fresh installs
get it from ``core.permissions.DEFAULT_GROUPS``.
"""

import logging

from sqlalchemy import JSON, Boolean, Integer, String, column, select, table, update

logger = logging.getLogger(__name__)

version = 286
name = "printer_options_permission"

NEW_PERMISSION = "printers:options"
FROM_PERMISSION = "printers:update"

# The columns as they are at this step — never the ORM model, which inherits later ones.
_groups = table(
    "groups",
    column("id", Integer),
    column("name", String),
    column("is_system", Boolean),
    column("permissions", JSON),
)


async def upgrade(conn):
    """No schema change."""


async def seed(session_factory):
    """Grant ``printers:options`` to the groups that hold ``printers:update`` and to Administrators, once."""
    async with session_factory() as db:
        result = await db.execute(select(_groups.c.id, _groups.c.name, _groups.c.is_system, _groups.c.permissions))
        dirty = 0
        for row in result.all():
            current = list(row.permissions or [])
            administrators = bool(row.is_system) and row.name == "Administrators"
            if NEW_PERMISSION in current or not (administrators or FROM_PERMISSION in current):
                continue
            await db.execute(
                update(_groups).where(_groups.c.id == row.id).values(permissions=[*current, NEW_PERMISSION])
            )
            dirty += 1
        if dirty:
            await db.commit()
            logger.info("m286: seeded printers:options into %d group(s)", dirty)
