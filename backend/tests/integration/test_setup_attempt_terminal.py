"""A dispatched print that ended in preparation is closed by its MQTT event (pause-before-running r7, AC11/AC12).

The event comes from a real MQTT client fed the frames of the attempt; ``main.on_print_complete`` handles it
as any bound terminal: the binding is accepted (finishing, the veto gone, the rows still printing), then the
final commit closes the archive and the queue row and the lane follows; no swap macro runs for a print that
never printed, wear is charged for the measured interval and the filament estimate is charged for nothing.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from backend.app import main
from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.services import usage_tracker, wear_cost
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
        archive.started_at -= timedelta(minutes=10)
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
    assert archive.wear_rate == 12
    stamp.assert_awaited_once()
    assert archive.wear_cost == wear_cost.wear_for(
        wear_cost.measured_seconds(archive, stamp.await_args.kwargs["ended_at"]), 12
    )
    assert archive.wear_cost > 0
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


@pytest.mark.parametrize("before", ["echo_and_ack", "late_anonymous_id"])
async def test_a_terminal_without_an_address_is_accepted_by_its_binding(make_rig, monkeypatch, before):
    rig = await make_rig(require_plate_clear=False, swap_mode=False)
    archive_id, item_id = await bind(rig)
    c = _client()
    _print_a(c)
    if before == "late_anonymous_id":
        prepare(c, identity="0")
        push(c, gcode_state="PAUSE")
        push(c, gcode_state="FINISH")
        push(c, gcode_state="FINISH", subtask_id="200")
        c.on_print_complete.reset_mock()
    else:
        push(c, gcode_state="FINISH", subtask_id="81")
        push(c, gcode_state="IDLE")
        push(c, command="project_file", subtask_id="888", result="success")
    prepare(c, identity=None)
    push(c, gcode_state="FAILED")
    push(c, gcode_state="FAILED", subtask_id="81")
    event = the_event(c)
    assert (event["subtask_id"], event["filename"], event["subtask_name"]) == (None, "job.gcode.3mf", "job")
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
