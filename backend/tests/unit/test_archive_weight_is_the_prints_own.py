"""A print's weight in the archive is the print's own, never the inventory's (owner 2026-12-12).

Three things keep it so, and each fails here when it stops holding:

- the inventory's modules write an archive's weight only in the two booking writers, and only through
  ``usage_tracker.actual_filament_grams`` -- which lets a weight the archive has stand;
- nothing else of the inventory writes it (deleting a spool's usage history once took the grams off
  the print);
- the live end weighs a stopped print (``printed_weight.settle_stopped_print``) before either
  booking writer runs, so both price their charges against the print's own weight.
"""

import ast
from pathlib import Path

from backend.app.services.usage_tracker import actual_filament_grams

APP = Path(__file__).resolve().parents[2] / "app"
FIELD = "filament_used_grams"

#: (file under backend/app, outermost function) -> why it writes an archive's weight.
ALLOWED = {
    ("services/usage_tracker.py", "_on_print_complete"): "the internal booking; a print without a file figure",
    ("services/spoolman_tracking.py", "_apply_spool_charges_to_archive"): "the Spoolman booking; the same rule",
}


def _inventory_modules() -> list[Path]:
    names = ("inventory", "spoolman", "usage_tracker", "spool")
    return sorted(p for p in APP.rglob("*.py") if "migrations" not in p.parts and any(n in p.name for n in names))


class _Writes(ast.NodeVisitor):
    def __init__(self, rel: str):
        self.rel = rel
        self.scope: list[str] = []
        self.hits: list[tuple[str, str, int]] = []

    def _enter(self, node) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _enter

    def _hit(self, node) -> None:
        self.hits.append((self.rel, self.scope[0] if self.scope else "<module>", node.lineno))

    def visit_Assign(self, node: ast.Assign) -> None:
        if any(isinstance(t, ast.Attribute) and t.attr == FIELD for target in node.targets for t in ast.walk(target)):
            self._hit(node)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Attribute) and node.target.attr == FIELD:
            self._hit(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name == "values" and any(k.arg == FIELD for k in node.keywords):
            self._hit(node)
        if name == "setattr" and len(node.args) >= 2:
            arg = node.args[1]
            if isinstance(arg, ast.Constant) and arg.value == FIELD:
                self._hit(node)
        self.generic_visit(node)


def _functions(tree: ast.AST) -> dict[str, ast.AST]:
    return {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_the_print_s_weight_stands_whatever_was_charged():
    assert actual_filament_grams(tracked_grams=80.0, estimate=120.0, stopped_progress=30.0) == 120.0
    assert actual_filament_grams(tracked_grams=46.16, estimate=None, stopped_progress=None) == 46.2
    assert actual_filament_grams(tracked_grams=10.0, estimate=0.0, stopped_progress=0.0) == 0.0


def test_the_inventory_writes_an_archive_s_weight_only_in_its_two_bookings():
    found: dict[tuple[str, str], int] = {}
    for path in _inventory_modules():
        rel = path.relative_to(APP).as_posix()
        visitor = _Writes(rel)
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        for file, scope, line in visitor.hits:
            found.setdefault((file, scope), line)
    unexpected = {key: line for key, line in found.items() if key not in ALLOWED}
    assert not unexpected, f"the inventory writes an archive's weight outside its bookings: {unexpected}"
    assert set(found) == set(ALLOWED), f"a listed booking stopped writing the weight: {set(ALLOWED) - set(found)}"


def test_each_booking_writes_the_weight_through_the_rule():
    for file, function in ALLOWED:
        tree = ast.parse((APP / file).read_text(encoding="utf-8"))
        node = _functions(tree)[function]
        calls = {
            n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", None)
            for n in ast.walk(node)
            if isinstance(n, ast.Call)
        }
        assert "actual_filament_grams" in calls, f"{file}::{function} writes the weight without the rule"


def test_the_live_end_weighs_a_stopped_print_before_the_bookings():
    source = (APP / "main.py").read_text(encoding="utf-8")
    node = _functions(ast.parse(source))["_on_print_complete_impl"]
    body = ast.get_source_segment(source, node)
    settle = body.index("printed_weight.settle_stopped_print(")
    assert settle < body.index("usage_on_print_complete("), "the internal booking runs before the print is weighed"
    assert settle < body.index("_cleanup_spoolman_tracking("), "the Spoolman booking runs before the print is weighed"
    assert settle < body.index("_report_spoolman_usage("), "the Spoolman report runs before the print is weighed"
