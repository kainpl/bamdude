"""A rejected/failed restore must keep the previous database's key and identity."""

import asyncio
import io
import json
import sqlite3
import tempfile
import threading
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import anyio
import pytest
from fastapi import HTTPException, UploadFile

from backend.app.api.routes import settings as route


@pytest.fixture(autouse=True)
def isolated_measurement_buffer(monkeypatch):
    from backend.app.services import measurement_buffer as measurements

    # Restore must really retire its buffer, without retiring later tests' owner.
    monkeypatch.setattr(measurements, "measurement_buffer", measurements.MeasurementBuffer())


def upload(tmp_path, *, damaged=False, migration_level=41):
    source = tmp_path / "source.db"
    if damaged:
        source.write_bytes(b"corrupt")
    else:
        with closing(sqlite3.connect(source)) as db:
            db.executescript(
                "CREATE TABLE printers(id INTEGER PRIMARY KEY); CREATE TABLE settings(key TEXT,value TEXT);"
            )
            # A deliberately minimal supported-level fixture: imports are
            # injected below. Real historical schema lives in the G02 fixtures.
            if migration_level is not None:
                db.execute("CREATE TABLE _migrations(version INTEGER)")
                db.execute("INSERT INTO _migrations VALUES (?)", (migration_level,))
                db.commit()
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.write(source, "bamdude.db")
        archive.writestr(".mfa_encryption_key", b"backup-key")
        archive.writestr(".install_id", b"backup-identity")
        archive.write(source, "zigbee/zigbee.db")
        archive.writestr("archive/restored.3mf", b"restored-model")
        archive.writestr("icons/", b"")
    payload.seek(0)
    return UploadFile(file=payload, filename="backup.zip")


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [21, None])
async def test_unsupported_pg_source_refuses_before_drains_and_file_work(tmp_path, monkeypatch, level):
    from backend.app.services.backup_files import FileRestore

    monkeypatch.setattr("backend.app.core.db_dialect.is_sqlite", lambda: False)
    prepare = Mock()
    drain = AsyncMock()
    monkeypatch.setattr(FileRestore, "prepare", prepare)
    monkeypatch.setattr(route, "_quiesce_part_render", drain)
    db = AsyncMock()
    with pytest.raises(HTTPException) as caught:
        await route.restore_backup(file=upload(tmp_path, migration_level=level), db=db, _=None)
    assert caught.value.status_code == 400
    assert caught.value.detail["error"] == "sqlite_source_below_supported_level"
    assert "COPY" in caught.value.detail["message"]
    prepare.assert_not_called()
    drain.assert_not_awaited()
    db.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_copy_failure_is_a_clear_400_before_drain(tmp_path, monkeypatch):
    from backend.app.core import sqlite_import_source
    from backend.app.services.backup_files import FileRestore

    monkeypatch.setattr("backend.app.core.db_dialect.is_sqlite", lambda: False)
    prepare = Mock()
    drain = AsyncMock()
    monkeypatch.setattr(FileRestore, "prepare", prepare)
    monkeypatch.setattr(route, "_quiesce_part_render", drain)
    monkeypatch.setattr(sqlite_import_source.shutil, "copyfile", Mock(side_effect=OSError(28, "private-temp-path")))
    db = AsyncMock()
    with pytest.raises(HTTPException) as caught:
        await route.restore_backup(file=upload(tmp_path), db=db, _=None)
    assert caught.value.status_code == 400
    assert caught.value.detail["error"] == "sqlite_source_read_failed"
    assert "temporary directory" in caught.value.detail["message"]
    assert "private-temp-path" not in caught.value.detail["message"]
    prepare.assert_not_called()
    drain.assert_not_awaited()
    db.close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
