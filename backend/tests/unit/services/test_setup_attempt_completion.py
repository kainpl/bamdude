"""A start that ends before its first RUNNING frame is completed once, with its own figures.

The MQTT client watched the print from PREPARE/SLICING (the start window is open), the
printer paused or failed during preparation, and the print ended FAILED / FINISH / IDLE
without ever reporting RUNNING. Vault spec ``pause-before-running-spec-r7`` (C1–C8,
AC1–AC10). Synthetic frames only.
"""

from unittest.mock import MagicMock

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.utils.tray_split import (
    TERMINAL_LAYER_NUM,
    TERMINAL_PROGRESS,
    TERMINAL_TOTAL_LAYERS,
    CompletionSnapshot,
)


def _client(calls=None):
    c = BambuMQTTClient(ip_address="192.0.2.1", serial_number="SETUP-ATTEMPT", access_code="test")
    _wire(c, calls)
    return c


def _wire(c, calls=None):
    calls = calls if calls is not None else []
    c.on_print_start = MagicMock(side_effect=lambda d: calls.append(("start", d)))
    c.on_print_running_observed = MagicMock()
    c.on_print_complete = MagicMock()
    c.on_finish_photo_moment = MagicMock()
    c.on_layer_change = MagicMock(side_effect=lambda new, old: calls.append(("layer", new, old)))
    return c


def _carry(prior, calls=None):
    c = BambuMQTTClient(ip_address="192.0.2.1", serial_number="SETUP-ATTEMPT", access_code="test")
    c.carry_print_lifecycle_from(prior)
    return _wire(c, calls)


def push(c, **data):
    c._process_message({"print": data})


def ack(c, command="project_file", **data):
    c._process_message({"print": {"command": command, "result": "success", **data}})


def _print_a(c):
    """Print A (id 100) watched from its start and finished; mocks reset afterwards."""
    push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
    push(
        c,
        gcode_state="RUNNING",
        gcode_file="a.3mf",
        subtask_name="a",
        subtask_id="100",
        layer_num=1,
        total_layer_num=100,
    )
    push(c, gcode_state="RUNNING", layer_num=50, mc_percent=50)
    push(c, gcode_state="FINISH", subtask_id="100")
    assert c.on_print_complete.call_count == 1
    for cb in (c.on_print_start, c.on_print_running_observed, c.on_print_complete, c.on_finish_photo_moment):
        cb.reset_mock()


def _events(c):
    return [call.args[0] for call in c.on_print_complete.call_args_list]


def _the_event(c):
    events = _events(c)
    assert len(events) == 1, f"completion calls: {len(events)}"
    return events[0]


def _assert_zero_counters(event, total):
    assert event["last_progress"] == 0
    assert event["last_layer_num"] == 0
    assert event[TERMINAL_LAYER_NUM] == 0
    assert event[TERMINAL_PROGRESS] == 0
    assert event[TERMINAL_TOTAL_LAYERS] == total
    snap = CompletionSnapshot.from_event(event)
    assert snap.layer_num is None and snap.progress is None
    assert snap.captured_layer is None and snap.captured_progress is None


# --- AC1 / AC2: the attempt's own figures ----------------------------------------------


def test_pause_then_failed_completes_once_with_the_attempts_own_figures():
    c = _client()
    _print_a(c)
    # A frame still naming the previous print: no total, no address for the attempt.
    push(c, gcode_state="PREPARE", gcode_file="a.3mf", subtask_id="100", total_layer_num=100)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_name="b", subtask_id="200", total_layer_num=12)
    push(c, gcode_state="PAUSE", gcode_file="b.3mf", subtask_name="b", subtask_id="200")
    push(c, gcode_state="FAILED", gcode_file="b.3mf", subtask_name="b", subtask_id="200")
    event = _the_event(c)
    assert event["status"] == "failed"
    assert event["subtask_id"] == "200"
    assert event["filename"] == "b.3mf"
    assert event["subtask_name"] == "b"
    _assert_zero_counters(event, total=12)
    c.on_print_start.assert_not_called()
    c.on_print_running_observed.assert_not_called()


