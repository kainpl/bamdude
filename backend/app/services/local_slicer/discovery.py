"""The Bambu Studio and the OrcaSlicer installed on this computer.

Windows only, for all users, by what the installers register (HKLM ``Uninstall``, both views): the program's path
in ``DisplayIcon`` and its version in ``DisplayVersion`` – ``orca-slicer.exe`` names none in itself. What one user
registered for themselves (HKCU) is not read: BamDude's service has the system's rights and must not run a program
that a user can point it to. There is no setting with a path, for the same reason.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Literal

from backend.app.services.local_slicer.windows_acl import replaceable_by
from backend.app.services.slicer_routing import SlicerKind

EXECUTABLE: dict[SlicerKind, str] = {"bambu_studio": "bambu-studio.exe", "orcaslicer": "orca-slicer.exe"}
#: Older ones are not offered. OrcaSlicer: the slicing service's end-to-end tests pass with 2.4.0 and fail with 2.3.2.
#: Bambu Studio: 2.9.1 passes and is the oldest build for Windows its publisher still gives out; 1.x is left out
#: because its command line has no nozzle options (``filament_map``, ``nozzle_volume_type``).
MIN_VERSION: dict[SlicerKind, tuple[int, ...]] = {"bambu_studio": (2, 0), "orcaslicer": (2, 4)}

_UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
# The version goes into a folder's name and a download's address.
_VERSION = re.compile(r"\d+(?:\.\d+)+[0-9A-Za-z.+-]{0,30}")


@dataclass(frozen=True)
class Installed:
    path: Path
    version: str
    #: Differs once the program was replaced, whatever its version says.
    fingerprint: tuple


@dataclass(frozen=True)
class Missing:
    state: Literal["not_found", "unsafe_location", "too_old", "unsupported_here"]
    path: Path | None = None
    version: str | None = None
    #: For the log: who could replace the program.
    detail: str | None = None


@dataclass(frozen=True)
class Registered:
    """One entry of the list of installed programs."""

    icon: str
    version: str


def supported_here() -> bool:
    from backend.app.services.render_runtime import UnsupportedPlatform, platform_key

    try:
        return platform_key() == "win-x64"
    except UnsupportedPlatform:
        return False


def version_numbers(version: str) -> tuple[int, ...]:
    """``02.09.02.65`` → (2, 9, 2, 65); a suffix such as ``-beta`` is left out."""
    head = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(part) for part in head.group().split(".")) if head else ()


def _registered() -> Iterator[Registered]:
    import winreg

    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            programs = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _UNINSTALL, access=winreg.KEY_READ | view)
        except OSError:
            continue
        with programs:
            for index in range(winreg.QueryInfoKey(programs)[0]):
                try:
                    with winreg.OpenKey(
                        programs, winreg.EnumKey(programs, index), access=winreg.KEY_READ | view
                    ) as key:
                        icon, _ = winreg.QueryValueEx(key, "DisplayIcon")
                        version, _ = winreg.QueryValueEx(key, "DisplayVersion")
                except OSError:
                    continue
                if isinstance(icon, str) and isinstance(version, str):
                    yield Registered(icon, version.strip())


def _program(icon: str) -> PureWindowsPath:
    """The file an icon is taken from: ``"C:\\…\\orca-slicer.exe",0`` is quoted and numbered by some installers."""
    return PureWindowsPath(re.sub(r",\s*-?\d+$", "", icon.strip()).strip('"'))


def _facts(program: Path) -> Iterator[tuple[str, int, int]]:
    """Name, size and time of the program and of the libraries beside it: the slicer itself is one of them."""
    for entry in sorted(os.scandir(program.parent), key=lambda entry: entry.name):
        if entry.name.lower().endswith((".exe", ".dll")):
            facts = entry.stat()
            yield entry.name, facts.st_size, facts.st_mtime_ns


def find(kind: SlicerKind, registered: Iterable[Registered] | None = None) -> Installed | Missing:
    """The newest installed release of ``kind`` whose program is there. Reads the registry and the disk: off the loop."""
    if registered is None:
        if not supported_here():
            return Missing("unsupported_here")
        registered = _registered()
    found: list[tuple[tuple[int, ...], str, Path]] = []
    for entry in registered:
        program = _program(entry.icon)
        if program.name.lower() != EXECUTABLE[kind] or not re.fullmatch(r"[A-Za-z]:", program.drive):
            continue
        if not program.is_absolute() or ".." in program.parts or not _VERSION.fullmatch(entry.version):
            continue
        if not os.path.isfile(program):
            continue  # an uninstalled program left its entry
        found.append((version_numbers(entry.version), entry.version, Path(program)))
    if not found:
        return Missing("not_found")
    numbers, version, path = max(found, key=lambda candidate: candidate[0])
    if numbers < MIN_VERSION[kind]:
        return Missing("too_old", path, version)
    if who := replaceable_by(path):
        return Missing("unsafe_location", path, version, who)
    return Installed(path, version, (str(path), version, *_facts(path)))
