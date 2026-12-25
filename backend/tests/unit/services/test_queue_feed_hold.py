"""What a queued job waits for before its filaments are judged (upstream #4079, 255d36973).

* A printer that has just connected names its AMS slots some seconds later: a slot the presence bits say is
  occupied but that names no filament yet is not «the wrong filament».
* An AMS 3P slot (P3C) is fed by hand: a queued job waits until its filament is in the PrintTool.

Both are the queue's own waits. A person's direct print is judged by the resolver alone.
"""

from __future__ import annotations

import copy
import time

import pytest

from backend.app.core.filament_scope import ALL_FILAMENTS
from backend.app.services import printer_feed_snapshot
from backend.app.services.filament_requirements import PrintRequirements, SourceIdentity
from backend.app.services.filament_routing import RoutingPolicy, queue_hold, resolve_filament_routing
from backend.app.services.printer_feed_snapshot import FEED_SETTLE_SECONDS, FeedTelemetry, snapshot_from_state
from backend.tests.unit.test_h3c_p3c_dispatch import P3C_CALIBRATED, _client
from backend.tests.unit.test_h3c_p3c_telemetry import P3C_FRAME


def frame(*trays, bits="f", exist="1"):
    return {
        "command": "push_status",
        "ams": {
            "ams_exist_bits": exist,
            "tray_exist_bits": bits,
            "ams": [{"id": "0", "tray": [{"id": str(i), **t} for i, t in enumerate(trays)]}],
        },
        "vt_tray": {"id": "254", "tray_type": ""},
    }


def spool(material="PLA", color="FF0000FF"):
    return {"tray_type": material, "tray_color": color, "tray_info_idx": "GFL99"}


BLANK: dict = {}


def requirements(*slots, model="N7"):
    return PrintRequirements(
        "ok",
        source_identity=SourceIdentity("synthetic", 1, 1),
        resolved_plate_id=1,
        model=model,
        used_filaments=tuple(
            {"slot_id": i + 1, "type": "PLA", "color": "#FF0000", "used_grams": 1, "tray_info_idx": None, **s}
            for i, s in enumerate(slots)
        ),
    )


def p2s(payload):
    return _client(payload, "P2S", serial="P2SA0001")


def judged(client, policy=None, *slots):
    policy = policy or RoutingPolicy()
    snapshot = client.get_feed_snapshot(1)
    result = resolve_filament_routing(requirements(*(slots or ({},))), policy, snapshot, filament_scope=ALL_FILAMENTS)
    return result, queue_hold(result, policy, snapshot)


def age(client, seconds):
    client.state.feed_telemetry.started = time.monotonic() - seconds


# --- the printer is still naming its slots --------------------------------------------------


def test_an_occupied_slot_without_a_filament_is_still_being_reported():
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))
    assert client.get_feed_snapshot(1).settling


def test_an_empty_slot_is_not_waited_for():
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="1"))
    assert not client.get_feed_snapshot(1).settling


def test_a_unit_that_sent_no_slots_is_still_being_reported():
    payload = frame(bits="1")
    del payload["ams"]["ams"][0]["tray"]
    assert p2s(payload).get_feed_snapshot(1).settling


def test_an_ams_named_only_by_its_bit_is_still_being_reported():
    payload = frame()
    del payload["ams"]["ams"]
    assert p2s(payload).get_feed_snapshot(1).settling


def test_a_printer_without_an_ams_reports_nothing_more():
    assert not p2s(frame(exist="0", bits="0")).get_feed_snapshot(1).settling


def test_the_wait_ends_a_minute_after_the_connection():
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))
    age(client, FEED_SETTLE_SECONDS + 1)
    assert not client.get_feed_snapshot(1).settling


def test_the_wait_is_no_part_of_the_revision():
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))
    before = client.get_feed_snapshot(1)
    age(client, FEED_SETTLE_SECONDS + 1)
    after = client.get_feed_snapshot(1)
    assert before.settling and not after.settling
    assert before.marker == after.marker


def test_a_new_connection_starts_the_wait_again():
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))
    age(client, FEED_SETTLE_SECONDS + 1)
    client.state.feed_telemetry = FeedTelemetry()
    client._process_message({"print": copy.deepcopy(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))})
    assert client.get_feed_snapshot(1).settling


# --- what the queue makes of it -------------------------------------------------------------


def test_a_mismatch_is_not_said_while_a_slot_is_unread():
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))
    direct, queued = judged(client)
    assert direct.reason == "material_mismatch"  # a person's direct print hears what the trays say now
    assert (queued.status, queued.reason, queued.plan) == ("unknown", "feed_state_unavailable", None)


def test_the_same_mismatch_is_said_once_the_minute_is_over():
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))
    age(client, FEED_SETTLE_SECONDS + 1)
    direct, queued = judged(client)
    assert queued == direct and queued.reason == "material_mismatch"


def test_an_exact_colour_does_not_wait():
    client = p2s(frame(spool(color="FF0000FF"), BLANK, BLANK, BLANK, bits="3"))
    direct, queued = judged(client)
    assert queued == direct and queued.status == "compatible"


def test_another_colour_waits_for_the_unread_slot():
    client = p2s(frame(spool(color="0000FFFF"), BLANK, BLANK, BLANK, bits="3"))
    direct, queued = judged(client)
    assert direct.status == "compatible"
    assert queued.reason == "feed_state_unavailable"
    age(client, FEED_SETTLE_SECONDS + 1)
    assert judged(client)[1].status == "compatible"


