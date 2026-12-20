"""The record writers, the printer lock and the hold (spec reprint-from-printer-storage §2, §3).

Events write without the lock and always win; a move's writes are compare-and-set; an upload's
obligation replaces what lay under its path; the baseline needs the local size; the hold comes
from three sources and nothing else.
"""

from datetime import datetime

import pytest
from sqlalchemy import select

from backend.app.core import database
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_file_record import PrinterFileRecord
from backend.app.models.queue_source import QueueSource
from backend.app.services import printer_file_reuse as reuse
from backend.app.services.printer_file_reuse import ENDED, PARKED, STAGED, STARTED

NOW = datetime(2026, 12, 20, 10, 5)
SHA = "a" * 64


def entry(size, mtime=NOW, quality="year_inferred"):
    return {"size": size, "mtime": mtime, "mtime_quality": quality}


async def get(record_id: int) -> PrinterFileRecord | None:
    async with database.async_session() as s:
        return await s.get(PrinterFileRecord, record_id)


async def obligation(printer_id: int, path: str = "/A.3mf", archive_id: int = 5, **kw) -> int:
    return await reuse.write_upload_obligation(
        printer_id,
        kw.get("storage", "external"),
        path,
        archive_id=archive_id,
        archive_identity=kw.get("identity", "id-5"),
        source_hash=kw.get("source_hash", SHA),
        content_hash=kw.get("content_hash", "c" * 64),
    )


@pytest.fixture(autouse=True)
def _clean_locks():
    reuse._locks.clear()
    yield
    reuse._locks.clear()


async def test_events_write_without_the_lock(test_engine, printer_factory):
    printer = await printer_factory()
    rid = await obligation(printer.id)
    async with reuse.printer_lock(printer.id, timeout=None) as got:
        assert got
        async with database.async_session() as s:
            await reuse.mark_started(
                s,
                printer_id=printer.id,
                storage="external",
                path="/A.3mf",
                archive_id=5,
                archive_identity="id-5",
                source_hash=SHA,
                content_hash="c" * 64,
            )
            await s.commit()
        await reuse.note_live_end(printer.id, 5)
    assert (await get(rid)).state == ENDED


async def test_started_upserts_a_missing_row(test_engine, printer_factory):
    printer = await printer_factory()
    async with database.async_session() as s:
        await reuse.mark_started(
            s,
            printer_id=printer.id,
            storage="external",
            path="/B.3mf",
            archive_id=9,
            archive_identity="id-9",
            source_hash=SHA,
            content_hash="c" * 64,
        )
        await s.commit()
        rows = (await s.execute(select(PrinterFileRecord))).scalars().all()
    assert [(r.path, r.state, r.archive_id, r.proof_size) for r in rows] == [("/B.3mf", STARTED, 9, None)]


async def test_a_move_loses_to_an_event(test_engine, printer_factory):
    printer = await printer_factory()
    rid = await obligation(printer.id)
    assert await reuse.cas(rid, expect={"state": STAGED}, state=STARTED)
    assert await reuse.cas(rid, expect={"state": STARTED, "moving_to": None}, moving_to="/cache/A.3mf")
    await reuse.note_live_end(printer.id, 5)
    assert not await reuse.cas(
        rid, expect={"state": STARTED, "moving_to": "/cache/A.3mf"}, path="/cache/A.3mf", state=PARKED, moving_to=None
    )
    record = await get(rid)
    assert (record.state, record.moving_to) == (ENDED, "/cache/A.3mf")


async def test_an_upload_obligation_replaces_rows_by_path_and_moving_to(test_engine, printer_factory):
    printer = await printer_factory()
    stale = await obligation(printer.id, "/cache/A.3mf", archive_id=3)
    assert await reuse.cas(stale, expect={}, state=PARKED, moving_to="/A.3mf")
    root = await obligation(printer.id, "/A.3mf", archive_id=4)
    fresh = await obligation(printer.id, "/A.3mf", archive_id=5)
    assert await get(stale) is None
    assert await get(root) is None
    assert (await get(fresh)).archive_id == 5


