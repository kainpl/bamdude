"""The part-render runtime: the pinned official Node.js -- platform, provisioning, location (spec §6).

Stdlib only, importable before the app runs: Dockerfile, install.sh and the
Windows build call ``python -m backend.app.services.render_runtime provision``.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform as _platform
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / "data" / "render_runtime.json"
PRODUCT_DIR = "node"
# Node 26 official builds for five platforms; Node 22 -- the last line with an official linux-armv7l -- for 32-bit
# ARM (part-render-node-lines-spec D1, D2). The lines live in scripts/pin_render_runtime.py LINES.
PLATFORMS = ("linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "win-x64", "linux-armv7l")
_ARMHF = "arm-linux-gnueabihf"
_ARM32_MACHINES = frozenset({"armv7l", "armv8l"})
_ARM64_KERNELS = frozenset({"aarch64", "arm64", "armv8l"})
_HEADERS = {"User-Agent": "BamDude render-runtime provisioning"}


class ProvisionError(RuntimeError):
    pass


class UnsupportedPlatform(ProvisionError):
    """No official Node.js build for this machine: part thumbnails run their fallback methods (no_runtime)."""


def interpreter_triplet() -> str:
    """This interpreter's target triplet from SOABI (``cpython-313-arm-linux-gnueabihf``), '' when it names none."""
    parts = (sysconfig.get_config_var("SOABI") or "").split("-", 2)
    return parts[2] if len(parts) == 3 else ""


def interpreter_libc() -> str:
    """'glibc' when this interpreter links glibc, '' when that cannot be told (musl, Windows, macOS)."""
    return _platform.libc_ver()[0]


def _interpreter_bits() -> int:
    """This interpreter's pointer width -- the USERLAND's, which uname does not report."""
    return struct.calcsize("P") * 8


def platform_key(
    system: str | None = None,
    machine: str | None = None,
    *,
    bits: int | None = None,
    triplet: str | None = None,
    libc: str | None = None,
) -> str:
    system = (system or _platform.system()).lower()
    machine = (machine or _platform.machine()).lower()
    bits = bits or _interpreter_bits()
    if system == "linux" and (machine in _ARM32_MACHINES or (bits == 32 and machine in _ARM64_KERNELS)):
        # uname names the KERNEL: Raspberry Pi OS 32-bit boots a 64-bit kernel on a Pi 4 / Pi 5 (aarch64) while the
        # userland is armhf. The official armv7l Node is glibc hard-float, so the userland decides (spec D4).
        abi = interpreter_triplet() if triplet is None else triplet
        if abi != _ARMHF:
            raise UnsupportedPlatform(
                f"no official Node.js build for a 32-bit ARM userland that is not armhf ({abi or 'unknown ABI'})"
            )
        # CPython before bpo-43112 reports a gnueabihf SOABI on musl too (final review M4): the libc decides as well
        if (interpreter_libc() if libc is None else libc) != "glibc":
            raise UnsupportedPlatform("no official Node.js build for a 32-bit ARM userland without glibc")
        key = "linux-armv7l"
    else:
        arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
        key = (
            {"linux": f"linux-{arch}", "darwin": f"darwin-{arch}", "windows": f"win-{arch}"}.get(system)
            if arch
            else None
        )
        if system == "linux" and bits == 32:
            raise UnsupportedPlatform(f"no official Node.js build for a 32-bit linux userland ({machine} kernel)")
    # ONE exit for every recognised machine (consilium NL-R1): a platform whose line ended and left PLATFORMS is
    # unsupported here -- exit 3 and the clean-up of D9 -- never a key the manifest no longer pins (exit 1, old Node
    # left on disk). armv6l (Pi 1, Zero), riscv64 ...: the top-view fallback (spec §5.3, §6.1), never a third-party build
    if key not in PLATFORMS:
        raise UnsupportedPlatform(f"no official Node.js build for {system}/{machine}")
    return key


