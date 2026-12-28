"""A PrintArmy take and its order kept at one number, on PostgreSQL: the same cases, and two writers at once."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.app.models.project import ProjectEvent
from backend.tests.integration.test_drukarmy_sync import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_sync import (  # noqa: F401
    clock,
    farm,
    kept,
    one_clock,
    takes,
    ukrainian,
)
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)  # ``upsert_setting`` asks the configured URL
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_a_person_and_bamdude_change_the_line_at_once(kept):  # noqa: F811
    await kept.of()
    kept.lands(30)
    await kept.passes(4)
    path = f"/api/v1/projects/{kept.project}/lines/{(await kept.row()).line_id}"
    edits = [kept.farm.client.patch(path, json={"quantity": quantity}) for quantity in (21, 22)]
    _, *answers = await asyncio.wait_for(asyncio.gather(kept.passes(1), *edits), 60)
    assert [resp.status_code for resp in answers] == [200, 200]
    events = [e.payload for e in await kept.farm.all(ProjectEvent, ProjectEvent.project_id == kept.project)]
    changes = [payload["changes"]["quantity"] for payload in events if "changes" in payload]
    # Whoever came first, each change begins where the one before it ended.
    assert [was for was, _ in changes] == [20, *(now for _, now in changes[:-1])]
    assert await kept.quantities() == [changes[-1][1]]
