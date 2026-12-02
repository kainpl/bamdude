"""A library upload reaches its library path off the event loop (P7 risk audit, 2026-11-08).

``store_library_upload`` is the one ingest of the browser's library upload and the slicer connector. It used to write
the whole body with a synchronous ``open(...).write`` on the loop: a 505 MiB file froze the whole server for about two
seconds (every request, socket push and MQTT callback), measured on a stand with the connector's cap at 512 MiB. It
now takes the upload from a staging file and moves it in (``_adopt_staged``, a copy across filesystems). The test makes
that move slow and counts what the loop does meanwhile.
"""

from __future__ import annotations

import asyncio
import io
import time
import zipfile
from pathlib import Path

import pytest

from backend.app.api.routes import library
from backend.app.core.config import settings as app_settings
from backend.tests.library_uploads import staged_upload

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

SLOW_WRITE = 0.6


def _3mf() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", b"<model/>")
    return buf.getvalue()


@pytest.fixture
def isolated_archive_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(app_settings, "archive_dir", str(tmp_path), raising=False)
    return tmp_path


async def test_the_upload_write_lets_the_event_loop_run(db_session, isolated_archive_dir, monkeypatch):
    real_adopt = library._adopt_staged
    writes = []

    def slow_adopt(path, staged):
        time.sleep(SLOW_WRITE)  # a large file copied across filesystems on a busy disk
        writes.append(staged)
        return real_adopt(path, staged)

    monkeypatch.setattr(library, "_adopt_staged", slow_adopt)
    ticks = 0
    done = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not done.is_set():
            await asyncio.sleep(0.02)
            ticks += 1

    beat = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    try:
        started = time.monotonic()
        result = await library.store_library_upload(
            db_session, filename="large.3mf", staged=staged_upload(_3mf()), target_folder=None
        )
        elapsed = time.monotonic() - started
    finally:
        done.set()
        await beat

    assert writes, "the slow write was not the one the upload used"
    assert result.outcome == "created"
    # On the loop, the ticker could not run during the write; off it, it keeps its ~50 beats a second.
    assert elapsed >= SLOW_WRITE and ticks >= int(SLOW_WRITE / 0.02 / 2), (ticks, elapsed)