_PLATFORM_ENTRY = re.compile(r"\.?((?:linux|darwin|win)-[a-z0-9]+)(?:\..*)?")


def prune_retired_platforms(runtime_root: Path) -> list[str]:
    """Spec D9: a platform that left PLATFORMS (its line ended, D3) leaves nothing executable behind -- its tree and
    its ``.<key>.*`` leftovers go. A pinned platform is never touched, this machine's or not: a checkout mounted
    into a container holds the HOST's Node. Names that are no platform key are not ours to judge."""
    product = runtime_root / PRODUCT_DIR
    if not product.is_dir():
        return []
    removed = []
    for entry in sorted(product.iterdir(), key=lambda p: p.name):
        match = _PLATFORM_ENTRY.fullmatch(entry.name)
        if match is None or match.group(1) in PLATFORMS:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
        removed.append(entry.name)
    return removed


def _prune(runtime_root: Path) -> None:
    """prune_retired_platforms, never fatal (final review M3): a leftover the service user cannot remove is
    reported, and the install -- or the exit code -- it would have answered stays what it is."""
    try:
        prune_retired_platforms(runtime_root)
    except OSError as exc:
        print(f"render-runtime: a retired runtime could not be removed: {exc}", file=sys.stderr)


def artifacts_from_shasums(text: str, version: str, platforms: Iterable[str]) -> dict[str, tuple[str, str]]:
    """The official archive of each of ``platforms`` (one line's) in a release's SHASUMS256.txt: platform ->
    (file name, sha256).

    A platform the release does not publish is an error naming every such platform at once (consilium N1);
    no other build is ever substituted.
    """
    sums = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 2:
            sums[fields[1]] = fields[0]
    found: dict[str, tuple[str, str]] = {}
    missing = []
    for key in platforms:
        name = f"node-{version}-{key}.{'zip' if key == 'win-x64' else 'tar.xz'}"
        if name in sums:
            found[key] = (name, sums[name])
        else:
            missing.append(key)
    if missing:
        raise ProvisionError(f"Node.js {version} publishes no official archive for {', '.join(missing)}")
    return found


def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def pinned_version(manifest: dict, key: str) -> str:
    """The version ``key`` is pinned to: its LINE's (part-render-node-lines-spec D1), written once per line."""
    entry = manifest["platforms"].get(key)
    if entry is None:
        raise ProvisionError(f"the manifest pins no build for {key}")
    try:
        return manifest["lines"][entry["line"]]["version"]
    except (KeyError, TypeError) as exc:
        # final review M10: a manifest of the old one-version shape is a message, not a traceback
        raise ProvisionError(f"the manifest names no pinned line for {key}: re-pin it") from exc


def download(url: str, dest: Path, limit: int | None = None) -> None:
    """Fetch ``url`` into ``dest``; past ``limit`` bytes (the pinned size) it stops instead of filling the disk."""
    size = 0
    with (
        urllib.request.urlopen(urllib.request.Request(url, headers=_HEADERS), timeout=60) as resp,
        dest.open("wb") as out,
    ):
        while block := resp.read(1024 * 1024):
            size += len(block)
            if limit is not None and size > limit:
                raise ProvisionError(f"{url}: larger than the pinned {limit} bytes")
            out.write(block)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _inside(root: Path, name: str) -> Path:
    """The archive entry ``name`` with its top directory stripped, refused if it would leave ``root``."""
    parts = Path(name).parts[1:]
    target = (root / Path(*parts)).resolve() if parts else root
    if target != root and root not in target.parents:
        raise ProvisionError(f"unsafe archive entry: {name}")
    return target


# What is installed of the official archive (owner, 2026-10-07): the executable and its licence. npm, npx,
# corepack, headers and docs are not needed by the renderer and do not belong beside a service.
_INSTALLED = frozenset({"bin/node", "node.exe", "LICENSE"})


