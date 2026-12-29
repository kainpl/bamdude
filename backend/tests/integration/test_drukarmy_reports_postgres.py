"""Reports of issued goods on PostgreSQL: the same cases, and what two people do at once."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.app.services import drukarmy, drukarmy_photos
from backend.tests.integration.test_drukarmy_photos import left
from backend.tests.integration.test_drukarmy_reports import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_reports import (  # noqa: F401
    API,
    clock,
    farm,
    one_clock,
    ships,
    takes,
    ukrainian,
)
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)  # ``upsert_setting`` asks the configured URL
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_the_order_is_deleted_while_its_parcel_goes(ships, monkeypatch):  # noqa: F811
    """The delete does not wait for the photos to go, and the report arrives all the same."""
    send, began, goes_on = drukarmy.send_report, asyncio.Event(), asyncio.Event()

    async def slow(*said, **how):
        began.set()
        await goes_on.wait()
        return await send(*said, **how)

    monkeypatch.setattr(drukarmy, "send_report", slow)
    await ships.issues(8)
    await asyncio.wait_for(began.wait(), 60)
    gone = await asyncio.wait_for(ships.farm.client.delete(f"/api/v1/projects/{ships.project}"), 60)
    assert gone.status_code == 200, gone.text
    goes_on.set()
    await ships.runs()
    await drukarmy_photos.drain()
    assert (ships.quantities_there(), await ships.states(), left()) == ([8], ["there"], [])


async def test_two_press_at_once(ships):  # noqa: F811
    """One report of one note, and one of the two is told that it has changed."""
    with ships.offline():
        await ships.goes(8)
        (photo, *_) = await ships.photos()
        body = {"issue_id": ships.issue, "method": "np", "photos": [photo]}
        await ships.done("drop")
        door = f"{API}/orders/{ships.project}/reports"
        answers = await asyncio.wait_for(
            asyncio.gather(*(ships.farm.client.post(door, json=body) for _ in range(2))), 60
        )
        assert sorted(resp.status_code for resp in answers) == [200, 409]
        await ships.runs()
    await ships.passes(6)
    assert (ships.quantities_there(), await ships.states()) == ([8], ["there"])
