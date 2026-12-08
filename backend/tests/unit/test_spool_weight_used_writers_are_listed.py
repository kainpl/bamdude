"""Every function that writes ``Spool.weight_used`` is listed here, with why (upstream e6abbb648, adapted).

The used weight is the built-in inventory's one figure of what is left on a reel, and it is
written from many places: print accounting from the 3MF and from the AMS remain% delta, the
AMS weight sync, run-out corrections, the usage return, spool creation, CSV import, PATCH and
backup restore. Those writers drift apart — one waits for the print's booking, honours the weight
lock or skips while a print runs, a sibling added later does not. A new writer fails here until it
is listed, which is the moment to compare its guards with the listed ones; a listed function that
stopped writing fails too, so the list stays the real one.

Found statically: attribute assignment (``spool.weight_used = ...``, ``+=``), the model
constructor with the field as a keyword or with ``**kwargs``, ``.values(weight_used=...)``,
``setattr(obj, "weight_used", ...)`` and raw ``UPDATE spool`` SQL naming the field. Not found:
``setattr`` with a variable name (generic PATCH loops) — those are listed by hand in ``DYNAMIC``.

Ours, not upstream's list: no SpoolBuddy scale, no ``main.on_ams_change`` writer (the remain%
sync goes through ``usage_tracker.record_ams_sync_usage``), and the bulk update drops the field.
"""

import ast
import functools
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
FIELD, MODEL, TABLE = "weight_used", "Spool", "spool"

#: (file under backend/app, outermost function) -> why it writes the used weight.
ALLOWED = {
    ("api/routes/inventory.py", "create_spool"): "Spool(**payload) from the add form",
    ("api/routes/inventory.py", "bulk_create_spools"): "Spool(**payload) per bulk-added spool",
    ("api/routes/inventory.py", "_return_usage_weight"): "a usage row's weight handed back to its spool",
    ("migrations/m183_rfid_core_weight_repair.py", "seed"): "one-shot RFID core-weight repair (frozen migration)",
    ("services/git_restore.py", "_restore_spools"): "Git backup restore (new rows and existing ones)",
    ("services/spool_csv.py", "persist_import"): "Spool(**row) from CSV import",
    ("services/spool_tag_matcher.py", "create_spool_from_tray"): "new spool from an RFID tray",
    ("services/usage_tracker.py", "apply_runout_zero_corrections"): "a spool that ran out closes at its label weight",
    ("services/usage_tracker.py", "record_ams_sync_usage"): "AMS remain% weight sync, after the print's booking",
    ("services/usage_tracker.py", "_on_print_complete"): "a print's usage from the AMS remain% delta",
    ("services/usage_tracker.py", "_track_from_3mf"): "a print's usage from the 3MF slicer data",
}

#: Reached through a ``setattr`` loop the scan cannot read; listed by hand.
DYNAMIC = {
    ("services/inventory_service.py", "update_spool"): "PATCH /spools/{id}; an explicit weight locks it",
}


class _Writers(ast.NodeVisitor):
    def __init__(self, rel: str):
        self.rel = rel
        self.sql = re.compile(rf"update\s+{TABLE}s?\b.*\b{FIELD}\b", re.IGNORECASE | re.DOTALL)
        self.scope: list[str] = []
        self.hits: list[tuple[str, str, int]] = []

    def _hit(self, node: ast.AST) -> None:
        # The outermost function, so a helper nested in it stays covered by its entry.
        self.hits.append((self.rel, self.scope[0] if self.scope else "<module>", node.lineno))

    def _enter(self, node) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _enter

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            if any(isinstance(sub, ast.Attribute) and sub.attr == FIELD for sub in ast.walk(target)):
                self._hit(node)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Attribute) and node.target.attr == FIELD:
            self._hit(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        keyword = name in (MODEL, "values") and any(kw.arg == FIELD for kw in node.keywords)
        unpacked = name == MODEL and any(kw.arg is None for kw in node.keywords)
        named = (
            name == "setattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == FIELD
        )
        if keyword or unpacked or named:
            self._hit(node)
        self.generic_visit(node)

    def visit_Expr(self, node: ast.Expr) -> None:
        # A bare string statement is a docstring, not SQL.
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and self.sql.search(node.value):
            self._hit(node)


def _writers(tree: ast.AST, rel: str = "<test>") -> dict[tuple[str, str], list[int]]:
    visitor = _Writers(rel)
    visitor.visit(tree)
    found: dict[tuple[str, str], list[int]] = {}
    for file, function, line in visitor.hits:
        found.setdefault((file, function), []).append(line)
    return found


@functools.cache
def _tree_writers() -> dict[tuple[str, str], list[int]]:
    # The whole tree is parsed once per process; the tests only read the result.
    found: dict[tuple[str, str], list[int]] = {}
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        for key, lines in _writers(ast.parse(path.read_text(encoding="utf-8")), rel).items():
            found.setdefault(key, []).extend(lines)
    return found


def _function_exists(rel: str, function: str) -> bool:
    tree = ast.parse((APP / rel).read_text(encoding="utf-8"))
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function for n in ast.walk(tree))


def test_no_unlisted_writer_of_the_used_weight():
    unlisted = [
        f"{file}:{lines[0]} {function}() writes Spool.weight_used – compare its guards with the listed writers, then list it"
        for (file, function), lines in sorted(_tree_writers().items())
        if (file, function) not in ALLOWED and (file, function) not in DYNAMIC
    ]
    assert unlisted == []


def test_every_listed_writer_still_writes_it():
    found = _tree_writers()
    stale = [f"{file} {function}()" for file, function in sorted(ALLOWED) if (file, function) not in found]
    gone = [f"{file} {function}()" for file, function in sorted(DYNAMIC) if not _function_exists(file, function)]
    assert stale == [] and gone == []


def test_the_bulk_update_keeps_dropping_the_used_weight():
    """``bulk_update_spools`` is a setattr loop too; it is not a writer because it drops the field first."""
    source = (APP / "api" / "routes" / "inventory.py").read_text(encoding="utf-8")
    body = source[source.index("async def bulk_update_spools(") :]
    body = body[: body.index("\nasync def ", 1)]
    assert re.search(r'for protected in \([^)]*"weight_used"', body)


def test_the_scan_sees_each_kind_of_write():
    # A guard that could never fail proves nothing.
    tree = ast.parse(
        "def a(s): s.weight_used = 1\n"
        "def b(s): s.weight_used += 1\n"
        "def c(): Spool(weight_used=1)\n"
        "def d(p): Spool(**p)\n"
        "def e(): update(Spool).values(weight_used=1)\n"
        "def f(s): setattr(s, 'weight_used', 1)\n"
        "def g(db): db.execute('UPDATE spool SET weight_used = 0')\n"
        "def h(s): '''UPDATE spool SET weight_used – a docstring, not a write'''\n"
    )
    assert sorted(function for _, function in _writers(tree)) == ["a", "b", "c", "d", "e", "f", "g"]