async def test_obico_drain_refusal_precedes_any_live_database_or_file_swap(tmp_path, monkeypatch, raises):
    from backend.app.services.backup_files import FileRestore

    live = tmp_path / "held-live"
    live.mkdir()
    sentinel = live / "keep.jpg"
    sentinel.write_bytes(b"unchanged")
    monkeypatch.setenv("DATA_DIR", str(live))
    monkeypatch.setattr(route, "_quiesce_part_render", AsyncMock())
    monkeypatch.setattr(route, "_quiesce_library_previews", AsyncMock())
    monkeypatch.setattr("backend.app.mcp_server.runtime.mcp_runtime.quiesce_for_restore", AsyncMock(return_value=True))
    stop = AsyncMock(return_value=False, side_effect=RuntimeError("stop failed") if raises else None)
    monkeypatch.setattr("backend.app.services.obico_detection.obico_detection_service.quiesce", stop)
    prepare = Mock()
    monkeypatch.setattr(FileRestore, "prepare", prepare)
    db = AsyncMock()
    with pytest.raises(HTTPException) as caught:
        await route.restore_backup(file=upload(tmp_path), db=db, _=None)
    assert caught.value.status_code == 409
    stop.assert_awaited_once()
    prepare.assert_not_called()
    db.close.assert_not_awaited()
    assert sentinel.read_bytes() == b"unchanged"


@pytest.mark.asyncio
async def test_corrupt_backup_is_rejected_before_service_or_database_changes(tmp_path, monkeypatch):
    stop = AsyncMock()
    monkeypatch.setattr(
        "backend.app.services.virtual_printer.virtual_printer_manager", SimpleNamespace(drain_for_restore=stop)
    )
    close = AsyncMock()
    monkeypatch.setattr("backend.app.core.database.close_all_connections", close)
    with pytest.raises(HTTPException) as caught:
        await route.restore_backup(file=upload(tmp_path, damaged=True), db=AsyncMock(), _=None)
    assert caught.value.status_code == 400
    stop.assert_not_awaited()
    close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["backup", "restore"])
async def test_staging_cleanup_stays_off_loop_and_owns_the_lock_until_finished(tmp_path, monkeypatch, operation):
    from backend.app.core import db_portable
    from backend.app.services import backup_files

    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    entered = asyncio.Event()
    release = threading.Event()
    cleanup_threads = []
    owned_paths = []
    output_zips = []

    class ObservedDirectory(tempfile.TemporaryDirectory):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            owned_paths.append(Path(self.name))

        def cleanup(self):
            thread = threading.get_ident()
            cleanup_threads.append(thread)
            loop.call_soon_threadsafe(entered.set)
            if thread != loop_thread:
                assert release.wait(10)
            return super().cleanup()

    monkeypatch.setattr(tempfile, "TemporaryDirectory", ObservedDirectory)
    if operation == "backup":
        mkstemp = tempfile.mkstemp

        def observe_zip(*args, **kwargs):
            descriptor, name = mkstemp(*args, **kwargs)
            if kwargs.get("suffix") == ".zip":
                output_zips.append(Path(name))
            return descriptor, name

        async def dump(_engine, _metadata, path):
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE fixture(id INTEGER)")

        monkeypatch.setattr(db_portable, "dump_to_sqlite", dump)
        monkeypatch.setattr(route, "_stage_files_and_pictures", AsyncMock())
        monkeypatch.setattr(tempfile, "mkstemp", observe_zip)
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "empty"))
        coro = route.create_backup_zip()
    else:
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("archive/example.3mf", b"staged content")
        coro = route.restore_backup(file=UploadFile(file=payload, filename="no-database.zip"), db=AsyncMock(), _=None)

    task = asyncio.create_task(coro)
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert cleanup_threads[0] != loop_thread
        assert owned_paths[0].is_dir()
        if operation == "backup":
            (zip_file,) = output_zips
            assert zip_file.is_file()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        with pytest.raises(backup_files.BackupBusyError):
            async with backup_files.exclusive_operation():
                pytest.fail("cleanup still owns the operation")
    finally:
        release.set()
        (result,) = await asyncio.gather(task, return_exceptions=True)
    assert isinstance(result, asyncio.CancelledError)
    assert not owned_paths[0].exists()
    assert all(not path.exists() for path in output_zips)
    async with backup_files.exclusive_operation():
        pass


