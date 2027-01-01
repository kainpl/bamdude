"""m342: a database of the version before it gets the test prints and keeps its photos as they were."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import settings
from backend.app.migrations import m336_drukarmy_shipping as m336, m342_drukarmy_quality as m342
from backend.app.models.drukarmy import DrukArmyPhoto, DrukArmyReport, DrukArmySample, DrukArmyTake
from backend.app.models.project import Project

pytestmark = pytest.mark.asyncio

TABLES = ("drukarmy_samples", "drukarmy_photos", "drukarmy_takes")


def _shape(sync) -> dict:
    """Columns with what may be empty, and indexes with what they keep apart."""
    look = inspect(sync)
    return {
        name: (
            {column["name"]: column["nullable"] for column in look.get_columns(name)},
            {(index["name"], tuple(index["column_names"]), bool(index["unique"])) for index in look.get_indexes(name)},
            {(tuple(key["constrained_columns"]), key["referred_table"]) for key in look.get_foreign_keys(name)},
        )
        for name in TABLES
    }


@pytest.fixture
async def old(db_session, test_engine, monkeypatch):
    """The tables as m341 left them, with an order, a report and two photos, and the shape they had before that."""
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))
    async with test_engine.connect() as conn:
        fresh = await conn.run_sync(_shape)
    order = Project(name="Request 501", status="active")
    db_session.add(order)
    await db_session.flush()
    take = DrukArmyTake(request_id=501, da_id=901, asked=5, project_id=order.id)
    db_session.add(take)
    await db_session.flush()
    report = DrukArmyReport(take_id=take.id, quantity=5, method="np", state="there")
    db_session.add(report)
    await db_session.flush()
    numbers = SimpleNamespace(order=order.id, take=take.id, report=report.id)
    await db_session.commit()
    async with test_engine.begin() as conn:
        for table in ("drukarmy_photos", "drukarmy_samples"):
            await conn.exec_driver_sql(f"DROP TABLE {table}")
        await conn.exec_driver_sql("ALTER TABLE drukarmy_takes DROP COLUMN quality")
        await m336.upgrade(conn)
        for name, of in (("a", "NULL"), ("b", numbers.report)):
            await conn.exec_driver_sql(
                "INSERT INTO drukarmy_photos (project_id, report_id, stored_name, width, height, created_at)"
                f" VALUES ({numbers.order}, {of}, '{name * 32}.jpg', 60, 40, '2026-12-28 10:00:00')"
            )
    return SimpleNamespace(engine=test_engine, fresh=fresh, **vars(numbers))


async def test_fresh_and_upgraded_are_one(old, db_session):
    for _ in range(2):  # a second run changes nothing
        async with old.engine.begin() as conn:
            await m342.upgrade(conn)
        async with old.engine.begin() as conn:
            await m342.replay(conn)
    async with old.engine.connect() as conn:
        assert await conn.run_sync(_shape) == old.fresh
    db_session.expire_all()
    rows = (await db_session.scalars(select(DrukArmyPhoto).order_by(DrukArmyPhoto.id))).all()
    assert [(row.report_id, row.sample_id, row.arrived, row.video) for row in rows] == [
        (None, None, False, None),
        (old.report, None, False, None),
    ]
    assert (await db_session.scalar(select(DrukArmyTake))).quality is None


async def test_one_on_its_way_for_a_take(old, db_session):
    async with old.engine.begin() as conn:
        await m342.upgrade(conn)

    def sample(state: str) -> DrukArmySample:
        return DrukArmySample(take_id=old.take, project_id=old.order, state=state)

    db_session.add_all([sample(state) for state in ("there", "ended", "ended", "waiting")])
    await db_session.commit()
    row = await db_session.scalar(select(DrukArmySample).where(DrukArmySample.state == "waiting"))
    assert (row.comment, row.rejected_then, row.fields_there, row.since is not None) == ("", False, False, True)
    db_session.add(sample("refused"))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
