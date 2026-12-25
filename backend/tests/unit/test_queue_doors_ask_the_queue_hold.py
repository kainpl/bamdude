"""Everything that routes a QUEUED job takes the resolver's answer through ``queue_hold`` (upstream #4079).

``filament_routing.resolve_filament_routing`` answers what the trays allow. A queued job starts with
nobody at the printer, so ``queue_hold`` adds two waits to that answer: for a printer that has not named
its trays yet, and for an AMS 3P slot only a hand can feed. A door that took the bare answer would start,
refuse or place a job the other doors hold. The previews answer a person who is choosing the trays now.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

# Files that show a person the bare answer.
PREVIEWS = {"services/filament_preview.py"}


def _calls(function: ast.AST) -> set[str]:
    return {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
    }


def test_every_queue_door_asks_the_queue_hold():
    routed, without = set(), set()
    for path in sorted(APP.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "resolve_filament_routing" not in source:
            continue
        rel = path.relative_to(APP).as_posix()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and "resolve_filament_routing" in _calls(node):
                routed.add(rel)
                if "queue_hold" not in _calls(node) and rel not in PREVIEWS:
                    without.add((rel, node.name))
    assert not without, "a queue door routes without queue_hold"
    # The scan still sees the doors it is for.
    assert routed == PREVIEWS | {
        "services/auto_queue_eligibility.py",
        "services/auto_queue_scheduler.py",
        "services/filament_preflight.py",
        "services/queue_rebalance.py",
    }