@pytest.mark.parametrize("asgi_spec", ["2.0", "2.4"])
@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("success", 200),
        ("range", 206),
        ("invalid-range", 416),
        ("send-error", 200),
        ("cancel", 200),
        ("cancel-again-in-close", 200),
        ("cancel-scope", 200),
    ],
)
async def test_backup_response_releases_temporary_zip(tmp_path, monkeypatch, mode, status, asgi_spec):
    from backend.app.core import db_portable

    async def dump(_engine, _metadata, path):
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE fixture(id INTEGER)")

    monkeypatch.setattr(db_portable, "dump_to_sqlite", dump)
    monkeypatch.setattr(route, "_stage_files_and_pictures", AsyncMock())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "empty"))
    response = await route.create_backup(db=None, _=None)
    path = Path(response.path)
    with zipfile.ZipFile(path) as archive:
        assert "bamdude.db" in archive.namelist()

    headers = {
        "range": [(b"range", b"bytes=0-3")],
        "invalid-range": [(b"range", b"bytes=999999-")],
    }.get(mode, [])
    scope = {"type": "http", "method": "GET", "headers": headers, "asgi": {"spec_version": asgi_spec}}
    if mode == "success":
        scope["extensions"] = {"http.response.pathsend": {}}
    messages = []
    sending_body = asyncio.Event()
    closing_reader = asyncio.Event()
    finish_close = asyncio.Event()
    cancel_task = mode in {"cancel", "cancel-again-in-close"}

    if mode == "cancel-again-in-close":
        aclose = anyio.AsyncFile.aclose

        async def pause_close(reader):
            closing_reader.set()
            await finish_close.wait()
            await aclose(reader)

        monkeypatch.setattr(anyio.AsyncFile, "aclose", pause_close)

    async def receive():
        await anyio.sleep_forever()

    async def send(message):
        assert path.is_file()
        messages.append(message)
        if message["type"] == "http.response.body":
            if mode == "send-error":
                raise OSError("closed transport")
            if cancel_task:
                sending_body.set()
                await asyncio.Future()
            if mode == "cancel-scope":
                cancel_scope.cancel()
                await anyio.sleep_forever()

    with anyio.CancelScope() as cancel_scope:
        if cancel_task:
            task = asyncio.create_task(response(scope, receive, send))
            try:
                await asyncio.wait_for(sending_body.wait(), 5)
                task.cancel()
                if mode == "cancel-again-in-close":
                    await asyncio.wait_for(closing_reader.wait(), 5)
                    task.cancel()
                    await asyncio.sleep(0)
                    assert path.is_file()
                    assert not task.done()
            finally:
                finish_close.set()
                if not task.cancelling():
                    task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        elif mode == "send-error":
            with pytest.raises(OSError, match="closed transport"):
                await response(scope, receive, send)
        else:
            await response(scope, receive, send)

    assert not path.exists()
    assert messages[0]["type"] == "http.response.start"
    assert messages[0]["status"] == status
    if status in (200, 206):
        assert dict(messages[0]["headers"])[b"x-bamdude-schema-residual-objects"] == b"0"
        assert messages[1]["type"] == "http.response.body"
        assert messages[1]["body"].startswith(b"PK\x03\x04")
    if mode == "range":
        assert messages[1]["body"] == b"PK\x03\x04"


