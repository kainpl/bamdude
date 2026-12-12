"""update.sh treats the owner's Node.js as install.sh treats its own (upstream 1.4.0 C66, adapted).

The web interface is built with Node.js 22.22.0 or newer: a deliberate pin, kept in update.sh, install.sh and
frontend/package.json's `engines`. install.sh reads the version, installs Node.js 22 when it is older (or missing, or
unreadable), reads it again and stops only when it still does not pass. update.sh does the same with the Node.js the
install's owner builds with, through install.sh's own install_nodejs, after the update was confirmed and before the
service is stopped. Upstream only warns and builds anyway.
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


def _frontend(tmp_path: Path) -> Path:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text("{}", encoding="utf-8")
    return frontend


def _gate(tmp_path: Path, node: str) -> str:
    major, minor = _floor()
    return "\n".join(
        [
            'sudo() { shift 3; "$@"; }',  # as the owner: the stub drops -H -u <owner>
            "npm() { return 0; }",
            node,
            f"FRONTEND_DIR='{_frontend(tmp_path).as_posix()}' INSTALL_OWNER=bamdude",
            f"FRONTEND_BUILD=0 NODE_NEEDS_INSTALL=0 REQUIRED_NODE_MAJOR={major} REQUIRED_NODE_MINOR={minor}",
            _lifted("as_owner"),
            _lifted("check_owner_node_version"),
            _lifted("check_owner_can_build"),
            'check_owner_can_build; echo "BUILD=$FRONTEND_BUILD NEEDS=$NODE_NEEDS_INSTALL"',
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
def test_the_owners_node_is_read_as_install_sh_reads_its_own(tmp_path, version, accepted):
    """The same table as install.sh's check_node_version: what does not pass asks for Node.js 22, it stops nothing."""
    result = _run(tmp_path, _gate(tmp_path, f"node() {{ printf '%s\\n' '{version}'; }}"))
    assert "integer expression expected" not in result.stderr, result.stderr
    assert "RC=0" in result.stdout, result.stdout + result.stderr
    if accepted:
        assert "BUILD=1 NEEDS=0" in result.stdout, result.stdout
        assert "22.22.0" in result.stdout, result.stdout  # the log names the pin it checked
    else:
        assert "BUILD=1 NEEDS=1" in result.stdout, result.stdout
        assert "22.22.0" in result.stderr, result.stderr


def test_a_node_that_fails_asks_for_node_22_even_with_a_valid_version(tmp_path):
    result = _run(tmp_path, _gate(tmp_path, "node() { printf 'v24.0.0\\n'; return 7; }"))
    assert "BUILD=1 NEEDS=1" in result.stdout, result.stdout + result.stderr
    assert "node --version does not" in result.stderr, result.stderr


def test_no_npm_still_skips_the_build_without_asking_node(tmp_path):
    """The gate guards the build, not the update: an install without npm keeps the release's committed bundle."""
    body = _gate(tmp_path, "node() { printf 'v18.0.0\\n'; }").replace(
        "npm() { return 0; }", "unset -f npm 2>/dev/null; PATH=/nonexistent"
    )
    body = body.replace('sudo() { shift 3; "$@"; }', 'sudo() { shift 3; [[ "$1" == npm ]] && return 127; "$@"; }')
    result = _run(tmp_path, body)
    assert "BUILD=0 NEEDS=0" in result.stdout and "RC=0" in result.stdout, result.stdout + result.stderr


