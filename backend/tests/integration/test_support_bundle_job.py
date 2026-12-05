"""The manual support bundle is a download job: built in the background, saved by a one-time URL.

A bundle of a day of DEBUG log can take minutes to build; one request held open
for that long is cut by a reverse proxy's timeout (a 504 with nothing saved). The
page starts a job, follows it, and hands the ready file to the browser's own
download (``services/media_downloads``, kind ``support``).
"""

from __future__ import annotations

import asyncio
import io
import uuid
import zipfile
from types import SimpleNamespace

import pytest

from backend.app.api.routes import media_downloads as routes, support as support_routes
from backend.app.services import media_downloads, support_pack
from backend.app.services.log_reader import LogReadDeadlineExceeded
from backend.app.services.log_window import LogWindow
from backend.app.services.media_downloads import media_download_runtime
from backend.tests.integration.test_media_download_jobs import (  # noqa: F401 -- the fixture is autouse here too
    _patient_authority,
    _until,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

BASE = "/api/v1/support/bundle-jobs"


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("support-info.json", "{}")
    return buffer.getvalue()


@pytest.fixture
async def bundle(monkeypatch, tmp_path):
    """Debug logging on, the data directory in ``tmp_path`` and a builder that writes a small pack."""
    monkeypatch.setattr(routes.settings, "base_dir", tmp_path)
    monkeypatch.setattr(media_downloads, "_base_reserve", lambda _usage: 0)
    monkeypatch.setattr(support_pack, "_BUSY_WAIT_SECONDS", 0.01)
    media_download_runtime.reopen()
    media_download_runtime.root = tmp_path / "media-downloads"

    async def debug_on(_db):
        return True, None

    monkeypatch.setattr(support_routes, "_get_debug_setting", debug_on)

    box = SimpleNamespace(calls=[], failures=[], hold=None, entered=asyncio.Event(), cancelled=False)

    async def build(**kwargs):
        box.calls.append(kwargs)
        if box.failures:
            raise box.failures.pop(0)
        box.entered.set()
        if box.hold is not None:
            try:
                await box.hold.wait()
            except asyncio.CancelledError:
                box.cancelled = True
                raise
        directory = support_pack.packs_dir() / uuid.uuid4().hex
        directory.mkdir(parents=True)
        (directory / support_pack.PACK_MARKER).write_text("")
        path = directory / support_pack.PACK_NAME
        path.write_bytes(_zip_bytes())
        return support_pack.SupportPack(
            path, directory, path.stat().st_size, "00", LogWindow(None, None, False, None, 0)
        )

    monkeypatch.setattr(support_pack, "build_support_pack", build)
    try:
        yield box
    finally:
        if box.hold is not None:
            box.hold.set()
        assert await media_download_runtime.quiesce(5)
        media_download_runtime.reopen()
        media_download_runtime.root = None


def _packs_left() -> list[str]:
    root = support_pack.packs_dir()
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


async def _start(client, query: str = ""):
    response = await client.post(f"{BASE}{query}")
    assert response.status_code == 202, response.text
    return response.json()


async def test_the_bundle_is_built_by_a_job_and_saved_by_a_one_time_url(async_client, bundle):
    created = await _start(async_client)
    assert created["kind"] == "support" and created["requested"] == 1 and created["as_zip"] is False

    ready = await _until(async_client, f"{BASE}/{created['job_id']}")
    assert ready["phase"] == "ready", ready
    assert ready["filename"].startswith("bamdude-support-") and ready["filename"].endswith(".zip")

    minted = await async_client.post(f"{BASE}/{created['job_id']}/download-token", json={})
    assert minted.status_code == 200, minted.text
    answer = await async_client.get(minted.json()["url"], headers={"Authorization": ""})
    assert answer.status_code == 200
    assert answer.content == _zip_bytes()
    assert answer.headers["content-type"] == "application/zip"
    # The pack's own directory went once its ZIP was in the job's scratch.
    assert _packs_left() == []


async def test_the_build_is_the_manual_downloads(async_client, bundle, printer_factory):
    printer = await printer_factory()
    created = await _start(async_client, f"?mqtt_printer_ids={printer.id}")
    await _until(async_client, f"{BASE}/{created['job_id']}")

    call = bundle.calls[-1]
    assert call["purpose"] == "download"
    assert call["max_zip_bytes"] is None
    assert list(call["mqtt_printer_ids"]) == [printer.id]


async def test_without_debug_logging_no_job_starts(async_client, bundle, monkeypatch):
    async def debug_off(_db):
        return False, None

    monkeypatch.setattr(support_routes, "_get_debug_setting", debug_off)

    response = await async_client.post(BASE)

    assert response.status_code == 400
    assert bundle.calls == []


async def test_a_busy_builder_is_waited_for(async_client, bundle):
    bundle.failures = [support_pack.PackBusy(), support_pack.PackBusy()]
    created = await _start(async_client)

    ready = await _until(async_client, f"{BASE}/{created['job_id']}")

    assert ready["phase"] == "ready"
    assert len(bundle.calls) == 3


@pytest.mark.parametrize(
    ("failure", "status"),
    [(LogReadDeadlineExceeded(), "build_timeout"), (RuntimeError("boom"), "build_failed")],
)
async def test_a_build_that_fails_fails_the_job(async_client, bundle, failure, status):
    bundle.failures = [failure]
    created = await _start(async_client)

    failed = await _until(async_client, f"{BASE}/{created['job_id']}")

    assert failed["phase"] == "failed"
    assert [f["status"] for f in failed["failures"]] == [status]
    assert _packs_left() == []


async def test_cancelling_stops_the_build_and_leaves_nothing(async_client, bundle):
    bundle.hold = asyncio.Event()
    created = await _start(async_client)
    await asyncio.wait_for(bundle.entered.wait(), 5)

    response = await async_client.delete(f"{BASE}/{created['job_id']}")
    assert response.status_code == 200

    done = await _until(async_client, f"{BASE}/{created['job_id']}")
    assert done["phase"] == "cancelled"
    assert bundle.cancelled is True
    assert _packs_left() == []
    root = media_download_runtime.root
    assert not root.exists() or list(root.iterdir()) == []


async def test_a_reopened_page_finds_its_job(async_client, bundle):
    created = await _start(async_client)
    await _until(async_client, f"{BASE}/{created['job_id']}")

    listed = (await async_client.get(BASE)).json()["jobs"]

    assert [job["job_id"] for job in listed] == [created["job_id"]]