def test_prepare_then_failed_after_a_previous_print_completes_once():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="a.3mf", subtask_id="100", total_layer_num=100)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_name="b", subtask_id="200", total_layer_num=12)
    push(c, gcode_state="FAILED", subtask_id="200", layer_num=0, mc_percent=0)
    event = _the_event(c)
    assert event["status"] == "failed"
    assert event["subtask_id"] == "200"
    assert event["filename"] == "b.3mf"
    _assert_zero_counters(event, total=12)
    c.on_print_start.assert_not_called()
    c.on_print_running_observed.assert_not_called()


def _attempt_b(c, total=120):
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_name="b", subtask_id="200", total_layer_num=total)


@pytest.mark.parametrize(
    "frames",
    [
        [{"gcode_state": "PREPARE", "subtask_id": "200", "layer_num": 50, "mc_percent": 100}],
        # A full report during the attempt's pause (a reconnect's pushall, an HMS action) still holds
        # print A's last layer, and the percent of its FINISH.
        [{"gcode_state": "PAUSE", "subtask_id": "200", "layer_num": 50, "mc_percent": 100}],
        [{"gcode_state": "PAUSE", "subtask_id": "200", "layer_num": 50, "mc_percent": 0}],
        [{"subtask_id": "200", "layer_num": 50, "mc_percent": 0}],
        # A start sequence's percent with no layer (an H3C counts it).
        [{"subtask_id": "200", "mc_percent": 20}],
    ],
    ids=["PREPARE report", "PAUSE report, A's percent", "PAUSE report, 0 %", "stateless frame", "start percent"],
)
@pytest.mark.parametrize("terminal_layer", [None, 50])
# Print A ended on layer 50: inside B's count, B's whole count, past it.
@pytest.mark.parametrize("b_total", [120, 50, 8])
def test_no_layer_an_attempt_s_frames_repeat_is_its_own(frames, terminal_layer, b_total):
    """Review r5 of G09: in preparation the printer still holds the previous print's last layer
    (upstream #3317), in any frame up to the terminal one; the attempt reports none of it, so a print
    that laid no layer weighs, charges and counts nothing. The cost is a known limit: a print whose
    every RUNNING frame was missed (a reconnect, a lost delta) also reads as one before its first
    layer."""
    c = _client()
    _attempt_b(c, total=b_total)
    for frame in frames:
        push(c, **frame)
    terminal = {"gcode_state": "FAILED", "subtask_id": "200"}
    if terminal_layer is not None:
        terminal.update(layer_num=terminal_layer, mc_percent=100)
    push(c, **terminal)
    _assert_zero_counters(_the_event(c), total=b_total)


def test_a_print_whose_every_running_frame_was_missed_reads_as_one_before_its_first_layer():
    """The known limit review r5 of G09 accepted: B reached its layer 2, but this client saw no
    RUNNING frame -- an H2S's first frame after the start still holds A's layer, and the delta that
    carried RUNNING was lost. The attempt cannot tell B's layer from A's held one and reports none."""
    c = _client()
    _attempt_b(c)
    push(c, subtask_id="200", layer_num=50, mc_percent=0)
    push(c, subtask_id="200", layer_num=2, mc_percent=1)
    push(c, gcode_state="FAILED", subtask_id="200", layer_num=2, mc_percent=1)
    _assert_zero_counters(_the_event(c), total=120)


# --- C4: the attempt's own HMS ----------------------------------------------------------

RUNOUT = {"attr": 0x07002000, "code": 0x8011}  # 0700200000008011, filament runout
CANCEL_ECHO = 0x0300400C  # "the task was canceled"


def _codes(event):
    return [error["full_code"] for error in event["hms_errors"]]


def test_the_previous_prints_hms_is_not_the_attempts_reason():
    c = _client()
    push(c, gcode_state="IDLE", subtask_id="0")
    push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=3, total_layer_num=8)
    push(c, gcode_state="FAILED", subtask_id="100", hms=[RUNOUT])
    c.on_print_complete.reset_mock()
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200", print_error=0x03004006)
    assert _codes(_the_event(c)) == ["03004006"]
    assert c.state.hms_errors, "the live list is the printer card's and stays"


def test_the_attempts_register_fault_counts_even_when_the_card_already_shows_its_code():
    """A's array and B's register name the same short code: the card keeps one, the attempt its own."""
    c = _client()
    push(c, gcode_state="IDLE", subtask_id="0")
    push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=3, total_layer_num=8)
    push(c, gcode_state="FAILED", subtask_id="100", hms=[RUNOUT])
    c.on_print_complete.reset_mock()
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200", print_error=0x07008011)
    assert _codes(_the_event(c)) == ["07008011"]


