"""Every worker on the shared broker is a member of the worker group, and the group has one protocol (worker group
spec §6, invariant «Every worker on the shared broker is a member of one group»).

An AST walk of ``backend/app``: who imports the broker or ``nats``, who starts and stops the broker, who reads a
member's health, which field each member fills on ``/system/info``, and whether MCP knows every reason a member can
report. Each check takes the app root as a parameter, so the mutation tests run it over a copy in ``tmp_path``."""

from __future__ import annotations

import ast
import importlib.util
import shutil
from pathlib import Path

import pytest

from backend.app.services import worker_group
from backend.app.services.farm_diagnostics import health as mcp_health

APP = Path(worker_group.__file__).resolve().parents[1]
REGISTRY = "backend.app.services.worker_group"
BROKER = "backend.app.services.local_worker_broker"

#: Modules that speak to the broker without being a member, each with its reason (spec §6).
EXCEPTIONS: dict[str, str] = {
    "backend.app.services.analysis_transport": "works over the connection of the member that calls it",
    "backend.app.services.preview_artifacts": "works over the connection of the member that calls it",
    "backend.app.analysis_service": "a worker child process: its member passes it the broker's address",
    "backend.app.assembly_service": "a worker child process: its member passes it the broker's address",
    "backend.app.library_file_service": "a worker child process: its member passes it the broker's address",
    "backend.app.part_render_service": "a worker child process: its member passes it the broker's address",
    "backend.app.preview_service": "a worker child process: its member passes it the broker's address",
}

HEALTH_READERS = {
    "get_preview_health",
    "get_analysis_health",
    "get_assembly_health",
    "get_library_file_health",
    "get_part_render_health",
    "get_local_worker_broker_health",
}


def _member_modules() -> set[str]:
    return {module for member in worker_group.MEMBERS.values() for module in member.modules}


_PARSED: dict[tuple[bytes, int, int], ast.AST] = {}


def _parse(path: Path) -> ast.AST:
    """One parse per file content: the checks and the copies in the mutation tests share it."""
    data = path.read_bytes()
    key = (data[:64], len(data), hash(data))
    if key not in _PARSED:
        _PARSED[key] = ast.parse(data.decode("utf-8"))
    return _PARSED[key]


