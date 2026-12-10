"""A downtime wait has one writer (``services/downtime_waits.py``).

The triggers (a pause and its end, the first frame after a restart, the plate pass, the gate's
release), the record writer that closes a wait when a record opens, the printer and archive
deletes and a person's door (the API) only call it. Nothing else builds a ``DowntimeWait``,
updates or deletes ``downtime_waits`` in bulk, or — in a module that knows the wait at all —
writes its bounds, its reason, its marks or its note.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "downtime_waits.py"
FIELDS = {"started_at", "ended_at", "reason", "not_counted", "note", "start_approximate", "end_approximate"}


def _name(node) -> str | None:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


def _offences(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    knows_wait = "DowntimeWait" in source
    where = path.relative_to(APP)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _name(node.func)
            if name == "DowntimeWait":
                found.append(f"{where}:{node.lineno} builds DowntimeWait")
            if name in ("update", "delete") and node.args and _name(node.args[0]) == "DowntimeWait":
                found.append(f"{where}:{node.lineno} {name}s DowntimeWait")
        if not knows_wait:
            continue
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            for part in target.elts if isinstance(target, ast.Tuple) else [target]:
                if isinstance(part, ast.Attribute) and part.attr in FIELDS:
                    found.append(f"{where}:{node.lineno} assigns .{part.attr}")
    return found


def test_the_writer_exists():
    assert WRITER.is_file()


def test_the_guard_sees_a_second_writer(tmp_path):
    door = tmp_path / "door.py"
    door.write_text(
        "from backend.app.models.downtime import DowntimeWait\n"
        "async def close(db, wait):\n"
        "    wait.ended_at = None\n"
        "    db.add(DowntimeWait(printer_id=1))\n"
        "    await db.execute(delete(DowntimeWait))\n",
        encoding="utf-8",
    )
    global APP
    saved, APP = APP, tmp_path
    try:
        assert len(_offences(door)) == 3
    finally:
        APP = saved


def test_nothing_else_writes_a_downtime_wait():
    offences = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == WRITER:
            continue
        offences.extend(_offences(path))
    assert offences == []
