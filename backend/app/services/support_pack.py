"""The support pack: one ZIP, built on disk, for the manual download and the relay upload alike.

It holds the sanitized support info, each printer's redacted push status, and
the sanitized log of the last 24 hours (``services/log_window.py``) — never a
fixed-size tail. A manual download may add the RAW MQTT recordings an operator
asked for by printer; an upload to the relay never does, whatever it is
handed, because those carry serials and LAN addresses.

The ZIP is written in its own directory under ``<data>/support-packs/``,
marked with :data:`PACK_MARKER`, and nothing else ever lands there: whoever
took the pack removes the directory (:func:`discard`), a failed build removes
its own, and :func:`sweep_stale` clears what a crash left at the next start —
only marked directories, never anything an operator put there.

Too large a ZIP is rebuilt from half the log, at most three times, and then
refused (:class:`PackTooLarge`): the newest entries are what stays.

One pack is built at a time (:class:`PackBusy` otherwise), on its own worker
thread — never the log viewer's slot, which a whole day of DEBUG log would hold
for minutes.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import shutil
import threading
import time
import uuid
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from backend.app.core.config import settings
from backend.app.services.log_reader import _file_context
from backend.app.services.log_window import LogWindow, write_log_window

logger = logging.getLogger(__name__)

PACK_MARKER = ".bamdude-support-pack"
PACK_NAME = "support-pack.zip"
DEFAULT_MAX_ZIP_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_RAW_BYTES = 200 * 1024 * 1024
#: Rebuilds from half the log before a too-large pack is refused.
ZIP_CAP_RETRIES = 3
#: A whole day of DEBUG log is sanitized entry by entry: minutes on a slow host, not seconds.
BUILD_TIMEOUT = 30 * 60.0


class PackTooLarge(Exception):
    """The ZIP stays over its cap even after the log was halved three times."""


class PackBusy(Exception):
    """Another pack is being built right now."""


@dataclass
class SupportPack:
    path: Path
    directory: Path
    size: int
    sha256: str
    log_window: LogWindow


def packs_dir() -> Path:
    """Read at call time: the data directory moves in tests and after a restore."""
    return settings.base_dir / "support-packs"


def discard(pack: SupportPack) -> None:
    shutil.rmtree(pack.directory, ignore_errors=True)


def sweep_stale() -> int:
    """Remove every marked pack directory (left by a crash); touch nothing unmarked."""
    root = packs_dir()
    if not root.is_dir():
        return 0
    removed = 0
    for entry in root.iterdir():
        if entry.is_dir() and not entry.is_symlink() and (entry / PACK_MARKER).is_file():
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed


@dataclass(frozen=True)
class _Contents:
    """Everything but the log, gathered on the event loop before the file phase starts."""

    info: dict
    push_status: tuple[tuple[str, str], ...]
    mqtt: tuple[tuple[Path, str], ...]
    sensitive_strings: dict[str, str]


def _window_json(window: LogWindow) -> dict:
    return {
        "start": window.start.isoformat() if window.start else None,
        "end": window.end.isoformat() if window.end else None,
        "truncated": window.truncated,
        "reason": window.reason,
        "raw_bytes": window.raw_bytes,
    }


def _write_zip(
    directory: Path, contents: _Contents, now: datetime, max_raw_bytes: int, zip_capped: bool
) -> tuple[Path, LogWindow]:
    # The log goes through a file first: the sanitizer needs a seekable target,
    # and a ZIP member being written is not one.
    log_path = directory / "bamdude.log"
    with log_path.open("wb") as log_file:
        window = write_log_window(
            settings.log_dir, log_file, contents.sensitive_strings, now=now, max_raw_bytes=max_raw_bytes
        )
    if zip_capped:
        window = dataclasses.replace(window, truncated=True, reason="zip_cap")
    zip_path = directory / PACK_NAME
    info = {**contents.info, "log_window": _window_json(window)}
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("support-info.json", json.dumps(info, indent=2, default=str))
        for arcname, text in contents.push_status:
            zf.writestr(arcname, text)
        for path, arcname in contents.mqtt:
            if path.exists():
                zf.write(path, arcname)
        zf.write(log_path, "bamdude.log")
    log_path.unlink()
    return zip_path, window


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _build_on_disk(contents: _Contents, max_zip_bytes: int | None, max_raw_bytes: int) -> SupportPack:
    directory = packs_dir() / uuid.uuid4().hex
    directory.mkdir(parents=True)
    try:
        (directory / PACK_MARKER).write_text("")
        now = datetime.now()  # local, like the log's own header times
        raw_cap = max_raw_bytes
        for attempt in range(ZIP_CAP_RETRIES + 1):
            zip_path, window = _write_zip(directory, contents, now, raw_cap, zip_capped=attempt > 0)
            size = zip_path.stat().st_size
            if max_zip_bytes is None or size <= max_zip_bytes:
                return SupportPack(zip_path, directory, size, _sha256(zip_path), window)
            zip_path.unlink()
            raw_cap = window.raw_bytes // 2
        raise PackTooLarge(f"Support pack stays over {max_zip_bytes} bytes with an eighth of the log")
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise


_build_slot = threading.Lock()


async def _run_build(contents: _Contents, max_zip_bytes: int | None, max_raw_bytes: int) -> SupportPack:
    """Build on a worker thread; a caller that gives up never leaves the pack behind.

    The thread cannot be killed: it checks the cancellation flag between log
    entries (``log_reader._file_checkpoint``) and removes its directory when it
    stops; a pack finished after its caller left is discarded by whoever sees it.
    """
    if not _build_slot.acquire(blocking=False):
        raise PackBusy("A support pack is already being built")
    cancelled = threading.Event()

    def work() -> SupportPack:
        _file_context.cancelled = cancelled
        _file_context.deadline = time.monotonic() + BUILD_TIMEOUT
        try:
            pack = _build_on_disk(contents, max_zip_bytes, max_raw_bytes)
            if cancelled.is_set():
                discard(pack)
                raise asyncio.CancelledError
            return pack
        finally:
            _file_context.cancelled = None
            _file_context.deadline = None
            _build_slot.release()

    future = asyncio.get_running_loop().run_in_executor(None, work)

    def orphaned(done: asyncio.Future) -> None:
        if cancelled.is_set() and not done.cancelled() and done.exception() is None:
            discard(done.result())

    future.add_done_callback(orphaned)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        cancelled.set()
        if future.done() and not future.cancelled() and future.exception() is None:
            discard(future.result())
        raise


async def build_support_pack(
    *,
    purpose: Literal["download", "upload"],
    print_state_allowed: bool,
    print_state_scope: frozenset | None,
    mqtt_printer_ids: Sequence[int] = (),
    max_zip_bytes: int | None = DEFAULT_MAX_ZIP_BYTES,
    max_raw_bytes: int = DEFAULT_MAX_RAW_BYTES,
) -> SupportPack:
    """Gather the support info (short DB phase, network probes), then write the ZIP on a worker thread."""
    # The support info and its sanitizing helpers live with the support routes.
    from backend.app.api.routes import support as routes  # noqa: PLC0415
    from backend.app.services import bug_report  # noqa: PLC0415
    from backend.app.services.diagnostic_snapshot import _sanitize_recursive  # noqa: PLC0415
    from backend.app.services.mqtt_recorder import mqtt_recorder  # noqa: PLC0415

    async with routes.async_session() as db:
        sensitive_strings = dict(await routes.collect_diagnostic_sensitive_strings(db))
        survey = await bug_report.load_survey(db)

    support_info, roster = await routes._build_support_info(
        print_state_scope=print_state_scope, include_print_state=print_state_allowed
    )
    # The operator's own answers beside what the install detected; sanitized with everything else below.
    support_info.setdefault("environment", {})["reported_by_operator"] = (
        survey.model_dump(exclude_none=True) if survey else None
    )
    sanitized_info = _sanitize_recursive(support_info, sensitive_strings)
    for section, fields in (("printers", ("model",)), ("virtual_printers", ("model", "model_name"))):
        for source, sanitized in zip(support_info.get(section, []), sanitized_info.get(section, []), strict=True):
            for field in fields:
                routes._restore_bundle_model(source, sanitized, field, sensitive_strings)

    # Per-printer cached push status, under the roster's index (support-info.json's ordering): a
    # ground-truth sample of each model's firmware shapes, redacted structurally and then by value.
    push_status = []
    for printer in roster.printers:
        index = roster.index_of[printer.id]
        state = roster.states.get(printer.id)
        if state is None or not getattr(state, "raw_data", None):
            continue
        snapshot = {
            "index": index,
            "model": printer.model or "Unknown",
            "firmware_version": getattr(state, "firmware_version", None),
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "raw_data": routes._redact_raw_push_status(state.raw_data),
        }
        sanitized_snapshot = _sanitize_recursive(snapshot, sensitive_strings)
        routes._restore_bundle_model(snapshot, sanitized_snapshot, "model", sensitive_strings)
        push_status.append((f"push-status/printer-{index}.json", json.dumps(sanitized_snapshot, indent=2, default=str)))

    # ⚠️ RAW recordings: only in a manual download, only for printers asked for by id. An upload to
    # the relay never carries one, whatever it is handed.
    mqtt = []
    if purpose == "download":
        for printer_id in mqtt_printer_ids:
            recording = mqtt_recorder.file_for(printer_id)
            if recording and recording.exists():
                index = roster.index_of.get(printer_id)
                arcname = f"mqtt/printer-{index}/{recording.name}" if index else f"mqtt/{recording.name}"
                mqtt.append((recording, arcname))

    contents = _Contents(
        info=sanitized_info,
        push_status=tuple(push_status),
        mqtt=tuple(mqtt),
        sensitive_strings=sensitive_strings,
    )
    pack = await _run_build(contents, max_zip_bytes, max_raw_bytes)
    logger.info(
        "Built support pack (%s): %d bytes, log %s",
        purpose,
        pack.size,
        _window_json(pack.log_window),
    )
    return pack
