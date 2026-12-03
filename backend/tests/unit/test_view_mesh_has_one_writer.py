"""The ``view_mesh_*`` columns have ONE writer at run time: ``library_preview.attach_result`` (spec §5 «Один
writer»). An AST scan of ``backend/app`` finds every attribute assignment, ``.values(...)`` keyword and dict key
passed to ``.values(**...)`` / ``insert(...).values(...)`` that names them."""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
COLUMNS = {"view_mesh_path", "view_mesh_identity"}
ALLOWED = {
    "services/library_preview.py",  # the writer
    "models/library.py",  # the columns
    "migrations/m279_library_view_mesh.py",  # adds them
    "services/backup_files.py",  # path normalisation in a restore's private copy
}


def _writes(tree: ast.AST) -> list[int]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Attribute) and sub.attr in COLUMNS:
                        found.append(node.lineno)
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in {"values", "insert", "update", "setattr"}:
                for keyword in node.keywords:
                    if keyword.arg in COLUMNS:
                        found.append(node.lineno)
                for arg in [*node.args, *(k.value for k in node.keywords if k.arg is None)]:
                    for sub in ast.walk(arg):
                        if isinstance(sub, ast.Dict) and any(
                            isinstance(k, ast.Constant) and k.value in COLUMNS for k in sub.keys
                        ):
                            found.append(node.lineno)
                        if isinstance(sub, ast.Constant) and name == "setattr" and sub.value in COLUMNS:
                            found.append(node.lineno)
                        if isinstance(sub, ast.Attribute) and sub.attr in COLUMNS and isinstance(sub.ctx, ast.Load):
                            # {LibraryFile.view_mesh_path: ...} or .values({Model.col: ...})
                            parent_dicts = [d for d in ast.walk(arg) if isinstance(d, ast.Dict) and sub in d.keys]
                            if parent_dicts:
                                found.append(node.lineno)
    return sorted(set(found))


def test_the_scanner_catches_each_form():
    sample = ast.parse(
        "row.view_mesh_path = x\n"
        "stmt = update(T).values(view_mesh_identity=None)\n"
        "stmt = update(T).values(**{'view_mesh_path': None})\n"
        "stmt = insert(T).values({'view_mesh_identity': 'x'})\n"
        "stmt = update(T).values({T.view_mesh_path: None})\n"
        "setattr(row, 'view_mesh_path', None)\n"
        "read = row.view_mesh_path\n"
    )
    assert _writes(sample) == [1, 2, 3, 4, 5, 6]


def test_view_mesh_has_one_writer():
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        relative = path.relative_to(APP).as_posix()
        if relative in ALLOWED:
            continue
        lines = _writes(ast.parse(path.read_text(encoding="utf-8")))
        offenders.extend(f"{relative}:{line}" for line in lines)
    assert offenders == [], "view_mesh_* is written only by library_preview.attach_result"
