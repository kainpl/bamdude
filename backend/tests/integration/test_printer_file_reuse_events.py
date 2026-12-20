"""Ends are proven by a live end, a newer start or a person (spec reprint-from-printer-storage §7, §8).

Each event is driven through its real door: the start's binding, the Info closes, the connect pass,
the scheduler's loop.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app import main
from backend.app.core import database
from backend.app.models.archive import PrintArchive
from backend.app.models.printer_file_record import PrinterFileRecord
from backend.app.services import (
    print_reconciliation,
    print_state_recovery_preview as tokens,
    print_state_recovery_store as store,
    printer_file_reuse as reuse,
)
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.printer_file_reuse import STARTED
from backend.tests.integration.printer_file_doubles import NOW
from backend.tests.integration.test_duplicate_start_callbacks import _old_run, _start_harness
from backend.tests.integration.test_interrupted_dispatch import (  # noqa: F401
    an_interrupted_job,
    close_through_info,
    owner,
)
from backend.tests.integration.test_print_state_recovery import prepare_stuck_print
from backend.tests.integration.test_reprint_creates_new_archive import run_reprint
from backend.tests.unit.services.test_terminal_queue_repair import telemetry  # noqa: F401


@pytest.fixture(autouse=True)
def _clean():
    reuse._locks.clear()
    reuse._reservations.clear()
    yield
    reuse._reservations.clear()


async def started(printer_id, path, archive_id, identity) -> int:
    rid = await reuse.write_upload_obligation(
        printer_id,
        "external",
        path,
        archive_id=archive_id,
        archive_identity=identity,
        source_hash="s" * 64,
        content_hash="c" * 64,
    )
    await reuse.cas(rid, expect={}, state=STARTED, proof_size=100, proof_mtime=NOW, proof_mtime_quality="exact")
    return rid


async def record(rid):
    async with database.async_session() as s:
        return await s.get(PrinterFileRecord, rid)


async def a_start_of(db_session, test_engine, printer_factory, archive_factory, monkeypatch, gcode_file):
    """The printer reports a new start of ``gcode_file`` (subtask 200) after run A (``a.3mf``, subtask 100)."""
    from backend.app.services import archive_download, macro_trigger

    p, _q, a, _item = await _old_run(db_session, printer_factory, archive_factory)
    main, client, *_rest = _start_harness(monkeypatch, db_session, test_engine, p, a)
    monkeypatch.setattr(archive_download, "try_download_3mf", AsyncMock(return_value=None))
    monkeypatch.setattr(macro_trigger, "fire_event_macros", AsyncMock())
    tasks = []
    client.on_print_start = lambda data: tasks.append(
        asyncio.create_task(
            main.on_print_start(p.id, {**data, "_bamdude_client_generation": 1, "_bamdude_printer_life": 0})
        )
    )
    return p, a, lambda: _push(client, tasks, gcode_file)


async def _push(client, tasks, gcode_file):
    client._process_message({"print": {"gcode_state": "RUNNING", "gcode_file": gcode_file, "subtask_id": "200"}})
    await asyncio.gather(*tasks)


async def test_an_observed_start_of_another_file_supersedes(
    db_session, test_engine, printer_factory, archive_factory, monkeypatch
):
    p, a, start = await a_start_of(db_session, test_engine, printer_factory, archive_factory, monkeypatch, "b.3mf")
    old = await started(p.id, "/a.3mf", a.id, a.recovery_identity)
    await start()
    assert (await record(old)).superseded is True
    # a start never marks its own execution's record
    own = await started(p.id, "/c.3mf", 7777, "id-own")
    await reuse.note_observed_start(p.id, archive_id=7777, gcode_file="/b.3mf", subtask_name="b")
    assert not (await record(own)).superseded


async def test_a_resume_after_reconcile_closed_R_supersedes_nothing(
    db_session, test_engine, printer_factory, archive_factory, monkeypatch
):
    """R4-I3: the reconcile closed R (``b.3mf``); the printer resumes it under a new run: R's file stays."""
    p, _a, start = await a_start_of(db_session, test_engine, printer_factory, archive_factory, monkeypatch, "b.3mf")
    closed = await started(p.id, "/b.3mf", 4242, "id-closed")
    await start()
    assert not (await record(closed)).superseded


async def test_a_prepared_bind_supersedes_nothing(db_session, test_engine, tmp_path, monkeypatch, printer_factory):
    """R3-I2: N+1 of another file is bound for its dispatch and fails before the start goes out."""
    seen = {}
    real = reuse.take_for_dispatch

    async def seeded(target, **kw):
        seen["rid"] = await started(target.printer_id, "/other-file.3mf", 4242, "id-old")
        return await real(target, **kw)

    monkeypatch.setattr(reuse, "take_for_dispatch", seeded)
    with pytest.raises(RoutingDeferred):
        await run_reprint(db_session, test_engine, tmp_path, monkeypatch, printer_factory, start_returns=False)
    assert not (await record(seen["rid"])).superseded


