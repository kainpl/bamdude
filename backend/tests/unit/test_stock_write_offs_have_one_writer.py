"""Only services/stock_write_offs.py writes stock_write_offs and stock_write_off_lines (spec
workshop-write-offs-and-manual-issue, item 7)."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
ALLOWED = {APP / "services" / "stock_write_offs.py", APP / "models" / "stock_write_off.py"}
_TABLES = {"StockWriteOff", "StockWriteOffLine"}


def _writes(tree: ast.AST) -> list[int]:
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if name in _TABLES:
                hits.append(node.lineno)
            elif name in {"insert", "update", "delete"} and node.args and isinstance(node.args[0], ast.Name):
                if node.args[0].id in _TABLES:
                    hits.append(node.lineno)
    return sorted(hits)


def test_nothing_but_the_writer_writes_acts():
    offenders = []
    for path in APP.rglob("*.py"):
        if path in ALLOWED or "migrations" in path.parts:
            continue
        offenders += [f"{path.relative_to(APP)}:{n}" for n in _writes(ast.parse(path.read_text(encoding="utf-8")))]
    assert offenders == []


def test_the_scan_sees_a_writer():
    tree = ast.parse(
        "db.add(StockWriteOff(note='x'))\nawait db.execute(delete(StockWriteOff))\n"
        "db.add(StockWriteOffLine(quantity=1))\nawait db.execute(update(StockWriteOffLine))\n"
    )
    assert _writes(tree) == [1, 2, 3, 4]
