"""A drying cycle cut off while the printer was out of sight is no finished cycle (upstream #3662).

The printer lost power mid-cycle and its first report after power came back
read dry_time 0. Against the 668 minutes it last showed, that looked like the
end of a cycle, so the drying auto-off switched the plug off again a few
minutes after power-on.
"""

from __future__ import annotations

import copy
from unittest.mock import MagicMock

import pytest

import backend.app.models.printer_location  # noqa: F401
from backend.app.services import bambu_mqtt as mod


@pytest.fixture
def client(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock["now"])
    completed: list[int] = []
    ended: list[object] = []
    c = mod.BambuMQTTClient(
        ip_address="192.168.1.100",
        serial_number="TEST-3662",
        access_code="12345678",
        on_drying_complete=completed.append,
        on_drying_cycle_end=ended.append,
    )
    c.state.connected = True
    c._clock, c._completed, c._ended = clock, completed, ended
    return c


def _report(client, dry_time, ams_id=128):
    client._handle_ams_data({"ams": [{"id": str(ams_id), "dry_time": dry_time, "tray": []}]})


def _minutes(client, minutes):
    client._clock["now"] += minutes * 60


def _drop(client):
    client._on_disconnect(None, None, rc=MagicMock(is_failure=True))


def test_a_power_loss_mid_cycle_is_not_a_finished_cycle(client):
    _report(client, 668)
    _drop(client)
    _minutes(client, 31)
    client.state.connected = True
    _report(client, 0)

    assert client._completed == []
    # The cycle is over all the same: its end is recorded, so its spools are
    # judged as for any cycle that ended short.
    assert len(client._ended) == 1


def test_bamdude_cutting_the_plug_under_a_cycle_is_a_cut_off(client):
    # 3 minutes left, power off for longer: the countdown could have run out,
    # but BamDude switched the plug off under it and the connection dropped.
    _report(client, 3)
    client.note_power_off()
    _drop(client)
    _minutes(client, 30)
    client.state.connected = True
    _report(client, 0)

    assert client._completed == []


def test_the_offline_mark_of_a_plug_off_notes_the_power_cut(client, monkeypatch):
    from backend.app.services.printer_manager import printer_manager

    monkeypatch.setitem(printer_manager._clients, 4242, client)
    _report(client, 3)
    printer_manager.mark_printer_offline(4242)
    _drop(client)
    _minutes(client, 30)
    client.state.connected = True
    _report(client, 0)

    assert client._completed == []


def test_a_power_cut_by_bamdude_lasts_until_the_printer_is_heard(client, monkeypatch):
    # What a plug's pending auto-off asks before it waits for an out-of-sight
    # printer: a cycle BamDude cut with the power is not waited for.
    from types import SimpleNamespace

    from backend.app.services.printer_manager import printer_manager

    def frame(c):
        c._on_message(None, None, SimpleNamespace(topic="", payload=b'{"print": {"command": "push_status"}}'))

    monkeypatch.setitem(printer_manager._clients, 4242, client)
    assert printer_manager.power_cut_by_bamdude(4242) is False
    printer_manager.mark_printer_offline(4242)
    assert printer_manager.power_cut_by_bamdude(4242) is True
    # A frame the printer sent before the power went (a relay that opened
    # after the switch returned, a frame already in the socket), handled ten
    # seconds after the mark: the cut stands.
    _minutes(client, 10 / 60)
    frame(client)
    assert printer_manager.power_cut_by_bamdude(4242) is True
    # A client rebuilt while the printer is still off keeps it, and a
    # connection within the grace does not end it either.
    rebuilt = mod.BambuMQTTClient(ip_address="192.168.1.100", serial_number="TEST-3662", access_code="12345678")
    rebuilt.carry_print_lifecycle_from(client)
    assert rebuilt.power_cut_by_bamdude is True
    rebuilt._request_topic_supported = False
    rebuilt._on_connect(MagicMock(), None, None, 0)
    assert rebuilt.power_cut_by_bamdude is True
    # Heard after the grace: over, by a message or by its broker taking the connection.
    _minutes(client, 1)
    frame(client)
    assert printer_manager.power_cut_by_bamdude(4242) is False
    rebuilt._on_connect(MagicMock(), None, None, 0)
    assert rebuilt.power_cut_by_bamdude is False
    assert printer_manager.power_cut_by_bamdude(4243) is False


