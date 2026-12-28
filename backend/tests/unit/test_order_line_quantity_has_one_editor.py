"""Only services/order_line_edit.py changes the quantity of an order's line (spec drukarmy-progress).

An attribute scan: it sees ``<something>.quantity = …``, ``setattr(<something>, …)`` where a line is what is
written to, and an ``update(ProjectLine)``. A new row's own ``quantity=`` is its creator's, listed below.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
EDITOR = "services/order_line_edit.py"

#: Who makes a line, with its first quantity.
CREATORS = {"api/routes/projects.py", "services/line_intake.py", "services/order_from_files.py"}

#: Another thing's ``quantity``.
OTHERS = {
    "services/archive.py": "a print's own count of pieces",
    "services/finished_stock.py": "the line's own counters (assembled, received, issued …), by name",
    "services/plate_fit.py": "a plain copy of the line, for a what-if",
}


def _name(node: ast.AST) -> str:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def _edits(tree: ast.AST) -> list[int]:
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            flat = [t for target in targets for t in (target.elts if isinstance(target, ast.Tuple) else [target])]
            hits += [node.lineno for t in flat if isinstance(t, ast.Attribute) and t.attr == "quantity"]
        elif isinstance(node, ast.Call) and _name(node.func) == "setattr" and len(node.args) == 3:
            target, field, _value = node.args
            constant = field.value if isinstance(field, ast.Constant) else None
            if constant == "quantity" or (constant is None and "line" in _name(target).lower()):
                hits.append(node.lineno)
        elif isinstance(node, ast.Call) and _name(node.func) == "update" and node.args:
            if _name(node.args[0]) == "ProjectLine":
                hits.append(node.lineno)
    return sorted(hits)


def _creations(tree: ast.AST) -> list[int]:
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and _name(n.func) == "ProjectLine"]


def _scan(find) -> dict[str, list[int]]:
    found = {}
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        if lines := find(ast.parse(path.read_text(encoding="utf-8"))):
            found[path.relative_to(APP).as_posix()] = lines
    return found


def test_order_line_quantity_has_one_editor():
    found = _scan(_edits)
    assert EDITOR in found, "the scan does not see the editor itself"
    assert {place: lines for place, lines in found.items() if place != EDITOR and place not in OTHERS} == {}
    assert set(OTHERS) <= set(found), "an entry of OTHERS names a file that has none any more"


def test_lines_are_made_only_by_their_creators():
    assert set(_scan(_creations)) == CREATORS


def test_the_scan_sees_an_edit_when_there_is_one():
    tree = ast.parse(
        "line.quantity = 3\n"
        "line.quantity += 1\n"
        "setattr(line, field, value)\n"
        "setattr(row, 'quantity', 3)\n"
        "await db.execute(update(ProjectLine).values(quantity=3))\n"
        "a, line.quantity = 1, 2\n"
        "line.note = 'x'\n"
        "setattr(line, 'note', 'x')\n"
    )
    assert _edits(tree) == [1, 2, 3, 4, 5, 6]
