"""A dispatched print that ended in preparation is closed by its MQTT event (pause-before-running r7, AC11/AC12).

The event comes from a real MQTT client fed the frames of the attempt; ``main.on_print_complete`` handles it
as any bound terminal: the binding is accepted (finishing, the veto gone, the rows still printing), then the
final commit closes the archive and the queue row and the lane follows; no swap macro runs for a print that
never printed, no wear is charged (the hour counter does not run in preparation) and the filament estimate is
charged for nothing.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import event as sql_event

from backend.app import main
from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.services import usage_tracker, wear_cost
from backend.app.services.farm_startup_guard import farm_startup_guard
from backend.app.services.print_run_binding import (
    bind_print_run,
    current_print_run,
    finishing_print_runs,
    prepared_print_run_conflicts,
)
from backend.tests.integration.swap_terminal_support import (
    CHANGE_TABLE,
    an_execution,
    archive_of,
    complete,
    item_of,
    make_rig,  # noqa: F401 -- the fixture
    queue_status,
)
from backend.tests.unit.services.test_partial_print_split import (
    by_snapshot,
    history,
    next_print_state,
    run_internal,
    stage,  # noqa: F401 -- the fixture
)
from backend.tests.unit.services.test_setup_attempt_completion import RUNOUT, _client, _print_a, push

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def prepare(c, identity="81"):
    push(
        c,
        gcode_state="PREPARE",
        gcode_file="job.gcode.3mf",
        subtask_name="job",
        subtask_id=identity,
        total_layer_num=12,
    )


def the_event(c) -> dict:
    c.on_print_complete.assert_called_once()
    return c.on_print_complete.call_args.args[0]


async def bind(rig, *, owed=False):
    """A dispatched run of ours, ten minutes in, on a printer with a wear rate; submission 81."""
    archive_id, item_id = await an_execution(rig, bound=False, fact=False, pending=[CHANGE_TABLE] if owed else None)
    async with rig.db() as db:
        archive = await db.get(PrintArchive, archive_id)
        item = await db.get(PrintQueueItem, item_id)
        printer = await db.get(Printer, rig.printer_id)
        printer.wear_cost_per_hour = 12
        printer.runtime_seconds = 7200
        archive.started_at -= timedelta(minutes=10)
        # Noted at the start; preparation is not RUNNING, so the counter stays where it was.
        archive.wear_runtime_start = 7200
        recovery = archive.recovery_identity
        await db.commit()
    bind_print_run(
        rig.manager,
        printer_id=rig.printer_id,
        archive_id=archive_id,
        archive_identity=recovery,
        queue_item_id=item_id,
        claim_started_at=item.started_at,
        expected_submission_id="81",
        origin="dispatch",
        listed=True,
    )
    return archive_id, item_id


@pytest.mark.parametrize("owed, lane", [(False, "error"), (True, "paused")])
async def test_a_failure_in_preparation_is_accepted_then_committed(make_rig, monkeypatch, owed, lane):
    rig = await make_rig(swap_mode=owed)
    archive_id, item_id = await bind(rig, owed=owed)
    accepted = []
    real_accept = main._accept_bound_terminal_run
    stamp = AsyncMock(wraps=wear_cost.stamp_measured_end)
    monkeypatch.setattr(wear_cost, "stamp_measured_end", stamp)

    async def capture(*args, **kwargs):
        result = await real_accept(*args, **kwargs)
        if result is not None:
            accepted.append(
                (
                    result,
                    current_print_run(rig.manager, rig.printer_id),
                    [binding.archive_id for binding in finishing_print_runs(rig.manager, rig.printer_id)],
                    prepared_print_run_conflicts(rig.manager, rig.printer_id),
                    (await archive_of(rig, archive_id)).status,
                    (await item_of(rig, item_id)).status,
                )
            )
        return result

    monkeypatch.setattr(main, "_accept_bound_terminal_run", capture)
    assert prepared_print_run_conflicts(rig.manager, rig.printer_id)
    c = _client()
    _print_a(c)
    prepare(c)
    push(c, gcode_state="PAUSE")
    push(c, gcode_state="FAILED")  # sparse: the attempt's own id from its PREPARE
    event = the_event(c)
    assert event["subtask_id"] == "81"

    await complete(rig, event)

    assert accepted == [(item_id, None, [archive_id], False, "printing", "printing")]
    archive = await archive_of(rig, archive_id)
    assert (archive.status, (await item_of(rig, item_id)).status, await queue_status(rig)) == ("failed", "failed", lane)
    # Ten minutes on the clock, none of them printing: wear is the counter's hours, and there are none.
    stamp.assert_awaited_once()
    assert (archive.wear_cost, archive.wear_rate) == (None, None)
    rig.macro.assert_not_awaited()


@pytest.mark.parametrize("mid_print", [False, True])
async def test_the_filament_estimate_is_charged_only_for_what_was_printed(db_session, stage, monkeypatch, mid_print):
    c = _client()
    _print_a(c)
    prepare(c)
    if mid_print:  # control: an ordinary failure at 25 %
        push(c, gcode_state="RUNNING", layer_num=1, total_layer_num=100)
        push(c, gcode_state="RUNNING", layer_num=25, mc_percent=25)
    else:
        push(c, gcode_state="PAUSE")
    push(c, gcode_state="FAILED")
    usage = by_snapshot(stage)
    usage.archive_identity = stage.archive.recovery_identity
    monkeypatch.setitem(usage_tracker._active_sessions, stage.printer.id, usage)
    await run_internal(db_session, stage.printer, stage.archive, the_event(c), next_print_state([]))
    assert await history(db_session) == ({(stage.a, 10.0)} if mid_print else set())


async def test_a_cancel_in_preparation_is_cancelled_and_a_repeat_changes_nothing(make_rig):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, item_id = await bind(rig)
    c = _client()
    _print_a(c)
    prepare(c)
    push(c, gcode_state="PAUSE")
    push(c, gcode_state="IDLE")
    event = the_event(c)
    assert event["status"] == "aborted"

    await complete(rig, event)
    first = await archive_of(rig, archive_id)
    await complete(rig, event)

    assert (await archive_of(rig, archive_id)).completed_at == first.completed_at
    assert first.status == (await item_of(rig, item_id)).status == "cancelled"
    assert await queue_status(rig) == "paused"
    usage_tracker.on_print_complete.assert_awaited_once()


async def test_a_user_stop_during_the_preparation_pause_is_cancelled(make_rig, monkeypatch):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, item_id = await bind(rig)
    monkeypatch.setattr(main, "_user_stopped_printers", {})
    c = _client()
    _print_a(c)
    prepare(c)
    push(c, gcode_state="PAUSE")
    main.mark_printer_stopped_by_user(rig.printer_id)
    push(c, gcode_state="FAILED")
    event = the_event(c)
    assert event["status"] == "failed"

    await complete(rig, event)
    first = await archive_of(rig, archive_id)
    await complete(rig, event)

    assert (await archive_of(rig, archive_id)).completed_at == first.completed_at
    assert first.status == (await item_of(rig, item_id)).status == "cancelled"
    assert await queue_status(rig) == "paused"
    usage_tracker.on_print_complete.assert_awaited_once()


@pytest.mark.parametrize("sparse_first", [True, False])
@pytest.mark.parametrize("before", ["echo_and_ack", "late_id_after_d2", "late_id_after_d1"])
async def test_the_attempts_terminal_is_accepted_by_its_binding(make_rig, monkeypatch, before, sparse_first):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, item_id = await bind(rig)
    c = _client()
    _print_a(c)
    if before == "echo_and_ack":
        push(c, gcode_state="FINISH", subtask_id="81")
        push(c, gcode_state="IDLE")
        push(c, command="project_file", subtask_id="888", result="success")
    else:
        prepare(c, identity="0")  # an anonymous attempt B, consumed, then its id at last
        b_end = "FINISH" if before == "late_id_after_d2" else "IDLE"
        if b_end == "FINISH":
            push(c, gcode_state="PAUSE")
        push(c, gcode_state=b_end)
        push(c, gcode_state=b_end, subtask_id="200")
        c.on_print_complete.reset_mock()
    prepare(c, identity=None)
    if sparse_first:
        push(c, gcode_state="FAILED")
    push(c, gcode_state="FAILED", subtask_id="81")
    push(c, gcode_state="FAILED", subtask_id="81")
    event = the_event(c)
    assert event["subtask_id"] == (None if sparse_first else "81")
    assert (event["filename"], event["subtask_name"]) == ("job.gcode.3mf", "job")
    accept = AsyncMock(wraps=main._accept_bound_terminal_run)
    monkeypatch.setattr(main, "_accept_bound_terminal_run", accept)

    await complete(rig, event)

    accept.assert_awaited_once()
    assert (await archive_of(rig, archive_id)).status == (await item_of(rig, item_id)).status == "failed"


async def test_the_previous_prints_fault_is_not_the_attempts_failure_reason(make_rig):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, item_id = await bind(rig)
    c = _client()
    push(c, gcode_state="IDLE", subtask_id="0")
    push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=3, total_layer_num=8)
    push(c, gcode_state="FAILED", subtask_id="100", hms=[RUNOUT])
    c.on_print_complete.reset_mock()
    prepare(c)
    push(c, gcode_state="FAILED", subtask_id="81", print_error=0x03004006)

    await complete(rig, the_event(c))

    assert (await archive_of(rig, archive_id)).failure_reason == "cloggedNozzle"
    assert (await item_of(rig, item_id)).error_code == "cloggedNozzle"


@pytest.mark.parametrize("marked_stop", [False, True])
async def test_ac12_duplicate_delivery_does_not_commit_terminal_rows_again(make_rig, monkeypatch, marked_stop):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, item_id = await bind(rig)
    monkeypatch.setattr(main, "_user_stopped_printers", {})
    c = _client()
    _print_a(c)
    prepare(c)
    push(c, gcode_state="PAUSE")
    if marked_stop:
        main.mark_printer_stopped_by_user(rig.printer_id)
    push(c, gcode_state="FAILED" if marked_stop else "IDLE")
    event = the_event(c)
    engine = rig.factory.kw["bind"].sync_engine
    committed_tables = []
    tables = {PrintArchive.__tablename__, PrintQueueItem.__tablename__}
    pending_key = "pbr_terminal_write_tables"

    def after_execute(conn, cursor, statement, parameters, context, executemany):
        compiled = context.compiled
        table = getattr(getattr(compiled, "statement", None), "table", None)
        if context.isupdate and getattr(table, "name", None) in tables:
            conn.info.setdefault(pending_key, []).append(table.name)

    def commit(conn):
        committed_tables.extend(conn.info.pop(pending_key, []))

    def rollback(conn):
        conn.info.pop(pending_key, None)

    hooks = {"after_cursor_execute": after_execute, "commit": commit, "rollback": rollback}
    for name, callback in hooks.items():
        sql_event.listen(engine, name, callback)
    try:
        await complete(rig, event)
        first = committed_tables[:]
        assert set(first) == tables
        assert (await archive_of(rig, archive_id)).status == (await item_of(rig, item_id)).status == "cancelled"
        await complete(rig, event)
        second = committed_tables[len(first) :]
        assert second == []
    finally:
        for name, callback in hooks.items():
            sql_event.remove(engine, name, callback)


@pytest.mark.parametrize("prior_terminal", ["IDLE", "FINISH"])
@pytest.mark.parametrize("addressed", [False, True], ids=["sparse", "addressed"])
async def test_ac6b_binding_after_anonymous_d1_or_d2(make_rig, monkeypatch, prior_terminal, addressed):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, item_id = await bind(rig)
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="unrelated.3mf", subtask_id="0")
    if prior_terminal == "FINISH":
        push(c, gcode_state="PAUSE")
    push(c, gcode_state=prior_terminal)
    assert c.on_print_complete.call_count == (prior_terminal == "FINISH")
    c.on_print_complete.reset_mock()
    if addressed:
        transport = Mock()
        with monkeypatch.context() as local:
            local.setattr(farm_startup_guard, "require", lambda: None)
            local.setattr(c, "_client", transport)
            local.setattr(c.state, "connected", True)
            assert c.start_print("job.gcode.3mf", submission_id="81")
        transport.publish.assert_called_once()
        sent = json.loads(transport.publish.call_args.args[1])["print"]
        assert (sent["command"], sent["subtask_id"]) == ("project_file", "81")
        push(c, command="push_status", gcode_state=prior_terminal, subtask_id=sent["subtask_id"])
    else:
        push(c, command="push_status", gcode_state=prior_terminal, subtask_id="200")
    prepare(c, identity=None)
    push(c, gcode_state="FAILED", **({"subtask_id": "81"} if addressed else {}))
    event = the_event(c)
    assert event["subtask_id"] == ("81" if addressed else None)
    await complete(rig, event)
    result = ((await archive_of(rig, archive_id)).status, (await item_of(rig, item_id)).status)
    assert result == ("failed", "failed")
