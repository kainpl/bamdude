"""A library file service that cannot take work answers 503 with what to do, before a byte is written.

Narrow spec «library file service unavailable», step 1 (vault 60-specs). Every door a person adds a file through
asks the service first (upload, ZIP, printer import, calibration, the 3MF door the imports share), so a refused
file leaves nothing in storage; the two doors that turn any error into a 500 let the refusal through. The real
broker's death is exercised here too: one line names how nats-server ended, a stop after it lets the rest of
BamDude's shutdown run, and the next start recovers.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import tempfile
import zipfile

import pytest
from sqlalchemy import func, select

from backend.app.api.routes.library import get_library_files_dir, save_3mf_bytes_to_library
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.services import library_file_runtime as lfr, local_worker_broker as lwb
from backend.app.services.library_file_runtime import LibraryFileServiceUnavailable
from backend.app.services.local_worker_broker import LocalWorkerBroker
from backend.tests.integration.test_library_dedup import _3mf, isolated_archive_dir  # noqa: F401

pytestmark = pytest.mark.integration

CODE = "library_file_service_unavailable"
EN = (
    "The background file service is not running. Try again in a minute; if it still fails, restart BamDude – "
    "the Information page shows why."
)
UK = (
    "Фоновий сервіс файлів не працює. Спробуйте за хвилину; якщо не допоможе – перезапустіть BamDude, причину "
    "видно на сторінці «Інформація»."
)


class Stopped:
    """The module runtime of a service that cannot take work (its broker lost, or its worker restarting)."""

    ready, closed = False, False

    def health(self):
        return {"state": "unavailable", "reason": "broker_disconnected"}


@pytest.fixture
def stopped(monkeypatch):
    monkeypatch.setattr(lfr, "runtime", Stopped())


def files_in(path):
    return {p for p in path.rglob("*") if p.is_file()}


def upload(name="model.3mf", content=None):
    return {"file": (name, content if content is not None else _3mf(), "application/octet-stream")}


async def test_an_upload_is_refused_503_in_the_readers_language_and_writes_nothing(
    async_client, db_session, isolated_archive_dir, stopped
):
    before = files_in(get_library_files_dir())
    english = await async_client.post("/api/v1/library/files", files=upload())
    assert english.status_code == 503
    assert english.json()["detail"] == {"error": CODE, "message": EN}
    ukrainian = await async_client.post("/api/v1/library/files", files=upload(), headers={"X-BamDude-Language": "uk"})
    assert ukrainian.json()["detail"] == {"error": CODE, "message": UK}
    assert files_in(get_library_files_dir()) == before
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 0


async def test_an_upload_to_a_share_writes_nothing_on_the_share(async_client, db_session, tmp_path, stopped):
    share = tmp_path / "share"
    share.mkdir()
    folder = LibraryFolder(name="nas", is_external=True, external_path=str(share), external_readonly=False)
    db_session.add(folder)
    await db_session.commit()
    response = await async_client.post(f"/api/v1/library/files?folder_id={folder.id}", files=upload())
    assert response.status_code == 503
    assert list(share.iterdir()) == []


async def test_the_3mf_door_of_the_imports_writes_nothing(db_session, isolated_archive_dir, tmp_path, stopped):
    share = tmp_path / "share"
    share.mkdir()
    folder = LibraryFolder(name="nas", is_external=True, external_path=str(share), external_readonly=False)
    db_session.add(folder)
    await db_session.commit()
    before = files_in(get_library_files_dir())
    for target in (None, folder):
        with pytest.raises(LibraryFileServiceUnavailable):
            await save_3mf_bytes_to_library(db_session, content=_3mf(), filename="clip.3mf", folder=target)
    assert files_in(get_library_files_dir()) == before
    assert list(share.iterdir()) == []


async def test_a_zip_is_refused_before_it_is_received_or_its_folder_made(
    async_client, db_session, isolated_archive_dir, stopped, monkeypatch
):
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", lambda *a, **k: pytest.fail("the archive was received"))
    archive = _3mf()  # any ZIP: it is never opened
    response = await async_client.post(
        "/api/v1/library/files/extract-zip?create_folder_from_zip=true", files=upload("set.zip", archive)
    )
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == CODE
    assert await db_session.scalar(select(func.count()).select_from(LibraryFolder)) == 0


async def test_a_printer_import_is_refused_before_the_first_file_is_read(
    async_client, printer_factory, stopped, monkeypatch
):
    from backend.app.api.routes import printers as printer_routes

    printer = await printer_factory()

    class Unread:
        async def read_bytes(self, path):
            pytest.fail("a file was read from the printer")

    monkeypatch.setattr(printer_routes, "transport_for", lambda *a, **k: Unread())
    response = await async_client.post(
        f"/api/v1/printers/{printer.id}/files/import-to-library", json={"paths": ["/cache/a.3mf"]}
    )
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == CODE


async def test_a_calibration_slice_is_refused_before_it_is_written(isolated_archive_dir, stopped):
    from backend.app.services.calibration_service import _persist_calibration_slice_to_library

    before = files_in(get_library_files_dir())
    with pytest.raises(LibraryFileServiceUnavailable):
        await _persist_calibration_slice_to_library(
            content=_3mf(),
            filename="calib.gcode.3mf",
            user_id=None,
            print_time_seconds=None,
            filament_used_g=None,
            filament_used_mm=None,
        )
    assert files_in(get_library_files_dir()) == before


async def test_the_upload_doors_catch_all_lets_the_refusal_through(async_client, isolated_archive_dir, monkeypatch):
    """The service went away after the check (a race): still the 503, never «500 Upload failed»."""

    class Gone:
        async def hash(self, path, **kwargs):
            raise LibraryFileServiceUnavailable("library file service unavailable")

    monkeypatch.setattr(lfr, "get_library_file_runtime", lambda: Gone())
    response = await async_client.post("/api/v1/library/files", files=upload())
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == CODE


async def test_a_files_own_failure_stays_a_500_of_that_upload(async_client, isolated_archive_dir, monkeypatch):
    """A worker that died on this file with the broker serving is not «the service is not running»."""

    class DiedOnTheFile:
        async def hash(self, path, **kwargs):
            raise RuntimeError("library file service unavailable")

    monkeypatch.setattr(lfr, "get_library_file_runtime", lambda: DiedOnTheFile())
    response = await async_client.post("/api/v1/library/files", files=upload())
    assert response.status_code == 500
    assert response.json()["detail"].startswith("Upload failed")


async def test_the_zip_doors_catch_all_lets_the_refusal_through(async_client, isolated_archive_dir, monkeypatch):
    def gone(*args, **kwargs):
        raise LibraryFileServiceUnavailable("library file service unavailable")

    archive = upload("set.zip", _3mf())  # built before ZipFile is replaced
    monkeypatch.setattr(zipfile, "ZipFile", gone)
    response = await async_client.post("/api/v1/library/files/extract-zip", files=archive)
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == CODE


# -- the real broker ---------------------------------------------------------------------------------------------


def kill(pid: int) -> None:
    os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


async def until(condition, seconds=10.0):
    for _ in range(int(seconds / 0.05)):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the condition never held")


def lines(caplog, text):
    return [r for r in caplog.records if text in r.getMessage()]


async def test_a_dead_broker_is_logged_with_its_exit_code_stopped_without_raising_and_recovered(tmp_path, caplog):
    root = tmp_path / ".cache" / "preview-service"
    owner = LocalWorkerBroker(root)
    await owner.start()
    pid = owner.server.pid
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        kill(pid)
        await until(lambda: lines(caplog, "Local worker broker lost"))
        [lost] = lines(caplog, "Local worker broker lost")
        assert f"pid={pid}" in lost.getMessage()
        assert "exited with code" in lost.getMessage()
        assert str(owner.server.log_path) in lost.getMessage()
        assert owner.token not in caplog.text
        await owner.stop()  # NatsServer.stop() refuses a dead child; this stop must not
    assert owner.server is None and owner.nc is None and owner.containment is None
    assert lines(caplog, "already exited at stop")
    caplog.clear()
    again = LocalWorkerBroker(root)
    with caplog.at_level(logging.WARNING, logger=lwb.__name__):
        await again.start()
        try:
            assert again.server.recovered_generation is not None
            assert again.nc.is_connected
        finally:
            await again.stop()
    assert lines(caplog, "Local worker broker lost") == []  # our own stop says nothing


async def test_a_lost_broker_stops_the_library_service_with_one_line_and_a_503(
    library_worker, async_client, caplog, monkeypatch
):
    monkeypatch.setattr(lwb, "_owner", library_worker.broker)
    assert lwb.get_local_worker_broker_health() == {"state": "ready", "reason": None}
    with caplog.at_level(logging.WARNING):
        kill(library_worker.broker.server.pid)
        await until(lambda: library_worker.health()["reason"] == "broker_disconnected")
        assert lwb.get_local_worker_broker_health() == {"state": "unavailable", "reason": "disconnected"}
        response = await async_client.post("/api/v1/library/files", files=upload())
        await until(lambda: lines(caplog, "Local worker broker lost"))
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == CODE
    assert len(lines(caplog, "lost the local worker broker")) == 1
    assert len(lines(caplog, "Local worker broker lost")) == 1
    assert library_worker.broker.token not in caplog.text


async def test_a_failed_start_beside_a_live_broker_says_startup_failed_and_no_loss(tmp_path, caplog, monkeypatch):
    broker = LocalWorkerBroker(tmp_path / ".cache" / "preview-service")
    await broker.start()
    try:
        runtime = lfr.LibraryFileRuntime(tmp_path, broker)

        async def broken_launch():
            raise RuntimeError("library file worker exited")

        monkeypatch.setattr(runtime, "launch", broken_launch)
        with caplog.at_level(logging.WARNING):
            with pytest.raises(RuntimeError):
                await runtime.start()
            await asyncio.sleep(0.2)  # time for any close callback to land
        assert runtime.health() == {"state": "unavailable", "reason": "startup_failed"}
        assert lines(caplog, "lost the local worker broker") == []
        assert broker.nc.is_connected
    finally:
        await broker.stop()
