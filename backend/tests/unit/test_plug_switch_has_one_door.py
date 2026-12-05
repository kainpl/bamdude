"""A person's plug switch has one door: ``plug_control.switch_by_person``.

The web's control button and the Telegram bot are the doors a person switches a plug through.
What has to follow a switch — the stored state, the auto-off reset on ON, the printer marked
offline when its mains go OFF, the linked scripts — lives behind that one function. A door that
calls a driver's ``turn_on`` / ``turn_off`` / ``toggle`` itself is a copy of it, and copies drift.
Automation (schedule, auto-off, failure detection, the queue) is not a person's door: it keeps
``plug_switched(..., scripts="automatic")`` in the services and is not scanned here.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
DOORS = (APP / "api", APP / "services" / "telegram_handlers")
DRIVER_SWITCHES = {"turn_on", "turn_off", "toggle"}


def test_no_person_door_switches_a_driver_itself():
    offenders = []
    for root in DOORS:
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in DRIVER_SWITCHES
                ):
                    offenders.append(f"{path.relative_to(APP)}:{node.lineno}")
    assert offenders == []
