"""PrintArmy's files on PostgreSQL: the same cases."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.tests.integration.test_drukarmy_files import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_files import _not_loaded, clock, depot, runtime, takes  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)  # ``upsert_setting`` asks the configured URL
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_two_presses_at_one_moment_fetch_once(depot):  # noqa: F811
    out = await _not_loaded(depot)
    await asyncio.gather(depot.again(out), depot.again(out))
    assert depot.fetched() == ["корпус.stl-0"]
