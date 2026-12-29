"""OrcaSlicer's own presets, for the version installed on this computer.

An installed OrcaSlicer has them only in its binary cache (``.opc``), which OrcaSlicer itself does not read across
builds. The readable ones are in its sources, so they are taken from the archive of that very version's tag –
where the sidecar's image takes them from too. Another version's presets are never put in their place.
"""

from __future__ import annotations

import contextlib
import http.client
import logging
import os
import secrets
import shutil
import tarfile
import threading
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

SOURCE = "https://codeload.github.com/OrcaSlicer/OrcaSlicer/tar.gz/refs/tags/v{version}"
#: The two trees the slicing service reads, with the index beside each.
FOLDERS = ("BBL", "OrcaFilamentLibrary")

READ_LIMIT = 400 * 1024 * 1024
UNPACKED_LIMIT = 4 * 1024 * 1024 * 1024
WRITTEN_LIMIT = 100 * 1024 * 1024
FILE_LIMIT = 8 * 1024 * 1024
FILES_LIMIT = 20_000
_SILENCE_SECONDS = 30

Reason = Literal["no_release", "offline", "invalid", "disk"]


class PresetsFailed(Exception):
    def __init__(self, reason: Reason, detail: str) -> None:
        super().__init__(detail)
        self.reason: Reason = reason


class Cancelled(Exception):
    """BamDude is stopping, or the slicer is not wanted any more."""


def _home(root: Path) -> Path:
    return root / "orca-presets"


def _complete(folder: Path) -> bool:
    return all((folder / name).is_dir() for name in FOLDERS)


def installed_presets(root: Path, version: str) -> Path | None:
    """The folder with this version's presets, when they were downloaded. It appears whole or not at all."""
    folder = _home(root) / version
    return folder if _complete(folder) else None


def keep_only(root: Path, version: str) -> None:
    """Remove what other versions and broken-off downloads left."""
    with contextlib.suppress(OSError):
        for entry in _home(root).iterdir():
            if entry.name != version:
                shutil.rmtree(entry, ignore_errors=True)


class _Download:
    """The response as tarfile reads it: counted, bounded and cancellable; its failures are the network's."""

    def __init__(self, response, progress: Callable[[int], None], cancelled: threading.Event) -> None:
        self._response = response
        self._progress = progress
        self._cancelled = cancelled
        self.done = 0

    def read(self, size: int = -1) -> bytes:
        if self._cancelled.is_set():
            raise Cancelled
        try:
            block = self._response.read(size)
        except Exception as exc:  # http.client's own errors and every OSError of the socket
            raise PresetsFailed("offline", f"the download broke off: {type(exc).__name__}") from exc
        if not block and getattr(self._response, "length", None):
            raise PresetsFailed("offline", "the download broke off")  # http.client says nothing about it
        self.done += len(block)
        if self.done > READ_LIMIT:
            raise PresetsFailed("invalid", "the archive is larger than any release")
        self._progress(self.done)
        return block


def _wanted(name: str) -> tuple[str, ...] | None:
    """``OrcaSlicer-2.5.4/resources/profiles/BBL/machine/x.json`` → ``("BBL", "machine", "x.json")``."""
    top, *parts = name.split("/")
    if parts[:2] != ["resources", "profiles"]:
        return None
    kept = tuple(parts[2:])
    inside = len(kept) > 1 and kept[0] in FOLDERS
    index = len(kept) == 1 and kept[0] in {f"{folder}.json" for folder in FOLDERS}
    if not (inside or index):
        return None
    if not top or any(not part or part in (".", "..") or "\\" in part or ":" in part for part in kept):
        raise PresetsFailed("invalid", "the archive names a file outside its own folder")
    return kept


def _unpack(download: _Download, staging: Path) -> None:
    files = written = passed = 0
    with tarfile.open(fileobj=download, mode="r|gz") as archive:
        for member in archive:
            passed += member.size
            if passed > UNPACKED_LIMIT:
                raise PresetsFailed("invalid", "the archive unpacks to more than any release")
            kept = _wanted(member.name.rstrip("/"))
            if kept is None or member.isdir():
                continue
            if not member.isreg():
                raise PresetsFailed("invalid", f"{'/'.join(kept)} is not a regular file")
            if not kept[-1].lower().endswith(".json"):
                continue  # pictures and bed models
            files += 1
            written += member.size
            if member.size > FILE_LIMIT or files > FILES_LIMIT or written > WRITTEN_LIMIT:
                raise PresetsFailed("invalid", "the presets are larger than any release's")
            content = archive.extractfile(member).read()
            target = staging.joinpath(*kept)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)


def download(
    root: Path,
    version: str,
    progress: Callable[[int], None],
    cancelled: threading.Event,
    *,
    source: str = SOURCE,
) -> Path:
    """Fetch the presets of ``version`` and return their folder. Blocks: run it in a thread.

    GitHub names no length for such an archive, so ``progress`` gets the bytes read so far and no total.
    """
    home = _home(root)
    staging = home / f".{secrets.token_hex(4)}"
    try:
        staging.mkdir(parents=True)
        request = urllib.request.Request(source.format(version=version), headers={"User-Agent": "BamDude"})
        try:
            response = urllib.request.urlopen(request, timeout=_SILENCE_SECONDS)  # noqa: S310  # nosec B310 — a fixed https address
        except urllib.error.HTTPError as exc:
            exc.close()
            reason: Reason = "no_release" if exc.code == 404 else "offline"
            raise PresetsFailed(reason, f"GitHub answered {exc.code}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise PresetsFailed("offline", f"GitHub did not answer: {type(exc).__name__}") from exc
        with response:
            _unpack(_Download(response, progress, cancelled), staging)
        if not _complete(staging):
            raise PresetsFailed("invalid", "the archive holds no presets for Bambu Lab printers")
        folder = home / version
        shutil.rmtree(folder, ignore_errors=True)
        os.replace(staging, folder)
        return folder
    except (tarfile.TarError, zlib.error, EOFError, UnicodeError) as exc:
        raise PresetsFailed("invalid", f"the archive cannot be read: {type(exc).__name__}") from exc
    except OSError as exc:
        raise PresetsFailed("disk", f"the presets could not be written: {exc.strerror or type(exc).__name__}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
