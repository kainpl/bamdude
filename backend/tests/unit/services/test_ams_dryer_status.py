"""What an AMS unit's status tells the drying popover (upstream #3892).

The length of the drying cycle BamDude sent, for the cycle's progress: a cycle
started at the printer, or before BamDude restarted, has no length we know,
so None, never a guess. A rack AMS's dryer: the slots it heats, its humidity
and its zone's temperature; a unit that dries as a whole has none.
"""

from __future__ import annotations

import copy

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient, PrinterState
from backend.app.services.printer_manager import ams_units_for
from backend.tests.unit.test_rack_drying_dries_its_slots import _h3c_frame, _p3c_frame


def _state() -> PrinterState:
    state = PrinterState()
    state.connected = True
    state.raw_data = {"ams": [{"id": "0", "dry_time": 600, "tray": []}]}
    return state


class TestTheCycleLength:
    def test_the_length_comes_from_the_cycle_we_sent(self):
        targets = {0: {"temp": 55, "filament": "PLA", "duration_hours": 12}}

        [unit] = ams_units_for(_state(), 1, targets)

        assert (unit.dry_duration_hours, unit.dry_target_temp, unit.dry_filament) == (12, 55, "PLA")

    @pytest.mark.parametrize(
        "targets",
        [None, {}, {0: {"temp": 55, "filament": "PLA"}}, {0: {"temp": 55, "duration_hours": "x"}}],
    )
    def test_an_unknown_length_is_none(self, targets):
        [unit] = ams_units_for(_state(), 1, targets)

        assert unit.dry_duration_hours is None


def _rack_unit(frame: dict, model: str):
    client = BambuMQTTClient(ip_address="192.0.2.41", serial_number=f"{model}0041", access_code="x", model=model)
    client._process_message({"print": copy.deepcopy(frame)})
    return ams_units_for(client.state, 1, None)[0]


class TestARackAmsDryer:
    def test_an_ams_3h_names_its_drying_zone(self):
        frame = _h3c_frame(0)
        frame["ams"]["ams"][0]["zone_info"][0].update({"temp": "52.5", "humidity_raw": "18"})

        unit = _rack_unit(frame, "H3C")

        assert unit.dryer_slots == [5, 7]
        assert unit.dryer_temp == 52.5

    def test_an_ams_3p_names_the_p3c_module_s_slots(self):
        frame = _p3c_frame(0)
        frame["device"]["ht"]["humidity_raw"] = 21

        unit = _rack_unit(frame, "P3C")

        # The P3C reports the module's slots as a zone of their own, with its temperature.
        assert (unit.dryer_slots, unit.dryer_humidity, unit.dryer_temp) == ([1, 3], 21, 48.0)

    def test_a_whole_unit_dryer_has_no_dryer_fields(self):
        [unit] = ams_units_for(_state(), 1, None)

        assert (unit.dryer_slots, unit.dryer_humidity, unit.dryer_temp) == (None, None, None)
