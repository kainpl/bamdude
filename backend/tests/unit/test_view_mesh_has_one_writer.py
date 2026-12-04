"""The ``view_mesh_*`` columns have ONE writer at run time: ``library_preview.attach_result`` (spec §5 «Один
writer»). An AST scan of ``backend/app`` finds every attribute assignment, ``.values(...)`` / ``setattr`` keyword,
dict literal and subscript assignment that names them — the writer's own form (``values["view_mesh_path"] = …``,
then ``.values(**values)``) included. In the writer's module only ``attach_result`` may."""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
COLUMNS = {"view_mesh_path", "view_mesh_identity"}
WRITER = ("services/library_preview.py", "attach_result")  # the writer, and only this function in it
ALLOWED = {
    "models/library.py",  # the columns
    "migrations/m279_library_view_mesh.py",  # adds them
    "services/backup_files.py",  # path normalisation in a restore's private copy
}


def _names_a_column(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in COLUMNS


def _writes(tree: ast.AST, allowed_function: str | None = None) -> list[int]:
    exempt: set[int] = set()
    if allowed_function is not None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == allowed_function:
                exempt.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Attribute) and sub.attr in COLUMNS:
                        found.append(node.lineno)
                    if isinstance(sub, ast.Subscript) and _names_a_column(sub.slice):
                        found.append(node.lineno)  # values["view_mesh_path"] = ...
        if isinstance(node, ast.Dict) and any(_names_a_column(k) for k in node.keys):
            found.append(node.lineno)  # {"view_mesh_path": ...} wherever it is built
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in {"values", "insert", "update", "setattr"}:
                for keyword in node.keywords:
                    if keyword.arg in COLUMNS:
                        found.append(node.lineno)
                for arg in [*node.args, *(k.value for k in node.keywords if k.arg is None)]:
                    for sub in ast.walk(arg):
                        if name == "setattr" and _names_a_column(sub):
                            found.append(node.lineno)
                        if isinstance(sub, ast.Attribute) and sub.attr in COLUMNS and isinstance(sub.ctx, ast.Load):
                            # {LibraryFile.view_mesh_path: ...} or .values({Model.col: ...})
                            parent_dicts = [d for d in ast.walk(arg) if isinstance(d, ast.Dict) and sub in d.keys]
                            if parent_dicts:
                                found.append(node.lineno)
    return sorted(set(found) - exempt)


def test_the_scanner_catches_each_form():
    sample = ast.parse(
        "row.view_mesh_path = x\n"
        "stmt = update(T).values(view_mesh_identity=None)\n"
        "stmt = update(T).values(**{'view_mesh_path': None})\n"
        "stmt = insert(T).values({'view_mesh_identity': 'x'})\n"
        "stmt = update(T).values({T.view_mesh_path: None})\n"
        "setattr(row, 'view_mesh_path', None)\n"
        "read = row.view_mesh_path\n"
        "values = {'thumbnail_path': p}\n"
        "values['view_mesh_path'] = q\n"
        "payload = {'view_mesh_identity': None}\n"
        "read = values['view_mesh_path']\n"
    )
    assert _writes(sample) == [1, 2, 3, 4, 5, 6, 9, 10]


def test_view_mesh_has_one_writer():
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        relative = path.relative_to(APP).as_posix()
        if relative in ALLOWED:
            continue
        allowed_function = WRITER[1] if relative == WRITER[0] else None
        lines = _writes(ast.parse(path.read_text(encoding="utf-8")), allowed_function)
        offenders.extend(f"{relative}:{line}" for line in lines)
    assert offenders == [], "view_mesh_* is written only by library_preview.attach_result"


def test_only_attach_result_writes_in_library_preview():
    """The writer's module is not a blanket exemption: in ``library_preview`` only ``attach_result`` names them."""
    sample = ast.parse(
        "async def attach_result(db):\n"
        "    values = {}\n"
        "    values['view_mesh_path'] = None\n"
        "async def other(db):\n"
        "    values = {}\n"
        "    values['view_mesh_identity'] = None\n"
    )
    assert _writes(sample, allowed_function="attach_result") == [6]
