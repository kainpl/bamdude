"""The slot weight has one sender, and every door that asks it is named here (G03 §W3–§W4, N8).

``services/slot_filament_weight.send_weights`` is the only thing that sends a slot's weight
(``ams_set_filament_weight``); four inputs ask it. A new caller of any of them fails this test until
it is named below, with the input it is.
"""

from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

# name -> {file relative to backend/app: how many calls}
EXPECTED = {
    # the one sender and its transport
    "send_weights": {"services/slot_filament_weight.py": 5},
    "ams_set_filament_weight": {"services/slot_filament_weight.py": 1},
    # input 1: a setting the weight follows (the two ams_filament_setting publishers), and its answer
    "weight_follows=True": {"services/slot_assignment_publish.py": 1, "api/routes/printers.py": 1},
    "setting_accepted": {"services/printer_manager.py": 1},
    # input 2: the tag doors
    "mark_pending": {"services/spool_tag_matcher.py": 1, "services/slot_filament_weight.py": 2},
    "request_pass": {"api/routes/inventory.py": 2},
    # input 3: an AMS push
    "ams_changed": {"main.py": 1},
    # input 4: a print's booking — the live end and the reconcile
    "print_booked": {"main.py": 1, "services/print_reconciliation.py": 1},
}


def _calls(pattern: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for path in APP.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        count = len(re.findall(pattern, text))
        if count:
            found[path.relative_to(APP).as_posix()] = count
    return found


def test_every_caller_of_the_slot_weight_is_named():
    for name, expected in EXPECTED.items():
        if name == "weight_follows=True":
            pattern = r"weight_follows=True"
        else:
            # a call, not the definition
            pattern = rf"(?<!def )\b{name}\("
        assert _calls(pattern) == expected, name
