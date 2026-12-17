"""The nozzles a file is cut for are decided by one function (G01·П1 §13).

The slice routes ask ``services/slice_nozzle_plan``; none of them reads a printer's live
state or its trays' ``raw_data`` itself.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ROUTES = {
    "backend/app/api/routes/library.py": (
        "_run_slicer_with_fallback",
        "slice_and_persist",
        "slice_and_persist_as_archive",
        "slice_library_file",
        "slice_plan_library_file",
        "slice_plan_preview",
        "_plan_preview",
        "_library_slice_source",
    ),
    "backend/app/api/routes/archives.py": ("slice_archive", "slice_plan_archive", "_archive_slice_source"),
}
LIVE_READS = {"get_status", "get_feed_snapshot", "peek_status"}


def _functions(path: str) -> dict[str, ast.AST]:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)}


def test_slice_routes_read_no_printer_state():
    offenders = []
    for path, names in ROUTES.items():
        functions = _functions(path)
        for name in names:
            assert name in functions, f"{path}: {name} is gone; update the guard"
            for node in ast.walk(functions[name]):
                if isinstance(node, ast.Attribute) and (node.attr in LIVE_READS or node.attr == "raw_data"):
                    offenders.append(f"{path}:{node.lineno} {name} reads .{node.attr}")
    assert offenders == []


def test_the_slice_runner_asks_the_plan():
    runner = _functions("backend/app/api/routes/library.py")["_run_slicer_with_fallback"]
    called = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        for node in ast.walk(runner)
        if isinstance(node, ast.Call)
    }
    assert "build_plan" in called
