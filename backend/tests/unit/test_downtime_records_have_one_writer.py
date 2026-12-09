"""A downtime record has one writer (``services/downtime_records.py``).

The triggers (an HMS error, a failed print, an AI pause, the maintenance mode, the printer
going offline) and the person's doors (the API, the bot) only call it. Nothing else builds a
``DowntimeRecord`` or a ``DowntimeEvent``, updates ``downtime_records`` in bulk, or — in a
module that knows the record at all — writes its bounds, its cause or its dismissal.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "downtime_records.py"
FIELDS = {"started_at", "ended_at", "cause_id", "not_downtime"}
BUILT = {"DowntimeRecord", "DowntimeEvent"}


def _name(node) -> str | None:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


def _offences(path: Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    knows_record = "DowntimeRecord" in source
    where = path.relative_to(APP)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _name(node.func)
            if name in BUILT:
                found.append(f"{where}:{node.lineno} builds {name}")
            if name == "update" and node.args and _name(node.args[0]) == "DowntimeRecord":
                found.append(f"{where}:{node.lineno} updates DowntimeRecord")
        if not knows_record:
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
        "from backend.app.models.downtime import DowntimeRecord\n"
        "async def close(db, record):\n"
        "    record.ended_at, record.cause_id = None, 3\n"
        "    db.add(DowntimeRecord(printer_id=1))\n"
        "    await db.execute(update(DowntimeRecord).values(not_downtime=True))\n",
        encoding="utf-8",
    )
    global APP
    saved, APP = APP, tmp_path
    try:
        assert len(_offences(door)) == 4
    finally:
        APP = saved


def test_nothing_else_writes_a_downtime_record():
    offences = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == WRITER:
            continue
        offences.extend(_offences(path))
    assert offences == []
