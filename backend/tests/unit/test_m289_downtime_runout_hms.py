"""m289: the runout signals m287's list missed join the «not downtime» list.

What a runout is has one home, ``hms_errors.classify_runout_ecode`` (the filament usage
tracking's reading of every way a printer, an AMS, a rack and an external spool report one). m287
missed the unit's «ran out, put a new filament into the same slot», the rack slot's runout and an
external spool that is empty or reports its end as «may be tangled or stuck» (an A1 mini:
``12FF800000020001``). They are seeded once; faults stay a downtime; a row the farm already has is
left as it is.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.migrations import m287_downtime_and_spare_parts as m287, m289_downtime_runout_hms as m289
from backend.app.services.downtime_hms import catalogue_text, matches
from backend.app.services.hms_errors import classify_runout_ecode
from backend.tests.unit.test_m287_downtime_and_spare_parts import _schema_at_m286

HMS_DIR = Path(__file__).resolve().parents[2] / "app" / "data" / "hms"

#: What m287 missed: the farm's A1 mini (2026-12-09) and the other models' runouts.
ROUTINE = (
    "12FF800000020001",  # A1 / A1 mini: the filament on the spool holder may be tangled or stuck
    "0700700000020007",  # AMS A: filament ran out, put a new filament into the same slot
    "0703700000020007",  # AMS D
    "1801700000020007",  # AMS-HT B
    "07FF700000020007",  # filament ran out from PrintTool 1, put a new one into the same PrintTool
    "07F7700000020007",  # … PrintTool 9 of a direct rack
    "2A00200000020001",  # AMS 3H slot 1 has run out
    "2A00280000020001",  # AMS 3H slot 9
    "07FF600000020001",  # external spool (right extruder, PrintTool 1) may be tangled or jammed
    "07FE600000020001",  # external spool of the left extruder
    "18FF600000020001",
    "18FE600000020001",
    "07FF200000020002",  # no filament detected from the external spool (H2 family)
    "07FE200000020002",
    "18FF200000020002",
    "18FE200000020002",
)

#: Faults that stay a downtime, m287's rule.
FAULTS = (
    "0700200000020005",  # ran out and purging the old filament went abnormally
    "07FF200000020005",
    "2A00200000020005",
    "0700700000020005",  # failed to feed the AMS filament
    "0700710000020005",
    "07FF450000020003",  # the cutter handle has not been released, may be jammed
    "07FF700000020002",  # failed to feed filament into PrintTool 1
    "07FF800000020001",  # the lifting action is abnormal during the extruder switch
    "12FF200000020005",  # filament may be broken in the tool head
)


@pytest.fixture
async def migrated(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm289.db'}")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await _schema_at_m286(conn)
        await m287.upgrade(conn)
    await m287.seed(factory)
    try:
        yield engine, factory
    finally:
        await engine.dispose()


async def _rows(engine) -> dict[str, tuple]:
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT pattern, note, seeded FROM downtime_hms_exclusions"))).all()
    return {pattern: (note, bool(seeded)) for pattern, note, seeded in rows}


def _catalogue_codes() -> set[str]:
    codes: set[str] = set()
    for path in HMS_DIR.glob("*.json"):
        codes.update(json.loads(path.read_text(encoding="utf-8")))
    return codes


def test_the_migration_is_named_and_numbered():
    assert m289.version == 289
    assert m289.name == "downtime_runout_hms"


async def test_the_missed_runouts_are_no_downtime(migrated):
    engine, factory = migrated
    before = await _rows(engine)
    assert not any(matches(pattern, code) for pattern in before for code in ROUTINE)

    await m289.upgrade(None)
    await m289.seed(factory)

    rows = await _rows(engine)
    assert set(m289.SEED_PATTERNS) <= set(rows)
    assert all(rows[pattern] == (None, True) for pattern in m289.SEED_PATTERNS)
    for code in ROUTINE:
        assert any(matches(pattern, code) for pattern in rows), code
    for code in FAULTS:
        assert not any(matches(pattern, code) for pattern in rows), code


def test_a_wildcard_pattern_matches_runouts_only():
    """Every catalogue code a ``?`` pattern covers is a runout by the usage tracking's reading."""
    codes = _catalogue_codes()
    for pattern in (p for p in m289.SEED_PATTERNS if "?" in p):
        covered = [code for code in codes if matches(pattern, code)]
        assert covered, pattern
        assert all(classify_runout_ecode(code) is not None for code in covered), pattern


async def test_the_seed_is_once_and_keeps_the_farms_own_row(migrated):
    engine, factory = migrated
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO downtime_hms_exclusions (pattern, note, seeded, created_at) "
                "VALUES ('12FF800000020001', 'ours', 0, CURRENT_TIMESTAMP)"
            )
        )

    await m289.seed(factory)
    await m289.seed(factory)

    rows = await _rows(engine)
    assert rows["12FF800000020001"] == ("ours", False)
    async with engine.connect() as conn:
        count = (await conn.execute(text("SELECT count(*) FROM downtime_hms_exclusions"))).scalar_one()
    assert count == len(m287.SEED_PATTERNS) + len(m289.SEED_PATTERNS)


def test_every_seeded_code_is_named_by_the_catalogue():
    assert catalogue_text("12FF800000020001", "en") == "The filament on the spool holder may be tangled or stuck."
    for pattern in m289.SEED_PATTERNS:
        assert catalogue_text(pattern, "en"), pattern
