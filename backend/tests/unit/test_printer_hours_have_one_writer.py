"""A printer's hours offset has one writer (``services/printer_hours.py``).

The maintenance page, the bot and a printer edit all set it through that module, which first lets
the spare parts on the printer keep the hours they ran (``spare_parts_stock.follow_hours_edit``).
A door that wrote the offset itself would make every part on the printer jump by the edit.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "printer_hours.py"


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = []
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            for part in target.elts if isinstance(target, ast.Tuple) else [target]:
                if isinstance(part, ast.Attribute) and part.attr == "print_hours_offset":
                    found.append(f"{path.relative_to(APP)}:{node.lineno} assigns .print_hours_offset")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "setattr":
            if (
                len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == "print_hours_offset"
            ):
                found.append(f"{path.relative_to(APP)}:{node.lineno} setattr print_hours_offset")
    return found


def test_the_writer_exists():
    assert WRITER.is_file()


def test_nothing_else_writes_the_hours_offset():
    offences = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == WRITER:
            continue
        offences += _offences(path)
    assert offences == []


def test_a_printer_edit_hands_the_offset_to_the_writer():
    # The generic printer edit sets every sent field by setattr: the offset must leave that loop.
    source = (APP / "api" / "routes" / "printers.py").read_text(encoding="utf-8")
    assert 'update_data.pop("print_hours_offset"' in source
    assert "printer_hours.set_offset(" in source