@pytest.mark.parametrize("terminal", [{"hms": []}, {"print_error": 0}, {}])
def test_a_register_fault_of_the_pause_is_cleared_only_by_the_register(terminal):
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="PAUSE", print_error=0x03004006)
    push(c, gcode_state="FAILED", subtask_id="200", **terminal)
    assert _codes(_the_event(c)) == ([] if "print_error" in terminal else ["03004006"])


@pytest.mark.parametrize("hidden_at_failed", [False, True])
@pytest.mark.parametrize("hidden_at_report", [False, True])
def test_the_attempts_array_fault_follows_what_is_hidden_when_it_ends(hidden_at_report, hidden_at_failed):
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    code = "0700200000008011"
    if hidden_at_report:
        c.mute_hms(code)
    push(c, gcode_state="PAUSE", hms=[RUNOUT])
    (c.mute_hms if hidden_at_failed else c.unmute_hms)(code)
    push(c, gcode_state="FAILED", subtask_id="200")
    assert [e.full_code for e in c.state.hms_errors] == ([] if hidden_at_failed else [code])
    assert _codes(_the_event(c)) == ([] if hidden_at_failed else [code])


@pytest.mark.parametrize("terminal_clears_array", [False, True])
def test_the_attempts_own_pause_hms_stays_its_reason(terminal_clears_array):
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="PAUSE", hms=[RUNOUT])
    fields = {"hms": []} if terminal_clears_array else {}
    push(c, gcode_state="FAILED", subtask_id="200", print_error=CANCEL_ECHO, **fields)
    event = _the_event(c)
    if terminal_clears_array:
        assert _codes(event) == [] and event["cancelled_on_printer"] is True
    else:
        assert _codes(event) == ["0700200000008011"] and event["cancelled_on_printer"] is False


# --- AC3: outcomes and the finish photo ------------------------------------------------


@pytest.mark.parametrize(
    "setup, terminal, status",
    [
        (["PREPARE", "PAUSE"], "IDLE", "aborted"),
        (["PREPARE", "PAUSE"], "FINISH", "completed"),
        (["PREPARE"], "FINISH", "completed"),
        (["SLICING"], "FINISH", "completed"),
    ],
)
def test_terminal_outcome_is_read_from_the_attempts_last_status(setup, terminal, status):
    c = _client()
    _print_a(c)
    for state in setup:
        push(c, gcode_state=state, gcode_file="b.3mf", subtask_name="b", subtask_id="200")
    push(c, gcode_state=terminal, subtask_id="200")
    push(c, gcode_state=terminal, subtask_id="200")
    event = _the_event(c)
    assert event["status"] == status
    assert event["subtask_id"] == "200"


@pytest.mark.parametrize("a_took_photo", [True, False])
def test_finish_photo_of_the_attempt_fires_once_with_its_own_identity(a_took_photo):
    c = _client()
    _print_a(c)
    c._finish_photo_captured = a_took_photo
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_name="b", subtask_id="200")
    push(c, gcode_state="PAUSE", subtask_id="200")
    push(c, gcode_state="FINISH", subtask_id="200", stg_cur=22)
    push(c, gcode_state="FINISH", subtask_id="200", stg_cur=22)
    assert c.on_finish_photo_moment.call_count == 1
    photo = c.on_finish_photo_moment.call_args.args[0]
    assert photo["filename"] == "b.3mf"
    assert photo["subtask_name"] == "b"
    assert photo["subtask_id"] == "200"
    assert c._finish_photo_captured is a_took_photo
    assert _the_event(c)["status"] == "completed"


# --- AC4: D1 and consumed attempts ------------------------------------------------------


def _start_ids(c):
    return [call.args[0]["_print_observation"].current_id for call in c.on_print_start.call_args_list]


def test_d1_on_a_fresh_window_closes_nothing_and_shuts_the_latch():
    c = _client()
    push(c, gcode_state="IDLE")
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    assert c._completion_triggered is False
    push(c, gcode_state="IDLE", subtask_id="200")
    c.on_print_complete.assert_not_called()
    assert c._setup_attempt is None
    assert c._consumed_attempt_ids == {"200"}
    assert c._completion_triggered is True


