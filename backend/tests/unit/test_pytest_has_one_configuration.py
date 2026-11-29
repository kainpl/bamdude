"""pytest has one configuration, the table in pyproject.toml (upstream 354200511, adapted).

A run given a path looks for its configuration from that path up; a bare run from the root
reads the root's. Until 2026-11-29 the first found backend/tests/pytest.ini and the second
pyproject.toml — two suites: the bare one had no timeout, no warning filters and no markers.
A second file anywhere on the way from a test to the root would split them again.
"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CONFIG_FILES = ("pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml")


def test_no_second_pytest_configuration_between_the_tests_and_the_root():
    tests = ROOT / "backend" / "tests"
    second = sorted(
        str(path.relative_to(ROOT))
        for folder in [
            tests,
            *[p for p in tests.rglob("*") if p.is_dir() and "__pycache__" not in p.parts],
            ROOT / "backend",
        ]
        for name in CONFIG_FILES
        if (path := folder / name).is_file()
    )
    assert second == []


def test_the_root_table_carries_the_suite_settings():
    options = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]
    assert "--timeout=" in options["addopts"] and options["asyncio_mode"] == "auto"
    assert options["testpaths"] == ["backend/tests"]
    assert {marker.split(":", 1)[0] for marker in options["markers"]} >= {"integration", "postgres", "slow", "unit"}
