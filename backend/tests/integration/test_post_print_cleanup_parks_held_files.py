"""The post-print cleanup parks a file another job needs (spec reprint-from-printer-storage §4).

Driven through the real ``on_print_complete`` on the swap rig (its own database, the run bound); the
card is ``printer_file_doubles.FakeCard`` behind every ``bambu_ftp`` call, and the file guard runs for
real on an IDLE observation.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from backend.app import main
from backend.app.core import database
from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_file_record import PrinterFileRecord
from backend.app.models.queue_source import QueueSource
from backend.app.services import bambu_ftp, printer_file_guard as guard, printer_file_reuse as reuse
from backend.app.services.printer_file_reuse import ENDED, PARKED, STARTED
from backend.tests.integration.printer_file_doubles import NOW, FakeCard, FakeTunnel
from backend.tests.integration.swap_terminal_support import an_execution, make_rig  # noqa: F401

SHA = "ab" * 32  # an_execution's source and content hash
ROOT, CACHE, BBL = "/job.3mf", "/cache/job.3mf", "/cache/1_job.bbl"


@pytest.fixture
async def rig(make_rig, monkeypatch):  # noqa: F811
    real_spawn = main.spawn_background_task
    built = await make_rig(require_plate_clear=False, swap_mode=False)

    def spawn(coro, *, name):
        task = real_spawn(coro, name=name)
        built.tasks.append(task)
        return task

    monkeypatch.setattr(main, "spawn_background_task", spawn)
    card = FakeCard()
    for name, fake in {
        "delete_file_async": card.delete,
        "download_file_bytes_async": card.download_bytes,
        "list_files_async": card.list_plain,
        "list_files_checked_async": card.list_checked,
        "rename_file_async": card.rename,
        "upload_bytes_async": card.upload_bytes,
    }.items():
        monkeypatch.setattr(bambu_ftp, name, fake)
    state = SimpleNamespace(connected=True, state="IDLE", gcode_file=None, subtask_name=None)
    monkeypatch.setattr(guard.printer_manager, "peek_status", lambda _: (state, 1.0, False))
    monkeypatch.setattr(main, "expected_print_archive", lambda *_a, **_k: None)
    monkeypatch.setattr(main, "printer_has_expected_print", lambda *_a, **_k: False)
    reuse._locks.clear()
    reuse._reservations.clear()
    built.card = card
    yield built
    reuse._reservations.clear()


async def a_print(rig, *, delete_mode=True, record=True, storage="external") -> int:
    """Our run of ``job.3mf``, uploaded and started: its archive names the upload, its record is STARTED."""
    async with rig.db() as db:
        await db.execute(update(Printer).where(Printer.id == rig.printer_id).values(cleanup_after_print=delete_mode))
        await db.commit()
    archive_id, _item = await an_execution(rig, name="job")
    async with rig.db() as db:
        archive = await db.get(PrintArchive, archive_id)
        archive.extra_data = {
            **(archive.extra_data or {}),
            "dispatch_intent": {"version": 1, "remote_filename": "job.3mf"},
        }
        identity = archive.recovery_identity
        await db.commit()
    if storage == "external":
        rig.card.put(ROOT)
        rig.card.put(BBL)
        rig.card.contents[BBL] = json.dumps({"auto_recovery": True, "file path": "/sdcard/job.3mf"}).encode()
    if record:
        rid = await reuse.write_upload_obligation(
            rig.printer_id,
            storage,
            ROOT,
            archive_id=archive_id,
            archive_identity=identity,
            source_hash=SHA,
            content_hash=SHA,
        )
        await reuse.cas(
            rid, expect={}, state=STARTED, proof_size=100, proof_mtime=NOW, proof_mtime_quality="year_inferred"
        )
    return archive_id


async def a_hold(rig) -> None:
    """Another pending job of this printer prints the same bytes."""
    async with rig.db() as db:
        source = QueueSource(
            sha256=SHA, size_bytes=1, relative_path="queue/objects/ab/a.3mf", format="3mf", state="ready"
        )
        db.add(source)
        await db.flush()
        db.add(PrintQueueItem(queue_id=rig.queue_id, status="pending", position=9, queue_source_id=source.id))
        await db.commit()


async def finish(rig) -> None:
    await main.on_print_complete(rig.printer_id, {"status": "completed", "subtask_id": "81", "subtask_name": "job"})
    while rig.tasks or any(not t.done() for t in reuse._idle_tasks.values()):
        running, rig.tasks[:] = list(rig.tasks), []
        running += [t for t in reuse._idle_tasks.values() if not t.done()]
        await asyncio.gather(*running, return_exceptions=True)


async def records():
    async with database.async_session() as s:
        return (await s.execute(select(PrinterFileRecord).order_by(PrinterFileRecord.id))).scalars().all()


async def test_live_end_is_written_before_the_cleanup(rig, monkeypatch):
    archive_id = await a_print(rig)
    seen = []
    real = reuse.after_print

    async def spy(target, record_id, **kw):
        seen.append((await reuse.load(record_id)).state)
        return await real(target, record_id, **kw)

    monkeypatch.setattr(reuse, "after_print", spy)
    await finish(rig)
    assert seen == [ENDED]
    assert archive_id


async def test_delete_mode_with_a_hold_parks_and_neutralises_the_bbl(rig):
    await a_print(rig, delete_mode=True)
    await a_hold(rig)
    await finish(rig)
    assert CACHE in rig.card.files and ROOT not in rig.card.files
    bbl = json.loads(rig.card.contents[BBL])
    assert bbl["auto_recovery"] is False and bbl["file path"] == "/sdcard/cache/job.3mf"
    [record] = await records()
    assert (record.path, record.state) == (CACHE, PARKED)


async def test_delete_mode_without_a_hold_deletes_as_today(rig):
    await a_print(rig, delete_mode=True)
    await finish(rig)
    assert ROOT not in rig.card.files and CACHE not in rig.card.files
    assert BBL not in rig.card.files  # today's /cache sweep in delete mode
    assert await records() == []


async def test_keep_mode_parks_and_records(rig):
    await a_print(rig, delete_mode=False)
    await finish(rig)
    assert CACHE in rig.card.files and ROOT not in rig.card.files
    [record] = await records()
    assert (record.path, record.state) == (CACHE, PARKED)


async def test_internal_with_a_hold_keeps_in_place(rig, monkeypatch):
    tunnel = FakeTunnel()
    tunnel.put("job.3mf")
    monkeypatch.setattr("backend.app.services.printer_files.factory.transport_for", lambda *_a, **_k: tunnel)
    monkeypatch.setattr(
        "backend.app.utils.printer_storage.storage_capability_for",
        lambda *_a, **_k: {"print_target": "internal", "can_browse_internal": False},
    )
    await a_print(rig, delete_mode=True, storage="internal")
    await a_hold(rig)
    await finish(rig)
    assert "job.3mf" in tunnel.files and tunnel.deleted == []
    [record] = await records()
    assert (record.path, record.state) == (ROOT, PARKED)


async def test_lock_wait_counts_against_the_budget(rig, monkeypatch):
    monkeypatch.setattr(main, "_POST_PRINT_CLEANUP_BUDGET", 0.3)
    await a_print(rig, delete_mode=True)
    await a_hold(rig)
    lock = reuse._locks.setdefault(rig.printer_id, asyncio.Lock())
    await lock.acquire()
    try:
        await finish(rig)
    finally:
        lock.release()
    assert ROOT in rig.card.files and not rig.card.renames()
    [record] = await records()
    assert record.state == ENDED  # the sweep settles it once the lock is free


async def test_a_reservation_after_the_park_does_not_skip_the_record(rig):
    await a_print(rig, delete_mode=True)
    await a_hold(rig)
    real = rig.card.rename

    async def rename(*a, may_run=None, **k):
        moved = await real(*a, may_run=may_run, **k)
        reuse.reserve(rig.printer_id, "job.3mf", 999)  # the next dispatch, the instant after the RENAME
        return moved

    rig.card.rename = rename
    await finish(rig)
    [record] = await records()
    assert (record.path, record.state) == (CACHE, PARKED)


async def test_no_record_behaves_as_today(rig):
    await a_print(rig, delete_mode=False, record=False)
    await finish(rig)
    assert CACHE in rig.card.files and ROOT not in rig.card.files
    assert await records() == []