def _ensure(tmp_path: Path, initial: str, installer: str | None) -> str:
    """check_owner_can_build, then ensure_owner_node over an install whose install.sh is `installer` (None: missing).

    The owner's Node prints the version kept in a file, so an install in the subshell reaches the parent's recheck."""
    install_dir = tmp_path / "bamdude"
    (install_dir / "install").mkdir(parents=True)
    if installer is not None:
        (install_dir / "install" / "install.sh").write_text(installer, encoding="utf-8", newline="\n")
    version = tmp_path / "node-version"
    version.write_text(initial, encoding="utf-8")
    major, minor = _floor()
    return "\n".join(
        [
            'sudo() { shift 3; "$@"; }',
            f"VERSION_FILE='{version.as_posix()}' NPM_GONE='{(tmp_path / 'npm-gone').as_posix()}'",
            'node() { [ -s "$VERSION_FILE" ] || return 127; printf \'%s\\n\' "$(cat "$VERSION_FILE")"; }',
            'npm() { [ ! -e "$NPM_GONE" ]; }',
            f"INSTALL_DIR='{install_dir.as_posix()}' FRONTEND_DIR='{_frontend(tmp_path).as_posix()}'",
            f"INSTALL_OWNER=bamdude FRONTEND_BUILD=0 NODE_NEEDS_INSTALL=0 REQUIRED_NODE_MAJOR={major} "
            f"REQUIRED_NODE_MINOR={minor}",
            _lifted("as_owner"),
            _lifted("check_owner_node_version"),
            _lifted("check_owner_can_build"),
            _lifted("install_nodejs_like_install_sh"),
            _lifted("ensure_owner_node"),
            "check_owner_can_build",
            "ensure_owner_node",
            'echo "BUILD=$FRONTEND_BUILD NEEDS=$NODE_NEEDS_INSTALL"',
        ]
    )


def _installer(installed: str, *, rc: int = 0, npm_gone: bool = False) -> str:
    return "\n".join(
        [
            "set -e",  # as install.sh: it must not leak into update.sh
            "detect_os() { PKG_MANAGER=apt; }",
            "install_nodejs() {",
            "  printf 'INSTALL_NODE %s\\n' \"$PKG_MANAGER\"",
            f"  printf '%s' '{installed}' > \"$VERSION_FILE\"",
            '  touch "$NPM_GONE"' if npm_gone else "  :",
            f"  return {rc}",
            "}",
        ]
    )


@pytest.mark.parametrize(
    ("initial", "installed", "accepted", "install_count"),
    [
        ("v22.22.0", "v22.22.0", True, 0),
        ("v24.1.0", "v24.1.0", True, 0),
        ("v20.19.0", "v22.22.0", True, 1),
        ("v22.21.9", "v22.22.1", True, 1),
        ("", "v22.22.0", True, 1),  # node does not run
        ("v22.22.0-rc.1", "v22.22.0", True, 1),  # unrecognised
        ("v22.21.9", "v22.21.9", False, 1),  # the distribution's older nodejs came back
        ("v18.20.0", "", False, 1),  # the install left no node
    ],
)
def test_an_older_node_is_installed_and_read_again(tmp_path, initial, installed, accepted, install_count):
    """install.sh's build_frontend, for the owner: read, install Node.js 22 once, read again, stop only then."""
    result = _run(tmp_path, _ensure(tmp_path, initial, _installer(installed)))
    assert result.stdout.count("INSTALL_NODE apt") == install_count, result.stdout + result.stderr
    if accepted:
        assert "BUILD=1 NEEDS=0" in result.stdout and "RC=0" in result.stdout, result.stdout + result.stderr
    else:
        assert result.returncode == 1 and "BUILD=" not in result.stdout, result.stdout
        assert "Failed to install Node.js 22.22.0+" in result.stderr, result.stderr
        assert "BamDude was not changed" in result.stderr and "manually" in result.stderr, result.stderr


def test_a_failed_install_is_read_again_and_refused(tmp_path):
    result = _run(tmp_path, _ensure(tmp_path, "v20.19.0", _installer("v20.19.0", rc=1)))
    assert result.returncode == 1 and "BUILD=" not in result.stdout, result.stdout
    assert "did not finish" in result.stderr and "Failed to install Node.js 22.22.0+" in result.stderr, result.stderr


