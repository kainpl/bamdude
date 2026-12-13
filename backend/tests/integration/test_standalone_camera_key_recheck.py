"""A standalone camera's API-key stream ends when the key's authority does (upstream #3707).

The printer camera's header streams are proven in ``test_connector_camera_recheck``; a standalone
camera's stream reaches ``live_authority`` the same way, with the key it was opened with bound to
the view. Disabling, rewriting or deleting the key, or taking the owner's camera right, ends it.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from backend.app.services import camera_fanout, live_authority
from backend.app.services.connector_runtime import connector_runtime
from backend.tests.integration.test_connector_camera_recheck import (
    JPEG,
    REVOCATION_SECONDS,
    change_authority,
    principal,
    runtime,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
async def clean(monkeypatch, tmp_path):
    from backend.tests import conftest as shared_fixtures

    # As in test_connector_camera_recheck: concurrent sessions need a file database.
    monkeypatch.setattr(shared_fixtures, "TEST_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'standalone.db'}")
    connector_runtime._reset_for_tests()
    monkeypatch.setattr(live_authority, "RECHECK_SECONDS", 0.50)
    monkeypatch.setattr(live_authority, "CHECK_SECONDS", 1.0)
    monkeypatch.setattr(live_authority, "PROOF_SECONDS", 3.0)
    monkeypatch.setattr(camera_fanout, "_DISCONNECT_POLL_SECONDS", 0.025)
    yield
    await camera_fanout.shutdown_all_broadcasters()
    connector_runtime._reset_for_tests()


def _start(app, camera_id, raw):
    first = asyncio.Event()
    bodies = []
    response = SimpleNamespace(status_code=None)
    path = f"/api/v1/cameras/{camera_id}/stream"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"x-api-key", raw.encode())],
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }
    requested = False
    disconnected = asyncio.Event()

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            response.status_code = message["status"]
        elif message["type"] == "http.response.body" and message.get("body"):
            bodies.append((time.monotonic(), message["body"]))
            if response.status_code == 200 and JPEG in message["body"]:
                first.set()

    async def run():
        await app(scope, receive, send)
        return response

    return asyncio.create_task(run()), bodies, first


@pytest.mark.parametrize("change", ["disable", "rekey", "delete", "permissions", "owner_inactive"])
async def test_a_standalone_key_stream_ends_with_the_keys_authority(async_client, db_session, monkeypatch, change):
    created = await async_client.post(
        "/api/v1/cameras/", json={"name": "Shelf", "camera_type": "mjpeg", "url": "http://192.0.2.50/stream"}
    )
    assert created.status_code == 201, created.text
    camera_id = created.json()["id"]
    raw, key, owner, group = await principal(db_session)
    runtime(monkeypatch)

    task, bodies, first = _start(async_client._transport.app, camera_id, raw)
    try:
        await asyncio.wait_for(first.wait(), 5)
        committed_at = await change_authority(db_session, key, owner, group, None, change)
        response = await asyncio.wait_for(asyncio.shield(task), REVOCATION_SECONDS)
        assert response.status_code == 200
        assert all(at < committed_at + REVOCATION_SECONDS for at, _ in bodies)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_standalone_key_stream_runs_while_the_key_holds(async_client, db_session, monkeypatch):
    created = await async_client.post(
        "/api/v1/cameras/", json={"name": "Shelf", "camera_type": "mjpeg", "url": "http://192.0.2.50/stream"}
    )
    camera_id = created.json()["id"]
    raw, *_ = await principal(db_session)
    runtime(monkeypatch)

    task, bodies, first = _start(async_client._transport.app, camera_id, raw)
    try:
        await asyncio.wait_for(first.wait(), 5)
        await asyncio.sleep(1.5)  # three rechecks
        assert not task.done()
        assert len(bodies) > 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_standalone_key_stream_ends_at_the_printers_lease(async_client, db_session, monkeypatch):
    """The lease a printer camera's key stream runs on: rechecks never renew it."""
    from backend.app.api.routes import camera

    monkeypatch.setattr(camera, "API_KEY_STREAM_LEASE_SECONDS", 1.0)
    created = await async_client.post(
        "/api/v1/cameras/", json={"name": "Shelf", "camera_type": "mjpeg", "url": "http://192.0.2.50/stream"}
    )
    camera_id = created.json()["id"]
    raw, *_ = await principal(db_session)
    runtime(monkeypatch)

    task, _bodies, first = _start(async_client._transport.app, camera_id, raw)
    try:
        await asyncio.wait_for(first.wait(), 5)
        response = await asyncio.wait_for(asyncio.shield(task), REVOCATION_SECONDS)
        assert response.status_code == 200
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
