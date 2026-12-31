"""What an order took of a print (``print_archive_parts.taken``, of what products – ``taken_for``, and ``used`` when
the order is gone) is written by ``services/print_pieces.py`` alone, and kept by ``archive_parts.seed_archive_parts``
when the rows are made anew: written anywhere else it would count a print's parts twice, or lose them."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
ROW = "PrintArchivePart"


def _writes(source: str, column: str) -> int:
    """Every write of ``column`` in a source that names the row: an assignment, a keyword, a key."""

    def writes(node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr == column and isinstance(node.ctx, (ast.Store, ast.Del))
        return (isinstance(node, ast.keyword) and node.arg == column) or (
            isinstance(node, ast.Constant) and node.value == column
        )

    return sum(map(writes, ast.walk(ast.parse(source))))


@pytest.mark.parametrize(("column", "times"), [("used", 3), ("taken", 3), ("taken_for", 4)])
def test_the_number_has_one_writer(column: str, times: int):
    writers = {}
    for path in APP.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        name = path.relative_to(APP).as_posix()
        if ROW in source and name != "models/archive_part.py" and (count := _writes(source, column)):
            writers[name] = count
    assert writers == {"services/print_pieces.py": times, "services/archive_parts.py": 1}


def test_the_scan_sees_every_way_to_write():
    for source in (
        "row.used += 1",
        f"update({ROW}).values(used=1)",
        'setattr(row, "used", 1)',
        f'{ROW}(**{{"used": 1}})',
    ):
        assert _writes(source, "used"), source
    assert not _writes("if row.used: pass", "used")
