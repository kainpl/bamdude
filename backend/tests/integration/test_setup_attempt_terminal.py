"""A dispatched print that ended in preparation is closed by its MQTT event (pause-before-running r7, AC11/AC12).

The event comes from a real MQTT client fed the frames of the attempt; ``main.on_print_complete`` handles it
as any bound terminal: the binding is accepted and leaves, the archive and the queue row reach their terminal
status, the lane follows it, and no swap macro runs for a print that never printed.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from backend.app.services import usage_tracker
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.print_run_binding import current_print_run, prepared_print_run_conflicts
from backend.tests.integration.swap_terminal_support import (
    START,
    an_execution,
    archive_of,
    complete,
    item_of,
    make_rig,  # noqa: F401 -- the fixture
    queue_status,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _attempt_event(terminal_frames: list[dict]) -> dict:
    """Print A watched and finished, then B (id 81, the binding's) prepared and ended per ``terminal_frames``."""
    client = BambuMQTTClient(ip_address="192.0.2.1", serial_number="SETUP-ATTEMPT", access_code="test")
    client.on_print_start = MagicMock()
    client.on_print_complete = MagicMock()

    def push(**data):
        client._process_message({"print": data})

    push(gcode_state="IDLE", gcode_file="", subtask_id="0")
    push(gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=1, total_layer_num=100)
    push(gcode_state="RUNNING", layer_num=50, mc_percent=50)
    push(gcode_state="FINISH", subtask_id="100")
    client.on_print_complete.reset_mock()
    push(gcode_state="PREPARE", gcode_file="job.gcode.3mf", subtask_name="job", subtask_id="81", total_layer_num=12)
    for frame in terminal_frames:
        push(**frame)
    assert client.on_print_complete.call_count == 1
    return client.on_print_complete.call_args.args[0]


async def test_a_failure_in_preparation_closes_the_bound_run(make_rig):
    rig = await make_rig()
    archive_id, item_id = await an_execution(rig, fact=True, pending=[START])
    event = _attempt_event(
        [{"gcode_state": "PAUSE", "subtask_id": "81"}, {"gcode_state": "FAILED", "subtask_id": "81"}]
    )
    assert event["last_layer_num"] == 0 and event["last_progress"] == 0

    await complete(rig, event)

    assert current_print_run(rig.manager, rig.printer_id) is None
    assert not prepared_print_run_conflicts(rig.manager, rig.printer_id)
    assert (await archive_of(rig, archive_id)).status == "failed"
    assert (await item_of(rig, item_id)).status == "failed"
    assert await queue_status(rig) in ("error", "paused")
    rig.macro.assert_not_awaited()
    # The accounting reads the attempt's own figures: nothing was printed.
    call = usage_tracker.on_print_complete.await_args
    usage_event = next(a for a in (*call.args, *call.kwargs.values()) if isinstance(a, dict) and "last_layer_num" in a)
    assert usage_event["last_layer_num"] == 0
    assert usage_event["last_progress"] == 0


async def test_a_cancel_in_preparation_is_cancelled_and_a_repeat_changes_nothing(make_rig):
    rig = await make_rig(swap_mode=False)
    archive_id, item_id = await an_execution(rig, fact=None)
    event = _attempt_event([{"gcode_state": "PAUSE", "subtask_id": "81"}, {"gcode_state": "IDLE"}])
    assert event["status"] == "aborted"

    await complete(rig, event)
    await complete(rig, event)

    assert (await archive_of(rig, archive_id)).status == "cancelled"
    assert (await item_of(rig, item_id)).status == "cancelled"
    assert await queue_status(rig) == "paused"
    assert usage_tracker.on_print_complete.await_count == 1