def test_prepare_then_idle_is_no_completion_and_does_not_lend_its_id():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="IDLE", subtask_id="200")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="PREPARE", gcode_file="c.3mf", subtask_id="0")
    push(c, gcode_state="RUNNING", gcode_file="c.3mf", subtask_id="0", layer_num=1)
    assert _start_ids(c) == [None]


@pytest.mark.parametrize("carry", [False, True])
def test_repeats_of_a_consumed_attempt_neither_complete_nor_address_the_next(carry):
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    assert len(_events(c)) == 1
    push(c, gcode_state="FAILED", subtask_id="200")
    if carry:
        prior, c = c, _carry(c)
        prior.on_print_complete.reset_mock()
    push(c, gcode_state="PREPARE", gcode_file="c.3mf", subtask_name="c", subtask_id="0")
    push(c, gcode_state="FAILED", subtask_id="200")
    expected_before = 0 if carry else 1
    assert len(_events(c)) == expected_before, "a repeat of B closed C"
    push(c, gcode_state="FAILED", subtask_id="300")
    events = _events(c)
    assert len(events) == expected_before + 1
    assert events[-1]["subtask_id"] == "300"
    assert events[-1]["filename"] == "c.3mf"


def test_a_consumed_attempt_with_an_id_does_not_address_the_next_start():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    push(c, gcode_state="PREPARE", gcode_file="c.3mf", subtask_id="0")
    push(c, gcode_state="RUNNING", gcode_file="c.3mf", subtask_id="0", layer_num=1)
    assert _start_ids(c) == [None]


@pytest.mark.parametrize("c_ends", ["FAILED", "IDLE"])
def test_two_consumed_attempts_neither_address_a_third(c_ends):
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    push(c, gcode_state="PREPARE", gcode_file="c.3mf", subtask_id="300")
    push(c, gcode_state=c_ends, subtask_id="300")
    c = _carry(c)
    push(c, gcode_state="PREPARE", gcode_file="d.3mf", subtask_id="0")
    push(c, gcode_state="FAILED", subtask_id="200")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="FAILED", subtask_id="400")
    event = _the_event(c)
    assert event["subtask_id"] == "400"
    assert event["filename"] == "d.3mf"


# --- AC5: addressing --------------------------------------------------------------------


def test_a_terminal_naming_the_previous_print_is_not_the_attempts():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="100")
    push(c, gcode_state="FINISH", subtask_id="100")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="FAILED")
    event = _the_event(c)
    assert event["status"] == "failed"
    assert event["subtask_id"] == "200"


def test_an_attempt_without_id_takes_a_new_id_but_never_an_old_one():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="0")
    push(c, gcode_state="FAILED", subtask_id="100")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="FAILED", subtask_id="300")
    assert _the_event(c)["subtask_id"] == "300"


# --- AC6: acknowledgements and frames without a state ----------------------------------


def test_an_ack_is_no_decision_and_the_status_after_it_is():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="PAUSE", subtask_id="200")
    ack(c, command="stop", gcode_state="IDLE")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="IDLE")
    assert _the_event(c)["status"] == "aborted"


def test_a_frame_without_a_state_does_not_change_the_last_status():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="PAUSE", subtask_id="200")
    push(c, mc_percent=0, subtask_id="200")
    push(c, gcode_state="IDLE")
    assert _the_event(c)["status"] == "aborted"


def test_an_acked_failed_with_the_latch_open_waits_for_the_status():
    """On a fresh window the #1111 branch is open: the base completed on the ack itself."""
    c = _client()
    push(c, gcode_state="IDLE")
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    assert c._completion_triggered is False
    ack(c, gcode_state="FAILED", subtask_id="200")
    c.on_print_complete.assert_not_called()
    assert c._setup_attempt is not None
    push(c, gcode_state="FAILED", subtask_id="200")
    assert _the_event(c)["status"] == "failed"


def test_an_acked_failed_is_not_consumed_and_repeats_complete_once():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    ack(c, gcode_state="FAILED", subtask_id="200")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="FAILED", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    push(c, gcode_state="FAILED")
    push(c, gcode_state="IDLE")
    assert _the_event(c)["status"] == "failed"


# --- AC6a: old ids, the #1078 echo, the direct address ---------------------------------