def _extract(archive: Path, dest: Path) -> None:
    """Unpack the executable and the licence of the official archive (``node-vX-<platform>/...``),
    top directory stripped. Every entry is checked first: an archive with one unsafe entry is refused whole."""
    root = dest.resolve()
    try:
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                infos = [(i, _inside(root, i.filename)) for i in zf.infolist()]
                for info, target in infos:
                    if target == root or info.is_dir() or target.relative_to(root).as_posix() not in _INSTALLED:
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, target.open("wb") as out:
                        shutil.copyfileobj(src, out, 1024 * 1024)
            return
        with tarfile.open(archive, "r:*") as tf:
            members = []
            for m in tf.getmembers():
                target = _inside(root, m.name)
                if target == root or not m.isfile() or target.relative_to(root).as_posix() not in _INSTALLED:
                    continue
                m.name = target.relative_to(root).as_posix()
                members.append(m)
            tf.extractall(root, members=members, filter="data")
    except (tarfile.TarError, zipfile.BadZipFile) as exc:
        raise ProvisionError(f"broken archive: {exc}") from exc


def _executable(target: Path, key: str) -> Path:
    return target / "node.exe" if key == "win-x64" else target / "bin" / "node"


# What the loader says of a library the machine does not have, and what distributions call the package. Node 26 needs
# libatomic beside glibc and libstdc++; Node 24 did not, and Fedora and openSUSE do not install it on their own.
_MISSING_LIBRARY = re.compile(r"error while loading shared libraries: ([^\s:]+): cannot open shared object file")
_LIBRARY_PACKAGE = {"libatomic.so.1": "libatomic on Fedora and RHEL, libatomic1 on Debian, Ubuntu and openSUSE"}
_START_SECONDS = 30.0


def _missing_library(executable: Path) -> str | None:
    """The system library this Node needs and the machine does not have. None when it starts, and when it does not
    for any other reason: that one is the runtime's own to report (runtime_failed)."""
    try:
        done = subprocess.run(
            [str(executable), "--version"],
            env={},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_START_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = _MISSING_LIBRARY.search(done.stderr.decode("utf-8", "replace")) if done.returncode else None
    return match.group(1) if match else None


_LOCK_POLL = 0.25  # seconds between two tries at a platform's lock held by another provision

if sys.platform == "win32":
    import msvcrt

    def _try_lock(handle) -> bool:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError:  # EACCES: another process holds the byte
            return False
        return True

    def _unlock(handle) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(handle) -> bool:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(handle) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _open_lock(product: Path, key: str):
    """The platform's lock file, opened for locking -- created when it is not there. The file stays: removing it would
    race a provision that has just opened it."""
    product.mkdir(parents=True, exist_ok=True)
    return (product / f".{key}.lock").open("a+b")


@contextlib.contextmanager
def _holding(handle, key: str):
    """The platform's provisioning lock, held on an open lock file (startup-provisioning spec P8). The OS releases it
    when its holder ends, however it ends -- on Windows a moment after the process is gone, hence the polling -- so a
    held lock is a live provision of ``key``."""
    with handle:
        waited = False
        while not _try_lock(handle):
            if not waited:
                print(f"render-runtime: another provisioning of {key} is running; waiting for it", file=sys.stderr)
                sys.stderr.flush()
                waited = True
            time.sleep(_LOCK_POLL)
        try:
            yield
        finally:
            _unlock(handle)


def _reclaim(product: Path, key: str) -> tuple[list[str], list[str]]:
    """Under the platform's lock: what dead provisions of ``key`` left -- downloads and staging of any version
    (startup-provisioning spec P8, consilium SP-R1). Never another platform's entries, the backup ``.<key>.old``
    (kept until a runtime is back in place) or the lock. Answers what is gone and what the OS kept (a file still
    held): only an entry that no longer exists is called removed (consilium r2 SP2-M1)."""
    dead = re.compile(rf"\.{re.escape(key)}\.(?:download\..+|.+\.part)")
    removed, held = [], []
    for entry in sorted(product.iterdir(), key=lambda p: p.name):
        if dead.fullmatch(entry.name) is None:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)  # a file still held stays for the next run
        else:
            with contextlib.suppress(OSError):
                entry.unlink()
        (held if os.path.lexists(entry) else removed).append(entry.name)
    return removed, held


