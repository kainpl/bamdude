"""The staggered start has ONE arithmetic and ONE owner of its slots (spec stagger-printer-load §2-§5).

A door that compared loads with a limit by itself, or took a slot beside the gate, would start a
printer past the order of waiting, or keep a place nobody gives back.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

#: What is called → where it may be, as "module" or "module::class".
ALLOWED: dict[str, set[str]] = {
    "load_for": {
        "services/stagger_groups.py",
        "services/stagger_ledger.py",
        "services/queue_rebalance.py::_PassGroups",
    },
    "cap_for": {"services/stagger_groups.py", "services/stagger_ledger.py", "services/queue_rebalance.py::_PassGroups"},
    "StaggerSlot": {"services/stagger_gate.py"},
}


def _uses(tree: ast.AST, module: str) -> list[tuple[str, str, int]]:
    """(name, place, line) of every call or bare mention that could be called later."""
    found = []

    def walk(node: ast.AST, inside: str | None) -> None:
        if isinstance(node, ast.ClassDef) and inside is None:
            inside = node.name
        if isinstance(node, ast.Attribute) and node.attr in ALLOWED and node.attr != "StaggerSlot":
            found.append((node.attr, inside, node.lineno))
        elif isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if name == "StaggerSlot":
                found.append((name, inside, node.lineno))
        for child in ast.iter_child_nodes(node):
            walk(child, inside)

    walk(tree, None)
    return [
        (name, f"{module}:{line}", line)
        for name, inside, line in found
        if module not in ALLOWED[name] and f"{module}::{inside}" not in ALLOWED[name]
    ]


def test_nobody_else_counts_loads_or_takes_slots():
    offenders = []
    for path in APP.rglob("*.py"):
        module = path.relative_to(APP).as_posix()
        source = path.read_text(encoding="utf-8")
        if any(name in source for name in ALLOWED):
            offenders += [f"{name} at {place}" for name, place, _ in _uses(ast.parse(source), module)]
    assert offenders == [], "ask services/stagger_ledger.py / stagger_gate.py instead: " + ", ".join(offenders)


def test_the_scan_sees_each_kind_of_offender():
    source = (
        "class Door:\n"
        "    def go(self, resolver, gate):\n"
        "        if resolver.load_for(1) > resolver.cap_for(None, 2):\n"
        "            gate.slots.append(StaggerSlot(1, 60))\n"
        "            gate.slots.append(stagger_gate.StaggerSlot(1, 60))\n"
        "        return list(map(resolver.load_for, [1]))\n"
    )
    found = [(name, line) for name, _, line in _uses(ast.parse(source), "services/some_door.py")]
    assert found == [("load_for", 3), ("cap_for", 3), ("StaggerSlot", 4), ("StaggerSlot", 5), ("load_for", 6)]
    # The rebalancer's cache is the exemption, not its module.
    assert _uses(ast.parse(source), "services/queue_rebalance.py") != []


def test_the_allowlist_is_live():
    for name, places in ALLOWED.items():
        for place in places:
            module, _, cls = place.partition("::")
            tree = ast.parse((APP / module).read_text(encoding="utf-8"))
            scope = tree if not cls else next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
            assert _uses(scope if cls else tree, "elsewhere.py") and name in ast.dump(scope), (
                f"{place} no longer uses {name}: drop it"
            )