async def test_the_baseline_needs_the_local_size(test_engine, printer_factory):
    printer = await printer_factory()
    rid = await obligation(printer.id)
    assert not await reuse.record_upload_proof(rid, entry(99), local_size=100)
    assert (await get(rid)).proof_size is None
    assert not await reuse.record_upload_proof(rid, entry(100, quality="date_only"), local_size=100)
    assert not await reuse.record_upload_proof(rid, None, local_size=100)
    assert await reuse.record_upload_proof(rid, entry(100), local_size=100)
    record = await get(rid)
    assert (record.proof_size, record.proof_mtime, record.proof_mtime_quality) == (100, NOW, "year_inferred")


async def test_the_proof_of_end_marks(test_engine, printer_factory):
    printer = await printer_factory()
    rid = await obligation(printer.id, "/Cube.3mf", archive_id=7)
    own = await obligation(printer.id, "/Other.3mf", archive_id=9)
    for record_id in (rid, own):
        assert await reuse.cas(record_id, expect={"state": STAGED}, state=STARTED)
    # A resume of the same file marks nothing.
    await reuse.note_observed_start(printer.id, archive_id=9, gcode_file="/Cube.3mf", subtask_name="Cube")
    assert not (await get(rid)).superseded
    # A start of another file marks the older run, never its own record.
    await reuse.note_observed_start(printer.id, archive_id=9, gcode_file="/Other.3mf", subtask_name="Other")
    assert (await get(rid)).superseded
    assert not (await get(own)).superseded
    async with database.async_session() as s:
        await reuse.note_person_closed(s, 9)
        await s.commit()
    assert (await get(own)).person_closed


async def test_try_lock_does_not_queue_behind_a_woken_waiter():
    """Review: just after a release, a waiter is woken but has not run; a try must not join the queue."""
    import asyncio

    holding, release, tried = asyncio.Event(), asyncio.Event(), []

    async def holder():
        async with reuse.printer_lock(1, timeout=None):
            holding.set()
            await release.wait()
        start = asyncio.get_running_loop().time()
        async with reuse.printer_lock(1, timeout=0) as got:
            tried.append((got, asyncio.get_running_loop().time() - start))

    async def next_mover():
        async with reuse.printer_lock(1, timeout=None):
            await asyncio.sleep(0.5)

    first = asyncio.create_task(holder())
    await holding.wait()
    second = asyncio.create_task(next_mover())
    await asyncio.sleep(0.01)
    release.set()
    await asyncio.gather(first, second)
    [(got, waited)] = tried
    assert got is False and waited < 0.2


async def test_try_lock_does_not_wait():
    async with reuse.printer_lock(1, timeout=None):
        async with reuse.printer_lock(1, timeout=0) as got:
            assert got is False
        async with reuse.printer_lock(1, timeout=0.01) as got:
            assert got is False
    async with reuse.printer_lock(1, timeout=0) as got:
        assert got is True


# ---------------------------------------------------------------------------
# The hold (spec §3)
# ---------------------------------------------------------------------------


async def _source(db) -> QueueSource:
    source = QueueSource(sha256=SHA, size_bytes=1, relative_path="queue/objects/aa/a.3mf", format="3mf", state="ready")
    db.add(source)
    await db.flush()
    return source


async def _record(printer_id: int, archive_id: int, identity: str | None = "id-5") -> PrinterFileRecord:
    rid = await obligation(printer_id, archive_id=archive_id, identity=identity)
    return await get(rid)


async def _queue(db, printer_id: int):
    from backend.app.services.printer_queues import ensure_printer_queue

    return await ensure_printer_queue(db, printer_id)


async def test_hold_by_a_pending_printer_queue_row(db_session, test_engine, printer_factory):
    printer = await printer_factory()
    record = await _record(printer.id, 5)
    assert not await reuse.holds(db_session, printer.id, record)
    source = await _source(db_session)
    queue = await _queue(db_session, printer.id)
    db_session.add(PrintQueueItem(queue_id=queue.id, status="pending", position=1, queue_source_id=source.id))
    await db_session.commit()
    assert await reuse.holds(db_session, printer.id, record)