def _names(entries: list[str], shown: int = 5) -> str:
    """Names, never paths, and a bounded list of them."""
    more = len(entries) - shown
    return ", ".join(entries[:shown]) + (f" and {more} more" if more > 0 else "")


def _rename(src: Path, dst: Path, *, attempts: int = 20, delay: float = 0.5) -> None:
    """Rename, waiting out a short hold: on Windows a just-unpacked tree is held for a moment
    (an antivirus scanning the new node.exe) and refuses the rename; a hold that outlasts the
    retries is an error."""
    for attempt in range(attempts):
        try:
            src.rename(dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def provision(
    runtime_root: Path,
    *,
    manifest: dict | None = None,
    platform: str | None = None,
    fetch: Callable[[str, Path, int | None], None] | None = None,
) -> Path:
    fetch = fetch or download  # looked up at call time: the CLI and its tests reach the module's download
    manifest = manifest or load_manifest()
    key = platform or platform_key()
    entry = manifest["platforms"].get(key)
    if entry is None:
        raise ProvisionError(f"the manifest pins no build for {key}")
    version = pinned_version(manifest, key)
    product = runtime_root / PRODUCT_DIR
    try:
        handle = _open_lock(product, key)
    except OSError:
        if not _in_place(product / key, key, version):
            raise
        # the pin is in place and this user may not write the lock (a runtime directory left root-owned by a sudo
        # run): the install's Node is fine, so this provision is too -- only the reclaim waits for a run that can lock
        # (final review M3; consilium r5 SP-I-M1: a pin in place is no reason to skip the reclaim otherwise)
        _prune(runtime_root)
        return product / key
    with _holding(handle, key):
        removed, held = _reclaim(product, key)
        if removed:
            print(f"render-runtime: removed what an interrupted provisioning left: {_names(removed)}", file=sys.stderr)
        if held:
            print(
                f"render-runtime: what an interrupted provisioning left could not be removed (a file still held, or "
                f"no permission): {_names(held)}",
                file=sys.stderr,
            )
        return _install(runtime_root, key, entry, version, fetch)


def _in_place(target: Path, key: str, version: str) -> bool:
    """The pinned version installed. The marker alone is not an install: a quarantined or deleted executable must be
    put back by the next run, not reported as already there."""
    marker = target / "VERSION"
    return (
        marker.is_file()
        and marker.read_text(encoding="utf-8").strip() == version
        and _executable(target, key).is_file()
    )


def _install(runtime_root: Path, key: str, entry: dict, version: str, fetch) -> Path:
    """The provision itself, under the platform's lock."""
    target = runtime_root / PRODUCT_DIR / key
    if _in_place(target, key, version):  # put in place by the provision this one waited for
        _prune(runtime_root)
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.parent / f".{key}.{version}.part"  # a dead run's is gone already (_reclaim) ...
    if os.path.lexists(staged):
        # ... unless the OS still holds it: refused before the download, in words (consilium r2 SP2-M1)
        raise ProvisionError(
            f"{key}: {staged.name}, left by an interrupted provisioning, could not be removed (a file still held, or "
            "no permission); a later run tries again"
        )
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=f".{key}.download.") as tmp:
        # Named after the URL so _extract sees the archive's suffix.
        archive = Path(tmp) / Path(entry["url"]).name
        fetch(entry["url"], archive, entry["bytes"])
        if archive.stat().st_size != entry["bytes"] or _sha256(archive) != entry["sha256"]:
            raise ProvisionError(f"{key}: sha256 or size does not match the manifest")
        staged.mkdir()
        try:
            _extract(archive, staged)
            (staged / "VERSION").write_text(version + "\n", encoding="utf-8")
            # asked before the swap: the in-app update has no root to install a library with, and must not trade a
            # Node that works for one this machine cannot start
            library = _missing_library(_executable(staged, key)) if key.startswith("linux-") else None
            if library is not None:
                package = f" ({_LIBRARY_PACKAGE[library]})" if library in _LIBRARY_PACKAGE else ""
                kept = ". The previous Node.js is kept" if target.exists() else ""
                raise ProvisionError(
                    f"{key}: Node.js {version} needs the system library {library}{package}; install it and provision "
                    f"again{kept}"
                )
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            raise
    old = target.parent / f".{key}.old"
    if target.exists():
        shutil.rmtree(old, ignore_errors=True)  # a stale backup of a swap that completed
        had_previous = True
        _rename(target, old)
    else:
        # No runtime in place: a backup left by an earlier failed restore is the only runtime there is,
        # and it stays until a runtime is back in place (Codex review 2026-10-07).
        had_previous = old.exists()
    try:
        _rename(staged, target)
    except OSError as exc:
        # The new tree is refused for good: put the previous runtime back where locate_in looks, never leave
        # the install with no Node at all; a failed restore keeps the backup and says where it is.
        if had_previous:
            try:
                _rename(old, target)
            except OSError as restore_exc:
                raise ProvisionError(
                    f"{key}: the new runtime could not be put in place ({exc}) and the previous one could not be "
                    f"restored ({restore_exc}); it is kept at {old}"
                ) from exc
        shutil.rmtree(staged, ignore_errors=True)
        kept = "; the previous one is kept" if had_previous else ""
        raise ProvisionError(f"{key}: the new runtime could not be put in place ({exc}){kept}") from exc
    shutil.rmtree(old, ignore_errors=True)
    _prune(runtime_root)
    return target