def test_a_frame_sent_before_the_cut_keeps_the_cycle_cut_off(client, monkeypatch):
    # 20 minutes left; BamDude switches the plug off; a frame the printer sent
    # before the power went is handled five seconds later, then the link dies.
    # Ten hours on, the power is back and the countdown reads 0: that frame
    # used to close the gap the cut opened, and the cycle read as finished
    # (the drying auto-off then switched the plug off again, #3662).
    from backend.app.services.printer_manager import printer_manager

    monkeypatch.setitem(printer_manager._clients, 4242, client)
    _report(client, 20)
    printer_manager.mark_printer_offline(4242)
    _minutes(client, 5 / 60)
    client.state.connected = True
    _report(client, 20)
    _drop(client)
    _minutes(client, 600)
    client._request_topic_supported = False
    client._on_connect(MagicMock(), None, None, 0)
    _report(client, 0)

    assert client._completed == []
    assert [(cycle.ams_id, cycle.interrupted) for cycle in client._ended] == [(128, True)]


def test_a_frame_handled_between_the_two_marks_of_the_cut_keeps_the_cycle_cut_off(client, monkeypatch):
    # The offline mark notes the power cut in two steps; a frame on paho's
    # thread can be handled between them. Whichever step runs first, such a
    # frame must neither close the gap the cut opens nor make it a mere drop.
    from backend.app.services.printer_manager import printer_manager

    monkeypatch.setitem(printer_manager._clients, 4242, client)
    _report(client, 20)
    between = {"done": False}

    def frame_after(step):
        def run():
            step()
            if not between["done"]:
                between["done"] = True
                _report(client, 20)

        return run

    monkeypatch.setattr(client, "note_power_off", frame_after(client.note_power_off))
    monkeypatch.setattr(client, "note_power_cut_by_bamdude", frame_after(client.note_power_cut_by_bamdude))
    printer_manager.mark_printer_offline(4242)
    assert between["done"]
    _drop(client)
    _minutes(client, 600)
    client._request_topic_supported = False
    client._on_connect(MagicMock(), None, None, 0)
    _report(client, 0)

    assert client._completed == []
    assert [(cycle.ams_id, cycle.interrupted) for cycle in client._ended] == [(128, True)]


def test_a_plug_off_while_the_printer_is_out_of_sight_notes_no_power_cut(client, monkeypatch):
    # A Wi-Fi drop already hid the printer: the plug switched off may not feed
    # it at all (an accessory left marked as the printer's), so the drying
    # wait keeps the power by the cycle it last showed.
    from backend.app.services.printer_manager import printer_manager

    monkeypatch.setitem(printer_manager._clients, 4242, client)
    _drop(client)
    printer_manager.mark_printer_offline(4242)
    assert printer_manager.power_cut_by_bamdude(4242) is False


def test_a_cycle_that_could_have_finished_unseen_counts_as_finished(client):
    # A network drop near the end of a cycle: it ran out while unseen.
    _report(client, 3)
    _drop(client)
    _minutes(client, 10)
    client.state.connected = True
    _report(client, 0)

    assert client._completed == [128]


def test_a_network_drop_mid_cycle_keeps_the_cycle(client):
    _report(client, 600)
    _drop(client)
    _minutes(client, 5)
    client.state.connected = True
    _report(client, 595)
    assert client._completed == []
    # Nothing about the cycle was forgotten in the gap.
    assert client._dry_cycles[128]["peak"] == 600
    # Its real end afterwards is a finished cycle again.
    _minutes(client, 595)
    _report(client, 1)
    _report(client, 0)

    assert client._completed == [128]


def test_a_plug_off_the_printer_did_not_feel_changes_nothing(client):
    # The plug did not feed the printer: it keeps reporting, and its cycle ends
    # normally later.
    _report(client, 3)
    client.note_power_off()
    _report(client, 2)
    _minutes(client, 2)
    _report(client, 0)

    assert client._completed == [128]


def test_a_stop_on_the_printer_while_watched_is_still_a_finished_cycle(client):
    # No gap: an early end is the firmware's or the user's, as before.
    _report(client, 300)
    _report(client, 0)

    assert client._completed == [128]


def test_each_unit_is_judged_on_its_own_countdown(client):
    client._handle_ams_data({"ams": [{"id": "0", "dry_time": 2, "tray": []}, {"id": "1", "dry_time": 400, "tray": []}]})
    _drop(client)
    _minutes(client, 10)
    client.state.connected = True
    client._handle_ams_data({"ams": [{"id": "0", "dry_time": 0, "tray": []}, {"id": "1", "dry_time": 0, "tray": []}]})

    assert client._completed == [0]