async def test_a_queue_row_of_another_printer_holds_nothing(db_session, test_engine, printer_factory):
    printer, other = await printer_factory(), await printer_factory()
    record = await _record(printer.id, 5)
    source = await _source(db_session)
    queue = await _queue(db_session, other.id)
    db_session.add(PrintQueueItem(queue_id=queue.id, status="pending", position=1, queue_source_id=source.id))
    await db_session.commit()
    assert not await reuse.holds(db_session, printer.id, record)


@pytest.mark.parametrize(("target", "held"), [(None, True), ("X1C", True), ("A1MINI", False)])
async def test_hold_by_a_compatible_pending_autoqueue_row(db_session, test_engine, printer_factory, target, held):
    printer = await printer_factory(model="X1C")
    record = await _record(printer.id, 5)
    source = await _source(db_session)
    db_session.add(AutoQueueItem(status="pending", queue_source_id=source.id, target_model=target))
    await db_session.commit()
    assert await reuse.holds(db_session, printer.id, record) is held


@pytest.mark.parametrize(
    ("plate", "auto_eject", "held"), [(True, False, True), (False, True, True), (False, False, False)]
)
async def test_hold_by_the_runs_own_printing_row(
    db_session, test_engine, printer_factory, archive_factory, monkeypatch, plate, auto_eject, held
):
    from backend.app.services import order_auto_eject

    printer = await printer_factory(require_plate_clear=plate)
    archive = await archive_factory(printer.id, status="printing", recovery_identity="id-r")
    record = await _record(printer.id, archive.id, identity="id-r")
    monkeypatch.setattr(order_auto_eject, "archive_mode", lambda a: auto_eject)
    queue = await _queue(db_session, printer.id)
    db_session.add(PrintQueueItem(queue_id=queue.id, status="printing", position=1, archive_id=archive.id))
    await db_session.commit()
    assert await reuse.holds(db_session, printer.id, record) is held


async def test_hold_by_the_plate_answer(db_session, test_engine, printer_factory, archive_factory, monkeypatch):
    from backend.app.models.printer import Printer
    from backend.app.services.printer_manager import printer_manager

    printer = await printer_factory()
    archive = await archive_factory(printer.id, status="completed", recovery_identity="id-r")
    record = await _record(printer.id, archive.id, identity="id-r")
    queue = await _queue(db_session, printer.id)
    db_session.add(PrintQueueItem(queue_id=queue.id, status="completed", position=1, archive_id=archive.id))
    row = await db_session.get(Printer, printer.id)
    row.awaiting_plate_clear = True
    row.awaiting_plate_clear_archive_id = archive.id
    await db_session.commit()
    monkeypatch.setattr(printer_manager, "is_awaiting_plate_clear", lambda _pid: False)
    assert not await reuse.holds(db_session, printer.id, record)
    monkeypatch.setattr(printer_manager, "is_awaiting_plate_clear", lambda _pid: True)
    assert await reuse.holds(db_session, printer.id, record)


async def test_a_reissued_archive_id_is_no_own_row(
    db_session, test_engine, printer_factory, archive_factory, monkeypatch
):
    printer = await printer_factory(require_plate_clear=True)
    archive = await archive_factory(printer.id, status="printing", recovery_identity="id-new")
    record = await _record(printer.id, archive.id, identity="id-old")
    queue = await _queue(db_session, printer.id)
    db_session.add(PrintQueueItem(queue_id=queue.id, status="printing", position=1, archive_id=archive.id))
    await db_session.commit()
    assert not await reuse.holds(db_session, printer.id, record)


async def test_record_for_archive_is_pinned_by_identity(test_engine, printer_factory):
    printer = await printer_factory()
    await _record(printer.id, 5, identity="id-5")
    async with database.async_session() as s:
        assert (await reuse.record_for_archive(s, printer.id, 5, "id-5")) is not None
        assert (await reuse.record_for_archive(s, printer.id, 5, "id-x")) is None
