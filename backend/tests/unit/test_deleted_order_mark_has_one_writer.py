"""``print_archives.used_by_deleted_order`` is written by ``part_stock.settle_deleted_order`` alone:
a mark set or taken off anywhere else would count a print's parts twice, or lose them."""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
MARK = "used_by_deleted_order"
#: The column itself and the migration that adds it.
DECLARED = {"models/archive.py", "migrations/m335_print_used_by_deleted_order.py"}


def _writes(tree: ast.AST) -> list[int]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == MARK and isinstance(node.ctx, (ast.Store, ast.Del)):
            found.append(node.lineno)
        elif isinstance(node, ast.keyword) and node.arg == MARK:
            found.append(node.value.lineno)
        elif isinstance(node, ast.Constant) and node.value == MARK:
            found.append(node.lineno)
    return found


def test_the_mark_has_one_writer():
    writers = {}
    for path in APP.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        name = path.relative_to(APP).as_posix()
        if MARK in text and name not in DECLARED and (lines := _writes(ast.parse(text))):
            writers[name] = len(lines)
    assert writers == {"services/part_stock.py": 1}


def test_the_scan_sees_every_way_to_write():
    for source in (f"a.{MARK} = True", f"update(A).values({MARK}=True)", f'setattr(a, "{MARK}", True)'):
        assert _writes(ast.parse(source)), source
    assert not _writes(ast.parse(f"if a.{MARK}: pass"))