def test_an_install_that_leaves_no_npm_for_the_owner_is_refused(tmp_path):
    result = _run(tmp_path, _ensure(tmp_path, "v20.19.0", _installer("v22.22.0", npm_gone=True)))
    assert result.stdout.count("INSTALL_NODE apt") == 1, result.stdout + result.stderr
    assert result.returncode == 1 and "Failed to install Node.js 22.22.0+" in result.stderr, result.stderr


def test_without_install_sh_an_older_node_is_refused(tmp_path):
    result = _run(tmp_path, _ensure(tmp_path, "v20.19.0", None))
    assert result.returncode == 1 and "BUILD=" not in result.stdout, result.stdout
    assert "install/install.sh" in result.stderr and "BamDude was not changed" in result.stderr, result.stderr


def test_the_real_install_sh_does_the_install(tmp_path):
    """Sourced from the repository: install.sh's own detect_os picks the package manager and its install_nodejs runs.

    macOS is the one branch of detect_os that reads no /etc/os-release, so it is the one a test can steer."""
    log = tmp_path / "brew.log"
    body = "\n".join(
        [
            "OSTYPE=darwin23",
            "sw_vers() { printf '14.5\\n'; }",
            f"brew() {{ printf 'BREW %s\\n' \"$*\" >> '{log.as_posix()}'; }}",
            f"INSTALL_DIR='{ROOT.as_posix()}'",
            _lifted("install_nodejs_like_install_sh"),
            "(install_nodejs_like_install_sh)",
        ]
    )
    result = _run(tmp_path, body)
    assert "RC=0" in result.stdout, result.stdout + result.stderr
    assert log.read_text(encoding="utf-8").splitlines() == ["BREW install node@22", "BREW link --overwrite node@22"]


def test_node_is_installed_after_the_update_is_confirmed_and_before_the_stop():
    """A declined update installs nothing; an install that fails leaves the service running on its old code."""
    text = _text()
    main = text[text.index("\nresolve_install_owner\n") :]
    order = [
        "\ncheck_owner_can_build\n",
        'read -r -p "An update for BamDude is available. Install now?',
        'read -r -p "Local edits were detected',
        "\nensure_owner_node\n",
        "\nplan_backup\n",
        'systemctl stop "$SERVICE_NAME"',
        'as_owner git reset --hard "origin/$BRANCH"',
    ]
    positions = [main.index(step) for step in order]
    assert positions == sorted(positions), dict(zip(order, positions, strict=True))
    assert main.count("\nensure_owner_node\n") == 1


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


# --- npm's `engines.node` ranges, enough of node-semver to read every range the lock holds ------------------------

_OPERATOR = r">=|<=|>|<|=|\^|~"
_VERSION = re.compile(r"v?(0|[1-9]\d*|[xX*])(?:\.(0|[1-9]\d*|[xX*])(?:\.(0|[1-9]\d*|[xX*]))?)?")

Version = tuple[int, int, int]


def _prefix(text: str) -> list[int]:
    match = _VERSION.fullmatch(text)
    if not match:
        raise ValueError(f"not a version: {text!r}")
    parts: list[int] = []
    for part in match.groups():
        if part is None or part in "xX*":
            break
        parts.append(int(part))
    return parts


def _pad(parts: list[int]) -> Version:
    return (*parts, *[0] * (3 - len(parts)))


def _next(parts: list[int]) -> Version | None:
    """The first version above everything the prefix names (None: no upper bound)."""
    return _pad([*parts[:-1], parts[-1] + 1]) if parts else None


