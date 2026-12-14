"""An AMS unit's status carries the length of the drying cycle BamDude sent (upstream #3892).

The drying popover draws the cycle's progress from it. A cycle started at the
printer, or before BamDude restarted, has no length we know: None, never a guess.
"""

from __future__ import annotations

import pytest

from backend.app.services.bambu_mqtt import PrinterState
from backend.app.services.printer_manager import ams_units_for


def _state() -> PrinterState:
    state = PrinterState()
    state.connected = True
    state.raw_data = {"ams": [{"id": "0", "dry_time": 600, "tray": []}]}
    return state


def test_the_length_comes_from_the_cycle_we_sent():
    targets = {0: {"temp": 55, "filament": "PLA", "duration_hours": 12}}

    [unit] = ams_units_for(_state(), 1, targets)

    assert (unit.dry_duration_hours, unit.dry_target_temp, unit.dry_filament) == (12, 55, "PLA")


@pytest.mark.parametrize(
    "targets",
    [None, {}, {0: {"temp": 55, "filament": "PLA"}}, {0: {"temp": 55, "duration_hours": "x"}}],
)
def test_an_unknown_length_is_none(targets):
    [unit] = ams_units_for(_state(), 1, targets)

    assert unit.dry_duration_hours is None
