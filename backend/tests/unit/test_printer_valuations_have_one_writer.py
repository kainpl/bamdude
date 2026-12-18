"""A printer's valuations have one writer (``services/printer_depreciation.py``).

The residual value is read from the newest valuation and the hour counter. A second writer -- a
route that edited a row, an import that inserted one -- would re-cost the life of a printer behind
the rule that nothing stamped is recomputed and only the newest row may go.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = APP / "services" / "printer_depreciation.py"
MODEL = "PrinterValuation"
#: Names no other table uses: an assignment to one of them can only be a valuation's.
COLUMNS = {"residual_value", "remaining_hours", "runtime_anchor", "full_life_hours"}
_STATEMENTS = {"insert", "update", "delete"}


def _names_the_model(node: ast.AST) -> bool:
    return any(
        (isinstance(leaf, ast.Name) and leaf.id == MODEL) or (isinstance(leaf, ast.Attribute) and leaf.attr == MODEL)
        for leaf in ast.walk(node)
    )


def _writes(tree: ast.AST) -> list[int]:
    hits = []
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        for target in targets:
            for leaf in ast.walk(target):
                if isinstance(leaf, ast.Attribute) and leaf.attr in COLUMNS:
                    hits.append(node.lineno)
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name == MODEL or name in _STATEMENTS and any(_names_the_model(arg) for arg in node.args):
            hits.append(node.lineno)
        elif name == "setattr" and len(node.args) >= 2:
            key = node.args[1]
            if isinstance(key, ast.Constant) and key.value in COLUMNS:
                hits.append(node.lineno)
    return hits


def test_the_writer_exists():
    assert WRITER.is_file()


def test_nothing_but_the_depreciation_service_writes_a_valuation():
    offences = []
    for path in APP.rglob("*.py"):
        if path == WRITER or "migrations" in path.parts or path.parent.name == "models":
            continue
        for line in _writes(ast.parse(path.read_text(encoding="utf-8"))):
            offences.append(f"{path.relative_to(APP).as_posix()}:{line}")
    assert offences == []


def test_the_depreciation_service_is_seen_as_a_writer():
    assert _writes(ast.parse(WRITER.read_text(encoding="utf-8")))


def test_the_scan_sees_a_writer_when_there_is_one():
    source = "\n".join(
        [
            "PrinterValuation(printer_id=1)",
            "await db.execute(insert(PrinterValuation).values(kind='x'))",
            "await db.execute(delete(models.PrinterValuation))",
            "row.residual_value = 3",
            "setattr(row, 'remaining_hours', 1)",
        ]
    )
    assert sorted(set(_writes(ast.parse(source)))) == [1, 2, 3, 4, 5]
