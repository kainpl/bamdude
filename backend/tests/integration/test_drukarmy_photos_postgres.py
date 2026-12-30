"""Photos of a batch on PostgreSQL: the same cases, and what two people do at once."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event, select, update

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.app.models.drukarmy import DrukArmyReport
from backend.app.services import drukarmy_photos
from backend.tests.integration.test_drukarmy_photos import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_photos import (  # noqa: F401
    batch,
    clock,
    farm,
    left,
    takes,
    ukrainian,
)
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)  # ``upsert_setting`` asks the configured URL
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_two_add_the_last_one_at_once(batch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(drukarmy_photos, "MAX_WAITING", 2)
    await batch.added()
    answers = await asyncio.wait_for(asyncio.gather(batch.adds(), batch.adds(), batch.adds()), 60)
    assert sorted(resp.status_code for resp in answers) == [201, 409, 409]
    assert len(left()) == 4


async def test_a_report_arrives_while_its_order_is_deleted(batch):  # noqa: F811
    """The order's delete waits for what the report says, and nothing is left without an owner."""
    photo = await batch.added()
    report = await batch.report(photo)
    await batch.db.execute(update(DrukArmyReport).where(DrukArmyReport.id == report).values(state="there"))
    await drukarmy_photos.released(batch.db, report)
    going = asyncio.create_task(batch.client.delete(f"/api/v1/projects/{batch.order}"))
    await asyncio.sleep(1)
    assert not going.done()
    await batch.db.commit()
    assert (await asyncio.wait_for(going, 60)).status_code == 200
    await drukarmy_photos.drain()
    assert (left(), await batch.row(photo)) == ([], None)
    state = await batch.db.scalar(select(DrukArmyReport.state).where(DrukArmyReport.id == report))
    assert state == "there"