@pytest.mark.parametrize(
    ("pin", "reason"),
    [
        # The chosen slot is known: the unread one changes nothing, whatever the answer is.
        ({"source_id": 0, "type": "PLA"}, None),
        ({"source_id": 1}, "material_mismatch"),
        # The chosen slot is the unread one.
        ({"source_id": 2}, "feed_state_unavailable"),
    ],
)
def test_a_chosen_slot_waits_only_for_itself(pin, reason):
    client = p2s(frame(spool(color="0000FFFF"), spool("PETG"), BLANK, BLANK, bits="7"))
    _direct, queued = judged(client, RoutingPolicy(mode="pinned", physical_pins={1: pin}))
    assert queued.reason == reason


def test_a_job_of_the_external_spool_does_not_wait_for_the_ams():
    client = p2s(frame(BLANK, BLANK, BLANK, BLANK, bits="1"))
    direct, queued = judged(client, RoutingPolicy(feed_policy="external_only"))
    assert queued == direct and queued.reason == "material_mismatch"


def test_a_refusal_of_the_job_itself_is_said_at_once():
    client = p2s(frame(BLANK, BLANK, BLANK, BLANK, bits="1"))
    policy = RoutingPolicy()
    snapshot = client.get_feed_snapshot(1)
    result = resolve_filament_routing(requirements({}, model="C12"), policy, snapshot, filament_scope=ALL_FILAMENTS)
    assert result.reason == "model_mismatch"
    assert queue_hold(result, policy, snapshot) == result


# --- an AMS 3P slot (P3C) ---------------------------------------------------------------------


@pytest.fixture
def p3c():
    client = _client(P3C_FRAME, "P3C", serial="P3CB0001")
    client.state.nozzle_rack = [{"id": 16 + a, "addr_id": a, "type": "HS00", "diameter": "0.4"} for a in range(7)]
    client.state.rack_holder_info2 = P3C_CALIBRATED
    return client


def rack_judged(client, policy):
    snapshot = snapshot_from_state(2, "P3C", client.state)
    result = resolve_filament_routing(
        requirements({"color": "#FFFFFF"}, model="N11"), policy, snapshot, filament_scope=ALL_FILAMENTS
    )
    return result, queue_hold(result, policy, snapshot)


def feed(client, addr, tray):
    """Filament of ``tray`` at the inlet of the hotend in dock ``addr`` (``stat`` bit 5, ``snow``)."""
    entry = client.state.nozzle_rack[addr]
    uid, slot = client.tray_layout().slot_key(tray)
    entry.update(stat=0b100000, snow=(uid << 8) | slot)


def test_a_chosen_ams_3p_slot_waits_until_its_print_tool_holds_the_filament(p3c):
    policy = RoutingPolicy(mode="pinned", physical_pins={1: {"source_id": 40}})
    direct, queued = rack_judged(p3c, policy)
    assert direct.status == "compatible" and [n["code"] for n in direct.notices] == ["manual_feed_slot"]
    assert queued.status == "incompatible" and queued.reason == "rack_slot_not_loaded"
    assert queued.params["print_tools"] == "4"
    assert queued.params["rack_slots"] == "AMS-3P 4"
    ((spool_named),) = queued.params["hand_fed"]
    assert (spool_named["colour_hex"], spool_named["rack_slots"]) == ("FFFFFF", "AMS-3P 4")

    feed(p3c, 3, 40)
    direct, queued = rack_judged(p3c, policy)
    assert queued == direct and queued.status == "compatible" and queued.notices == ()


def test_an_automatic_plan_names_the_ams_3p_slots_to_load(p3c):
    direct, queued = rack_judged(p3c, RoutingPolicy())
    assert direct.reason == "rack_manual_feed_only"
    assert queued.reason == "rack_slot_not_loaded"
    assert queued.params["print_tools"] == direct.params["print_tools"]
    assert queued.params["rack_slots"].startswith("AMS-3P ")


def test_a_pinned_external_input_keeps_the_notice_alone(p3c):
    p3c._process_message(
        {"print": {"command": "push_status", "vir_slot": [{"id": "252", "tray_type": "PLA", "tray_color": "FFFFFFFF"}]}}
    )
    p3c.state.nozzle_rack[3].update(stat=0, snow=252 << 8)  # PrintTool 4 takes its own input, nothing in it
    policy = RoutingPolicy(mode="pinned", physical_pins={1: {"source_id": 252}})
    snapshot = snapshot_from_state(2, "P3C", p3c.state)
    source = next(s for s in snapshot.sources if s.id == 252)
    result = resolve_filament_routing(
        requirements({"type": source.material, "color": "#FFFFFF"}, model="N11"),
        policy,
        snapshot,
        filament_scope=ALL_FILAMENTS,
    )
    assert result.status == "compatible" and [n["code"] for n in result.notices] == ["manual_feed"]
    assert queue_hold(result, policy, snapshot) == result


def test_the_clock_is_monotonic(monkeypatch):
    """The minute is counted by a clock a corrected system time does not move."""
    client = p2s(frame(spool("PETG"), BLANK, BLANK, BLANK, bits="3"))
    monkeypatch.setattr(printer_feed_snapshot.time, "monotonic", lambda: client.state.feed_telemetry.started + 61)
    assert not client.get_feed_snapshot(1).settling
