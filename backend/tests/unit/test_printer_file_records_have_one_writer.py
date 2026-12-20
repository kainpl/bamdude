"""``printer_file_records`` has one writer, ``services/printer_file_reuse.py`` (spec reprint-from-printer-storage §1).

An AST scan of ``backend/app``: a statement that inserts, updates or deletes the table, a row built from
the model, or SQL text naming the table outside the service and its migration fails. The two bulk
removals are called only by the printer delete and the restore.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
WRITER = "services/printer_file_reuse.py"
ALLOWED = {WRITER, "migrations/m319_printer_file_records.py", "models/printer_file_record.py"}
NAMES = ("PrinterFileRecord", "printer_file_records")
SQL = re.compile(r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+[\"`]?printer_file_records\b", re.IGNORECASE)
BULK = {"forget_printer": {"api/routes/printers.py"}, "clear_in_prepared_copy": {"api/routes/settings.py"}}


def _names_the_table(node: ast.AST) -> bool:
    text = ast.unparse(node)
    return any(name in text for name in NAMES)


def writes_in(source: str) -> list[int]:
    """Line numbers of the writes of the table in ``source``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if (
                name in ("insert", "update", "delete")
                and any(_names_the_table(a) for a in node.args)
                or name == "PrinterFileRecord"
            ):
                found.append(node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL.search(node.value):
            found.append(node.lineno)
    return found


def bulk_callers(source: str) -> set[str]:
    """The service's bulk removals ``source`` calls."""
    called = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in BULK
            and ast.unparse(node.value).endswith("printer_file_reuse")
        ):
            called.add(node.attr)
        elif isinstance(node, ast.ImportFrom) and (node.module or "").endswith("printer_file_reuse"):
            called.update(alias.name for alias in node.names if alias.name in BULK)
    return called


def _sources():
    for path in sorted(APP.rglob("*.py")):
        yield path.relative_to(APP).as_posix(), path.read_text(encoding="utf-8")


def test_the_scan_sees_each_write_shape():
    sample = (
        "from sqlalchemy import delete, insert, update\n"
        "a = delete(PrinterFileRecord)\n"
        "b = update(PrinterFileRecord.__table__)\n"
        "c = insert(table_named('printer_file_records'))\n"
        "d = PrinterFileRecord(path='/x')\n"
        "e = 'DELETE FROM printer_file_records'\n"
        "f = delete(OtherTable)\n"
    )
    assert writes_in(sample) == [2, 3, 4, 5, 6]


def test_only_the_service_writes_printer_file_records():
    offenders = [f"{rel}:{line}" for rel, source in _sources() if rel not in ALLOWED for line in writes_in(source)]
    assert offenders == []


def test_the_bulk_removals_have_their_two_callers():
    seen: dict[str, set[str]] = {name: set() for name in BULK}
    for rel, source in _sources():
        if rel == WRITER:
            continue
        for name in bulk_callers(source):
            seen[name].add(rel)
    assert seen == BULK
