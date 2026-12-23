"""The DrukArmy connection on PostgreSQL: its timestamps refuse an aware time and its columns a
longer text, its transactions are per session, and the migration speaks its dialect."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from backend.app.services import drukarmy_connection as service
from backend.tests.integration.test_drukarmy_connection import (  # noqa: F401
    API,
    _connect,
    _me,
    _status,
    clock,
    fake,
    sessions,
)
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_connect_renew_and_disconnect(async_client, fake, clock, sessions):  # noqa: F811
    await _connect(async_client, fake, clock)
    connected = await _status(async_client)
    assert connected["name"] == "Maker"
    clock.forward(3600)
    answers = await asyncio.gather(*(async_client.get(f"{API}/account") for _ in range(3)))
    assert [a.status_code for a in answers] == [200, 200, 200]
    assert len(fake.sent("/api/oauth/token", grant_type="refresh_token")) == 1
    assert (await _me(sessions)).drukarmy_refresh_token == fake.refresh
    assert (await _status(async_client))["connected_at"] == connected["connected_at"]
    assert (await async_client.post(f"{API}/disconnect")).json() == {"success": True, "revoked": True}
    assert (await _status(async_client))["ended"] is False


async def test_the_migration(test_engine, monkeypatch):  # noqa: F811
    from backend.app.core.config import settings
    from backend.app.migrations import m321_drukarmy_connection as m321

    # The migration helpers ask the configured dialect, as in a running install.
    monkeypatch.setattr(settings, "database_url", test_engine.url.render_as_string(hide_password=False))
    names = ["drukarmy_cloud_generation", *service._COLUMNS]
    shape = text(
        "SELECT column_name, data_type, character_maximum_length, is_nullable FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'users' AND column_name LIKE 'drukarmy%' ORDER BY 1"
    )
    async with test_engine.begin() as conn:
        fresh = (await conn.execute(shape)).all()
        assert [row[0] for row in fresh] == sorted(names)
        for name in names:
            await conn.exec_driver_sql(f"ALTER TABLE users DROP COLUMN {name}")
        await m321.upgrade(conn)
        await m321.upgrade(conn)
        assert (await conn.execute(shape)).all() == fresh
