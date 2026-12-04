"""Guard: a queued job's yield is read in one place (spec library-file-new-version r3, §3).

Every caller that turns pending queue rows into parts — the plan's ``queued_yield_by_line``, ``plate_fit`` and
the rebalancer's ``LineCatalog`` — asks ``plan_engine.recipes_for_job``, which reads a job by the bytes it will
print. The current-file lookups it is built on (``recipes_for_row``, ``plate_recipe_index``) are called nowhere
else: a second caller would count a job on the previous version by the new slice again.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
LOW_LEVEL = {"recipes_for_row", "plate_recipe_index"}


def _calls(tree: ast.AST) -> list[tuple[str, int, str | None]]:
    """``(called name, line, enclosing function)`` for every call to a low-level lookup."""
    found: list[tuple[str, int, str | None]] = []

    def visit(node: ast.AST, function: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            inner = function
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                inner = child.name
            if isinstance(child, ast.Call):
                target = child.func
                name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
                if name in LOW_LEVEL:
                    found.append((name, child.lineno, function))
            visit(child, inner)

    visit(tree, None)
    return found


def test_low_level_recipe_lookups_are_called_only_by_the_job_recipe():
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        for name, line, function in _calls(ast.parse(path.read_text(encoding="utf-8"))):
            if rel == "services/plan_engine.py" and function in {"job_recipe_index", "recipes_for_job"}:
                continue
            offenders.append(f"{rel}:{line} {name} in {function}")
    assert offenders == []


def test_the_job_recipe_is_what_the_three_readers_ask():
    for rel in ("services/plan_engine.py", "services/plate_fit.py", "services/queue_rebalance.py"):
        source = (APP / rel).read_text(encoding="utf-8")
        assert "recipes_for_job(" in source, rel
