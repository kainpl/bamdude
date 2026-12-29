"""``print_archive_parts.used`` is counted up by ``order_surplus.keep_used`` alone, and kept by
``archive_parts.seed_archive_parts`` when the rows are made anew: a number written anywhere else would
count a print's parts twice, or lose them."""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
ROW = "PrintArchivePart"


def _writes(source: str) -> int:
    """Every write of ``used`` in a source that names the row: an assignment, a keyword, a key."""

    def writes(node: ast.AST) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr == "used" and isinstance(node.ctx, (ast.Store, ast.Del))
        return (isinstance(node, ast.keyword) and node.arg == "used") or (
            isinstance(node, ast.Constant) and node.value == "used"
        )

    return sum(map(writes, ast.walk(ast.parse(source))))


def test_the_number_has_one_writer():
    writers = {}
    for path in APP.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        name = path.relative_to(APP).as_posix()
        if ROW in source and name != "models/archive_part.py" and (count := _writes(source)):
            writers[name] = count
    assert writers == {"services/order_surplus.py": 1, "services/archive_parts.py": 1}


def test_the_scan_sees_every_way_to_write():
    for source in (
        "row.used += 1",
        f"update({ROW}).values(used=1)",
        'setattr(row, "used", 1)',
        f'{ROW}(**{{"used": 1}})',
    ):
        assert _writes(source), source
    assert not _writes("if row.used: pass")