def test_a_plug_off_alone_does_not_make_a_later_end_a_cut_off(client):
    # The connection never dropped after the plug went off, so the power was
    # not cut: the next report decides on the countdown alone.
    _report(client, 3)
    client.note_power_off()
    _minutes(client, 2)
    _report(client, 0)

    assert client._completed == [128]


def test_a_stale_connection_counts_as_out_of_sight(client, monkeypatch):
    _report(client, 668)
    monkeypatch.setattr(client, "is_stale", lambda: True)
    monkeypatch.setattr(client, "_reset_client_for_reconnect", lambda: None)
    client.check_staleness()
    _minutes(client, 31)
    client.state.connected = True
    _report(client, 0)

    assert client._completed == []


def test_a_forced_reconnect_counts_as_out_of_sight(client):
    # force_reconnect_stale_session closes the socket; its disconnect callback
    # is the one that notes the gap.
    _report(client, 668)
    client._stale_reconnecting = True
    _drop(client)
    _minutes(client, 31)
    client.state.connected = True
    _report(client, 0)

    assert client._completed == []


def test_a_frame_that_does_not_name_the_unit_leaves_the_gap_open(client):
    # Ours beyond upstream: the merged state keeps the unit's last countdown
    # through a frame naming only another unit, and that remembered value must
    # not answer for the gap — the unit's own 0 afterwards is still a cut-off.
    _report(client, 668)
    _drop(client)
    _minutes(client, 31)
    client.state.connected = True
    _report(client, 0, ams_id=0)
    _report(client, 0)

    assert client._completed == []


# ── How the cycle ended, for its record (upstream #3714) ─────────────────────


def test_a_cut_off_cycle_is_recorded_as_interrupted(client):
    _report(client, 668)
    _drop(client)
    _minutes(client, 31)
    client.state.connected = True
    _report(client, 0)

    assert [cycle.interrupted for cycle in client._ended] == [True]


def test_a_cycle_that_ran_out_is_not_interrupted(client):
    _report(client, 2)
    _minutes(client, 1)
    _report(client, 1)
    _minutes(client, 1)
    _report(client, 0)

    assert client._completed == [128]
    assert [cycle.interrupted for cycle in client._ended] == [False]


def test_a_stop_sent_near_the_end_is_still_an_interrupted_cycle(client):
    _report(client, 3)
    client._drying_stops_sent.add(128)
    _report(client, 0)

    assert client._completed == [128]  # the drying auto-off behaves as before
    assert [cycle.interrupted for cycle in client._ended] == [True]


def test_a_late_stop_does_not_interrupt_the_next_cycle_the_printer_starts(client):
    from backend.app.services.spool_drying import ran_to_term

    _report(client, 1)
    _report(client, 0)
    client._client = MagicMock()
    assert client.send_drying_command(128, temp=0, duration=0, mode=0)
    _report(client, 60)
    _report(client, 1)
    _report(client, 0)

    assert [ran_to_term(cycle) for cycle in client._ended] == [True, True]
    assert client._completed == [128, 128]


def test_a_start_sent_after_a_stop_clears_it(client):
    client._client = MagicMock()
    _report(client, 120)
    assert client.send_drying_command(128, temp=0, duration=0, mode=0)
    assert client.send_drying_command(128, temp=55, duration=2, mode=1, filament="PLA")
    _report(client, 120)
    _report(client, 1)
    _report(client, 0)

    assert [cycle.interrupted for cycle in client._ended] == [False]


# ── A rack AMS: its countdown is its dryer's (AMS 3H zone, P3C module) ───────


@pytest.fixture
def rack(monkeypatch):
    """An H3C (AMS 3H, id 32) or a P3C (AMS 3P, id 33) on the client's clock."""
    from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME, P3C_FRAME

    clock = {"now": 1000.0}
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock["now"])

    def make(model):
        completed: list[int] = []
        ended: list[object] = []
        c = mod.BambuMQTTClient(
            ip_address="192.0.2.36",
            serial_number=f"{model}-3662",
            access_code="12345678",
            model=model,
            on_drying_complete=completed.append,
            on_drying_cycle_end=ended.append,
        )
        c.state.connected = True
        c._clock, c._completed, c._ended = clock, completed, ended
        c._process_message({"print": copy.deepcopy(H3C_FRAME if model == "H3C" else P3C_FRAME)})
        return c

    return make


