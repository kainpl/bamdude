"""A pause's wait reason (``downtime_waits.pause_reason``, spec downtime-waits §5.2).

The printer's own detection is an incident, not a wait. BamDude's own plate-check pause keeps its
reason. A runout the filament classifier recognises among the standing codes wins over the pause
classifier's verdict (an A1's tangled-or-stuck end of reel, an external spool). Everything else
maps from the pause classifier's key, keeping its code.
"""

from __future__ import annotations

import pytest

from backend.app.services.downtime_waits import pause_reason


@pytest.mark.parametrize(
    ("reason_code", "hms_code", "full_codes", "expected"),
    [
        ("ai_spaghetti", "0300_8003", [], None),
        ("ai_first_layer_defect", "0300_8002", [], None),
        ("foreign_object", "0300_8017", [], None),
        ("plate_objects", None, ["12FF200000020001"], ("plate_check", None)),
        ("plate_check_unavailable", None, [], ("plate_check", None)),
        ("user", "0300_8001", ["07FF200000020001"], ("filament_runout", "07FF200000020001")),
        ("hms_other", "12FF_0001", ["12FF800000020001"], ("filament_runout", "12FF800000020001")),
        # An AMS backup that took over is no runout pause.
        ("user", "0300_8001", ["0700200000030002"], ("person_pause", "0300_8001")),
        # The runout classifier knows the print_error too: its full code is kept.
        ("filament_runout", "0300_8004", ["03008004"], ("filament_runout", "03008004")),
        ("door_open", "0300_800F", [], ("door_open", "0300_800F")),
        ("file_pause_command", "0300_8013", [], ("slicer_pause", "0300_8013")),
        ("presence_check", "0500_8089", [], ("plate_check", "0500_8089")),
        ("hms_other", "0C00_0001", ["0C00010000020001"], ("printer_message", "0C00_0001")),
        ("unknown", None, [], ("unknown", None)),
    ],
)
def test_pause_reason_cases(reason_code, hms_code, full_codes, expected):
    assert pause_reason(reason_code, hms_code, full_codes) == expected