def test_a_retired_id_never_addresses_the_attempt():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="0")
    push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="0", layer_num=1)
    push(c, gcode_state="FINISH", subtask_id="0")
    assert c._retired_run_id == "100"
    c.on_print_complete.reset_mock()
    push(c, gcode_state="PREPARE", gcode_file="c.3mf", subtask_id="100")
    push(c, gcode_state="FAILED", subtask_id="300")
    assert _the_event(c)["subtask_id"] == "300"


def test_an_echo_before_the_attempt_is_no_address_of_its_terminal():
    c = _client()
    _print_a(c)
    push(c, gcode_state="FINISH", subtask_id="200")  # #1078: the next job's id, still FINISH
    push(c, gcode_state="IDLE")
    ack(c, subtask_id="888")
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_name="b")
    push(c, gcode_state="FAILED")
    event = _the_event(c)
    assert event["subtask_id"] is None
    assert event["filename"] == "b.3mf"
    assert event["subtask_name"] == "b"


def test_the_echo_still_addresses_the_running_boundary():
    c = _client()
    _print_a(c)
    push(c, gcode_state="FINISH", subtask_id="200")
    push(c, gcode_state="IDLE")
    push(c, gcode_state="PREPARE", gcode_file="b.3mf")
    push(c, gcode_state="RUNNING", gcode_file="b.3mf", layer_num=1)
    assert _start_ids(c) == ["200"]


def test_the_attempts_own_id_outranks_a_terminal_of_another():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="300")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="FAILED", subtask_id="200")
    assert _the_event(c)["subtask_id"] == "200"


# --- AC6b: an attempt consumed without an id -------------------------------------------


def _consume_anonymous_b(c, b_ends):
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_name="b", subtask_id="0")
    if b_ends == "FINISH":
        push(c, gcode_state="PAUSE")
        push(c, gcode_state="FINISH")
        event = _the_event(c)
        assert event["status"] == "completed"
        assert event["subtask_id"] is None
    else:
        push(c, gcode_state="IDLE")
        c.on_print_complete.assert_not_called()
    c.on_print_complete.reset_mock()
    c.on_finish_photo_moment.reset_mock()


@pytest.mark.parametrize("b_ends", ["FINISH", "IDLE"])
@pytest.mark.parametrize("first_failed_sparse", [False, True])
def test_a_late_full_report_of_an_anonymous_attempt_does_not_address_the_next(b_ends, first_failed_sparse):
    c = _client()
    _print_a(c)
    _consume_anonymous_b(c, b_ends)
    push(c, gcode_state=b_ends, subtask_id="200")  # B still current, its id at last
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="PREPARE", gcode_file="c.3mf", subtask_name="c", subtask_id="0")
    if first_failed_sparse:
        push(c, gcode_state="FAILED")
    push(c, gcode_state="FAILED", subtask_id="300")
    push(c, gcode_state="FAILED", subtask_id="300")
    event = _the_event(c)
    assert event["subtask_id"] == (None if first_failed_sparse else "300")
    assert event["filename"] == "c.3mf"


def _send_c(c, monkeypatch):
    """BamDude sends job C (submission 300) through the real ``start_print``; the wire is a stub."""
    import json
    from unittest.mock import Mock

    from backend.app.services.farm_startup_guard import farm_startup_guard

    transport = Mock()
    with monkeypatch.context() as local:
        local.setattr(farm_startup_guard, "require", lambda: None)
        local.setattr(c, "_client", transport)
        local.setattr(c.state, "connected", True)
        assert c.start_print("c.3mf", submission_id="300")
    command = json.loads(transport.publish.call_args.args[1])["print"]
    assert (command["command"], command["subtask_id"]) == ("project_file", "300")


@pytest.mark.parametrize("b_ends", ["FINISH", "IDLE"])
@pytest.mark.parametrize("c_ends", ["FAILED", "RUNNING"])
def test_an_echo_of_the_next_command_after_an_anonymous_attempt_stays_the_next(b_ends, c_ends, monkeypatch):
    c = _client()
    _print_a(c)
    _consume_anonymous_b(c, b_ends)
    _send_c(c, monkeypatch)
    push(c, gcode_state=b_ends, subtask_id="300")  # #1078 echo of C while B is current
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="PREPARE", gcode_file="c.3mf", subtask_name="c", subtask_id="0")
    if c_ends == "FAILED":
        push(c, gcode_state="FAILED", subtask_id="300")
        assert _the_event(c)["subtask_id"] == "300"
    else:
        push(c, gcode_state="RUNNING", gcode_file="c.3mf", layer_num=1)
        assert _start_ids(c) == ["300"]


