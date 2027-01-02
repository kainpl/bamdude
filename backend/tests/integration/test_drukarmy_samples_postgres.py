"""Test prints on PostgreSQL: the same cases, and what two people do at once."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import event

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.app.models.user import User
from backend.app.schemas.drukarmy_sample import DrukArmySampleIn
from backend.app.services import drukarmy_photos, drukarmy_sync
from backend.app.services.drukarmy_connection import code_of
from backend.tests.integration.test_drukarmy_photos import left
from backend.tests.integration.test_drukarmy_samples import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_samples import (  # noqa: F401
    clock,
    farm,
    one_clock,
    s,
    ships,
    takes,
    template,
    ukrainian,
)
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)  # ``upsert_setting`` asks the configured URL
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def _presses(s, photos: list[int]) -> int | str:  # noqa: F811
    """One press in a session of its own: the sample, or why there is none."""
    async with database.async_session() as db:
        actor = await db.get(User, s.user.id)
        try:
            return await drukarmy_sync.press_sample(db, s.project, DrukArmySampleIn(photos=photos), actor=actor)
        except HTTPException as e:
            await db.rollback()
            return code_of(e) or str(e.status_code)


async def test_two_press_at_once(s):  # noqa: F811
    photos = await s.photos(4)
    both = asyncio.gather(_presses(s, photos[:2]), _presses(s, photos[2:]))
    made, why = sorted(await asyncio.wait_for(both, 30), key=str)
    assert (why, [row.id for row in await s.samples()]) == ("drukarmy_sample_on_its_way", [made])
    await s.passes(1)
    assert (len(s.names()), await s.verdicts()) == (2, [("there", None)])


async def test_the_order_goes_as_it_is_pressed(s):  # noqa: F811
    """Whichever comes first: nothing of a deleted order stays here."""
    photos = await s.photos(2)
    door = f"/api/v1/projects/{s.project}"
    said, gone = await asyncio.wait_for(asyncio.gather(_presses(s, photos), s.farm.client.delete(door)), 60)
    assert (said == "404" or isinstance(said, int), gone.status_code) == (True, 200), (said, gone.text)
    await s.runs()
    await drukarmy_photos.drain()
    assert (await s.samples(), await s.whose(), left()) == ([], [], [])
