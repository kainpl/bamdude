"""A rack AMS dries only its dryer's slots, and its cycle-end report names them (upstream #3891).

An AMS 3H dries the two slots of its drying zone; an AMS 3P only the slots of
the P3C's dryer module. Every other AMS dries the whole unit, so its report
names no slots (None); a rack AMS whose dryer never named its slots reports an
empty tuple, which marks no spool.
"""

from __future__ import annotations

import copy

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME, P3C_FRAME

ZONES = [
    {"zone_id": 0, "zone_slots": [5, 7]},
    {"zone_id": 1, "zone_slots": [0, 1, 2, 3, 4, 6, 8]},
]


def _client(frame: dict, model: str) -> tuple[BambuMQTTClient, list]:
    client = BambuMQTTClient(ip_address="192.0.2.31", serial_number=f"{model}0031", access_code="x", model=model)
    reports: list = []
    client.on_drying_cycle_end = reports.append
    client._process_message({"print": copy.deepcopy(frame)})
    return client, reports


def _h3c_frame(minutes: int, slots: list | None = None) -> dict:
    """The unit's ``info`` says drying (phase 2) while the countdown runs, idle at 0."""
    frame = copy.deepcopy(H3C_FRAME)
    zones = copy.deepcopy(ZONES)
    for zone in zones:
        zone["dry_time"] = minutes
    if slots is not None:
        zones[0]["zone_slots"] = slots
    unit = frame["ams"]["ams"][0]
    unit["zone_info"] = zones
    unit["info"] = "240842026" if minutes else "240842006"
    return frame


def _p3c_frame(minutes: int) -> dict:
    frame = copy.deepcopy(P3C_FRAME)
    frame["device"]["ht"] = {"remain_time": minutes, "state": 0}
    return frame


def test_an_ams_3h_names_its_drying_zone():
    client, reports = _client(_h3c_frame(0), "H3C")
    client._process_message({"print": _h3c_frame(675)})
    client._process_message({"print": _h3c_frame(0)})

    [report] = reports
    assert (report.ams_id, report.slots) == (32, (5, 7))


def test_the_slots_seen_while_it_ran_win_over_the_end():
    client, reports = _client(_h3c_frame(675), "H3C")
    client._process_message({"print": _h3c_frame(0, slots=[0, 1])})

    [report] = reports
    assert report.slots == (5, 7)


def test_an_ams_3p_names_the_p3c_dryer_s_slots():
    client, reports = _client(_p3c_frame(0), "P3C")
    client._process_message({"print": _p3c_frame(90)})
    client._process_message({"print": _p3c_frame(0)})

    [report] = reports
    assert (report.ams_id, report.slots) == (33, (1, 3))


def test_slots_first_reported_at_the_end_are_used():
    client, _ = _client(H3C_FRAME, "H3C")
    assert client._drying_cycle_slots(32, {"id": "32", "dry_zone_slots": [7, 5]}, {"slots": ()}) == (5, 7)


def test_a_rack_ams_whose_dryer_named_no_slot_names_none():
    """Empty, not None: None would mark every spool of the unit."""
    client, _ = _client(H3C_FRAME, "H3C")
    assert client._drying_cycle_slots(32, {"id": "32"}, {"slots": ()}) == ()


def test_a_regular_ams_dries_the_whole_unit():
    client = BambuMQTTClient(ip_address="192.0.2.32", serial_number="X1C0032", access_code="x")
    reports: list = []
    client.on_drying_cycle_end = reports.append
    for minutes in (0, 360, 0):
        client._handle_ams_data({"ams": [{"id": "0", "dry_time": minutes, "tray": []}]})

    [report] = reports
    assert report.slots is None
    assert client._drying_cycle_slots(0, {"id": "0", "dry_zone_slots": [5, 7]}, {"slots": (5, 7)}) is None
