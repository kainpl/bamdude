"""A dual-nozzle printer's nozzles are filed by MQTT extruder, whatever key reports them (G01·П1 §3).

``device.nozzle.info`` names a nozzle by its MQTT extruder id: 0 is the right one,
1 the left (BambuStudio ``DevNozzleSystem``). The older flat keys
``left_nozzle_*`` / ``right_nozzle_*`` were filed the other way round — left into
``nozzles[0]`` — so the same H2D read two different ways depending on the
firmware's report, and the slice planner compared a file's left side with the
right nozzle.

The nozzle code is read as BambuStudio's ``s_parse_nozzle_type`` reads it: a flow
class only from a code starting with ``H``; a ``C…`` code is a cutter. A nozzle
whose code no longer gives a class has an unread class, not the last one read.
"""

from __future__ import annotations

from backend.app.services.bambu_mqtt import BambuMQTTClient, _parse_nozzle_type


def _client() -> BambuMQTTClient:
    return BambuMQTTClient(ip_address="192.168.1.100", serial_number="TESTSERIAL0000", access_code="12345678")


def test_legacy_keys_land_where_device_info_puts_them():
    legacy, modern = _client(), _client()
    legacy._update_state(
        {
            "left_nozzle_diameter": "0.2",
            "right_nozzle_diameter": "0.4",
            "left_nozzle_type": "HH01",
            "right_nozzle_type": "HS00",
        }
    )
    modern._update_state(
        {
            "device": {
                "nozzle": {
                    "info": [
                        {"id": 0, "diameter": 0.4, "type": "HS00"},
                        {"id": 1, "diameter": 0.2, "type": "HH01"},
                    ]
                }
            }
        }
    )
    for c in (legacy, modern):
        assert c.state.nozzles[1].nozzle_diameter in ("0.2", "0.20")
        assert c.state.nozzles[1].nozzle_flow == "high_flow"
        assert c.state.nozzles[0].nozzle_diameter in ("0.4", "0.40")
        assert c.state.nozzles[0].nozzle_flow == "standard"


def test_parse_nozzle_type_reads_class_only_for_h_codes():
    assert _parse_nozzle_type("HH01") == ("hardened_steel", "high_flow")
    assert _parse_nozzle_type("CS01") == ("undefine", "")
    assert _parse_nozzle_type("XH01") == ("", "")
    assert _parse_nozzle_type("N/A") == ("undefine", "")
    assert _parse_nozzle_type("hardened_steel") == ("hardened_steel", "")


def test_a_code_without_class_clears_the_stale_class():
    c = _client()
    c._update_state({"device": {"nozzle": {"info": [{"id": 0, "diameter": 0.4, "type": "HH01"}]}}})
    assert c.state.nozzles[0].nozzle_flow == "high_flow"
    c._update_state({"device": {"nozzle": {"info": [{"id": 0, "diameter": 0.4, "type": "N/A"}]}}})
    assert c.state.nozzles[0].nozzle_flow == ""

    legacy = _client()
    legacy._update_state({"right_nozzle_type": "HH01"})
    legacy._update_state({"right_nozzle_type": "CS01"})
    assert legacy.state.nozzles[0].nozzle_flow == ""


def test_a_full_material_name_keeps_the_class():
    c = _client()
    c._update_state({"device": {"nozzle": {"info": [{"id": 0, "diameter": 0.4, "type": "HH01"}]}}})
    c._update_state({"device": {"nozzle": {"info": [{"id": 0, "diameter": 0.4, "type": "hardened_steel"}]}}})
    assert c.state.nozzles[0].nozzle_flow == "high_flow"
    assert c.state.nozzles[0].nozzle_type == "hardened_steel"
