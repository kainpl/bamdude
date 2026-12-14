"""An external-only print starts on the external spool (upstream #3832).

An A2L without an AMS reports ``tray_now`` 0 while idle. The print's mapping is
captured after that frame, and the printer repeats ``tray_now`` only when it
changes, so the print-start seed of the tray log read the stale 0. When the next
``tray_now`` came late (a stale connection, then the reconnect pushall at layer
82), every layer before it went to AMS 0 slot 0, which has no spool. The #1822
rule (every filament mapped to the external spool → the slot is the external
spool) is now one helper, read from the slot the firmware reported, and applied
to the stored value at the print start too.
"""

from __future__ import annotations

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient


def _ams(tray_now: int) -> dict:
    return {"print": {"ams": {"tray_now": str(tray_now)}}}


@pytest.fixture
def client() -> BambuMQTTClient:
    return BambuMQTTClient(ip_address="192.0.2.10", serial_number="TEST_A2L", access_code="12345678")


def _start(client: BambuMQTTClient, mapping) -> list[int]:
    client._process_message(_ams(0))  # idle, before the print command
    seen: list[int] = []
    client.on_print_start = lambda *_args, **_kw: seen.append(client.state.tray_now)
    client._captured_ams_mapping = mapping
    client._previous_gcode_state = "IDLE"
    client._process_message({"print": {"gcode_state": "RUNNING", "gcode_file": "plate.3mf"}})
    return seen


class TestPrintStartSeed:
    def test_an_external_only_print_seeds_the_external_spool(self, client):
        seen = _start(client, [254])

        assert client.state.tray_change_log == [(254, 0)]
        assert client.state.tray_now == 254
        assert client.state.last_loaded_tray == 254
        # The usage tracker reads the start tray in on_print_start.
        assert seen == [254]

    def test_a_late_tray_now_is_not_a_tray_change(self, client):
        _start(client, [254])
        client.state.layer_num = 82

        client._process_message(_ams(0))  # the reconnect pushall

        assert client.state.tray_change_log == [(254, 0)]

    def test_an_unresolved_external_mapping_seeds_the_external_spool(self, client):
        _start(client, [-1])
        assert client.state.tray_change_log == [(254, 0)]

    @pytest.mark.parametrize("mapping", [None, [0], [0, 254]])
    def test_other_prints_seed_the_reported_tray(self, client, mapping):
        _start(client, mapping)
        assert client.state.tray_change_log == [(0, 0)]
        assert client.state.tray_now == 0

    def test_an_a2l_with_an_ams_lite_seeds_the_external_spool(self, client):
        """With an AMS Lite the idle slot 0 is kept as tray 24: the rule reads the reported slot."""
        client._has_a2l_am_unit = True
        client._process_message(_ams(0))
        assert client.state.tray_now == 24

        _start(client, [254])

        assert client.state.tray_change_log == [(254, 0)]

    def test_an_a2l_printing_from_its_ams_lite_is_left_alone(self, client):
        client._has_a2l_am_unit = True
        _start(client, [24])
        assert client.state.tray_change_log == [(24, 0)]

    def test_a_dual_nozzle_printer_is_left_alone(self, client):
        client._is_dual_nozzle = True
        client._reported_tray_now = 0
        client.state.tray_now = 0
        client._captured_ams_mapping = [254]
        client._previous_gcode_state = "IDLE"

        client._process_message({"print": {"gcode_state": "RUNNING", "gcode_file": "plate.3mf"}})

        assert client.state.tray_now == 0


class TestTheStoredValue:
    def test_nothing_to_apply_without_a_captured_mapping(self, client):
        client._process_message(_ams(0))
        client.apply_external_feed()
        assert client.state.tray_now == 0

    def test_applied_once_the_mapping_is_known(self, client):
        client._process_message(_ams(0))
        client._captured_ams_mapping = [254]
        client.apply_external_feed()
        assert client.state.tray_now == 254
        assert client.state.last_loaded_tray == 254
