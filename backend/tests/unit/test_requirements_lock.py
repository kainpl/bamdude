"""requirements.lock is what every install puts in place, and it covers requirements.txt everywhere we ship.

``requirements.txt`` holds the bounds; ``requirements.lock`` (compiled from it with ``uv pip compile --universal``)
pins the exact versions Docker, ``install.sh`` / ``update.sh``, the in-app update, the Windows installer and CI
install. A dependency added or raised in ``requirements.txt`` without a regenerated lock would ship without it — and
a lock compiled for one platform would leave Windows without ``tzdata`` or install ``uvloop`` there. Checked
statically (no network), for every platform and Python we ship, not only the machine the test runs on.
"""

import re
import tomllib
from pathlib import Path

import pytest
from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

REPO = Path(__file__).resolve().parents[3]
LOCK = REPO / "requirements.lock"

_PLATFORMS = {
    "linux-x86_64": {
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
        "os_name": "posix",
    },
    "linux-aarch64": {
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "aarch64",
        "os_name": "posix",
    },
    "linux-armv7l": {
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "armv7l",
        "os_name": "posix",
    },
    "win-amd64": {"sys_platform": "win32", "platform_system": "Windows", "platform_machine": "AMD64", "os_name": "nt"},
    "darwin-arm64": {
        "sys_platform": "darwin",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
        "os_name": "posix",
    },
    "darwin-x86_64": {
        "sys_platform": "darwin",
        "platform_system": "Darwin",
        "platform_machine": "x86_64",
        "os_name": "posix",
    },
}
_PYTHONS = ("3.12", "3.13", "3.14")


def _environments():
    for platform, values in _PLATFORMS.items():
        for python in _PYTHONS:
            env = {
                **values,
                "python_version": python,
                "python_full_version": f"{python}.0",
                "implementation_name": "cpython",
                "platform_python_implementation": "CPython",
            }
            yield f"{platform}-py{python}", env


def _floor() -> str:
    spec = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["requires-python"]
    match = re.fullmatch(r">=\s*(\d+\.\d+)", spec.strip())
    assert match, f"pyproject requires-python is not a plain floor: {spec!r}"
    return match.group(1)


def _requirements() -> list[Requirement]:
    reqs = []
    for line in (REPO / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            reqs.append(Requirement(line))
    return reqs


def _pins() -> dict[str, list[tuple[Version, Marker | None]]]:
    pins: dict[str, list[tuple[Version, Marker | None]]] = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith((" ", "#")):
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([^\s;]+)\s*(?:;\s*(.+))?", line)
        assert match, f"requirements.lock line is not an exact pin: {line!r}"
        name, version, marker = match.groups()
        pins.setdefault(canonicalize_name(name), []).append((Version(version), Marker(marker) if marker else None))
    return pins


def _compile_command(text: str) -> list[str]:
    for line in text.splitlines()[:3]:
        words = line.strip("# ").split()
        if words[:3] == ["uv", "pip", "compile"]:
            return words
    return []


def _compiled_as_we_ship(words: list[str]) -> bool:
    """``uv pip compile requirements.txt --universal --python-version <floor> -o requirements.lock``; a refresh of every
    pin (``--upgrade`` / ``-U``) or of some (``--upgrade-package <name>``) may be in it, nothing that changes the
    targets."""
    rest = words[3:]
    needed = [["requirements.txt"], ["--universal"], ["--python-version", _floor()], ["-o", "requirements.lock"]]
    for group in needed:
        at = next((i for i in range(len(rest)) if rest[i : i + len(group)] == group), None)
        if at is None:
            return False
        del rest[at : at + len(group)]
    while rest:
        if rest[0] in ("--upgrade", "-U"):
            rest = rest[1:]
        elif rest[0] in ("--upgrade-package", "-P") and len(rest) > 1:
            rest = rest[2:]
        else:
            return False
    return True


def test_the_lock_was_compiled_universally_from_requirements_txt_for_the_python_floor():
    """The header names the command; a lock compiled for one platform or another floor is not the one we ship."""
    words = _compile_command(LOCK.read_text(encoding="utf-8"))
    assert _compiled_as_we_ship(words), (
        f"requirements.lock was compiled with `{' '.join(words) or 'no uv command'}`, not "
        f"`uv pip compile requirements.txt --universal --python-version {_floor()} -o requirements.lock` (CONTRIBUTING.md)"
    )


@pytest.mark.parametrize(
    ("command", "ships"),
    [
        ("uv pip compile requirements.txt --universal --python-version {floor} -o requirements.lock", True),
        ("uv pip compile requirements.txt --universal --python-version {floor} -o requirements.lock --upgrade", True),
        (
            "uv pip compile requirements.txt --universal --upgrade-package lxml --python-version {floor} -o requirements.lock",
            True,
        ),
        ("uv pip compile requirements.txt --python-version {floor} -o requirements.lock", False),
        ("uv pip compile requirements.txt --universal --python-version 3.11 -o requirements.lock", False),
        (
            "uv pip compile requirements.txt --universal --python-version {floor} -o requirements.lock --python-platform linux",
            False,
        ),
    ],
)
def test_the_header_check_reads_the_command(command, ships):
    assert _compiled_as_we_ship(command.format(floor=_floor()).split()) is ships


def test_every_requirement_is_pinned_on_every_platform_and_python_we_ship():
    pins = _pins()
    problems = []
    for label, env in _environments():
        for req in _requirements():
            if req.marker is not None and not req.marker.evaluate(env):
                continue
            candidates = [
                v for v, marker in pins.get(canonicalize_name(req.name), []) if marker is None or marker.evaluate(env)
            ]
            if not candidates:
                problems.append(f"{label}: {req.name} is not in requirements.lock")
            elif not any(req.specifier.contains(v, prereleases=True) for v in candidates):
                problems.append(f"{label}: {req} — the lock pins {', '.join(map(str, candidates))}")
    assert not problems, (
        "requirements.lock does not cover requirements.txt; regenerate it (CONTRIBUTING.md):\n  "
        + "\n  ".join(problems)
    )


def test_a_platform_only_pin_reaches_only_its_platform():
    """The windows-only tzdata of requirements.txt and the non-Windows uvloop: a lock that lost their markers would
    install them everywhere (or nowhere); both directions are checked against the lock itself."""
    pins = _pins()
    windows = dict(_environments())["win-amd64-py3.12"]
    linux = dict(_environments())["linux-x86_64-py3.12"]

    def applies(name, env):
        return any(marker is None or marker.evaluate(env) for _, marker in pins.get(name, []))

    assert applies("tzdata", windows)
    assert applies("uvloop", linux) and not applies("uvloop", windows)
