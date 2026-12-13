"""m300: the extrusion check of a filament load joins the «not downtime» list.

A reel put into the external slot of an idle P1S raised «Please check if the filament is coming out
of the nozzle…» (``07FF700000020003``, serious) and opened a downtime record (the owner's farm,
2026-12-13). The prompt's four codes are seeded once; the load's faults stay a downtime; a row the
farm already has is left as it is.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.migrations import (
    m287_downtime_and_spare_parts as m287,
    m289_downtime_runout_hms as m289,
    m300_downtime_load_prompt_hms as m300,
)
from backend.app.services.downtime_hms import catalogue_text, matches
from backend.app.services.hms_catalogue import describe
from backend.tests.unit.test_m287_downtime_and_spare_parts import _schema_at_m286

#: The prompt, on every model that words it so.
PROMPTS = (
    "07FF700000020003",  # the nozzle of the external spool; H2: the right (Aux) nozzle
    "07FE700000020003",  # H2: the left nozzle
    "18FF700000020003",
    "18FE700000020003",
)

#: The load's faults stay a downtime.
FAULTS = (
    "07FF700000020002",  # failed to feed filament into PrintTool 1
    "07FF700000020011",  # external spool extrusion failed, the hotend may be clogged
    "07FF700000030012",  # extruder grab failed
    "07FD700000020003",  # a direct rack's PrintTool 3: failed to extrude
    "07F7700000020003",  # … PrintTool 9
)


@pytest.fixture
async def migrated(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm300.db'}")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await _schema_at_m286(conn)
        await m287.upgrade(conn)
    await m287.seed(factory)
    await m289.seed(factory)
    try:
        yield engine, factory
    finally:
        await engine.dispose()


async def _rows(engine) -> dict[str, tuple]:
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT pattern, note, seeded FROM downtime_hms_exclusions"))).all()
    return {pattern: (note, bool(seeded)) for pattern, note, seeded in rows}


def test_the_migration_is_named_and_numbered():
    assert m300.version == 300
    assert m300.name == "downtime_load_prompt_hms"


def test_the_farms_code_is_the_load_prompt_on_a_p1s():
    assert describe("01S", "07FF700000020003", "07FF0003", "en") == (
        "Please check if the filament is coming out of the nozzle. If not, gently push the material and try "
        "to extrude again."
    )


async def test_the_load_prompt_is_no_downtime(migrated):
    engine, factory = migrated
    before = await _rows(engine)
    assert not any(matches(pattern, code) for pattern in before for code in PROMPTS)

    await m300.upgrade(None)
    await m300.seed(factory)

    rows = await _rows(engine)
    assert set(m300.SEED_PATTERNS) <= set(rows)
    assert all(rows[pattern] == (None, True) for pattern in m300.SEED_PATTERNS)
    for code in PROMPTS:
        assert any(matches(pattern, code) for pattern in rows), code
    for code in FAULTS:
        assert not any(matches(pattern, code) for pattern in rows), code


async def test_the_seed_is_once_and_keeps_the_farms_own_row(migrated):
    engine, factory = migrated
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO downtime_hms_exclusions (pattern, note, seeded, created_at) "
                "VALUES ('07FF700000020003', 'ours', 0, CURRENT_TIMESTAMP)"
            )
        )

    await m300.seed(factory)
    await m300.seed(factory)

    rows = await _rows(engine)
    assert rows["07FF700000020003"] == ("ours", False)
    async with engine.connect() as conn:
        count = (await conn.execute(text("SELECT count(*) FROM downtime_hms_exclusions"))).scalar_one()
    assert count == len(m287.SEED_PATTERNS) + len(m289.SEED_PATTERNS) + len(m300.SEED_PATTERNS)


def test_every_seeded_code_is_named_by_the_catalogue():
    for pattern in m300.SEED_PATTERNS:
        assert catalogue_text(pattern), pattern
