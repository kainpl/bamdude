"""Downtime («Extended maintenance»): the load prompt is no downtime, and a cause has its printers.

**The extrusion check of a filament load.** Loading a spool, the printer asks the person to look at
the nozzle: «Please check if the filament is coming out of the nozzle. If not, gently push the
material and try to extrude again.» It is a serious-level HMS entry, so a load while the printer
stands idle — a reel put into the external slot after a print with the AMS — opened a downtime
record (the owner's farm, a P1S, 2026-12-13). It is part of a working day, as a runout is, and
joins m287's and m289's list:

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

**A cause's printers.** ``downtime_causes`` gains ``printer_models`` (a JSON list of model names, as a
maintenance type's; ``["*"]`` — every model, what every existing cause becomes) and
``swap_mode_only``: a cause is offered only for the printers it names (``services.downtime_causes``).
A seeded cause ``swap_failure`` («Swap Mode failure», under «Bed and adhesion», for Swap Mode
printers only) names what a farm with a plate swapper sees: a plate the swapper did not seat, so
the printer's bed levelling fails (``03004002``, the owner's farm, 2026-12-13). Inserted once, by
its code; a farm that renamed, archived or rescoped it keeps it as it is.
"""

import logging

from sqlalchemy import Boolean, DateTime, Integer, String, Text, column, insert, select, table

from backend.app.migrations.helpers import add_column

logger = logging.getLogger(__name__)

version = 300
name = "downtime_load_prompt_and_cause_scope"

SEED_PATTERNS = (
    "07FF700000020003",
    "07FE700000020003",
    "18FF700000020003",
    "18FE700000020003",
)

#: (cause_code, English name, category, sort order) — between m287's «Bed adhesion» (50) and
#: «AMS feed problem» (60). Named through ``downtime_causes_{lang}.json`` while it keeps this name.
SWAP_CAUSE = ("swap_failure", "Swap Mode failure", "bed", 55)

# The columns as they are at this step — never the ORM model, which inherits later ones.
_exclusions = table(
    "downtime_hms_exclusions",
    column("id", Integer),
    column("pattern", String),
    column("note", String),
    column("seeded", Boolean),
    column("created_at", DateTime),
)
_causes = table(
    "downtime_causes",
    column("id", Integer),
    column("cause_code", String),
    column("name", String),
    column("category", String),
    column("planned", Boolean),
    column("sort_order", Integer),
    column("is_archived", Boolean),
    column("printer_models", Text),
    column("swap_mode_only", Boolean),
    column("created_at", DateTime),
)


async def upgrade(conn):
    await add_column(conn, "downtime_causes", "printer_models TEXT NOT NULL DEFAULT '[\"*\"]'")
    await add_column(conn, "downtime_causes", "swap_mode_only BOOLEAN NOT NULL DEFAULT FALSE")


async def seed(session_factory):
    """Add the load prompts the list does not hold yet, and the Swap Mode cause."""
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
            logger.info("m300: seeded %d filament load prompt HMS code(s)", len(rows))

        code, label, category, sort_order = SWAP_CAUSE
        if (await db.execute(select(_causes.c.id).where(_causes.c.cause_code == code))).first() is None:
            await db.execute(
                insert(_causes),
                [
                    {
                        "cause_code": code,
                        "name": label,
                        "category": category,
                        "planned": False,
                        "sort_order": sort_order,
                        "is_archived": False,
                        "printer_models": '["*"]',
                        "swap_mode_only": True,
                        "created_at": now,
                    }
                ],
            )
            logger.info("m300: seeded the Swap Mode downtime cause")
        await db.commit()
