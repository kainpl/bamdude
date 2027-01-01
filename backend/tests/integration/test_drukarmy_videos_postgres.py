"""Videos of a test print on PostgreSQL: the same cases, and what two people do at once."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.app.services import drukarmy_videos
from backend.tests.integration.test_drukarmy_videos import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_videos import (  # noqa: F401
    _slowly,
    clips,
    clock,
    farm,
    one_clock,
    received,
    s,
    ships,
    shop,
    slow,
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


async def test_three_at_once(shop, monkeypatch):  # noqa: F811
    """The room is counted again when the row is written."""
    _slowly(monkeypatch)
    answers = await asyncio.wait_for(asyncio.gather(*(shop.adds() for _ in range(5))), 60)
    assert sorted(resp.status_code for resp in answers) == [201, 201, 201, 409, 409]
    assert len([name for name in received() if name.endswith(".part")]) == 3


async def test_it_is_ready_as_its_sample_is_pressed(shop, monkeypatch):  # noqa: F811
    """Whichever comes first, the test print goes, and nobody waits for the other for ever."""
    moved, goes_on, move = asyncio.Event(), asyncio.Event(), drukarmy_videos._moved

    async def slowly(*said):
        await move(*said)
        moved.set()
        await goes_on.wait()

    monkeypatch.setattr(drukarmy_videos, "_moved", slowly)
    number, photos = await shop.added(), await shop.s.photos(2)
    await asyncio.wait_for(moved.wait(), 60)
    pressed = asyncio.create_task(shop.s.presses_sample([*photos, number]))
    goes_on.set()
    await asyncio.wait_for(pressed, 30)
    await shop.made()
    await shop.s.hurries()
    assert (len(shop.s.names()), await shop.s.verdicts()) == (3, [("there", None)])