# --- AC7: a legacy-armed client ---------------------------------------------------------


def _legacy_armed(c):
    push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=5, total_layer_num=10)
    push(c, gcode_state="PREPARE", gcode_file="a.3mf", subtask_id="100")
    push(c, gcode_state="IDLE", subtask_id="100")
    assert c._was_running is True
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="PAUSE", subtask_id="200")


def test_a_legacy_armed_client_hands_completion_to_the_attempt():
    c = _client()
    _legacy_armed(c)
    assert c._completion_triggered is False
    push(c, gcode_state="FAILED", subtask_id="100")
    assert c._completion_triggered is False, "the diagnostic branch must not shut the latch on a rejected frame"
    push(c, gcode_state="IDLE", subtask_id="100")
    ack(c, command="stop", gcode_state="IDLE", subtask_id="200")
    c.on_print_complete.assert_not_called()
    push(c, gcode_state="FAILED")
    event = _the_event(c)
    assert event["status"] == "failed"
    assert event["subtask_id"] == "200"


@pytest.mark.parametrize("trigger", ["stage22", "last_layer"])
@pytest.mark.parametrize("photo_latch", [True, False])
def test_a_foreign_finish_takes_no_photo_while_the_attempt_is_armed(photo_latch, trigger):
    c = _client()
    _legacy_armed(c)
    c._finish_photo_captured = photo_latch
    fields = {"stg_cur": 22, "mc_percent": 100} if trigger == "stage22" else {"layer_num": 10}
    push(c, gcode_state="FINISH", subtask_id="100", **fields)
    c.on_finish_photo_moment.assert_not_called()
    c.on_print_complete.assert_not_called()


# --- AC8: the RUNNING boundary after a pause in preparation ----------------------------


def _boundary(paused):
    calls = []
    c = _client(calls)
    _print_a(c)
    calls.clear()
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    if paused:
        push(c, gcode_state="PAUSE", subtask_id="200", layer_num=2, timelapse=True)
        assert c._was_running is False
        assert c._inflight_recovery_pending is False
    push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200", layer_num=3)
    starts = [entry for entry in calls if entry[0] == "start"]
    assert len(starts) == 1
    assert calls[0][0] == "start", f"start must precede the first layer edge: {calls}"
    obs = starts[0][1]["_print_observation"]
    c.on_print_running_observed.assert_not_called()
    return obs.verdict, obs.previous_id, obs.current_id, obs.previous_state


def test_a_pause_in_preparation_does_not_change_the_start_observation():
    assert _boundary(paused=True) == _boundary(paused=False) == ("observed_new_start", "100", "200", "FINISH")


def test_a_pause_with_a_fault_a_tray_and_timelapse_starts_nothing_before_running():
    calls = []
    c = _client(calls)
    _print_a(c)
    c.on_usage_event = MagicMock()
    a_tray_log = c.state.tray_change_log.copy()
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(
        c,
        gcode_state="PAUSE",
        subtask_id="200",
        layer_num=2,
        timelapse=True,
        print_error=0x03008004,
        ams={"tray_now": "1"},
    )
    assert c.state.tray_now == 1 and c.state.timelapse is True and c.state.hms_errors
    assert c.state.tray_change_log == a_tray_log
    assert not c._timelapse_during_print and not c._was_running
    c.on_usage_event.assert_not_called()
    c.on_print_start.assert_not_called()
    c.on_print_running_observed.assert_not_called()
    calls.clear()
    push(c, gcode_state="RUNNING", gcode_file="b.3mf", layer_num=1, print_error=0)
    obs = c.on_print_start.call_args.args[0]["_print_observation"]
    assert (obs.verdict, obs.previous_id, obs.current_id, obs.previous_state) == (
        "observed_new_start",
        "100",
        "200",
        "FINISH",
    )
    assert calls == [("start", calls[0][1]), ("layer", 1, 0)]


# --- AC9: carry and RUNNING without a boundary -----------------------------------------


