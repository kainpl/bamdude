"""On PostgreSQL the CSV import writes tags under the tag writes' serialization (G04 review r2, L1).

The import held only ``LOCK TABLE spool``. A tag door (or the AMS pass) took the
advisory key, read no holder of a tag the import had inserted but not yet
committed, and its UPDATE waited on the table lock -- then went on with the
decision it had made, and the tag ended on two active spools.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.tests.integration.test_embedded_postgres_live import live_settings  # noqa: F401
from backend.tests.integration.test_g01_a_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

TAG_UID = "AABBCCDD11223344"
TRAY_UUID = "AABBCCDDEEFF4011AABBCCDDEEFF0011"


def _spool(**kwargs):
    from backend.app.models.spool import Spool

    values = {
        "material": "PETG",
        "subtype": "HF",
        "rgba": "179CB0FF",
        "brand": "Bambu Lab",
        "label_weight": 1000,
        "core_weight": 250,
        "weight_used": 0,
    }
    values.update(kwargs)
    return Spool(**values)


async def test_a_tag_door_waits_for_an_import_writing_the_same_tag(test_engine):  # noqa: F811
    from backend.app.models.spool import Spool
    from backend.app.services.spool_csv import hold_spool_numbers
    from backend.app.services.spool_tag_matcher import begin_tag_write, get_spool_by_tag

    sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    async with sessions() as db:
        candidate = _spool()
        db.add(candidate)
        await db.commit()
        candidate_id = candidate.id

    importing = asyncio.Event()

    async def the_import():
        async with sessions() as db:
            await hold_spool_numbers(db)
            db.add(_spool(brand="Polymaker", tag_uid=TAG_UID, tray_uuid=TRAY_UUID))
            await db.flush()
            importing.set()
            await asyncio.sleep(0.5)
            await db.commit()

    async def the_door():
        # A tag write as the doors and the AMS pass make it: the key, then the holder, then the write.
        await importing.wait()
        async with sessions() as db:
            await begin_tag_write(db, Spool.__table__, candidate_id)
            if await get_spool_by_tag(db, TAG_UID, TRAY_UUID) is None:
                await db.execute(
                    update(Spool).where(Spool.id == candidate_id).values(tag_uid=TAG_UID, tray_uuid=TRAY_UUID)
                )
            await db.commit()

    await asyncio.wait_for(asyncio.gather(the_import(), the_door()), 30)

    async with sessions() as db:
        holders = (
            (await db.execute(select(Spool.brand).where(Spool.tray_uuid == TRAY_UUID, Spool.archived_at.is_(None))))
            .scalars()
            .all()
        )
    assert holders == ["Polymaker"]
