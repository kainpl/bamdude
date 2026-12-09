"""A maintenance task is reset in one place (``services/maintenance_reset.record_reset``).

The web route and the Telegram bot used to build the history row and move the counter each
in its own code, and the two copies had already drifted (the bot stamped ``performed_at``,
the route left it to the server default). Nothing outside the writer constructs a
``MaintenanceHistory`` or assigns ``last_performed_hours`` / ``last_performed_at``.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "maintenance_reset.py"
FIELDS = {"last_performed_hours", "last_performed_at"}


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if name == "MaintenanceHistory":
                found.append(f"{path.relative_to(APP)}:{node.lineno} builds MaintenanceHistory")
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr in FIELDS:
                found.append(f"{path.relative_to(APP)}:{node.lineno} assigns .{target.attr}")
    return found


def test_the_writer_exists():
    assert WRITER.is_file()


def test_nothing_else_resets_a_maintenance_task():
    offences = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == WRITER:
            continue
        offences.extend(_offences(path))
    assert offences == []
