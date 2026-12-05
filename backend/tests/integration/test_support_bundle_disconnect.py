"""The manual support bundle's pack directory is removed however the response ends.

The pack is a file in ``<data>/support-packs/<uuid>/``; the response owns it. A
client that goes away before the first body chunk never starts the streaming
generator, so a ``finally`` inside the generator alone would leave the
directory behind until the next restart's sweep.
"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from starlette.requests import ClientDisconnect

from backend.app.api.routes import support
from backend.app.services.support_pack import SupportPack


def _pack(tmp_path: Path) -> SupportPack:
    directory = tmp_path / "support-packs" / "p1"
    directory.mkdir(parents=True)
    path = directory / "bamdude-support.zip"
    path.write_bytes(b"PK\x03\x04" + b"x" * 300_000)
    return SupportPack(path=path, directory=directory, size=path.stat().st_size, sha256="0", log_window=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [OSError("Client disconnected"), asyncio.CancelledError()])
async def test_pack_removed_when_client_leaves_before_the_body(tmp_path, failure):
    pack = _pack(tmp_path)
    response = support._bundle_response(pack, "b.zip")
    with pytest.raises((ClientDisconnect, OSError, asyncio.CancelledError)):
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), AsyncMock(side_effect=failure))
    assert not pack.directory.exists()


@pytest.mark.asyncio
async def test_pack_removed_after_disconnect_during_stream(tmp_path):
    """Older HTTP servers: the disconnect listener cancels the stream."""
    pack = _pack(tmp_path)
    response = support._bundle_response(pack, "b.zip")
    started = asyncio.Event()

    async def receive():
        await started.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            started.set()
            await asyncio.sleep(0)

    await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)
    assert started.is_set()
    assert not pack.directory.exists()


@pytest.mark.asyncio
async def test_pack_removed_after_a_complete_download(tmp_path):
    pack = _pack(tmp_path)
    response = support._bundle_response(pack, "b.zip")
    body = bytearray()

    async def send(message):
        if message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    await response({"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), send)
    assert len(body) == pack.size
    assert not pack.directory.exists()