def _rack_frame(model, minutes):
    from backend.tests.unit.test_rack_drying_dries_its_slots import _h3c_frame, _p3c_frame

    return _h3c_frame(minutes) if model == "H3C" else _p3c_frame(minutes)


def _rack_report(client, model, minutes):
    client._process_message({"print": _rack_frame(model, minutes)})


RACKS = [("H3C", 32), ("P3C", 33)]


@pytest.mark.parametrize(("model", "ams_id"), RACKS)
def test_a_rack_ams_cut_off_unseen_is_not_a_finished_cycle(rack, model, ams_id):
    client = rack(model)
    _rack_report(client, model, 0)
    _rack_report(client, model, 600)
    _drop(client)
    _minutes(client, 1)
    client.state.connected = True
    _rack_report(client, model, 0)

    assert client._completed == []
    assert [(cycle.ams_id, cycle.interrupted) for cycle in client._ended] == [(ams_id, True)]
    assert client._dry_unseen == {}


@pytest.mark.parametrize(("model", "ams_id"), RACKS)
def test_a_rack_cycle_seen_again_after_a_gap_closes_the_gap(rack, model, ams_id):
    # A rack unit left out of sight forever kept the power-cut flags set, and a
    # later end of another unit across a blip read as cut off.
    client = rack(model)
    _rack_report(client, model, 600)
    _drop(client)
    _minutes(client, 5)
    client.state.connected = True
    _rack_report(client, model, 595)

    assert client._dry_unseen == {}
    _rack_report(client, model, 0)
    assert client._completed == [ams_id]


def test_a_p3c_frame_without_its_module_leaves_the_gap_open(rack):
    # The module's countdown is kept between frames: an AMS block with no
    # ``device.ht`` of its own reports nothing for the gap.
    client = rack("P3C")
    _rack_report(client, "P3C", 600)
    _drop(client)
    _minutes(client, 31)
    client.state.connected = True
    frame = _rack_frame("P3C", 0)
    del frame["device"]["ht"]
    client._process_message({"print": frame})
    assert 33 in client._dry_unseen

    _rack_report(client, "P3C", 0)
    assert client._completed == []


def test_a_p3c_module_report_in_a_frame_of_its_own_still_counts(rack):
    # ``device.ht`` and the AMS block may arrive in different frames: the
    # module's report is read by the next AMS block.
    client = rack("P3C")
    _rack_report(client, "P3C", 600)
    _drop(client)
    _minutes(client, 31)
    client.state.connected = True
    client._process_message({"print": {"command": "push_status", "device": {"ht": {"remain_time": 0, "state": 0}}}})
    frame = _rack_frame("P3C", 0)
    del frame["device"]["ht"]
    client._process_message({"print": frame})

    assert client._completed == []
    assert [cycle.interrupted for cycle in client._ended] == [True]


@pytest.mark.parametrize("plug_off", [False, True], ids=["drop", "plug-off-then-drop"])
def test_a_p3c_module_report_from_before_the_gap_does_not_answer_for_it(rack, plug_off):
    # The module's last tick came in a frame of its own just before the drop:
    # the first AMS block after the gap must not read it as a report for the gap.
    client = rack("P3C")
    _rack_report(client, "P3C", 600)
    client._process_message({"print": {"command": "push_status", "device": {"ht": {"remain_time": 599, "state": 2}}}})
    if plug_off:
        client.note_power_off()
    _drop(client)
    _minutes(client, 31)
    client.state.connected = True
    frame = _rack_frame("P3C", 0)
    del frame["device"]["ht"]
    client._process_message({"print": frame})
    assert 33 in client._dry_unseen

    _rack_report(client, "P3C", 0)
    assert client._completed == []
    assert [(cycle.ams_id, cycle.interrupted) for cycle in client._ended] == [(33, True)]


@pytest.mark.parametrize(("model", "ams_id"), RACKS)
def test_a_parked_rack_countdown_is_seen(rack, model, ams_id):
    # A countdown that holds still in no live phase is a parked timer, on a
    # rack AMS as on any other.
    client = rack(model)
    for look in range(2):
        if look:
            _minutes(client, mod.DRY_COUNTDOWN_STALL_SECONDS / 60 + 1)
        frame = _rack_frame(model, 600)
        if model == "H3C":
            frame["ams"]["ams"][0]["info"] = "240842006"  # idle phase, the countdown held
        client._process_message({"print": frame})

    [unit] = [u for u in client.state.raw_data["ams"] if str(u.get("id")) == str(ams_id)]
    assert unit["dry_countdown_stalled"] is True
