"""Each DrukArmy table has one writer (spec drukarmy-orders, «Екран» and plan 1).

A take is asked for and booked in one place, a file's copy belongs to the download runtime, and
the links to a product's parts and options are only ever set by the module that built them: a
second writer would skip the order in which the intent, DrukArmy's answer and our rows are written.
The scan sees, outside a table's own module and the models:

* building one of its rows;
* Core ``insert`` / ``update`` / ``delete`` of the model, its ``__table__`` or the table by name,
  and raw SQL naming the table;
* in a function that looks the row up (``select(DrukArmyTake)``, ``get(DrukArmyTake, …)``):
  handing anything to ``add`` / ``delete`` / ``merge``, or assigning a column of the table to an
  object of that name.

Out of reach (named so nobody mistakes the guard for a proof): a row reached through another
function, a table name built at run time -- the account delete, which walks its policy file.
Migrations are excluded.
"""

import ast
import re
from pathlib import Path

import pytest

from backend.app.core.database import Base, import_all_models

APP = Path(__file__).resolve().parents[2] / "app"
SERVICES = APP / "services"
WRITERS = {
    "DrukArmySettings": SERVICES / "drukarmy_folders.py",
    "DrukArmyFolder": SERVICES / "drukarmy_folders.py",
    "DrukArmyProduct": SERVICES / "drukarmy_catalog.py",
    "DrukArmyVariant": SERVICES / "drukarmy_catalog.py",
    "DrukArmyProductFile": SERVICES / "drukarmy_catalog.py",
    "DrukArmyFilePart": SERVICES / "drukarmy_catalog.py",
    "DrukArmyFileCopy": SERVICES / "drukarmy_files.py",
    "DrukArmyTake": SERVICES / "drukarmy_takes.py",
    "DrukArmyReport": SERVICES / "drukarmy_reports.py",
    "DrukArmyPhoto": SERVICES / "drukarmy_photos.py",
    "DrukArmySample": SERVICES / "drukarmy_samples.py",
}
TABLES = {
    "drukarmy_settings": "DrukArmySettings",
    "drukarmy_folders": "DrukArmyFolder",
    "drukarmy_products": "DrukArmyProduct",
    "drukarmy_variants": "DrukArmyVariant",
    "drukarmy_files": "DrukArmyProductFile",
    "drukarmy_file_parts": "DrukArmyFilePart",
    "drukarmy_file_copies": "DrukArmyFileCopy",
    "drukarmy_takes": "DrukArmyTake",
    "drukarmy_reports": "DrukArmyReport",
    "drukarmy_photos": "DrukArmyPhoto",
    "drukarmy_samples": "DrukArmySample",
}
_STATEMENTS = {"insert", "update", "delete"}
_RAW_WRITE = re.compile(r"\b(?:insert\s+into|delete\s+from|update)\s+(drukarmy_[a-z_]+)\b", re.IGNORECASE)


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _model(node: ast.AST) -> str | None:
    """The model ``node`` names: itself, its ``__table__``, ``table("…")``, ``tables["…"]``."""
    if isinstance(node, ast.Attribute) and node.attr == "__table__":
        return _model(node.value)
    if _name(node) in WRITERS:
        return _name(node)
    if isinstance(node, ast.Call) and _name(node.func) == "table" and node.args:
        node = node.args[0]
    elif isinstance(node, ast.Subscript):
        node = node.slice
    return TABLES.get(node.value) if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _looked_up(scope: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Call) and _name(node.func) in {"select", "get", "get_one", "query"} and node.args:
            found.add(_model(node.args[0]))
    return found - {None}


def _writes(tree: ast.AST) -> set[tuple[int, str]]:
    found: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = _name(node.func)
        if called in WRITERS:
            found.add((node.lineno, called))
        if called in _STATEMENTS:
            for candidate in [*node.args[:1], *([node.func.value] if isinstance(node.func, ast.Attribute) else [])]:
                if model := _model(candidate):
                    found.add((node.lineno, model))
        if called in {"text", "exec_driver_sql"} and node.args and isinstance(node.args[0], ast.Constant):
            for table in _RAW_WRITE.findall(str(node.args[0].value)):
                if model := TABLES.get(table.lower()):
                    found.add((node.lineno, model))
    columns = {model: _columns(model) for model in WRITERS}
    for scope in ast.walk(tree):
        if not isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for model in _looked_up(scope):
            for node in ast.walk(scope):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"add", "add_all", "delete", "merge"}
                    and _name(node.func.value) in {"db", "session"}
                ):
                    found.add((node.lineno, model))
                if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if any(isinstance(t, ast.Attribute) and t.attr in columns[model] for t in targets):
                        found.add((node.lineno, model))
    return found


def _columns(model: str) -> set[str]:
    import_all_models()
    table = next(name for name, of in TABLES.items() if of == model)
    return {column.name for column in Base.metadata.tables[table].c}


def test_every_drukarmy_table_is_named_here():
    import_all_models()
    assert {name for name in Base.metadata.tables if name.startswith("drukarmy_")} == set(TABLES)


def test_nothing_but_its_writer_writes_a_table():
    offenders = []
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts or path == APP / "models" / "drukarmy.py":
            continue
        source = path.read_text(encoding="utf-8")
        if "DrukArmy" not in source and "drukarmy_" not in source:
            continue
        for line, model in _writes(ast.parse(source)):
            if WRITERS[model] != path:
                offenders.append(f"{path.relative_to(APP)}:{line} {model}")
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    [
        "db.add(DrukArmyTake(request_id=1, asked=2))",
        "await db.execute(update(DrukArmyProductFile).values(part_id=None))",
        "await db.execute(delete(models.DrukArmyFolder))",
        "await db.execute(insert(DrukArmyVariant.__table__), rows)",
        "await db.execute(DrukArmyProduct.__table__.update().values(code='x'))",
        "await db.execute(insert(table('drukarmy_settings', column('user_id'))), rows)",
        "await db.execute(Base.metadata.tables['drukarmy_file_copies'].delete())",
        "await db.execute(text('UPDATE drukarmy_takes SET reserved = 1'))",
        "async def f(db):\n    take = await db.get(DrukArmyTake, 1)\n    take.reserved = 3",
        "async def f(db):\n    take = await db.get(DrukArmyTake, 1)\n    await db.delete(take)",
    ],
)
def test_the_scan_sees_a_writer_when_there_is_one(snippet):
    assert _writes(ast.parse(snippet))


@pytest.mark.parametrize(
    "snippet",
    [
        "take = await db.scalar(select(DrukArmyTake).where(DrukArmyTake.project_id == 1))",
        "async def f(db):\n    take = await db.get(DrukArmyTake, 1)\n    return take.reserved",
        "async def f(db, product):\n    product.name = 'x'\n    db.add(product)",
        "await drukarmy_takes.detach_line(db, 1)",
    ],
)
def test_reads_are_not_writes(snippet):
    assert _writes(ast.parse(snippet)) == set()
