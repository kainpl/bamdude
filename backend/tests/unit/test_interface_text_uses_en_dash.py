"""Text a person reads takes the en dash ``–``, never the em dash ``—``.

The owner's choice (2026-12-09): the long dash is hard to read in an
interface, so interface text, API refusals, notifications, Telegram messages,
the Ukrainian HMS catalogue and the defaults written to the database take the
short one. Comments, docstrings, log lines and documentation keep whatever
dash they have; released migrations are frozen and are not read.

A string that holds both dashes side by side is a character set (separators a
name is split on), not text, and keeps the em dash so old names still split.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
EM, EN = "—", "–"
_LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
# Developer documentation kept as data, not text a person is shown.
_NOT_INTERFACE_DATA = {"content_delete_json_reference_policy.json"}


def _is_log_call(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr not in _LOG_METHODS:
        return False
    base = node.func.value
    name = base.id if isinstance(base, ast.Name) else base.attr if isinstance(base, ast.Attribute) else ""
    return name in {"log", "_log", "logging"} or name.lower().endswith("logger")


def _skipped(tree: ast.AST) -> set[int]:
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                skipped.add(id(first.value))
        if _is_log_call(node):
            skipped.update(id(sub) for sub in ast.walk(node))
    return skipped


def _python_offenders() -> list[str]:
    found = []
    for path in APP.rglob("*.py"):
        rel = path.relative_to(APP)
        if rel.parts[0] == "migrations":
            continue
        source = path.read_text(encoding="utf-8")
        if EM not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        skipped = _skipped(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if EM in node.value and id(node) not in skipped and EN + EM not in node.value:
                found.append(f"{rel}:{node.lineno}")
    return found


def _data_offenders() -> list[str]:
    data = APP / "data"
    files = [p for p in data.glob("*.json") if p.name not in _NOT_INTERFACE_DATA]
    files += list((data / "hms" / "uk").glob("*.json"))
    return [str(p.relative_to(APP)) for p in files if EM in p.read_text(encoding="utf-8")]


def test_python_strings_a_person_reads_use_the_en_dash():
    assert not _python_offenders(), _python_offenders()


def test_interface_data_files_use_the_en_dash():
    assert not _data_offenders(), _data_offenders()
