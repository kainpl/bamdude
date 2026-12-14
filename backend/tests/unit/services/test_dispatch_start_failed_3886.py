"""A printer that answers the start with FAILED ends the attempt at once (upstream #3886).

An H3C refusing a file with HMS 0502-4014 («the slice file is incomplete») can
go PREPARE → FAILED between two polls of ``_await_print_response``. The active
state was never seen, so the attempt waited out the whole window and ended as
"accepted, not started" with a generic text. It now raises
``PrintCommandRejectedError`` quoting the printer's own faults; a FAILED left
from the previous print does not count until the printer shows another state.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.app.services.background_dispatch import (
    RESPONSE_ACCEPTED,
    RESPONSE_NO_ACKNOWLEDGEMENT,
    BackgroundDispatchService,
    PrintCommandRejectedError,
    dispatch_failure_code,
)
from backend.app.services.bambu_mqtt import HMS_MQTT_VERIFY_FAILED, HMSError
from backend.app.utils.failure_reasons import DISPATCH_COMMAND_REJECTED

SLICE_INCOMPLETE = HMSError(code="0x4014", attr=0x05024014, module=0x05, severity=1, full_code="05024014")
OLD_FAULT = HMSError(code="0x8012", attr=0x03000200, module=0x03, severity=3, full_code="0300020000018012")


def _status(state: str, subtask_id: str | None = "NEW", hms=()):
    return SimpleNamespace(state=state, subtask_id=subtask_id, gcode_file=None, hms_errors=list(hms))


async def _answer(statuses, *, pre_state="FINISH", pre_fault_codes=frozenset(), timeout=30.0):
    get_status = MagicMock(side_effect=list(statuses) + [statuses[-1]] * 1000)
    with (
        patch("backend.app.services.background_dispatch.printer_manager.get_status", get_status),
        patch("backend.app.services.background_dispatch.printer_manager.get_client", MagicMock(return_value=None)),
        patch("backend.app.services.hms_catalogue.device_of", MagicMock(return_value="32X")),
    ):
        return await BackgroundDispatchService._await_print_response(
            printer_id=7,
            printer_name="H3C",
            pre_state=pre_state,
            pre_subtask_id="OLD",
            timeout=timeout,
            poll_interval=0.01,
            phase_b_timeout=timeout,
            pre_fault_codes=pre_fault_codes,
        )


@pytest.mark.asyncio
async def test_a_failed_answer_ends_the_attempt_at_once_with_the_printers_reason():
    started = time.monotonic()
    with pytest.raises(PrintCommandRejectedError) as refused:
        await _answer([_status("FINISH"), _status("FAILED", hms=[SLICE_INCOMPLETE])])
    assert time.monotonic() - started < 5, "the refusal must not wait out the window"
    message = str(refused.value)
    assert "HMS 0502-4014: The slice file is incomplete." in message
    assert "would be refused the same way" in message
    assert dispatch_failure_code(refused.value) == DISPATCH_COMMAND_REJECTED


@pytest.mark.asyncio
async def test_a_failed_left_from_the_previous_print_is_not_this_ones_answer():
    # The printer sat at FAILED before the send and never took the file.
    answer = await _answer([_status("FAILED", subtask_id="OLD", hms=[OLD_FAULT])], pre_state="FAILED", timeout=0.3)
    assert answer == RESPONSE_NO_ACKNOWLEDGEMENT


@pytest.mark.asyncio
async def test_a_failed_after_the_printer_left_the_old_one_is_this_ones_answer():
    with pytest.raises(PrintCommandRejectedError):
        await _answer(
            [_status("FAILED", subtask_id="OLD"), _status("IDLE"), _status("FAILED", hms=[SLICE_INCOMPLETE])],
            pre_state="FAILED",
        )


@pytest.mark.asyncio
async def test_the_fault_that_comes_a_push_after_the_state_is_quoted():
    with pytest.raises(PrintCommandRejectedError) as refused:
        await _answer([_status("FAILED"), _status("FAILED", hms=[SLICE_INCOMPLETE])])
    assert "0502-4014" in str(refused.value)


@pytest.mark.asyncio
async def test_a_print_that_starts_while_the_fault_is_awaited_wins():
    assert await _answer([_status("FAILED"), _status("PREPARE")]) == RESPONSE_ACCEPTED


@pytest.mark.asyncio
async def test_a_fault_held_before_the_send_gives_way_to_a_new_one():
    with pytest.raises(PrintCommandRejectedError) as refused:
        await _answer(
            [_status("FAILED", hms=[OLD_FAULT, SLICE_INCOMPLETE])],
            pre_fault_codes=frozenset({OLD_FAULT.full_code}),
        )
    assert "0502-4014" in str(refused.value)
    assert "0300-0200-0001-8012" not in str(refused.value)


@pytest.mark.asyncio
async def test_a_failed_answer_with_no_fault_says_so():
    with pytest.raises(PrintCommandRejectedError) as refused:
        await _answer([_status("FAILED")])
    assert "reported no error code" in str(refused.value)


@pytest.mark.asyncio
async def test_the_command_verification_fault_keeps_its_own_refusal():
    verify = HMSError(code="0x7", attr=0x05000500, module=0x05, severity=2, full_code=HMS_MQTT_VERIFY_FAILED)
    with pytest.raises(PrintCommandRejectedError) as refused:
        await _answer([_status("FAILED", hms=[verify])])
    assert "Developer Mode" in str(refused.value)
