"""A printer's print and filament counters have one writer (``services/printer_counters.py``, N47).

``Printer.print_count`` / ``Printer.filament_grams_total`` and the archive's ``printer_counted`` mark
are written together, once per print, by ``count_finished_print``: the mark makes a second end of the
same print count nothing. A door that wrote a counter itself would count a print twice or not at all,
and one that set the mark alone would leave a print out of the counters for good.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "printer_counters.py"
FIELDS = {"print_count", "filament_grams_total", "printer_counted"}
# ``print_count`` is also a library file's own count (``LibraryFile.print_count``, its reprints): that
# name is the printer's only where the write names a printer.
SHARED = {"print_count"}
# The two ends of a print that hand it to the writer.
CALLERS = {
    APP / "main.py": "printer_counters.count_finished_print(",
    APP / "services" / "print_reconciliation.py": "printer_counters.count_finished_print(",
}


def _ours(field: str, written_on: ast.AST) -> bool:
    return field not in SHARED or "printer" in ast.unparse(written_on).lower()


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    where = path.relative_to(APP)
    found = []
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            for part in target.elts if isinstance(target, ast.Tuple) else [target]:
                if isinstance(part, ast.Attribute) and part.attr in FIELDS and _ours(part.attr, part.value):
                    found.append(f"{where}:{node.lineno} assigns .{part.attr}")
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "setattr":
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value in FIELDS:
                    found.append(f"{where}:{node.lineno} setattr {node.args[1].value}")
            for keyword in node.keywords:
                if keyword.arg in FIELDS and _ours(keyword.arg, node.func):
                    found.append(f"{where}:{node.lineno} passes {keyword.arg}=")
    return found


def test_the_writer_exists():
    assert WRITER.is_file()


def test_nothing_else_writes_the_counters_or_the_mark():
    offences = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == WRITER:
            continue
        offences += _offences(path)
    assert offences == []


def test_the_writer_writes_the_mark_and_the_counters():
    passed = {line.rsplit(" ", 1)[-1].rstrip("=") for line in _offences(WRITER) if " passes " in line}
    assert passed == FIELDS


def test_both_ends_of_a_print_hand_it_to_the_writer():
    for path, call in CALLERS.items():
        assert call in path.read_text(encoding="utf-8"), f"{path.relative_to(APP)} no longer counts the print"