def _paused_b(c):
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_name="b", subtask_id="200", total_layer_num=12)
    push(c, gcode_state="PAUSE", subtask_id="200")


def test_a_carried_attempt_completes_on_the_new_client_with_its_figures():
    c = _client()
    _paused_b(c)
    c._captured_ams_mapping = [0, 1]
    prior = c
    c = _carry(c)
    c._captured_ams_mapping = prior._captured_ams_mapping  # the cell is not carried (out of scope, r7)
    push(c, gcode_state="FAILED", print_error=CANCEL_ECHO)
    event = _the_event(c)
    assert event["subtask_id"] == "200"
    assert event["filename"] == "b.3mf"
    assert event["subtask_name"] == "b"
    assert event["status"] == "failed"
    assert event["cancelled_on_printer"] is True  # the cancel echo, no fault reported
    assert event["hms_errors"] == []
    assert event["ams_mapping"] == [0, 1]
    _assert_zero_counters(event, total=12)


def test_a_carried_attempt_starts_once_on_running_with_a_file():
    calls = []
    c = _client()
    _paused_b(c)
    c = _carry(c, calls)
    generation = c._run_boundary_generation
    push(c, gcode_state="RUNNING", subtask_id="200")
    c.on_print_start.assert_not_called()
    assert c._setup_attempt is not None and c._setup_attempt.last_state == "PAUSE"
    assert c._run_boundary_generation == generation
    assert c._last_known_run_id == "100"
    push(c, gcode_state="RUNNING", gcode_file="b.3mf", subtask_id="200", layer_num=1)
    assert c.on_print_start.call_count == 1
    assert [entry[0] for entry in calls] == ["start", "layer"]
    obs = c.on_print_start.call_args.args[0]["_print_observation"]
    assert (obs.verdict, obs.previous_id, obs.current_id, obs.previous_state) == (
        "observed_new_start",
        "100",
        "200",
        "FINISH",
    )
    assert calls[0][0] == "start"


def test_running_without_a_boundary_does_not_take_the_attempts_completion():
    c = _client()
    _paused_b(c)
    c = _carry(c)
    push(c, gcode_state="RUNNING", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    c.on_print_start.assert_not_called()
    event = _the_event(c)
    assert event["status"] == "failed"
    assert event["subtask_id"] == "200"


def test_running_without_its_file_field_is_still_a_boundary_when_prepare_named_it():
    c = _client()
    _print_a(c)
    push(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="RUNNING", subtask_id="200", layer_num=1)
    push(c, gcode_state="RUNNING", subtask_id="200", layer_num=5, mc_percent=30)
    assert c.on_print_start.call_count == 1
    push(c, gcode_state="FAILED", subtask_id="200")
    event = _the_event(c)
    assert CompletionSnapshot.from_event(event).progress_percent == 30


def test_an_id_only_change_mid_print_outside_the_window_stays_a_boundary():
    c = _client()
    push(c, gcode_state="IDLE", gcode_file="", subtask_id="0")
    push(c, gcode_state="RUNNING", gcode_file="a.3mf", subtask_id="100", layer_num=1)
    c.on_print_start.reset_mock()
    push(c, gcode_state="RUNNING", subtask_id="200", layer_num=2)
    assert c.on_print_start.call_count == 1
    assert c.on_print_start.call_args.args[0]["_print_observation"].verdict == "different_client_run_id"


# --- AC10: a process that never saw the window -----------------------------------------


def test_process_fresh_pause_is_a_catch_up():
    c = _client()
    push(c, gcode_state="PAUSE", gcode_file="b.3mf", subtask_id="200")
    c.on_print_running_observed.assert_called_once()
    c.on_print_start.assert_not_called()


@pytest.mark.parametrize("setup", ["PREPARE", "SLICING"])
def test_process_fresh_setup_failure_is_issue_1111(setup):
    c = _client()
    push(c, gcode_state=setup, gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    push(c, gcode_state="IDLE")
    assert _the_event(c)["status"] == "failed"


def test_process_fresh_acked_prepare_then_failed_is_issue_1111():
    c = _client()
    ack(c, gcode_state="PREPARE", gcode_file="b.3mf", subtask_id="200")
    push(c, gcode_state="FAILED", subtask_id="200")
    assert _the_event(c)["status"] == "failed"
