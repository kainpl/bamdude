"""The runout signals m287's list missed are no downtime («Extended maintenance»).

What a runout is has one home, ``hms_errors.classify_runout_ecode`` — the filament usage
tracking's reading of every way a printer, an AMS, a rack and an external spool report one. Read
against it, m287's routine list (derived from the catalogue's wording) missed signals a working day
raises at a runout without a backup, each of which would open a downtime record:

- ``07??700000020007`` / ``18??700000020007`` — the AMS / AMS-HT unit's «filament ran out, put a new
  filament into the same slot» (and a direct rack's «… into the same PrintTool», ``07F7``-``07FF``),
  which comes beside the slot's own runout code;
- ``2A??2?0000020001`` — a direct rack's AMS 3H / 3P slot has run out;
- ``12FF800000020001`` — the A1 family's spool holder «may be tangled or stuck»: how an A1 mini
  reports the end of its reel (a taped tail), answered with a new spool (measured live 2026-08-25;
  the owner's farm, 2026-12-09);
- ``07FF600000020001``, ``07FE600000020001``, ``18FF600000020001``, ``18FE600000020001`` — an
  external spool (the right or the left extruder, PrintTool 1) tangled or jammed;
- ``07FF200000020002``, ``07FE200000020002``, ``18FF200000020002``, ``18FE200000020002`` — no
  filament detected from the external spool (the H2 family), as m287's «Slot N is empty».

Every catalogue code a ``?`` pattern here matches is a runout by ``classify_runout_ecode``. Faults
stay a downtime, m287's rule: a runout whose purge went abnormally (``…0005``), a failed feed from
the AMS («check if the spool is stuck», ``7?…0005`` — the usage tracking reads it as ambiguous), a
cutter handle that may be jammed, an extruder switch. A ``print_error`` of the ``0x8xxx`` family is a
warning and opens no record either way.

Inserted once; a pattern the farm already has keeps its row and note. The farm may remove any of
them, and this step never brings one back.
"""

import logging

from sqlalchemy import Boolean, DateTime, Integer, String, column, insert, select, table

logger = logging.getLogger(__name__)

version = 289
name = "downtime_runout_hms"

SEED_PATTERNS = (
    "07??700000020007",
    "18??700000020007",
    "2A??2?0000020001",
    "12FF800000020001",
    "07FF600000020001",
    "07FE600000020001",
    "18FF600000020001",
    "18FE600000020001",
    "07FF200000020002",
    "07FE200000020002",
    "18FF200000020002",
    "18FE200000020002",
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
    """Add the runout signals the list does not hold yet."""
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
            logger.info("m289: seeded %d runout HMS code(s)", len(rows))