def _comparator(token: str) -> tuple[Version, Version | None]:
    """[low, high) of one comparator."""
    match = re.fullmatch(rf"({_OPERATOR})?(.+)", token)
    if not match:
        raise ValueError(f"not a comparator: {token!r}")
    operator, parts = match.group(1) or "", _prefix(match.group(2))
    if operator in ("", "="):
        return _pad(parts), _next(parts)
    if operator == ">=":
        return _pad(parts), None
    if operator == "<=":
        return (0, 0, 0), _next(parts)
    if not parts:
        raise ValueError(f"an empty range: {token!r}")
    if operator == ">":
        return _next(parts), None
    if operator == "<":
        return (0, 0, 0), _pad(parts)
    if operator == "~":
        return _pad(parts), _next(parts[:2])
    nonzero = next((i for i, part in enumerate(parts) if part), None)  # ^
    return _pad(parts), _next(parts if nonzero is None else parts[: nonzero + 1])


def _satisfies(version: Version, text: str) -> bool:
    for raw in text.split("||"):
        alternative = raw.strip()
        if " - " in alternative:
            low, high = (part.strip() for part in alternative.split(" - "))
            bounds = [(_pad(_prefix(low)), _next(_prefix(high)))]
        else:
            tokens = re.sub(rf"({_OPERATOR})\s+", r"\1", alternative).split() or ["*"]
            bounds = [_comparator(token) for token in tokens]
        if all(low <= version and (high is None or version < high) for low, high in bounds):
            return True
    return False


@pytest.mark.parametrize(
    ("text", "version", "expected"),
    [
        (">=22.22.0", (22, 22, 0), True),
        (">=22.22.0", (22, 21, 99), False),
        ("^20.19.0 || >=22.12.0", (22, 22, 0), True),
        ("^20.19.0 || >=22.12.0", (21, 0, 0), False),
        ("^22.23.0", (22, 22, 0), False),
        ("^22.0.0", (23, 0, 0), False),
        (">=24", (22, 22, 0), False),
        ("~22.21", (22, 22, 0), False),
        ("~22.22", (22, 22, 9), True),
        ("<22.22.0", (22, 22, 0), False),
        ("<=22.22", (22, 22, 9), True),
        (">22.21", (22, 22, 0), True),
        (">22.22", (22, 22, 9), False),
        ("22.22.0 - 22.22.5", (22, 22, 0), True),
        ("22.0 - 22.21", (22, 22, 0), False),
        ("6.* || 8.* || >= 10.*", (22, 22, 0), True),
        ("6.* || 8.*", (22, 22, 0), False),
        ("20 || >=22", (22, 22, 0), True),
        ("20 || >=22", (21, 9, 9), False),
        (">=v12.22.7", (22, 22, 0), True),
        (">= 0.4", (22, 22, 0), True),
        ("^0.0.3", (0, 0, 3), True),
        ("^0.0.3", (0, 0, 4), False),
        ("^0.2", (0, 3, 0), False),
        ("*", (22, 22, 0), True),
        (">=18 <22", (22, 22, 0), False),
    ],
)
def test_the_range_reader_agrees_with_npm(text, version, expected):
    assert _satisfies(version, text) is expected


@pytest.mark.parametrize("text", ["latest", ">=22.x.1.0", "node 22", "<*"])
def test_the_range_reader_refuses_what_it_cannot_read(text):
    with pytest.raises(ValueError):
        _satisfies((22, 22, 0), text)


def test_every_locked_package_takes_the_pinned_node():
    """The lowest Node.js the pin lets through must be one every locked package's `engines.node` accepts, whatever
    form the range takes (`>=`, `^`, `~`, x-ranges, `||`); a range the reader cannot read fails the test."""
    major, minor = _floor()
    lock = json.loads((FRONTEND / "package-lock.json").read_text(encoding="utf-8"))
    refused = []
    for name, entry in lock["packages"].items():
        engines = entry.get("engines")
        if not name or engines is None:
            continue
        assert isinstance(engines, dict), f"{name}: engines is not an object: {engines!r}"
        if "node" in engines and not _satisfies((major, minor, 0), engines["node"]):
            refused.append(f"{name}: {engines['node']}")
    assert not refused, f"Node.js {major}.{minor}.0 is refused by: {refused}"
