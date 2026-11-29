"""A PostgreSQL twin keeps the fixtures its source module applies to every test.

The ``*_on_postgres.py`` files re-run SQLite modules on PostgreSQL with ``from <module> import *``.
The functions travel; the source's module-level ``pytestmark`` does not — the twin collects them
under its own. A source that gives all its tests a fixture through
``pytestmark = [..., pytest.mark.usefixtures("x")]`` therefore runs them WITHOUT it on PostgreSQL,
and they fail there for a reason SQLite never sees: 2026-11-29 the tail-refill journal tests lost
``spoolman_charge_admitted`` (C047 S33) and every Spoolman charge in ``test_post_rebuild_on_postgres``
read the real settings and charged nothing. A twin names every such fixture again.
"""

import ast
from pathlib import Path

INTEGRATION = Path(__file__).resolve().parents[1] / "integration"
PREFIX = "backend.tests.integration."


def _module_usefixtures(tree: ast.Module) -> set[str]:
    """Fixture names in the module's own ``pytestmark`` ``usefixtures(...)`` marks."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets
        ):
            for call in ast.walk(node.value):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "usefixtures"
                ):
                    names.update(arg.value for arg in call.args if isinstance(arg, ast.Constant))
    return names


def _star_sources(tree: ast.Module) -> list[str]:
    return [
        node.module[len(PREFIX) :]
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.module
        and node.module.startswith(PREFIX + "test_")
        and any(alias.name == "*" for alias in node.names)
    ]


def _twin_names(source: str) -> set[str]:
    """Every fixture name the twin spells, as a string literal, anywhere in it."""
    return {node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant)}


def test_every_postgres_twin_names_the_fixtures_its_sources_apply_to_all_tests():
    lost = []
    twins = sorted(INTEGRATION.glob("*_on_postgres.py"))
    assert twins, "no PostgreSQL twins found — the glob is wrong"
    for twin in twins:
        text = twin.read_text(encoding="utf-8")
        spelled = _twin_names(text)
        for module in _star_sources(ast.parse(text)):
            source = INTEGRATION / f"{module}.py"
            for fixture in sorted(_module_usefixtures(ast.parse(source.read_text(encoding="utf-8")))):
                if fixture not in spelled:
                    lost.append(f"{twin.name} re-runs {module} without its module fixture {fixture!r}")
    assert lost == []


def test_the_scan_reads_a_module_fixture_and_a_star_import():
    # A guard that could never fail proves nothing.
    tree = ast.parse(
        "from backend.tests.integration.test_x import *\n"
        "pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('a', 'b')]\n"
    )
    assert _module_usefixtures(tree) == {"a", "b"}
    assert _star_sources(tree) == ["test_x"]
