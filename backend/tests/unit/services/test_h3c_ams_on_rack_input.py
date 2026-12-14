"""An AMS plugged into an AMS 3H input on the H3C (upstream #3906).

The AMS 3H and the AMS on its input both report a bare slot: ``tray_now`` "2"
is slot 2 of either. The toolhead's ``snow`` names the unit
(``(ams_id << 8) | slot``), and the print's ``mapping`` does too. Frames from
upstream's reporter (H3C fw 01.01.03.00): AMS 0 on input 1, printing from its
slot 3 with ``tray_now`` "2", ``snow`` 2, ``mapping`` [65535, 2].

A frame that carries the snow was already placed right; a frame without one put
the bare slot on the rack, and the runout's ``tray_tar`` / ``tray_pre`` always
went to the rack.
"""

from __future__ import annotations

import copy

from backend.app.services.bambu_mqtt import BambuMQTTClient


def _tray(slot: int, kind: str, colour: str) -> dict:
    return {"id": str(slot), "state": 11, "tray_type": kind, "tray_color": colour, "remain": -1}


FRAME = {
    "command": "push_status",
    "ams": {
        "tray_now": "2",
        "ams_exist_bits": "2001",
        "tray_exist_bits": "1de000000f",
        "ams": [
            {"id": "0", "info": "50002003", "tray": [_tray(k, "PETG", "000000FF") for k in range(4)]},
            {"id": "32", "info": "240002006", "tray": [_tray(k, "PLA", "E24585FF") for k in range(9)]},
        ],
    },
    "mapping": [65535, 2],
    "device": {"extruder": {"state": 1, "info": [{"id": 0, "snow": 2, "spre": 2, "star": 2}]}},
}


def _frame(tray_now: str = "2", snow: int | None = 2) -> dict:
    frame = copy.deepcopy(FRAME)
    frame["ams"]["tray_now"] = tray_now
    if snow is None:
        del frame["device"]
    else:
        frame["device"]["extruder"]["info"][0]["snow"] = snow
    return frame


def _ingested(frame: dict) -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="10.0.0.1", serial_number="H3C-3906", access_code="c", model="H3C")
    client._process_message({"print": frame})
    return client


class TestTrayNow:
    def test_snow_on_the_ams_names_its_tray(self):
        assert _ingested(_frame()).state.tray_now == 2

    def test_snow_on_the_ams3h_keeps_the_rack_slot(self):
        assert _ingested(_frame(snow=(32 << 8) | 2)).state.tray_now == 30

    def test_without_any_snow_the_slot_stays_on_the_rack(self):
        client = _ingested(_frame(snow=None))
        client._process_message({"print": {"ams": {"tray_now": "2"}}})
        assert client.state.tray_now == 30

    def test_an_earlier_snow_counts_only_while_it_agrees(self):
        client = _ingested(_frame())
        assert client.state.tray_now == 2
        # A bare AMS push, no toolhead data: snow 2 still names slot 2 ...
        client._process_message({"print": {"ams": {"tray_now": "2"}}})
        assert client.state.tray_now == 2
        # ... but not slot 3, which is the rack's.
        client._process_message({"print": {"ams": {"tray_now": "3"}}})
        assert client.state.tray_now == 31

    def test_an_earlier_snow_on_the_rack_leaves_the_rack(self):
        client = _ingested(_frame(snow=(32 << 8) | 2))
        client._process_message({"print": {"ams": {"tray_now": "2"}}})
        assert client.state.tray_now == 30


def _runout(tray_tar: str, *, mapping: list | None, units: list | None = None) -> BambuMQTTClient:
    """The tray_tar of a pause, read after a frame that carried ``mapping`` (or none)."""
    frame = _frame()
    if units is not None:
        frame["ams"]["ams"] = units
    if mapping is None:
        del frame["mapping"]
    else:
        frame["mapping"] = mapping
    client = _ingested(frame)
    client._process_message({"print": {"ams": {"tray_tar": tray_tar, "tray_pre": tray_tar}}})
    return client


class TestRunoutSlots:
    def test_the_mapping_names_the_ams_tray(self):
        client = _runout("2", mapping=[65535, 2])
        assert client.state.tray_tar == 2
        assert client.state.tray_pre == 2

    def test_the_mapping_names_the_rack_slot(self):
        assert _runout("2", mapping=[(32 << 8) | 2]).state.tray_tar == 30

    def test_unplaceable_is_not_the_rack(self):
        assert _runout("2", mapping=None).state.tray_tar == -1
        assert _runout("2", mapping=[2, (32 << 8) | 2]).state.tray_tar == -1

    def test_rack_slots_above_3_stay_on_the_rack(self):
        assert _runout("6", mapping=None).state.tray_tar == 34

    def test_a_rack_alone_is_unchanged(self):
        rack_only = [copy.deepcopy(FRAME["ams"]["ams"][1])]
        assert _runout("2", mapping=None, units=rack_only).state.tray_tar == 30