def _modules(app: Path):
    """Every module under ``app`` as ``(dotted name, path, tree)``."""
    for path in sorted(app.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(app).with_suffix("")
        parts = list(relative.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        yield ".".join(["backend", "app", *parts]), path, _parse(path)


def _where(app: Path, path: Path, node: ast.AST) -> str:
    return f"{path.relative_to(app.parent).as_posix()}:{node.lineno}"


def _package(module: str, path: Path) -> str:
    """The package a relative import in ``module`` resolves against."""
    return module if path.name == "__init__.py" else module.rpartition(".")[0]


def _imports(tree: ast.AST, package: str):
    """Every name a module imports, relative imports resolved against its ``package``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
            elif node.module:
                base = node.module
            else:
                continue
            yield node, base
            for alias in node.names:
                yield node, f"{base}.{alias.name}"


def broker_importers_outside(app: Path) -> list[str]:
    members = _member_modules() | {REGISTRY}
    found = []
    for module, path, tree in _modules(app):
        if module in members:
            continue
        for node, name in _imports(tree, _package(module, path)):
            if name == BROKER or name.startswith(BROKER + "."):
                found.append(f"{_where(app, path, node)} imports the worker broker but is no worker group member")
                break
    return found


def nats_importers_outside(app: Path) -> list[str]:
    members = _member_modules() | {REGISTRY}
    found = []
    for module, path, tree in _modules(app):
        if module in members or module in EXCEPTIONS:
            continue
        for node, name in _imports(tree, _package(module, path)):
            if name == "nats" or name.startswith("nats."):
                found.append(f"{_where(app, path, node)} imports nats but is no worker group member or exception")
                break
    return found


def _calls(tree: ast.AST, names: set[str]):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if name in names:
                yield node, name


def broker_lifecycle_outside(app: Path) -> list[str]:
    return [
        f"{_where(app, path, node)} calls {name} outside the worker group"
        for module, path, tree in _modules(app)
        if module != REGISTRY
        for node, name in _calls(tree, {"start_local_worker_broker", "stop_local_worker_broker"})
    ]


def health_readers_outside(app: Path) -> list[str]:
    """A member's health is read through ``worker_group.member_health``; only the registry and the members' own
    modules call the members' health functions."""
    allowed = _member_modules() | {REGISTRY}
    return [
        f"{_where(app, path, node)} reads {name} directly instead of worker_group.member_health"
        for module, path, tree in _modules(app)
        if module not in allowed
        for node, name in _calls(tree, HEALTH_READERS)
    ]


def _system_info_keys(app: Path) -> set[str]:
    tree = ast.parse((app / "api" / "routes" / "system.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef) and node.name == "get_system_info":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Dict):
                    return {key.value for key in inner.value.keys if isinstance(key, ast.Constant)}
    raise AssertionError("get_system_info returns no dict literal")


def _constants(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _constants(node.body) + _constants(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [value for operand in node.values for value in _constants(operand)]
    return []


def _reason_target(target: ast.AST) -> bool:
    return (isinstance(target, ast.Attribute) and target.attr in {"reason", "node_reason"}) or (
        isinstance(target, ast.Name) and target.id in {"reason", "_start_failure"}
    )


def reported_reasons(tree: ast.AST) -> set[str]:
    """The reasons a member's health can carry, read only where ``health()`` takes them from: assignments to
    ``self.reason`` / ``self.node_reason`` (tuples included), ``_unavailable("…")``, ``"reason": "…"`` in a dict
    literal and ``reason="…"`` in a call (the registry's ``health.update``)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if _reason_target(target) and node.value is not None:
                    found.update(_constants(node.value))
                elif isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    for element, value in zip(target.elts, node.value.elts, strict=False):
                        if _reason_target(element):
                            found.update(_constants(value))
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if name == "_unavailable" and node.args:
                found.update(_constants(node.args[0]))
            for keyword in node.keywords:
                if keyword.arg == "reason":
                    found.update(_constants(keyword.value))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=False):
                if isinstance(key, ast.Constant) and key.value == "reason":
                    found.update(_constants(value))
    return found


def unknown_reasons(app: Path) -> list[str]:
    """Members with a health of their own: a member that shows through another's field (the library preview jobs)
    reports no health reason, and its jobs' terminal states (``job_expired``, …) are none (spec §6)."""
    modules = {
        module for member in worker_group.MEMBERS.values() if member.health is not None for module in member.modules
    } | {REGISTRY}
    known = mcp_health._REASONS
    found = []
    for module, path, tree in _modules(app):
        if module not in modules:
            continue
        for reason in sorted(reported_reasons(tree) - known):
            found.append(f"{path.relative_to(app.parent).as_posix()} reports {reason!r}, which MCP does not know")
    return found


# --- the checks over the real tree -------------------------------------------------------------------------------


def test_every_broker_importer_is_a_member():
    assert broker_importers_outside(APP) == []


def test_every_nats_importer_is_a_member_or_excepted():
    assert nats_importers_outside(APP) == []
    modules = {module for module, _, _ in _modules(APP)}
    assert set(EXCEPTIONS) <= modules, "an exception names a module that no longer exists"


def test_broker_start_and_stop_only_in_the_registry():
    assert broker_lifecycle_outside(APP) == []


def test_member_health_readers_go_through_the_group():
    assert health_readers_outside(APP) == []


def test_every_member_has_a_system_info_field():
    keys = _system_info_keys(APP)
    owners: dict[str, str] = {}
    for name, member in worker_group.MEMBERS.items():
        assert member.health_field in keys, f"{name}: /system/info has no field {member.health_field!r}"
        if member.health is None:
            assert member.shared_field_reason, f"{name} shares {member.health_field!r} without a reason"
        else:
            assert member.health_field not in owners, f"{name} and {owners[member.health_field]} fill one field"
            owners[member.health_field] = name


def test_every_member_reason_is_known_to_mcp():
    assert unknown_reasons(APP) == []
    # the overlay's own reasons, read where member_health writes them
    assert {"broker_restarting", "broker_restart_blocked"} <= mcp_health._REASONS


def test_every_member_module_exists():
    modules = {module for module, _, _ in _modules(APP)}
    assert _member_modules() <= modules


# --- mutations: a new consumer outside the group turns the guard red ---------------------------------------------


def _not_python(path: Path) -> bool:
    return path.name == "__pycache__" or (path.is_file() and path.suffix != ".py")


@pytest.fixture
def copy(tmp_path) -> Path:
    app = tmp_path / "app"
    # the Python files alone: the guard reads nothing else
    shutil.copytree(APP, app, ignore=lambda folder, names: [n for n in names if _not_python(Path(folder) / n)])
    return app


def test_mutation_new_broker_importer_turns_red(copy):
    (copy / "services" / "rogue_worker.py").write_text(
        "from backend.app.services.local_worker_broker import get_local_worker_broker\n", encoding="utf-8"
    )
    assert broker_importers_outside(copy) == [
        "app/services/rogue_worker.py:1 imports the worker broker but is no worker group member"
    ]


@pytest.mark.parametrize(
    "source",
    ["from .local_worker_broker import get_local_worker_broker\n", "from . import local_worker_broker\n"],
)
def test_mutation_relative_broker_importer_turns_red(copy, source):
    (copy / "services" / "rogue_worker.py").write_text(source, encoding="utf-8")
    assert broker_importers_outside(copy) == [
        "app/services/rogue_worker.py:1 imports the worker broker but is no worker group member"
    ]


def test_mutation_new_nats_importer_turns_red(copy):
    (copy / "services" / "rogue_worker.py").write_text("from nats.aio.client import Client\n", encoding="utf-8")
    assert nats_importers_outside(copy) == [
        "app/services/rogue_worker.py:1 imports nats but is no worker group member or exception"
    ]


def test_mutation_broker_start_outside_the_registry_turns_red(copy):
    (copy / "services" / "rogue_worker.py").write_text(
        "async def go(base):\n    from backend.app.services import local_worker_broker\n\n"
        "    await local_worker_broker.start_local_worker_broker(base)\n",
        encoding="utf-8",
    )
    assert broker_lifecycle_outside(copy) == [
        "app/services/rogue_worker.py:4 calls start_local_worker_broker outside the worker group"
    ]


def test_mutation_a_direct_health_read_turns_red(copy):
    (copy / "services" / "rogue_reader.py").write_text(
        "def read():\n    from backend.app.services.preview_runtime import get_preview_health\n\n"
        "    return get_preview_health()\n",
        encoding="utf-8",
    )
    assert health_readers_outside(copy) == [
        "app/services/rogue_reader.py:4 reads get_preview_health directly instead of worker_group.member_health"
    ]


def test_mutation_an_unknown_member_reason_turns_red(copy):
    path = copy / "services" / "analysis_runtime.py"
    path.write_text(
        path.read_text(encoding="utf-8") + "\n\ndef _odd(self):\n    self.reason = 'a_reason_mcp_never_heard'\n",
        encoding="utf-8",
    )
    assert unknown_reasons(copy) == [
        "app/services/analysis_runtime.py reports 'a_reason_mcp_never_heard', which MCP does not know"
    ]
