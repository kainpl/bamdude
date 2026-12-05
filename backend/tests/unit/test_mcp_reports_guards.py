"""The report readers' standing rules, checked over the source: they read, and personal fields
go through ``common.personal`` (spec mcp-reports)."""

import ast
from pathlib import Path

from backend.app.mcp_server.tools import reports

READERS_DIR = Path(__file__).resolve().parents[2] / "app" / "services" / "mcp_reads"
WRITES = frozenset({"add", "add_all", "delete", "commit", "flush", "merge", "refresh", "begin", "begin_nested"})
SQL_WRITES = frozenset({"insert", "update", "delete"})
PERSONAL = frozenset({"phone", "email", "recipient_name", "recipient_phone", "delivery_details", "waybill", "notes"})
# A field named like a personal one that is the farm's own text, with why.
NOT_PERSONAL = {
    # A maintenance entry's note is the operator's about the printer, not about a person.
    ("maintenance.py", "list_maintenance"),
}


def modules():
    for path in sorted(READERS_DIR.glob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def test_every_report_tool_has_requirements_and_module():
    for tool in reports.TOOLS:
        assert tool.name in reports.REQUIREMENTS or tool.name in reports.ANY_OF, tool.name
        assert tool.name in reports.MODULE_OF, tool.name
        assert tool.name in reports.READERS, tool.name
    assert set(reports.READERS) == {tool.name for tool in reports.TOOLS}


def write_calls(tree) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("sqlalchemy"):
            found += [f"imports {alias.name}" for alias in node.names if alias.name in SQL_WRITES]
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in WRITES
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "db"
        ):
            found.append(f"db.{node.func.attr}() at line {node.lineno}")
    return found


def test_report_readers_never_write():
    offenders = {path.name: calls for path, tree in modules() if (calls := write_calls(tree))}
    assert offenders == {}


def test_write_guard_catches_a_write():
    tree = ast.parse("async def reader(db):\n    db.add(object())\n")
    assert write_calls(tree) == ["db.add() at line 2"]
    assert write_calls(ast.parse("from sqlalchemy import update\n")) == ["imports update"]


def asks_personal(function) -> bool:
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if name == "personal":
                return True
    return False


def unguarded_personal_reads(path_name, tree) -> list[str]:
    found = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if (path_name, function.name) in NOT_PERSONAL or asks_personal(function):
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Attribute) and node.attr in PERSONAL and isinstance(node.ctx, ast.Load):
                found.append(f"{function.name}: .{node.attr} at line {node.lineno}")
    return found


def test_personal_fields_go_through_common():
    offenders = {path.name: reads for path, tree in modules() if (reads := unguarded_personal_reads(path.name, tree))}
    assert offenders == {}


def test_personal_guard_catches_an_unguarded_read():
    tree = ast.parse("def row(contact):\n    return {'phone': contact.phone}\n")
    assert unguarded_personal_reads("x.py", tree) == ["row: .phone at line 2"]
    guarded = ast.parse("def row(contact, access):\n    return contact.phone if common.personal(access) else None\n")
    assert unguarded_personal_reads("x.py", guarded) == []