async def test_info_close_of_an_attempt_marks_person_closed(
    db_session,
    test_engine,
    printer_factory,
    archive_factory,
    telemetry,
    owner,  # noqa: F811
):
    printer, _queue, archive, item, _source = await an_interrupted_job(
        db_session, printer_factory, archive_factory, phase="sent"
    )
    rid = await started(printer.id, "/plate.3mf", archive.id, archive.recovery_identity)
    other = await started(printer.id, "/older.3mf", archive.id, "another-execution")
    await close_through_info(db_session, test_engine, printer, item)
    assert (await record(rid)).person_closed is True
    assert not (await record(other)).person_closed  # an id issued again is not this attempt


async def test_info_close_of_a_print_marks_nothing(
    db_session,
    test_engine,
    printer_factory,
    archive_factory,
    telemetry,
    monkeypatch,  # noqa: F811
):
    from backend.app.services.print_state_recovery import CLOSE_PRINT_ACTION

    (p, _q, a, item, _pending), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch, with_context=False
    )
    rid = await started(p.id, "/stuck.3mf", a.id, a.recovery_identity)
    await store.list_issues(db_session, None)  # the first idle sighting
    tick[0] += 11
    await store.list_issues(db_session, None)  # and the second, past the window
    answer = await store.make_preview(
        db_session,
        p.id,
        "item",
        item.id,
        CLOSE_PRINT_ACTION,
        "user:1",
        confirmed_idle=True,
        operator_outcome="interrupted",
    )
    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    await store.apply_preview(factory, tokens.verify(answer["preview_token"]), "user:1", "Operator")
    assert not (await record(rid)).person_closed


async def test_power_loss_on_both_leaves_the_file(
    db_session, test_engine, printer_factory, archive_factory, monkeypatch
):
    """The reconcile closes R as completed on IDLE: no proof of end, so the sweep leaves R's file."""
    from backend.app.services import bambu_ftp, printer_file_guard as guard

    printer = await printer_factory(cleanup_after_print=True)
    archive = await archive_factory(printer.id, status="completed")
    rid = await started(printer.id, "/job.3mf", archive.id, archive.recovery_identity)
    commands = AsyncMock()
    for name in ("delete_file_async", "rename_file_async", "list_files_checked_async"):
        monkeypatch.setattr(bambu_ftp, name, commands)
    state = SimpleNamespace(connected=True, state="IDLE", gcode_file=None, subtask_name=None)
    monkeypatch.setattr(guard.printer_manager, "peek_status", lambda _: (state, 1.0, False))
    await reuse.sweep_printer(printer.id)
    assert commands.await_count == 0
    row = await record(rid)
    assert row is not None and row.state == STARTED


async def test_connect_pass_spawns_and_never_waits(printer_factory, monkeypatch):
    """Review Focus 4: a reconnect while a move holds the printer's lock neither waits nor acts."""
    printer = await printer_factory()
    rid = await started(printer.id, "/job.3mf", 4242, "id-old")
    await reuse.cas(rid, expect={}, superseded=True)
    spawned = []
    real_spawn = reuse.spawn_sweep

    def spawn(pid):
        spawned.append(pid)
        real_spawn(pid)

    monkeypatch.setattr(reuse, "spawn_sweep", spawn)
    monkeypatch.setattr(print_reconciliation, "_reconcile", AsyncMock(return_value=[]))
    monkeypatch.setattr("backend.app.services.printer_counters.count_missed_prints", AsyncMock())
    monkeypatch.setattr("backend.app.services.wear_cost.write_missed_rows", AsyncMock())
    lock = reuse._locks.setdefault(printer.id, asyncio.Lock())
    await lock.acquire()
    try:
        await asyncio.wait_for(print_reconciliation._sweep_printer_prints(printer.id, "IDLE", ""), 5)
        assert spawned == [printer.id]
        await asyncio.gather(*reuse._idle_tasks.values(), return_exceptions=True)
    finally:
        lock.release()
    assert (await record(rid)).path == "/job.3mf"  # the sweep only tried the lock


async def test_scheduler_tick_spawns_and_never_waits(printer_factory, monkeypatch):
    from backend.app.services import downtime_triggers
    from backend.app.services.print_scheduler import PrintScheduler

    printer = await printer_factory()
    rid = await started(printer.id, "/job.3mf", 4242, "id-old")
    await reuse.cas(rid, expect={}, superseded=True)
    scheduler = PrintScheduler()
    monkeypatch.setattr(scheduler, "check_queue", AsyncMock(return_value=False))
    monkeypatch.setattr(downtime_triggers, "plate_pass", AsyncMock())

    async def one_tick(_interval):
        scheduler._running = False

    monkeypatch.setattr(scheduler, "_sleep_or_wake", one_tick)
    lock = reuse._locks.setdefault(printer.id, asyncio.Lock())
    await lock.acquire()
    try:
        await asyncio.wait_for(scheduler.run(), 5)
        assert printer.id in reuse._idle_tasks
        await asyncio.gather(*reuse._idle_tasks.values(), return_exceptions=True)
    finally:
        lock.release()
    assert (await record(rid)).path == "/job.3mf"  # the sweep only tried the lock
