"""update.sh asks the owner's Node.js before the stop (upstream 1.4.0 C66, adapted).

The frontend builds on Node.js 22.22.0 (react-router's own floor). update.sh ran `npm ci` and `npm run build` only
after stopping the service, so an older Node failed there and the update rolled the code back with the service down;
upstream only warns and builds anyway. Here the owner's `node --version` is read before anything changes, the way
install.sh reads it, and an older, failing or unreadable one stops the update. The floor is one number kept in
update.sh, install.sh and frontend/package.json's `engines`, and it is the highest hard floor a locked package names.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from backend.tests.unit.test_update_script_repairs_loop_flag import BASH
from backend.tests.unit.test_update_script_runs_files_as_the_owner import ROOT, _lifted, _run, _text

pytestmark = pytest.mark.skipif(BASH is None, reason="named skip: bash is not available")

FRONTEND = ROOT / "frontend"


def _floor() -> tuple[int, int]:
    found = dict(re.findall(r"^REQUIRED_NODE_(MAJOR|MINOR)=(\d+)$", _text(), re.M))
    assert set(found) == {"MAJOR", "MINOR"}, "update.sh must name REQUIRED_NODE_MAJOR and REQUIRED_NODE_MINOR"
    return int(found["MAJOR"]), int(found["MINOR"])


def _gate(tmp_path: Path, node: str) -> str:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text("{}", encoding="utf-8")
    major, minor = _floor()
    return "\n".join(
        [
            'sudo() { shift 3; "$@"; }',  # as the owner: the stub drops -H -u <owner>
            "npm() { return 0; }",
            node,
            f"FRONTEND_DIR='{frontend.as_posix()}' INSTALL_OWNER=bamdude FRONTEND_BUILD=0",
            f"REQUIRED_NODE_MAJOR={major} REQUIRED_NODE_MINOR={minor}",
            _lifted("as_owner"),
            _lifted("check_owner_node_version"),
            _lifted("check_owner_can_build"),
            'check_owner_can_build; echo "BUILD=$FRONTEND_BUILD"',
        ]
    )


@pytest.mark.parametrize(
    ("version", "accepted"),
    [
        ("v18.20.0", False),
        ("v20.19.0", False),
        ("v21.7.3", False),
        ("v22.12.0", False),  # upstream's floor, not ours
        ("v22.21.99", False),
        ("v22.22.0", True),
        ("v22.22.1", True),
        ("v22.23.0", True),
        ("v23.0.0", True),
        ("v24.0.0", True),
        ("", False),
        ("v22", False),
        ("v22.22", False),
        ("broken", False),
        ("v22.22.0-rc.1", False),
        ("v24.0.0\nnoise", False),
        ("v999999999999999999999.0.0", False),
    ],
)
def test_the_owners_node_is_asked_before_anything_changes(tmp_path, version, accepted):
    result = _run(tmp_path, _gate(tmp_path, f"node() {{ printf '%s\\n' '{version}'; }}"))
    assert "integer expression expected" not in result.stderr, result.stderr
    if accepted:
        assert "BUILD=1" in result.stdout and "RC=0" in result.stdout, result.stdout + result.stderr
        assert "22.22.0" in result.stdout, result.stdout  # the log names the floor it checked
    else:
        assert result.returncode == 1 and "BUILD=" not in result.stdout, result.stdout
        assert "Nothing was changed" in result.stderr and "22.22.0" in result.stderr, result.stderr


def test_a_node_that_fails_is_refused_even_with_a_valid_version(tmp_path):
    result = _run(tmp_path, _gate(tmp_path, "node() { printf 'v24.0.0\\n'; return 7; }"))
    assert result.returncode == 1 and "BUILD=" not in result.stdout, result.stdout
    assert "Nothing was changed" in result.stderr, result.stderr


def test_a_node_the_owner_cannot_run_is_refused(tmp_path):
    result = _run(tmp_path, _gate(tmp_path, "unset -f node 2>/dev/null; PATH=/nonexistent"))
    assert result.returncode == 1 and "BUILD=" not in result.stdout, result.stdout
    assert "node --version does not" in result.stderr and "Nothing was changed" in result.stderr, result.stderr


def test_no_npm_still_skips_the_build_without_asking_node(tmp_path):
    """The gate guards the build, not the update: an install without npm keeps the release's committed bundle."""
    body = _gate(tmp_path, "node() { printf 'v18.0.0\\n'; }").replace(
        "npm() { return 0; }", "unset -f npm 2>/dev/null; PATH=/nonexistent"
    )
    body = body.replace('sudo() { shift 3; "$@"; }', 'sudo() { shift 3; [[ "$1" == npm ]] && return 127; "$@"; }')
    result = _run(tmp_path, body)
    assert "BUILD=0" in result.stdout and "RC=0" in result.stdout, result.stdout + result.stderr


def test_the_floor_is_one_number_in_three_places():
    major, minor = _floor()
    floor = f"{major}.{minor}.0"

    install = (ROOT / "install" / "install.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
    gate = re.search(r"^check_node_version\(\) \{\n.*?^\}\n", install, re.S | re.M)
    assert gate, "install.sh must define check_node_version()"
    assert f"major > {major} || (major == {major} && minor >= {minor})" in gate.group(0)
    assert f"need {floor}+" in gate.group(0)

    engines = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))["engines"]
    assert engines == {"node": f">={floor}"}
    lock = json.loads((FRONTEND / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"][""]["engines"] == engines, "package-lock.json must carry the root's engines"


def test_the_floor_is_the_highest_a_locked_package_demands():
    """A dependency that raises its own hard floor (`>=X.Y.Z`, no alternatives) raises ours, or the build fails on
    the Node the gate let through. Today that package is react-router."""
    lock = json.loads((FRONTEND / "package-lock.json").read_text(encoding="utf-8"))
    hard = []
    for name, entry in lock["packages"].items():
        node = (entry.get("engines") or {}).get("node", "") if name else ""
        match = re.fullmatch(r">=\s*(\d+)\.(\d+)\.(\d+)", node.strip())
        if match:
            hard.append((tuple(int(x) for x in match.groups()), name))
    assert hard, "no locked package names a hard Node floor; the gate's reason is gone"
    highest = max(hard)[0]
    major, minor = _floor()
    assert (major, minor, 0) == highest, f"the floor {major}.{minor}.0 is not the highest locked one: {max(hard)}"