@dataclass(frozen=True)
class NodeInstall:
    executable: Path
    version: str
    platform: str


def locate(app_dir: Path) -> NodeInstall | None:
    """The provisioned Node under <app_dir>/runtime -- the only place looked at (spec §6.2)."""
    return locate_in(app_dir / "runtime")


def locate_in(runtime_root: Path, platform: str | None = None) -> NodeInstall | None:
    """The Node provisioned into this runtime directory.

    Three answers, never folded into one (consilium R5.3):
      NodeInstall          -- installed;
      None                 -- a supported platform with nothing installed: runtime_missing;
      UnsupportedPlatform  -- raised, never caught here: no official Node build exists for
                              this machine, part thumbnails run their fallback methods (no_runtime).
    """
    key = platform_key() if platform is None else platform
    if key not in PLATFORMS:
        raise UnsupportedPlatform(f"no official Node.js build for {key}")
    target = runtime_root / PRODUCT_DIR / key
    marker = target / "VERSION"
    executable = _executable(target, key)
    if not marker.is_file() or not executable.is_file():
        return None
    return NodeInstall(executable=executable, version=marker.read_text(encoding="utf-8").strip(), platform=key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="render_runtime")
    sub = parser.add_subparsers(dest="command", required=True)
    prov = sub.add_parser("provision", help="install the pinned official Node.js")
    prov.add_argument("--runtime", type=Path, required=True)
    prov.add_argument("--platform", default=None)
    # The Docker build provisions from a copy of this module and the manifest
    # alone, before the rest of backend/ is copied, so the layer is cached.
    prov.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args(argv)
    try:
        target = provision(args.runtime, manifest=load_manifest(args.manifest), platform=args.platform)
    except UnsupportedPlatform as exc:
        _prune(args.runtime)  # spec D9: a line that ended leaves no runtime behind
        print(f"render-runtime: {exc}: part thumbnails use the top-view fallback", file=sys.stderr)
        return 3
    except (ProvisionError, OSError) as exc:
        # A blocked host, a full disk or a tree still held after the retries: a message, not a traceback.
        print(f"render-runtime: {exc}", file=sys.stderr)
        return 1
    print(f"render-runtime: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
