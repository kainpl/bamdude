"""The extrusion check of a filament load is no downtime («Extended maintenance»).

Loading a spool, the printer asks the person to look at the nozzle: «Please check if the filament
is coming out of the nozzle. If not, gently push the material and try to extrude again.» It is a
serious-level HMS entry, so a load while the printer stands idle — a reel put into the external
slot after a print with the AMS — opened a downtime record (the owner's farm, a P1S, 2026-12-13).
It is part of a working day, as a runout is, and joins m287's and m289's list:

- ``07FF700000020003`` — the nozzle of the external spool (X1, P1, A1, X2D, H2 right / Aux);
- ``07FE700000020003`` — the H2 family's left nozzle;
- ``18FF700000020003`` / ``18FE700000020003`` — the same two in the AMS-HT module's numbering.

⚠️ The list matches a code, not a model. On a direct rack (H3C, P3C) ``07FF…0003`` and
``07FE…0003`` are worded as the failure of the same check — «Failed to extrude filament from
PrintTool 1 / 2. Possible causes: the filament tip has not reached the extruder gears, …» — and
this step makes them no downtime there too. The same rack's PrintTools 3-9 (``07F7``-``07FD``)
have no prompt wording anywhere and are not seeded. A print_error ``…8019`` («Extrusion error on
PrintTool n. Gently push the filament forward») is of the ``0x8xxx`` family, a warning that opens no
record either way.

What the filament usage tracking reads as a runout (``hms_errors.classify_runout_ecode``) needs
nothing more here: every serious one is on the list since m289, and its common-level codes
(«purging the old filament», «switched to the backup slot») never reach the trigger, which takes the
notification threshold.

Inserted once; a pattern the farm already has keeps its row and note. The farm may remove any of
them, and this step never brings one back.
"""

import logging

from sqlalchemy import Boolean, DateTime, Integer, String, column, insert, select, table

logger = logging.getLogger(__name__)

version = 300
name = "downtime_load_prompt_hms"

SEED_PATTERNS = (
    "07FF700000020003",
    "07FE700000020003",
    "18FF700000020003",
    "18FE700000020003",
)

# The columns as they are at this step — never the ORM model, which inherits later ones.
_exclusions = table(
    "downtime_hms_exclusions",
    column("id", Integer),
    column("pattern", String),
    column("note", String),
    column("seeded", Boolean),
    column("created_at", DateTime),
)


async def upgrade(conn):
    """No schema change."""


async def seed(session_factory):
    """Add the load prompts the list does not hold yet."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with session_factory() as db:
        present = set((await db.execute(select(_exclusions.c.pattern))).scalars().all())
        rows = [
            {"pattern": pattern, "note": None, "seeded": True, "created_at": now}
            for pattern in SEED_PATTERNS
            if pattern not in present
        ]
        if rows:
            await db.execute(insert(_exclusions), rows)
            await db.commit()
            logger.info("m300: seeded %d filament load prompt HMS code(s)", len(rows))
