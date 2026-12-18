"""Text a person reads takes the en dash ``–``, never the em dash ``—``.

The owner's choice (2026-12-09): the long dash is hard to read in an
interface, so interface text, API refusals, notifications, Telegram messages,
the Ukrainian HMS catalogue and the defaults written to the database take the
short one. Comments, docstrings, log lines and documentation keep whatever
dash they have; released migrations are frozen and are not read.

A string that holds both dashes side by side is a character set (separators a
name is split on), not text, and keeps the em dash so old names still split.

Text is read as it is shown, not as it is spelt: ``"\\u2014"`` in a Python
string or a JSON file is the same long dash on screen.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
EM, EN = "—", "–"
# Any way a source can spell the dash: a file without one is not parsed.
_EM_IN_SOURCE = re.compile(r"—|\\u2014|\\U00002014|\\N\{EM DASH\}", re.IGNORECASE)
_LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
# Developer documentation kept as data, not text a person is shown; and the
# protocol mirror of the slicers' CLI error tables (like data/printers/): its
# texts are the slicers' own, byte for byte, never shown as ours.
_NOT_INTERFACE_DATA = {"content_delete_json_reference_policy.json", "slicer_cli_errors.json"}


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


def _python_offenders(app: Path = APP) -> list[str]:
    found = []
    for path in app.rglob("*.py"):
        rel = path.relative_to(app)
        if rel.parts[0] == "migrations":
            continue
        source = path.read_text(encoding="utf-8")
        if not _EM_IN_SOURCE.search(source):
            continue
        tree = ast.parse(source, filename=str(path))
        skipped = _skipped(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if EM in node.value and id(node) not in skipped and EN + EM not in node.value:
                found.append(f"{rel}:{node.lineno}")
    return found


def _data_offenders(app: Path = APP) -> list[str]:
    data = app / "data"
    files = [p for p in data.glob("*.json") if p.name not in _NOT_INTERFACE_DATA]
    files += list((data / "hms" / "uk").glob("*.json"))
    # Parsed, so an escaped dash reads as the dash it is.
    return [
        str(p.relative_to(app))
        for p in files
        if EM in json.dumps(json.loads(p.read_text(encoding="utf-8")), ensure_ascii=False)
    ]


def test_python_strings_a_person_reads_use_the_en_dash():
    assert not _python_offenders(), _python_offenders()


def test_interface_data_files_use_the_en_dash():
    assert not _data_offenders(), _data_offenders()


def test_an_escaped_dash_is_read_as_the_dash_it_shows(tmp_path):
    # The guards themselves, on a tree whose only long dashes are escapes.
    (tmp_path / "services").mkdir()
    (tmp_path / "services" / "texts.py").write_text(
        'A = "one \\u2014 two"\nB = "one \\N{EM DASH} two"\n', encoding="utf-8"
    )
    (tmp_path / "data" / "hms" / "uk").mkdir(parents=True)
    (tmp_path / "data" / "texts.json").write_text('{"a": "one \\u2014 two"}', encoding="utf-8")
    rel = str(Path("services") / "texts.py")
    assert _python_offenders(tmp_path) == [f"{rel}:1", f"{rel}:2"]
    assert _data_offenders(tmp_path) == [str(Path("data") / "texts.json")]
