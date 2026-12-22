"""A pause's wait reason (``downtime_waits.pause_reason``, spec downtime-waits §5.2).

The printer's own detection is an incident, not a wait. BamDude's own plate-check pause keeps its
reason. A runout the filament classifier recognises among the standing codes wins over the pause
classifier's verdict (an A1's tangled-or-stuck end of reel, an external spool). Everything else
maps from the pause classifier's key, keeping its code.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.services.downtime_waits import pause_reason, standing_runout_codes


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


def _status(*codes, state="PAUSE", connected=True, reason=None):
    errors = [SimpleNamespace(full_code=code, short_code=f"{code[:4]}_{code[-4:]}") for code in codes]
    return SimpleNamespace(state=state, connected=connected, pause_reason=reason, hms_errors=errors)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (_status("0700200000020001"), ["0700200000020001"]),
        (_status("07008011", reason="hms_other"), ["07008011"]),
        (_status("0300800F", "03008004", reason="door_open"), ["03008004"]),
        # The code that names the slot comes before the one that only says filament ran out.
        (_status("03008004", "0700220000020001", reason="filament_runout"), ["0700220000020001", "03008004"]),
        # The code outlives the pause: a printer that prints again, or is offline, waits for nobody.
        (_status("0700200000020001", state="RUNNING"), []),
        (_status("0700200000020001", connected=False), []),
        # The AMS switched to its backup slot; a person's pause; the printer's own detection.
        (_status("0700200000030002", reason="user"), []),
        (_status("03008001", reason="user"), []),
        (_status("0700200000020001", reason="ai_spaghetti"), []),
        # The same detection met already standing after a restart: no reason on the state yet.
        (_status("0700200000020001", "03008003"), []),
        (_status(), []),
        (None, []),
    ],
)
def test_the_runout_a_paused_printer_stands_on(status, expected):
    assert standing_runout_codes(status) == expected