async def test_part_render_refusal_keeps_vps_retired_until_restart(tmp_path, monkeypatch):
    from backend.app.core.auth_runtime import auth_runtime
    from backend.app.services import library_scan, part_render_scheduler, virtual_printer
    from backend.app.services.backup_files import FileRestore
    from backend.app.services.credential_rollout import credential_rollout
    from backend.app.services.farm_startup_guard import farm_startup_guard
    from backend.app.services.git_backup import git_backup_service
    from backend.app.services.slice_dispatch import slice_dispatch
    from backend.app.services.virtual_printer.manager import VirtualPrinterInstance, VirtualPrinterManager

    manager = VirtualPrinterManager()
    vp = VirtualPrinterInstance(
        vp_id=7,
        name="Owned",
        mode="file_manager",
        model="N2S",
        access_code="12345678",
        serial_suffix="12345678",
        base_dir=tmp_path,
    )
    manager._instances[vp.id] = vp
    monkeypatch.setattr(virtual_printer, "virtual_printer_manager", manager)
    monkeypatch.setattr(farm_startup_guard, "active", False)
    for owner in (git_backup_service, slice_dispatch, library_scan, credential_rollout, auth_runtime):
        monkeypatch.setattr(owner, "quiesce_for_restore", AsyncMock(return_value=True))
    render_stop = AsyncMock(return_value=False)
    monkeypatch.setattr(part_render_scheduler, "stop_part_render_scheduler", render_stop)
    monkeypatch.setattr(part_render_scheduler, "scheduler", Mock(name="the running scheduler"))
    prepare, apply = Mock(), Mock()
    monkeypatch.setattr(FileRestore, "prepare", prepare)
    monkeypatch.setattr(FileRestore, "apply", apply)

    with pytest.raises(HTTPException) as refused:
        await route.restore_backup(file=upload(tmp_path), db=AsyncMock(), _=None)

    assert refused.value.status_code == 409
    render_stop.assert_awaited_once_with("restore")
    assert farm_startup_guard.restart_required
    assert manager._drain_task.done() and not manager._instances
    assert vp.activities.closed
    prepare.assert_not_called()
    apply.assert_not_called()
    sync = AsyncMock()
    monkeypatch.setattr(manager, "_sync_from_db_locked", sync)
    manager.set_session_factory(Mock(name="session_factory"))
    await manager.sync_from_db()
    sync.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("previous", [None, b"previous-key"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_failed_database_swap_restores_previous_key_and_keeps_identity(tmp_path, monkeypatch, previous, cancel):
    live = tmp_path / "live"
    (live / "zigbee").mkdir(parents=True)
    (live / "custom-archive").mkdir()
    (live / "custom-archive/old.3mf").write_bytes(b"old-model")
    (live / "icons").mkdir()
    (live / "icons/old.png").write_bytes(b"old-icon")
    key = live / ".mfa_encryption_key"
    if previous is not None:
        key.write_bytes(previous)
    (live / ".install_id").write_bytes(b"previous-identity")
    (live / "zigbee/zigbee.db").write_bytes(b"previous-network")
    monkeypatch.setenv("DATA_DIR", str(live))
    monkeypatch.setattr(route.app_settings, "base_dir", live)
    monkeypatch.setattr(route.app_settings, "archive_dir", live / "custom-archive")
    monkeypatch.setattr("backend.app.core.db_dialect.is_sqlite", lambda: False)
    monkeypatch.setattr(
        "backend.app.services.virtual_printer.virtual_printer_manager",
        SimpleNamespace(
            drain_for_restore=AsyncMock(
                return_value={"proxy_connections_cut": {}, "camera_leases_released": 0, "uploads_without_options": 0}
            )
        ),
    )
    monkeypatch.setattr("backend.app.services.print_scheduler.scheduler", SimpleNamespace(stop=Mock()))
    stop_plug_scheduler = AsyncMock()
    monkeypatch.setattr(
        "backend.app.services.smart_plug_manager.smart_plug_manager",
        SimpleNamespace(stop_scheduler=stop_plug_scheduler),
    )
    monkeypatch.setattr(
        "backend.app.services.notification_service.notification_service", SimpleNamespace(stop_digest_scheduler=Mock())
    )
    monkeypatch.setattr(
        "backend.app.services.background_dispatch.background_dispatch", SimpleNamespace(stop=AsyncMock())
    )
    monkeypatch.setattr("backend.app.core.database.close_all_connections", AsyncMock())

    async def failed_import(*args, acceptance=None):
        assert acceptance is None
        assert key.read_bytes() == b"backup-key"
        assert (live / "custom-archive/restored.3mf").read_bytes() == b"restored-model"
        assert not (live / "icons/old.png").exists()
        raise asyncio.CancelledError if cancel else RuntimeError("injected database failure")

    monkeypatch.setattr("backend.app.core.db_portable.import_sqlite_to_postgres", failed_import)
    session = AsyncMock()
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await route.restore_backup(file=upload(tmp_path), db=session, _=None)
    else:
        response = await route.restore_backup(file=upload(tmp_path), db=session, _=None)
        assert response.status_code == 500
    session.close.assert_awaited_once()
    # The plug scheduler's stop is a coroutine: it must be awaited, not merely called.
    stop_plug_scheduler.assert_awaited_once()
    assert (key.read_bytes() if key.exists() else None) == previous
    assert (live / ".install_id").read_bytes() == b"previous-identity"
    assert (live / "zigbee/zigbee.db").read_bytes() == b"previous-network"
    assert (live / "custom-archive/old.3mf").read_bytes() == b"old-model"
    assert not (live / "custom-archive/restored.3mf").exists()
    assert (live / "icons/old.png").read_bytes() == b"old-icon"
    assert not list(live.rglob(".bamdude-restore-*"))
    # Nothing was replaced: the slicer connector's old storage epoch stands, no fence for the next start.
    assert not (live / ".connector-restore-pending").exists()


@pytest.mark.asyncio
async def test_zip_write_failure_preserves_previous_backup(tmp_path, monkeypatch):
    live, output = tmp_path / "live", tmp_path / "backups"
    live.mkdir()
    output.mkdir()
    monkeypatch.setenv("DATA_DIR", str(live))
    monkeypatch.setattr(route.app_settings, "base_dir", live)
    monkeypatch.setattr(route.app_settings, "archive_dir", live / "custom-archive")
    monkeypatch.setattr(route.app_settings, "plate_calibration_dir", live / "plate_calibration")
    monkeypatch.setattr(route, "datetime", SimpleNamespace(now=lambda: datetime(2026, 9, 11)))

    async def dump(engine, metadata, destination):
        # The production exporter always writes SQLite. The queue-source stage
        # now reads that portable snapshot, so this focused ZIP-write test uses
        # the smallest valid snapshot rather than opaque placeholder bytes.
        with closing(sqlite3.connect(destination)) as db:
            db.execute(
                """CREATE TABLE queue_sources (
                    sha256 TEXT, size_bytes INTEGER, relative_path TEXT, format TEXT, state TEXT
                )"""
            )

    monkeypatch.setattr("backend.app.core.db_portable.dump_to_sqlite", dump)
    path, _ = await route.create_backup_zip(output)
    previous = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("injected ZIP write failure")

    monkeypatch.setattr(zipfile.ZipFile, "write", fail)
    with pytest.raises(OSError, match="injected"):
        await route.create_backup_zip(output)
    assert path.read_bytes() == previous
    assert list(output.iterdir()) == [path]


@pytest.mark.asyncio
async def test_copy_failure_aborts_before_database_swap(tmp_path, monkeypatch):
    from backend.app.services.backup_files import FileRestore

    def fail_copy(self):
        raise OSError("injected full disk")

    monkeypatch.setattr(FileRestore, "prepare", fail_copy)
    replace = AsyncMock()
    monkeypatch.setattr("backend.app.core.db_portable.import_sqlite_to_postgres", replace)
    session = AsyncMock()
    from backend.app import i18n

    # The card shows a failed restore's refusal: one the boundary words in the system language (audit 1.4.0 C53).
    monkeypatch.setattr(i18n, "_current_language", "uk")
    response = await route.restore_backup(file=upload(tmp_path), db=session, _=None)
    assert response.status_code == 500
    assert json.loads(response.body) == {
        "detail": "Не вдалося відновити резервну копію. Подробиці – у журналі сервера."
    }
    replace.assert_not_awaited()
    session.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_backup_and_restore_refuse_running_operation(tmp_path):
    from backend.app.services.backup_files import exclusive_operation

    async with exclusive_operation():
        for operation in (
            route.create_backup(db=AsyncMock(), _=None),
            route.restore_backup(file=upload(tmp_path), db=AsyncMock(), _=None),
        ):
            with pytest.raises(HTTPException) as caught:
                await operation
            assert caught.value.status_code == 409


@pytest.mark.asyncio
async def test_a_failed_backup_download_is_refused_in_the_system_language(monkeypatch):
    """Audit 1.4.0 C53 review r1: the backup card shows the refusal's text, so the 500 is a ``detail`` the boundary
    translates, never an English ``message`` of its own."""
    from backend.app import i18n

    async def broken(*_args, **_kwargs):
        raise RuntimeError("injected failure")

    monkeypatch.setattr(route, "create_backup_zip", broken)
    monkeypatch.setattr(i18n, "_current_language", "uk")
    response = await route.create_backup(db=AsyncMock(), _=None)
    assert response.status_code == 500
    assert json.loads(response.body) == {"detail": "Не вдалося створити резервну копію. Подробиці – у журналі сервера."}


@pytest.mark.asyncio
async def test_unreadable_source_fails_backup_instead_of_publishing_partial_zip(tmp_path, monkeypatch):
    from backend.app.services import backup_files

    live, output = tmp_path / "live", tmp_path / "backups"
    live.mkdir()
    output.mkdir()
    monkeypatch.setenv("DATA_DIR", str(live))
    monkeypatch.setattr(route.app_settings, "base_dir", live)
    monkeypatch.setattr(route.app_settings, "archive_dir", live / "archive")
    (live / "archive").mkdir()
    (live / "archive/model.3mf").write_bytes(b"model")

    async def dump(engine, metadata, destination):
        destination.write_bytes(b"synthetic db")

    def denied(*args):
        raise PermissionError("injected unreadable file")

    monkeypatch.setattr("backend.app.core.db_portable.dump_to_sqlite", dump)
    monkeypatch.setattr(backup_files, "copy_file", denied)
    with pytest.raises(PermissionError):
        await route.create_backup_zip(output)
    assert not list(output.iterdir())


@pytest.mark.asyncio
async def test_cancel_after_sqlite_commit_keeps_matching_new_files(tmp_path, monkeypatch):
    import threading

    from backend.app.core import db_portable

    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setenv("DATA_DIR", str(live))
    monkeypatch.setattr(route.app_settings, "base_dir", live)
    monkeypatch.setattr(route.app_settings, "archive_dir", live / "archive")
    monkeypatch.setattr(route.app_settings, "database_url", f"sqlite+aiosqlite:///{live / 'bamdude.db'}")
    monkeypatch.setattr("backend.app.core.database.close_all_connections", AsyncMock())
    original = db_portable._snapshot_sqlite
    copied, release = threading.Event(), threading.Event()

    def copy_then_wait(source, target):
        original(source, target)
        copied.set()
        assert release.wait(5)

    monkeypatch.setattr(db_portable, "_snapshot_sqlite", copy_then_wait)
    task = asyncio.create_task(route.restore_backup(file=upload(tmp_path), db=AsyncMock(), _=None))
    assert await asyncio.to_thread(copied.wait, 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    with closing(sqlite3.connect(live / "bamdude.db")) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name='printers'").fetchone() == ("printers",)
    assert (live / ".mfa_encryption_key").read_bytes() == b"backup-key"
    assert (live / "archive/restored.3mf").read_bytes() == b"restored-model"
    assert not list(live.rglob(".bamdude-restore-*"))


def _restore_reaches_the_workers(tmp_path, monkeypatch):
    """Every owner before the worker group answers quiet at once."""
    from backend.app.core.auth_runtime import auth_runtime
    from backend.app.services import library_scan, virtual_printer
    from backend.app.services.backup_files import FileRestore
    from backend.app.services.credential_rollout import credential_rollout
    from backend.app.services.farm_startup_guard import farm_startup_guard
    from backend.app.services.git_backup import git_backup_service
    from backend.app.services.slice_dispatch import slice_dispatch
    from backend.app.services.virtual_printer.manager import VirtualPrinterManager

    monkeypatch.setattr(virtual_printer, "virtual_printer_manager", VirtualPrinterManager())
    monkeypatch.setattr(farm_startup_guard, "active", False)
    for owner in (git_backup_service, slice_dispatch, library_scan, credential_rollout, auth_runtime):
        monkeypatch.setattr(owner, "quiesce_for_restore", AsyncMock(return_value=True))
    monkeypatch.setattr(FileRestore, "prepare", Mock())
    monkeypatch.setattr(FileRestore, "apply", Mock())


async def test_restore_closes_the_worker_group_before_assembly_is_read(tmp_path, monkeypatch):
    """Worker group spec §3: the group is closed right after admission closes, before the first member is read,
    so no restart cycle can start a member beside the restore."""
    from backend.app.services import worker_group
    from backend.app.services.assembly import runtime as assembly_runtime

    _restore_reaches_the_workers(tmp_path, monkeypatch)
    order = []

    async def close(cause, *, within):
        order.append(("close", cause, within))
        return True

    def assembly_quiesced():
        order.append(("assembly",))
        return False

    monkeypatch.setattr(worker_group.group, "close", close)
    monkeypatch.setattr(assembly_runtime, "assembly_quiesced", assembly_quiesced)
    with pytest.raises(HTTPException) as refused:
        await route.restore_backup(file=upload(tmp_path), db=AsyncMock(), _=None)
    assert refused.value.status_code == 409
    assert order == [("close", "restore", 60), ("assembly",)]


async def test_restore_refuses_409_while_the_cycle_holds(tmp_path, monkeypatch):
    from backend.app.services import worker_group
    from backend.app.services.assembly import runtime as assembly_runtime

    _restore_reaches_the_workers(tmp_path, monkeypatch)
    monkeypatch.setattr(worker_group.group, "close", AsyncMock(return_value=False))
    read = Mock(return_value=True)
    monkeypatch.setattr(assembly_runtime, "assembly_quiesced", read)
    with pytest.raises(HTTPException) as refused:
        await route.restore_backup(file=upload(tmp_path), db=AsyncMock(), _=None)
    assert refused.value.status_code == 409
    assert refused.value.detail == "Worker services are restarting; try the restore again in a minute"
    read.assert_not_called()


async def test_restore_stops_part_render_and_previews_through_the_group(monkeypatch):
    from backend.app.services import library_preview, library_preview_jobs, worker_group

    calls = []

    async def stop_member(name, cause, *, within=None):
        calls.append((name, cause, within))
        return True

    monkeypatch.setattr(worker_group.group, "stop_member", stop_member)
    monkeypatch.setattr(library_preview, "publication", library_preview.PublicationGate())
    await route._quiesce_part_render()
    assert await library_preview_jobs.quiesce_library_previews_for_restore(drain_seconds=30) is True
    assert calls == [
        ("part_render", "restore", None),
        ("library_preview_jobs", "restore", 30),
        ("preview", "restore", 30),
    ]
