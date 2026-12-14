"""Capture a queued job's source into the managed spool — spec §5 and §6.

Spec: ``60-specs/queue-source-spool-spec.md``. This module is the two halves of
§5's seven-step sequence that nothing else may own:

* **the worker** (steps 2–4) — a daemon thread that opens the *original* file,
  streams it in 1 MiB chunks into ``queue-sources/staging/<token>.part`` hashing as
  it goes, fsyncs it, checks the source did not change under it and validates the
  container. It has no DB session, no printer API and no way to publish
  anything: a late worker must not be able to create work (S6).
* **the supervisor** (steps 5–7) — the coroutine the caller awaits. It owns the
  deadlines, cancellation and the storage epoch, and at publication time it holds
  the one storage-mutation guard while it renames the staged file into
  ``objects/<aa>/<sha256>.<ext>``, writes the row and runs the caller's ``attach``
  in a single transaction. **The commit never precedes the file being in place.**

Between the two the caller holds a :class:`CaptureReceipt`: it owns the staged
bytes (so nothing else may unlink them — S6) and carries the right to publish
them exactly once. That gap is where §5 step 4 lives: build requirements and
policy from the *staged* bytes, and on a refusal call
:meth:`CaptureReceipt.discard` instead of :func:`publish`.

⚠️ **Why not ``services/source_io.py``.** That module is deliberately read-only
("never submit writes, DB work or printer commands here") and its four slots are
sized for 5-second metadata probes; a multi-MB copy through it would starve every
readiness check in the app. What is copied from it is the *shape*: a hard cap, a
daemon thread (an OS call cannot be cancelled, and a daemon is not joined at
shutdown — §6 forbids an interpreter that hangs waiting for a dead SMB read), and
a timed-out slot that stays held until the syscall really returns.

⚠️ **One process owns one spool** (§2's deployment contract). The guard here is an
``asyncio.Lock``, not an inter-process lock, and nothing in this module pretends
otherwise.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import secrets
import shutil
import stat as stat_module
import threading
import time
import zipfile
import zlib
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.core.config import settings
from backend.app.core.db_portable import _file_work
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.queue_source import (
    FORMAT_3MF,
    QUEUE_SOURCE_FORMATS,
    STATE_BROKEN,
    STATE_DELETING,
    STATE_READY,
    QueueSource,
)
from backend.app.services.backup_files import _signature as _stat_signature, digest
from backend.app.services.library_file_preparation import EXTRACTION_KEY, EXTRACTION_VERSION
from backend.app.services.queue_source_descriptor import QueueSourceDescriptor, source_snapshot
from backend.app.services.swap_compatibility import UNKNOWN_SOURCE, SourceFact, confirm as confirm_swap_fact
from backend.app.utils.safe_path import PathTraversalError, assert_under, safe_join_under

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Limits — spec §6. ONE block, and every value is patchable from a test.
# --------------------------------------------------------------------------- #

#: Concurrent capture workers per process. There is deliberately **no waiting
#: queue**: a third caller is refused (``503 source_copy_busy``) and a background
#: tick simply asks again, because an unbounded backlog of copies over a slow
#: share is how one dead mount becomes an unresponsive app.
CAPTURE_WORKERS = 2

#: How many of those slots background legacy hydration (§8) may hold at once.
#: Hydration must never be able to starve an operator who is adding a file now.
HYDRATION_WORKERS = 1

#: Read/write granularity. Also the unit at which the worker re-checks
#: cancellation and reports progress.
CHUNK_SIZE = 1024 * 1024

#: No bytes for this long ⇒ the supervisor gives up (``504``). It bounds a
#: *stalled* transfer, never a slow one: the window restarts with every chunk.
NO_PROGRESS_SECONDS = 60.0

#: Total wall-clock ceiling for one capture, however well it is progressing.
CAPTURE_CEILING_SECONDS = 30 * 60.0

#: Free space that must remain **after** the expected capture, counting what the
#: other live workers have reserved and not yet written (§6).
FREE_SPACE_RESERVE_BYTES = 256 * 1024 * 1024

#: How often the supervisor re-reads the clock while waiting for its worker.
#: Not a spec number — an implementation detail of watching the two deadlines
#: above without a callback from the thread, and small enough in tests that a
#: simulated 30 minutes costs milliseconds.
PROGRESS_POLL_SECONDS = 0.5

#: The garbage collector's two numbers (§6), in this block because the spec asks
#: for one home for all of them. Read by :func:`collect` at the bottom of this
#: module — declaring them again beside the collector would be a second answer to
#: the same question, which is the whole reason they were parked here first.
GC_MIN_INTERVAL_SECONDS = 15 * 60.0
ORPHAN_GRACE_SECONDS = 60 * 60.0

#: Every capture thread is named with this prefix so a leaked one is visible.
THREAD_NAME_PREFIX = "queue-source-capture"

SPOOL_DIRNAME = "queue-sources"
LEGACY_SPOOL_DIRNAME = "queue-spool"
OBJECTS_DIRNAME = "objects"
STAGING_DIRNAME = "staging"
_HEX = frozenset("0123456789abcdef")

#: What makes a job an owner of a blob — §9's owner table, as columns.
#:
#: **Written once on purpose.** :func:`_owned_ids` reads it to decide what the
#: collector may release, and ``services/queue_source_release.py`` reads the same
#: two tables to tell a delete pre-flight which jobs survive their original. A
#: second list of "who owns a snapshot" is how those two answers start to
#: disagree, and the disagreement shows up as a file unlinked under a running
#: print. Status is deliberately not part of it — see :func:`_owned_ids`.
OWNER_COLUMNS = (PrintQueueItem.queue_source_id, AutoQueueItem.queue_source_id)


# --------------------------------------------------------------------------- #
# Errors — the taxonomy the API maps (§6). The HTTP status lives with the class
# so no route can invent a different one for the same failure.
# --------------------------------------------------------------------------- #


class QueueSourceError(Exception):
    """Base class. ``reason`` is the machine code, ``http_status`` the answer."""

    reason = "source_copy_failed"
    http_status = 500

    def __init__(self, detail: str | None = None) -> None:
        self.detail = detail
        # The reason always leads, so a caller (and a test) can match on it even
        # when a human-readable detail is attached.
        super().__init__(self.reason if detail is None else f"{self.reason}: {detail}")


class QueueSourceBusy(QueueSourceError):
    """No capacity, or another owner is mid-operation. Busy is never evidence
    that a file is broken — the caller retries later (§6)."""

    reason = "source_copy_busy"
    http_status = 503


class StorageReplaced(QueueSourceBusy):
    """A restore swapped the spool under an unpublished receipt (§11).

    A ``QueueSourceBusy`` on purpose: the answer is "ask again", and the API must
    not need a second mapping for it.
    """

    reason = "source_spool_replaced"
    http_status = 503


class SourceUnreadable(QueueSourceError):
    reason = "source_unreadable"
    http_status = 422


class SourceChanged(QueueSourceError):
    """The original changed while it was being read, or the read was short."""

    reason = "source_changed"
    http_status = 422


class SourceInvalid(QueueSourceError):
    """The bytes are not the container they claim to be (truncated 3MF, bad CRC)."""

    reason = "source_invalid"
    http_status = 422


class CaptureTimeout(QueueSourceError):
    reason = "source_copy_timeout"
    http_status = 504


class NoSpace(QueueSourceError):
    reason = "source_spool_no_space"
    http_status = 507


class WriteFailed(QueueSourceError):
    reason = "source_spool_write_failed"
    http_status = 507


class _Abandoned(Exception):
    """Internal: the supervisor stopped waiting, so this worker's bytes are void."""


# --------------------------------------------------------------------------- #
# The spool's layout. Derived from ``settings.data_dir`` at CALL time — a root
# captured at import time would ignore a restore and every test's isolation.
# --------------------------------------------------------------------------- #


def spool_root() -> Path:
    return Path(settings.data_dir) / SPOOL_DIRNAME  # SEC-PATH-OK: module constant, never input


def legacy_spool_root() -> Path:
    """The one pre-release directory name, retained only for an upgrade move."""
    return Path(settings.data_dir) / LEGACY_SPOOL_DIRNAME  # SEC-PATH-OK: module constant, never input


def objects_root() -> Path:
    return spool_root() / OBJECTS_DIRNAME


def staging_root() -> Path:
    return spool_root() / STAGING_DIRNAME


def object_relative_path(sha256: str, fmt: str) -> str:
    """The DB's ``relative_path``: POSIX, relative to ``settings.base_dir``.

    Written out rather than derived with ``relative_to`` so the stored string is
    identical on both platforms — this tree travels through portable backup and
    a Windows-flavoured path would not resolve after a restore onto Linux.
    """
    _check_hash(sha256)
    _check_format(fmt)
    return f"{SPOOL_DIRNAME}/{OBJECTS_DIRNAME}/{sha256[:2]}/{sha256}.{fmt}"


def object_path(sha256: str, fmt: str) -> Path:
    """Absolute path of the object for these bytes, containment-checked."""
    _check_hash(sha256)
    _check_format(fmt)
    return safe_join_under(objects_root(), sha256[:2], f"{sha256}.{fmt}", http=False)


def _relocate_legacy_spool(old_root: Path, new_root: Path) -> bool:
    """Atomically rename the old root; two roots are an unsafe manual state."""
    if not old_root.exists():
        return False
    if new_root.exists():
        raise RuntimeError(f"Both queue-source directories exist: {old_root} and {new_root}")
    old_root.replace(new_root)
    return True


async def migrate_legacy_spool(*, session_factory: async_sessionmaker | None = None) -> bool:
    """Rename the pre-release directory and repoint its persisted source rows.

    The move deliberately precedes the database update. A killed process finds
    ``queue-sources`` at the next start and completes the idempotent row update.
    If both roots exist, leave them intact instead of guessing which queued bytes
    should win.
    """
    legacy_prefix = f"{LEGACY_SPOOL_DIRNAME}/{OBJECTS_DIRNAME}/"
    async with storage_mutation():
        old_root = legacy_spool_root()
        new_root = spool_root()
        try:
            moved = await _file_work(_relocate_legacy_spool, old_root, new_root)
        except RuntimeError as exc:
            logger.error("Queue-source directory migration skipped: %s", exc)
            return False
        if not new_root.exists():
            return False

        factory = session_factory or database.async_session
        async with factory() as session:
            rows = list(
                await session.scalars(select(QueueSource).where(QueueSource.relative_path.startswith(legacy_prefix)))
            )
            for row in rows:
                row.relative_path = object_relative_path(row.sha256, row.format)
            if rows:
                await session.commit()

    if moved or rows:
        logger.info(
            "Queue-source directory migrated from %s to %s (%d row(s))",
            LEGACY_SPOOL_DIRNAME,
            SPOOL_DIRNAME,
            len(rows),
        )
    return moved or bool(rows)


def _check_hash(sha256: str) -> None:
    if len(sha256) != 64 or not set(sha256) <= _HEX:
        raise ValueError("a queue source is addressed by a lowercase hex SHA-256")


def _check_format(fmt: str) -> None:
    if fmt not in QUEUE_SOURCE_FORMATS:
        raise ValueError(f"unsupported queue source format {fmt!r}")


# --------------------------------------------------------------------------- #
# Process state: live workers, pins, the storage epoch.
# --------------------------------------------------------------------------- #

_state_lock = threading.Lock()
_inflight: dict[str, _Capture] = {}
_pins: dict[int, int] = {}
_backup_pins = 0
_staging_pins: set[Path] = set()
_epoch = 0

_storage_lock: asyncio.Lock | None = None
_storage_lock_loop: asyncio.AbstractEventLoop | None = None

#: Monotonic reading of the last :func:`collect` that was allowed to run — §6's
#: "GC не частіше разу на 15 хвилин", held here rather than by one caller so the
#: rule belongs to the collector and not to whoever happens to trigger it.
_last_collection: float | None = None


def _now() -> float:
    """The monotonic clock, behind one name so a test can replace it."""
    return time.monotonic()


def _disk_free(path: Path) -> int:
    return shutil.disk_usage(path).free


def _open_source(path: Path):
    """Open the ORIGINAL. Called only from a worker thread — never from the loop."""
    return path.open("rb")


def _open_staging(path: Path):
    """Create this worker's private ``.part``. Exclusive: a token collision must fail."""
    return path.open("xb")


def _stat_source(path: Path):
    """``stat`` the original (follows links: an external share may legitimately
    hand us one, and we copy content, not the link)."""
    return path.stat()


def active_captures() -> int:
    """Slots currently held — including a worker the supervisor already gave up on."""
    with _state_lock:
        return len(_inflight)


def pinned_source_ids() -> frozenset[int]:
    with _state_lock:
        return frozenset(_pins)


def backup_pinned() -> bool:
    with _state_lock:
        return _backup_pins > 0


def pinned_staging_paths() -> frozenset[Path]:
    """``.part`` files an unpublished receipt owns (§9, S6)."""
    with _state_lock:
        return frozenset(_staging_pins)


def staging_in_use() -> frozenset[Path]:
    """Every ``.part`` a LIVE worker is writing **or** a receipt still owns.

    ⚠️ This, not :func:`pinned_staging_paths`, is what the GC must ask. A path
    enters ``_staging_pins`` only when :func:`_finish` hands it to a receipt, so
    for the whole duration of the copy the file exists and is pinned by nothing:
    a sweep that consulted only the pin set would unlink a live capture's staging
    file out from under it (§6: "Не unlink .part з-під живого writer", S6). A copy
    over a slow share can outlast the one-hour grace, and the restart sweep waives
    that grace for ``.part`` files altogether.

    Both halves are read in one critical section, and :func:`_finish` moves a path
    from one to the other in one too, so a handover cannot be observed as neither.
    """
    with _state_lock:
        live = {record.part for record in _inflight.values() if record.part is not None}
        return frozenset(live | _staging_pins)


def current_epoch() -> int:
    with _state_lock:
        return _epoch


def invalidate_receipts() -> int:
    """Void every receipt that has not been published yet (§11, before a DB swap)."""
    global _epoch
    with _state_lock:
        _epoch += 1
        # A replaced database reuses source ids: a failure remembered for the old tree says nothing of the new.
        _describe_failed.clear()
        wake_describer()
        return _epoch


def _reset_state() -> None:
    """Tests only: drop the process state.

    Refuses while a worker is alive rather than warning about it in a docstring.
    Resetting under a live thread would hand its slot to the next test and leave
    it writing into a spool nobody is tracking — a test that leaks a worker has
    to fail, loudly, in its own teardown.
    """
    global _backup_pins, _epoch, _last_collection
    with _state_lock:
        if _inflight:
            raise RuntimeError(f"{len(_inflight)} capture worker(s) still alive; drain them before resetting")
        _pins.clear()
        _staging_pins.clear()
        _backup_pins = 0
        _epoch = 0
        _last_collection = None
        _describe_failed.clear()


def _guard() -> asyncio.Lock:
    """The one storage-mutation guard: capture publication, clone, delete and GC.

    Created lazily and re-created when the running loop changes. A module-level
    ``asyncio.Lock`` caches the loop of its first *contended* acquire and then
    refuses every other one, which in a test suite that builds a fresh loop per
    test is a failure that appears only once two callers contend.
    """
    global _storage_lock, _storage_lock_loop
    loop = asyncio.get_running_loop()
    if _storage_lock is None or _storage_lock_loop is not loop:
        _storage_lock = asyncio.Lock()
        _storage_lock_loop = loop
    return _storage_lock


@asynccontextmanager
async def storage_mutation():
    """Serialise everything that changes the spool or its rows."""
    async with _guard():
        yield


@asynccontextmanager
async def pin(source_id: int):
    """Hold a blob against the GC for the body of the ``async with`` (§9).

    Registered **under the storage guard** on purpose: that is what makes the
    GC's "re-check the pins under the guard" authoritative — a pin taken while
    the GC holds the guard cannot slip in after its decision.

    ⚠️ Never call this from inside :func:`publish`'s ``attach``: that callback
    already runs under the guard and would deadlock.
    """
    global _pins
    async with storage_mutation():
        with _state_lock:
            _pins[source_id] = _pins.get(source_id, 0) + 1
    try:
        yield
    finally:
        with _state_lock:
            remaining = _pins.get(source_id, 0) - 1
            if remaining > 0:
                _pins[source_id] = remaining
            else:
                _pins.pop(source_id, None)


@asynccontextmanager
async def pin_backup():
    """Hold every blob against the GC while a backup stages its files (§11)."""
    global _backup_pins
    async with storage_mutation():
        with _state_lock:
            _backup_pins += 1
    try:
        yield
    finally:
        with _state_lock:
            _backup_pins = max(0, _backup_pins - 1)


def _blob_is_pinned(source_id: int) -> bool:
    with _state_lock:
        return source_id in _pins or _backup_pins > 0


# --------------------------------------------------------------------------- #
# The request, the live record and the receipt
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class CaptureRequest:
    """What to capture. ``path`` is touched by the worker thread and nowhere else."""

    path: Path
    format: str
    display_filename: str
    plate_fallback: int | None = None
    provenance: dict[str, Any] = field(default_factory=dict)
    #: Background legacy hydration (§8) — bounded by :data:`HYDRATION_WORKERS`.
    background: bool = False
    #: What the source row declares about a baked swap sequence, and the hash its bytes must have for that to
    #: count (swap-source-lifecycle spec r4 §5). The receipt confirms it against the hash the worker computed.
    swap_fact: SourceFact = UNKNOWN_SOURCE
    expected_sha256: str | None = None


class _Capture:
    """One live worker's slot: its reservation, its progress and its staging."""

    __slots__ = ("token", "expected", "written", "started", "last_progress", "stop", "abandoned", "background", "part")

    def __init__(self, token: str, *, background: bool) -> None:
        self.token = token
        self.expected = 0
        self.written = 0
        self.started = _now()
        self.last_progress = self.started
        self.stop = threading.Event()
        self.abandoned = False
        self.background = background
        self.part: Path | None = None

    def outstanding(self) -> int:
        return max(0, self.expected - self.written)


@dataclass(slots=True)
class CaptureReceipt:
    """Verified bytes in staging, plus the right to publish them once.

    The receipt is the only owner of its ``.part`` file: no other caller and no
    GC sweep may unlink it (S6). A caller that decides against the job must
    :meth:`discard` it rather than leave it for the grace window.
    """

    token: str
    staging_path: Path
    sha256: str
    size_bytes: int
    format: str
    display_filename: str
    plate_fallback: int | None
    provenance: dict[str, Any]
    epoch: int
    state: str = "staged"
    #: The source's declaration, confirmed against :attr:`sha256` -- unknown when the hash was missing or
    #: different. The job's own from here on: nothing reads the source row again for it.
    swap_fact: SourceFact = UNKNOWN_SOURCE
    #: The original's ``st_mtime_ns`` as the copy found it, unchanged for the whole read; with
    #: :attr:`size_bytes` it is the stat revision of the original these bytes are.
    source_mtime_ns: int | None = None

    def descriptor(self, source: QueueSource) -> QueueSourceDescriptor:
        """The one shape readers get — path and format come from the ROW.

        The row is the disk truth: on a reuse the published object may predate
        this capture entirely.
        """
        return QueueSourceDescriptor(
            path=Path(settings.base_dir) / source.relative_path,
            format=source.format,
            sha256=source.sha256,
            size_bytes=source.size_bytes,
            display_filename=self.display_filename,
            plate_fallback=self.plate_fallback,
            provenance=dict(self.provenance),
            swap_fact=self.swap_fact,
        )

    async def discard(self) -> None:
        """Give up the staged bytes (§5 step 4's refusal, or any caller's own)."""
        if self.state == "published":
            raise RuntimeError("a published receipt has no staged bytes to discard")
        self.state = "discarded"
        _unpin_staging(self.staging_path)
        await _file_work(_drop, self.staging_path)

    def _claim(self) -> None:
        if self.state != "staged":
            raise RuntimeError(f"this capture receipt is already {self.state}")
        self.state = "publishing"

    def _release_claim(self) -> None:
        """Hand the receipt back as publishable — only when nothing moved."""
        if self.state == "publishing":
            self.state = "staged"

    def _spend(self) -> None:
        """The staged file is gone, so this receipt can never publish again.

        A publication that failed *after* the rename has no bytes left to retry
        with: handing the receipt back as ``staged`` would advertise a file that
        does not exist, and the retry would reach ``os.replace`` on nothing and
        escape the error taxonomy as a bare ``OSError``. The caller must capture
        again.
        """
        if self.state == "publishing":
            self.state = "discarded"


class _Publication:
    """One publication's single question: has the staged file left staging yet?

    A holder rather than a return value because both writing paths — a brand-new
    object and a repair — can move it, and the failure handler must know even
    when the exception came from inside the move itself.
    """

    __slots__ = ("staging_consumed",)

    def __init__(self) -> None:
        self.staging_consumed = False


def snapshot_for(receipt: CaptureReceipt, source: QueueSource) -> dict[str, Any]:
    """The ``source_snapshot`` payload for a job backed by this capture.

    One line, and it exists so that no queue writer hand-writes the dict:
    :func:`~backend.app.services.queue_source_descriptor.source_snapshot` is the
    single builder of that layout.
    """
    return source_snapshot(receipt.descriptor(source))


# --------------------------------------------------------------------------- #
# Filesystem primitives (always off the loop)
# --------------------------------------------------------------------------- #


def _drop(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        # Never pretend a completed rollback when the storage call failed (§6).
        logger.warning("Could not remove queue-source file %s: %s", path, exc)


def _fsync_dir(path: Path) -> None:
    """Flush the directory entry where the platform supports it."""
    if os.name == "nt":  # Windows has no directory handle to fsync.
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError as exc:
        logger.debug("Directory fsync unsupported for %s: %s", path, exc)
        return
    try:
        os.fsync(fd)
    except OSError as exc:
        logger.debug("Directory fsync failed for %s: %s", path, exc)
    finally:
        os.close(fd)


def _install_object(part: Path, target: Path) -> None:
    """Atomically move the staged file into its final content-addressed place.

    The containment check lives here rather than at the call site because
    ``target`` can come from a row's ``relative_path``: the check resolves paths,
    which is filesystem work, and §6 keeps that off the loop. A row that names a
    path outside the spool is a refusal inside the taxonomy (507), never a
    traversal that reaches ``os.replace`` and never a bare 500.
    """
    try:
        assert_under(objects_root(), target, http=False)
    except PathTraversalError as exc:
        raise WriteFailed(f"{target} is not inside queue-sources") from exc
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(part, target)
    except OSError as exc:
        # Mapped, not left to escape as a bare OSError — and it keeps the rule
        # :func:`_install` depends on exact: a ``WriteFailed`` out of this
        # function always means the staged file did NOT move (``mkdir`` runs
        # before the rename, and a rename either happens or does not).
        raise _write_failure(exc) from exc
    _fsync_dir(target.parent)


def _verify_object(target: Path, sha256: str, size_bytes: int) -> bool:
    """Is the published object present and still the bytes it claims to be?

    §7 verifies the full hash at capture, reuse and restore — cheap here (a local
    read) and the only thing that makes reuse safe. A row whose ``relative_path``
    points outside the spool is not "a file we could not verify", it is a row
    that must never be read from: contained first, hashed second.
    """
    try:
        assert_under(objects_root(), target, http=False)
        if not target.is_file() or target.stat().st_size != size_bytes:
            return False
        return digest(target) == sha256
    except (OSError, PathTraversalError) as exc:
        logger.warning("Queue source object %s could not be verified: %s", target, exc)
        return False


def _validate_container(part: Path, fmt: str) -> None:
    """Refuse bytes that are not the container the caller claimed (§5 step 3)."""
    if fmt == FORMAT_3MF:
        try:
            with zipfile.ZipFile(part) as zf:
                if not zf.namelist():
                    raise SourceInvalid("the 3MF container is empty")
                broken = zf.testzip()
            if broken is not None:
                raise SourceInvalid(f"CRC mismatch in {broken}")
        except (zipfile.BadZipFile, EOFError, zlib.error) as exc:
            # ⚠️ ``zlib.error`` belongs here: a mangled deflate stream raises
            # BadZipFile most of the time and "invalid block type" the rest, so a
            # guard without it lets roughly one torn file in five through
            # (measured on the printer-file path, routes/printers.py).
            raise SourceInvalid(f"not a readable 3MF container: {exc}") from exc
        except OSError as exc:
            raise WriteFailed(f"the staged copy could not be re-read: {exc}") from exc
    else:
        try:
            with part.open("rb") as handle:
                head = handle.read(4)
        except OSError as exc:
            raise WriteFailed(f"the staged copy could not be re-read: {exc}") from exc
        if head[:4] == b"PK\x03\x04":
            # Raw gcode has its own per-printer rules downstream; a ZIP stored
            # under that format would take them with the wrong file (§4).
            raise SourceInvalid("a ZIP container was offered as raw gcode")


# --------------------------------------------------------------------------- #
# The worker (thread side). No DB session, no printer API, no publication.
# --------------------------------------------------------------------------- #


def _reserve_space(record: _Capture, expected: int, root: Path) -> None:
    with _state_lock:
        record.expected = expected
        others = sum(other.outstanding() for other in _inflight.values() if other is not record)
    try:
        free = _disk_free(root)
    except OSError as exc:
        raise WriteFailed(f"the spool could not be measured: {exc}") from exc
    if free < expected + others + FREE_SPACE_RESERVE_BYTES:
        raise NoSpace(
            f"{free} bytes free, need {expected} for this copy plus {others} reserved "
            f"by other workers and a {FREE_SPACE_RESERVE_BYTES} byte reserve"
        )


def _capture_bytes(record: _Capture, request: CaptureRequest) -> tuple[str, int, int]:
    """Copy the original into this worker's ``.part``, hashing as it goes.

    Returns the hash, the size and the original's ``st_mtime_ns`` -- the stat the copy was proved against (it
    did not change while it was read), which tells a caller which revision of the original these bytes are.
    """
    staging = staging_root()
    try:
        staging.mkdir(parents=True, exist_ok=True)
        objects_root().mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WriteFailed(f"the spool directories could not be created: {exc}") from exc

    try:
        before = _stat_source(request.path)
    except OSError as exc:
        raise SourceUnreadable(f"{request.path}: {exc}") from exc
    if not stat_module.S_ISREG(before.st_mode):
        raise SourceUnreadable(f"{request.path} is not a regular file")

    _reserve_space(record, before.st_size, staging)

    part = staging / f"{record.token}.part"
    record.part = part
    digest_state = hashlib.sha256()
    written = 0
    # Opened in two steps so the two failures keep their own codes: the original
    # is the source's fault (422), our own staging file is the spool's (507).
    try:
        source_handle = _open_source(request.path)
    except OSError as exc:
        raise SourceUnreadable(f"{request.path}: {exc}") from exc
    with source_handle as reader:
        try:
            staging_handle = _open_staging(part)
        except OSError as exc:
            raise _write_failure(exc) from exc
        with staging_handle as writer:
            while True:
                if record.stop.is_set():
                    raise _Abandoned()
                try:
                    chunk = reader.read(CHUNK_SIZE)
                except OSError as exc:
                    raise SourceUnreadable(f"{request.path}: {exc}") from exc
                if record.stop.is_set():
                    raise _Abandoned()
                if not chunk:
                    break
                try:
                    writer.write(chunk)
                except OSError as exc:
                    raise _write_failure(exc) from exc
                digest_state.update(chunk)
                written += len(chunk)
                progress_at = _now()  # read the clock before taking the lock
                with _state_lock:
                    record.written = written
                    record.last_progress = progress_at
                if _now() - record.started > CAPTURE_CEILING_SECONDS:
                    raise CaptureTimeout(f"capture exceeded {CAPTURE_CEILING_SECONDS} seconds")
            try:
                writer.flush()
                os.fsync(writer.fileno())
            except OSError as exc:
                raise _write_failure(exc) from exc

    try:
        after = _stat_source(request.path)
    except OSError as exc:
        raise SourceUnreadable(f"{request.path}: {exc}") from exc
    if _stat_signature(before) != _stat_signature(after):
        raise SourceChanged(f"{request.path} changed while it was being copied")
    if written != before.st_size:
        raise SourceChanged(f"read {written} of {before.st_size} bytes from {request.path}")
    if written == 0:
        raise SourceInvalid(f"{request.path} is empty")

    _validate_container(part, request.format)
    return digest_state.hexdigest(), written, before.st_mtime_ns


def _write_failure(exc: OSError) -> QueueSourceError:
    """Both spool write failures answer 507; the reason code says which (§6)."""
    if exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return NoSpace(str(exc))
    return WriteFailed(str(exc))


def _finish(record: _Capture, *, kept: bool) -> bool:
    """Release the slot; hand the ``.part`` to the receipt, or clean it up.

    Returns whether the bytes survived. The decision is made under the lock
    together with dropping out of ``_inflight``, so the supervisor can tell
    "this worker is still alive, abandon it" from "it already finished".
    """
    with _state_lock:
        handover = kept and not record.abandoned
        _inflight.pop(record.token, None)
        if handover and record.part is not None:
            _staging_pins.add(record.part)
    if not handover and record.part is not None:
        # Only the owning worker ever unlinks its own staging file (S6).
        _drop(record.part)
    return handover


def _work(record: _Capture, request: CaptureRequest, future: Future) -> None:
    try:
        sha256, size, source_mtime_ns = _capture_bytes(record, request)
    except BaseException as exc:  # noqa: BLE001 - every failure travels to the supervisor
        _finish(record, kept=False)
        future.set_exception(exc)
        return
    if _finish(record, kept=True):
        future.set_result((sha256, size, record.part, source_mtime_ns))
    else:
        # The supervisor stopped waiting: these bytes are gone and nobody is
        # owed a result. The future's exception is consumed by the callback the
        # supervisor left behind.
        future.set_exception(_Abandoned())


def _unpin_staging(path: Path) -> None:
    with _state_lock:
        _staging_pins.discard(path)


# --------------------------------------------------------------------------- #
# The supervisor (loop side)
# --------------------------------------------------------------------------- #


def _admit(request: CaptureRequest) -> _Capture:
    """Take a slot or refuse. Never waits — §6 rules out a backlog of copies."""
    with _state_lock:
        if len(_inflight) >= CAPTURE_WORKERS:
            raise QueueSourceBusy(f"all {CAPTURE_WORKERS} capture workers are busy")
        if request.background and sum(1 for r in _inflight.values() if r.background) >= HYDRATION_WORKERS:
            raise QueueSourceBusy("background hydration already holds its slot")
        record = _Capture(secrets.token_hex(16), background=request.background)
        _inflight[record.token] = record
        return record


def _remaining(record: _Capture) -> float:
    with _state_lock:
        last_progress, started = record.last_progress, record.started
    now = _now()
    return min(NO_PROGRESS_SECONDS - (now - last_progress), CAPTURE_CEILING_SECONDS - (now - started))


def _release_unclaimed(record: _Capture) -> None:
    """Drop bytes a finished worker handed over to a caller that has gone.

    The handover pinned the ``.part`` for the receipt, and only its owner may
    unlink a pinned staging file (S6) -- here that owner is this supervisor,
    which will never build the receipt. Off the loop, on a short daemon thread,
    because a cancelled caller must not wait for a filesystem call.
    """
    with _state_lock:
        part = record.part
        if part is None or part not in _staging_pins:
            return
        _staging_pins.discard(part)
    threading.Thread(target=_drop, args=(part,), name=f"{THREAD_NAME_PREFIX}-drop", daemon=True).start()


def _abandon(record: _Capture) -> bool:
    """Stop waiting for this worker. False ⇒ it already finished, so its answer stands."""
    with _state_lock:
        if record.token not in _inflight:
            return False
        record.abandoned = True
        record.stop.set()
        return True


async def capture(source: CaptureRequest) -> CaptureReceipt:
    """Copy ``source`` into staging and hash it — spec §5 steps 2–4.

    The caller must already have released any long DB transaction (§5 step 1):
    this awaits a filesystem copy that may take minutes.

    Raises :class:`QueueSourceBusy` (no slot), :class:`SourceUnreadable`,
    :class:`SourceChanged`, :class:`SourceInvalid`, :class:`CaptureTimeout`,
    :class:`NoSpace` or :class:`WriteFailed`. On every one of those the staged
    bytes are cleaned up by the worker that wrote them and the slot is released
    when the syscall really returns — which, for a hung mount, can be later than
    the refusal (§6).
    """
    _check_format(source.format)
    record = _admit(source)
    future: Future = Future()
    threading.Thread(
        target=_work,
        args=(record, source, future),
        name=f"{THREAD_NAME_PREFIX}-{record.token[:8]}",
        daemon=True,
    ).start()
    wrapped = asyncio.wrap_future(future)
    # Consume a late failure so an abandoned worker cannot log "exception was
    # never retrieved" minutes after the caller gave up (source_io's trick).
    wrapped.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)

    try:
        while not future.done():
            remaining = _remaining(record)
            if remaining <= 0:
                if _abandon(record):
                    raise CaptureTimeout(f"no progress for {NO_PROGRESS_SECONDS} seconds, or over the ceiling")
                break
            await asyncio.wait({wrapped}, timeout=min(remaining, PROGRESS_POLL_SECONDS))
    except asyncio.CancelledError:
        # Do NOT join: a dead SMB read would hold shutdown forever (§6). The
        # worker keeps its slot and cleans up its own staging when it returns.
        if not _abandon(record):
            # Too late to abandon: the worker finished and handed its bytes to a
            # receipt nobody will ever hold.
            _release_unclaimed(record)
        raise

    sha256, size, part, source_mtime_ns = await wrapped
    return CaptureReceipt(
        token=record.token,
        staging_path=part,
        sha256=sha256,
        size_bytes=size,
        format=source.format,
        display_filename=source.display_filename,
        plate_fallback=source.plate_fallback,
        provenance=dict(source.provenance),
        epoch=current_epoch(),
        swap_fact=confirm_swap_fact(source.swap_fact, source.expected_sha256, sha256),
        source_mtime_ns=source_mtime_ns,
    )


async def publish(
    receipt: CaptureReceipt,
    attach: Callable[[AsyncSession, QueueSource], Awaitable[None]],
    *,
    session_factory: async_sessionmaker | None = None,
    before_publish: Callable[[AsyncSession], Awaitable[None]] | None = None,
    before_attach: Callable[[AsyncSession], Awaitable[None]] | None = None,
    process_lanes=(),
) -> QueueSource:
    """Publish the staged bytes and attach the caller's rows — §5 steps 5–7.

    Under the one storage-mutation guard, in this order: re-check the epoch,
    look the hash up, put the file in its final place, write the row, run
    ``attach`` and commit. The commit is last, so a job row can never name bytes
    that are not on disk.

    ``attach`` receives the transaction's session and the ready
    :class:`~backend.app.models.queue_source.QueueSource`. It must not pin, take
    the guard or start another capture — it already runs under the guard. If it
    raises, nothing is committed and an object this publication created is
    removed again.

    ``session_factory`` exists because publication owns its own short
    transaction rather than borrowing the request's (§5 step 1). Tests pass the
    test engine's factory; production leaves it alone.
    """
    receipt._claim()
    publication = _Publication()
    try:
        async with AsyncExitStack() as guards:
            await guards.enter_async_context(storage_mutation())
            if process_lanes:
                from backend.app.services.queue_ops import queue_process_lanes

                await guards.enter_async_context(queue_process_lanes(process_lanes))
            if receipt.epoch != current_epoch():
                # A restore replaced the tree: these bytes belong to the old one.
                receipt.state = "discarded"
                _unpin_staging(receipt.staging_path)
                await _file_work(_drop, receipt.staging_path)
                raise StorageReplaced("queue-sources was replaced while this capture was in flight")

            factory = session_factory or database.async_session
            async with factory() as session:
                # ``attach`` can be a direct-printer claim. Take SQLite's
                # writer before the hash lookup, rather than admitting from a
                # deferred snapshot which a competing writer can invalidate.
                bind = session.get_bind()
                # ``:memory:`` uses one DBAPI connection for all test sessions;
                # another fixture can already own its transaction, so a nested
                # BEGIN IMMEDIATE is neither possible nor evidence of the
                # file-backed multi-writer boundary this protects in production.
                if bind.dialect.name == "sqlite" and bind.url.database != ":memory:":
                    await session.execute(text("BEGIN IMMEDIATE"))
                if before_publish is not None:
                    await before_publish(session)
                # No SELECT ... FOR UPDATE: one process owns this spool (§2), the
                # guard above is the mutual exclusion, and SQLite has no such lock.
                existing = await session.scalar(select(QueueSource).where(QueueSource.sha256 == receipt.sha256))
                created = False
                relative = object_relative_path(receipt.sha256, receipt.format)
                if existing is None:
                    # Path arithmetic only on the loop; the containment check and
                    # every syscall happen inside the worker call below.
                    target = Path(settings.base_dir) / relative  # SEC-PATH-OK: object_relative_path()-validated
                    await _install(receipt, target, publication)
                    created = True
                    row = QueueSource(
                        sha256=receipt.sha256,
                        size_bytes=receipt.size_bytes,
                        relative_path=relative,
                        format=receipt.format,
                        state=STATE_READY,
                    )
                    session.add(row)
                    await session.flush()
                else:
                    row = await _reuse_or_repair(existing, receipt, publication)
                if _undescribed(row):
                    # What the bytes hold, for the plan (library-file-new-version §3): copied from a library
                    # row or a previous version of the same bytes; otherwise the describer reads it later.
                    await describe_from_library(session, row)

                commit_attempted = False
                try:
                    if before_attach is not None:
                        await before_attach(session)
                    await attach(session, row)
                    # Set with no await before the call: from here on the commit may reach the database
                    # whatever this coroutine is told afterwards.
                    commit_attempted = True
                    await session.commit()
                    # Settled the instant the commit returns: after this point a
                    # failure must not hand the receipt back as publishable, or a
                    # retry would attach the caller's rows a second time (§5.7 —
                    # a lost response is not a rollback).
                    receipt.state = "published"
                except BaseException:
                    await session.rollback()
                    if created and not commit_attempted:
                        # Nothing could reference it yet, and the row is gone.
                        await _file_work(
                            _drop,
                            Path(settings.base_dir) / relative,  # SEC-PATH-OK: object_relative_path()-validated
                        )
                    # A commit that raised may still have committed (a dropped connection, a cancellation inside
                    # it); the rollback after it proves nothing. Its object stays: a committed row protects it, and
                    # with no row the GC releases it after its grace (OrcaBamDude B1, addendum C1).
                    raise
    except BaseException:
        if publication.staging_consumed or receipt.state == "published":
            # Nobody owns that ``.part`` any more — it has either been renamed
            # away or (on the reuse path after a committed publication) become a
            # duplicate this receipt no longer speaks for. Either way the pin must
            # go: the GC reads that set, and a pin nothing will ever release would
            # hold a file, or the memory of one, forever.
            _unpin_staging(receipt.staging_path)
        if publication.staging_consumed:
            receipt._spend()
        else:
            # Nothing moved (busy, a traversal refusal, a stale epoch): the
            # caller still holds its bytes and may retry.
            receipt._release_claim()
        raise

    _unpin_staging(receipt.staging_path)
    # Reuse leaves the staged duplicate behind; an install already moved it.
    await _file_work(_drop, receipt.staging_path)
    if _undescribed(row):
        wake_describer()
    return row


# --------------------------------------------------------------------------- #
# What a source holds (spec library-file-new-version r3, §3)
#
# The plan counts a queued job by the bytes it will print, so a source carries
# the file's metadata as the library extractor reads it — plates, their objects,
# filaments, model, nozzle, time, grams. This module is its only writer
# (inv-queue-job-owns-its-bytes). A publication copies it from a library row or a
# previous-version record of the same bytes, without reading the file; whatever
# is left is read in the background, off the loop, by the library's own
# extractor, with the blob pinned against the collector.
# --------------------------------------------------------------------------- #


def _described(meta: Any) -> dict | None:
    """The metadata a source keeps: the library's, without its private ``_``-keys."""
    if not isinstance(meta, dict):
        return None
    return {key: value for key, value in meta.items() if not str(key).startswith("_")}


def _extraction_version(meta: Any) -> int:
    """The extractor version the metadata was read with; ``0`` for a reading older than the marker."""
    marker = meta.get(EXTRACTION_KEY) if isinstance(meta, dict) else None
    version = marker.get("version") if isinstance(marker, dict) else None
    return version if isinstance(version, int) else 0


def _undescribed(source: QueueSource) -> bool:
    """No metadata yet, or a reading by an older extractor (``EXTRACTION_VERSION``).

    An older reading stays the source's description until the describer has read the bytes
    again: a job is planned by what it had, never by nothing.
    """
    return source.plate_metadata is None or (source.metadata_version or 0) < EXTRACTION_VERSION


async def describe_from_library(db: AsyncSession, source: QueueSource) -> bool:
    """Copy the metadata of a library row or a previous version holding the same bytes. No file is read.

    Runs in the caller's transaction (``publish`` calls it under the storage guard). Returns whether it wrote.
    Only a reading by the current extractor is copied; an older one leaves the source to the describer.
    """
    from backend.app.models.library import LibraryFile
    from backend.app.models.library_file_version import LibraryFileVersion

    if not _undescribed(source) or source.format != FORMAT_3MF:
        return False
    candidates = list(
        (
            await db.execute(
                select(LibraryFile.file_metadata).where(LibraryFile.file_hash == source.sha256).order_by(LibraryFile.id)
            )
        ).scalars()
    ) + list(
        (
            await db.execute(
                select(LibraryFileVersion.file_metadata)
                .where(LibraryFileVersion.file_hash == source.sha256)
                .order_by(LibraryFileVersion.id)
            )
        ).scalars()
    )
    for meta in candidates:
        described = _described(meta)
        if described and _extraction_version(meta) >= EXTRACTION_VERSION:
            source.plate_metadata = described
            source.metadata_version = _extraction_version(meta)
            return True
    return False


_describe_wake: asyncio.Event | None = None
#: Sources whose reading failed in this process — not retried until the next start, so one unreadable file
#: cannot hold the batch every other source is waiting behind.
_describe_failed: set[int] = set()


def wake_describer() -> None:
    """Ask the background describer for another pass (a publication left a source undescribed)."""
    if _describe_wake is not None:
        _describe_wake.set()


async def _prepare_with_library_runtime(path: Path) -> dict:
    from backend.app.services.library_file_runtime import get_library_file_runtime

    prepared = await get_library_file_runtime().prepare(path, root=objects_root(), filename=path.name)
    return prepared.metadata


async def _describe_pass(
    factory: async_sessionmaker, batch: int, prepare: Callable[[Path], Awaitable[dict]]
) -> tuple[int, int]:
    """One batch: ``(sources examined, sources described)``."""
    async with factory() as db:
        query = (
            select(QueueSource.id, QueueSource.sha256, QueueSource.format)
            .where(
                # Undescribed, or read by an older extractor (``_undescribed``).
                or_(
                    QueueSource.plate_metadata.is_(None),
                    func.coalesce(QueueSource.metadata_version, 0) < EXTRACTION_VERSION,
                ),
                QueueSource.state == STATE_READY,
                QueueSource.format == FORMAT_3MF,
            )
            .order_by(QueueSource.id)
            .limit(batch)
        )
        if _describe_failed:
            query = query.where(QueueSource.id.notin_(sorted(_describe_failed)))
        rows = (await db.execute(query)).all()
    from backend.app.services.library_file_runtime import LibraryFileServiceUnavailable

    described = 0
    for source_id, sha256, fmt in rows:
        async with pin(source_id):
            try:
                meta = await prepare(object_path(sha256, fmt))
            except asyncio.CancelledError:
                raise
            except LibraryFileServiceUnavailable:
                # Not the source's failure: the service is not up (the first pass at start runs before it).
                # Nothing is set aside; the lifespan wakes the describer once the service has started.
                logger.info("Queue-source describer waits for the library file service")
                return 0, described
            except Exception:
                logger.warning("Queue source %s: its metadata could not be read", source_id, exc_info=True)
                _describe_failed.add(source_id)
                continue
            async with storage_mutation(), factory() as db:
                current = await db.get(QueueSource, source_id)
                kept = _described(meta)
                version = _extraction_version(meta) or EXTRACTION_VERSION
                if (
                    current is None
                    or current.state != STATE_READY
                    or current.sha256 != sha256
                    or not _undescribed(current)
                    or not kept
                    or version < EXTRACTION_VERSION
                ):
                    if not kept or version < EXTRACTION_VERSION:
                        # Unreadable, or read by an older extractor: set aside for this process, so the
                        # pass does not take it again and again.
                        _describe_failed.add(source_id)
                    continue
                current.plate_metadata = kept
                current.metadata_version = version
                await db.commit()
                described += 1
    return len(rows), described


async def backfill_metadata(
    *,
    session_factory: async_sessionmaker | None = None,
    batch: int = 20,
    prepare: Callable[[Path], Awaitable[dict]] | None = None,
) -> int:
    """Describe sources that publication could not, one batch; returns how many were described.

    Each source is pinned while its file is read, and written only if it is still the same ready bytes.
    """
    factory = session_factory or database.async_session
    _examined, described = await _describe_pass(factory, batch, prepare or _prepare_with_library_runtime)
    return described


async def run_metadata_backfill() -> None:
    """The background describer: a pass at start, another whenever a publication leaves a source bare."""
    global _describe_wake
    _describe_wake = asyncio.Event()
    _describe_wake.set()
    while True:
        await _describe_wake.wait()
        _describe_wake.clear()
        try:
            while True:
                examined, _described_count = await _describe_pass(
                    database.async_session, 20, _prepare_with_library_runtime
                )
                if examined == 0:
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Queue-source describer pass failed", exc_info=True)


async def _install(receipt: CaptureReceipt, target: Path, publication: _Publication) -> None:
    """Move the staged file into place, recording the move PESSIMISTICALLY.

    ⚠️ ``_file_work`` joins its worker thread and only **then** re-raises
    ``CancelledError`` (``core/db_portable.py:79-96`` — deliberately, so that file
    work cannot be abandoned half-done). A cancellation from a client disconnect
    or from shutdown therefore arrives with ``os.replace`` already completed, and
    a flag set on the line *after* the await would still read False.

    So everything except our own :class:`WriteFailed` counts as consumed:
    ``_install_object`` raises that one only before the rename, which proves
    nothing moved. Spending a receipt we could have kept costs one re-capture;
    reviving one over a file that has moved costs a bare ``OSError`` out of the
    taxonomy on the retry and a pin in the GC's set that nothing will release.

    ⚠️ The rule is deliberately coarser than "did the file move": :class:`NoSpace`
    is not a :class:`WriteFailed`, so an ``ENOSPC``/``EDQUOT`` out of ``mkdir``
    spends a receipt whose bytes are still staged and intact. That is the safe
    direction — the caller re-captures — and it keeps this a single ``except``
    clause rather than a per-errno reading of what the filesystem did.
    """
    try:
        await _file_work(_install_object, receipt.staging_path, target)
    except WriteFailed:
        raise
    except BaseException:
        publication.staging_consumed = True
        raise
    publication.staging_consumed = True


async def _reuse_or_repair(existing: QueueSource, receipt: CaptureReceipt, publication: _Publication) -> QueueSource:
    """Decide what an already-known hash means for these bytes (§5 step 5).

    A verified ``ready`` object is reused as it stands — one blob for the whole
    queue (A01). A ``deleting`` one answers busy rather than letting a file be
    swapped under an unfinished unlink. A ``broken`` one (or a ``ready`` row
    whose file went missing) is repaired in place by exactly these bytes, with
    the same id — but only with no live reader/writer/backup pin, and failed jobs
    stay failed until somebody retries them.

    A repair moves the staged file, so it records that on ``publication`` exactly
    as the new-object path does — see :func:`_install` for why the flag cannot
    live on the line after the await.
    """
    if existing.state == STATE_DELETING:
        # ⚠️ Before the verification, not after: the GC may have unlinked the
        # object already, and "missing" must not route these bytes into the
        # repair branch and put a file back under an unfinished unlink.
        raise QueueSourceBusy("the garbage collector is still unlinking these bytes")

    # The row owns where its bytes live; a repair must land there, not at a path
    # recomputed from the receipt's own format.
    target = Path(settings.base_dir) / existing.relative_path
    intact = await _file_work(_verify_object, target, existing.sha256, existing.size_bytes)
    if intact and existing.state == STATE_READY:
        return existing

    if _blob_is_pinned(existing.id):
        raise QueueSourceBusy("these bytes are in use and cannot be repaired right now")
    if not intact:
        await _install(receipt, target, publication)
        logger.info("Repaired queue source %s (%s) from a fresh capture", existing.id, existing.sha256[:12])
    existing.state = STATE_READY
    existing.size_bytes = receipt.size_bytes
    existing.unreferenced_at = None
    return existing


# --------------------------------------------------------------------------- #
# Garbage collection — spec §9. A blob goes when its LAST owner is gone.
#
# The owners of a blob are every job row of BOTH queues that names it, in ANY
# status — pending, printing, paused, failed, cancelled, skipped, completed and
# waiting for a plate answer — plus the short-lived writer / reader / backup pins.
# There is no ``ref_count`` column and no hidden TTL: the question is asked with a
# query against both tables, every pass, under the one storage-mutation guard.
# ``unreferenced_at`` is the grace window's start, never on its own a licence to
# unlink (§4).
#
# ⚠️ "Count → unlink" without that guard is forbidden (S5), and the guard is the
# *whole* mechanism: a reference to an existing blob is created under it (a
# publication's reuse, a clone, an assignment), so there is no window between the
# count and the unlink for one to appear in. The grace is a margin, not the lock.
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class GcReport:
    """What one pass did. Every number is also a log line's worth of evidence."""

    #: The pass was refused because the last one was less than
    #: :data:`GC_MIN_INTERVAL_SECONDS` ago. Not a failure — ask again later.
    throttled: bool = False
    rows: int = 0
    #: Rows that lost their last owner and had their grace window started.
    marked: int = 0
    #: Rows that got an owner back, so the window was cleared.
    unmarked: int = 0
    #: Blobs whose file was unlinked and whose row was then deleted.
    released: int = 0
    #: ``deleting`` rows adopted from a previous pass (or a previous process).
    tombstones: int = 0
    #: Tombstones an owner came back to, bytes intact ⇒ ``ready`` again.
    revived: int = 0
    #: Tombstones an owner came back to with the bytes gone ⇒ ``broken``.
    broken: int = 0
    orphan_objects: int = 0
    orphan_parts: int = 0
    #: Entries skipped because they are — or resolve to — something outside this
    #: tree: a symlink, a Windows junction, an unreadable entry.
    skipped_links: int = 0
    #: Entries inside the spool that do not have the shape this module writes.
    #: Reported, never deleted: a GC removes only what it put there.
    skipped_unexpected: int = 0
    #: Unlinks that failed. Each one leaves its tombstone for the next pass.
    failed: int = 0

    def touched(self) -> bool:
        return bool(
            self.marked
            or self.unmarked
            or self.released
            or self.tombstones
            or self.revived
            or self.broken
            or self.orphan_objects
            or self.orphan_parts
            or self.skipped_links
            or self.skipped_unexpected
            or self.failed
        )


@dataclass(frozen=True, slots=True)
class _SpoolScan:
    """What one walk of the spool found. Paths only — the decisions are the loop's."""

    orphan_objects: tuple[tuple[Path, float], ...] = ()
    stray_parts: tuple[tuple[Path, float], ...] = ()
    links: int = 0
    unexpected: int = 0


def _naive(value: datetime) -> datetime:
    """The stored form: naive UTC, as every ``DateTime`` column here holds it."""
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def _moment(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    return _naive(now.astimezone(timezone.utc)) if now.tzinfo is not None else now


def _object_path_of(row: QueueSource) -> Path:
    """Where the ROW says its bytes are — never a path recomputed from the hash."""
    return Path(settings.base_dir) / row.relative_path


def _fs_key(path: Path) -> str:
    """One spelling of a path, so the walk and the rows can be compared."""
    return os.path.normcase(os.path.abspath(str(path)))


def _unlink_blob(path: Path) -> None:
    """Remove a published object, containment-checked, off the loop.

    Unlike :func:`_drop` this **raises**: an unlink that did not happen must leave
    the row's tombstone standing for the next pass (§9), never be logged as done.
    ``missing_ok`` because a file that is already gone is a finished release.
    """
    assert_under(objects_root(), path, http=False)
    path.unlink(missing_ok=True)


def _unlink_part(path: Path) -> None:
    """Remove a staging file nobody owns. Containment-checked; raises like above."""
    assert_under(staging_root(), path, http=False)
    path.unlink(missing_ok=True)


def _entries(directory: Path) -> list[os.DirEntry]:
    try:
        with os.scandir(directory) as scan:
            return list(scan)
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("Queue spool inventory could not read %s: %s", directory, exc)
        return []


def _is_link(entry: os.DirEntry) -> bool:
    """Symlink or Windows junction — either way, not ours to walk into.

    An ``OSError`` answers True: an entry we cannot classify is one we must not
    delete. ``is_junction`` is 3.12's, and the guard keeps this honest if the
    floor ever moves back.
    """
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True
    try:
        return entry.is_junction()
    except (AttributeError, OSError):
        return False


def _is_dir(entry: os.DirEntry) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _is_file(entry: os.DirEntry) -> bool:
    try:
        return entry.is_file(follow_symlinks=False)
    except OSError:
        return False


def _age_cutoff(now_ts: float, grace: float) -> float | None:
    """The mtime a file must be older than, or ``None`` for "do not ask its age".

    ⚠️ A zero grace is deliberately **not** ``now_ts``. ``datetime.now()``
    truncates to microseconds and a filesystem timestamp does not, so a file
    written a moment *before* that reading can carry an mtime up to a microsecond
    *later* than it (measured on NTFS, 2026-09-13 — it made the restart sweep keep
    a ``.part`` it had just been asked to drop). The restart sweep's argument is
    that the writer is provably dead, never that the litter is old, so there the
    age is not a gate at all.
    """
    return None if grace <= 0 else now_ts - grace


def _entry_mtime(entry: os.DirEntry) -> float:
    try:
        return entry.stat(follow_symlinks=False).st_mtime
    except OSError:
        # An age we could not read is treated as "brand new", which keeps the file.
        return time.time()


def _scan_spool(known: frozenset[str]) -> _SpoolScan:
    """List what the spool holds that no row names — off the loop (§9, S10).

    Confined to the two directories this module writes, one shard deep, and it
    never follows a link: a symlink or a junction is counted and skipped, never
    descended into and never unlinked (§9 — "не ходити за symlink/junction і не
    торкатися інших data trees"). Every candidate is containment-checked as well,
    so a link somebody else dropped in here cannot make the GC delete a file in
    another tree.

    Anything without the shape this module writes — a file loose in ``objects/``,
    a directory two shards deep, a ``notes.txt`` in ``staging/`` — is reported and
    left alone. A collector deletes only what it created.
    """
    objects_found: list[tuple[Path, float]] = []
    parts: list[tuple[Path, float]] = []
    links = 0
    unexpected = 0
    objects_dir = objects_root()
    staging_dir = staging_root()

    for shard in _entries(objects_dir):
        if _is_link(shard):
            links += 1
            continue
        if not _is_dir(shard):
            unexpected += 1
            continue
        for entry in _entries(Path(shard.path)):
            if _is_link(entry):
                links += 1
                continue
            if not _is_file(entry):
                unexpected += 1
                continue
            candidate = Path(entry.path)
            if _fs_key(candidate) in known:
                continue
            try:
                assert_under(objects_dir, candidate, http=False)
            except PathTraversalError:
                links += 1
                continue
            objects_found.append((candidate, _entry_mtime(entry)))

    for entry in _entries(staging_dir):
        if _is_link(entry):
            links += 1
            continue
        if not _is_file(entry) or not entry.name.endswith(".part"):
            unexpected += 1
            continue
        candidate = Path(entry.path)
        try:
            assert_under(staging_dir, candidate, http=False)
        except PathTraversalError:
            links += 1
            continue
        parts.append((candidate, _entry_mtime(entry)))

    return _SpoolScan(tuple(objects_found), tuple(parts), links, unexpected)


async def _owned_ids(session: AsyncSession) -> set[int]:
    """Every blob id either queue names, **in any status** (§9's owner table).

    Deliberately status-blind. A failed, cancelled or skipped row keeps its bytes
    for Retry/Unskip; a completed row keeps them until the plate is answered for;
    and a ``printing`` row that a proven noncurrent-execution close retired
    keeps them too, because that closure is the tidying of a stuck row and not
    a print ending (§9, added 2026-09-13). The only thing that releases a
    reference is the row going away.
    """
    owned: set[int] = set()
    for column in OWNER_COLUMNS:
        rows = await session.scalars(select(column).where(column.is_not(None)).distinct())
        owned.update(int(value) for value in rows)
    return owned


async def collect(
    now: datetime | None = None,
    *,
    session_factory: async_sessionmaker | None = None,
    force: bool = False,
    part_grace_seconds: float | None = None,
) -> GcReport:
    """One garbage-collection pass — spec §9.

    Under the same guard as finalize/attach/clone/delete, and in this order: ask
    both tables and the pins who owns what; start (or clear) the grace window;
    then, for a blob whose window has run out, flip the row to ``deleting``,
    **commit that**, unlink, delete the row. The tombstone is durable before the
    unlink so a crash in between leaves work for the next pass rather than a
    ``ready`` row with no file, and a failed unlink leaves it standing too.

    ``now`` is the wall clock the grace is measured against (naive UTC or aware);
    tests pass it so no test waits out an hour. ``force`` skips §6's minimum
    interval. ``part_grace_seconds`` overrides the grace for ``staging/*.part``
    only — see :func:`sweep_after_restart`, the one caller that does.

    Never verifies a healthy object's bytes: §7 forbids hashing a large file on
    every tick, and the GC is not the place a broken blob is discovered.
    """
    global _last_collection
    moment = _moment(now)
    if not force:
        last = _last_collection
        if last is not None and _now() - last < GC_MIN_INTERVAL_SECONDS:
            return GcReport(throttled=True)
    # Stamped BEFORE the guard so two callers that both passed the check above do
    # not turn into two passes queued behind each other.
    _last_collection = _now()
    async with storage_mutation():
        return await _collect_locked(moment, session_factory, part_grace_seconds)


async def _collect_locked(
    moment: datetime,
    session_factory: async_sessionmaker | None,
    part_grace_seconds: float | None,
) -> GcReport:
    report = GcReport()
    factory = session_factory or database.async_session
    async with factory() as session:
        rows = list(await session.scalars(select(QueueSource).order_by(QueueSource.id)))
        report.rows = len(rows)
        owned = await _owned_ids(session)
        pinned = pinned_source_ids()
        backup = backup_pinned()

        tombstones: list[QueueSource] = []
        contested: list[QueueSource] = []
        candidates: list[QueueSource] = []
        for row in rows:
            held = backup or row.id in pinned
            owner = row.id in owned
            if row.state == STATE_DELETING:
                # Its deletion was already decided; the only question left is
                # whether somebody has claimed it since.
                (contested if owner or held else tombstones).append(row)
                continue
            if owner:
                if row.unreferenced_at is not None:
                    row.unreferenced_at = None
                    report.unmarked += 1
                continue
            if held:
                # The grace never beats a live pin (§9). The mark is left where it
                # is: it records when the row was last seen with no DB owner, and
                # a pin is not an owner.
                continue
            if row.unreferenced_at is None:
                row.unreferenced_at = moment
                report.marked += 1
                continue
            if (moment - _naive(row.unreferenced_at)).total_seconds() < ORPHAN_GRACE_SECONDS:
                continue
            candidates.append(row)

        # Verified BEFORE the first write of this transaction: this is the one
        # path that hashes a whole file, and S10 forbids doing that with a write
        # lock held. It is also rare — a tombstone somebody owns again.
        verdicts = [
            (row, await _file_work(_verify_object, _object_path_of(row), row.sha256, row.size_bytes))
            for row in contested
        ]
        for row, intact in verdicts:
            row.state = STATE_READY if intact else STATE_BROKEN
            row.unreferenced_at = None
            if intact:
                report.revived += 1
            else:
                # Never revive a job on a vanished file (§9). The reference stays
                # so the operator can see which jobs died with those bytes.
                report.broken += 1
                logger.warning(
                    "Queue source %s was being deleted and has an owner again, but its bytes are gone", row.id
                )
        if report.marked or report.unmarked or verdicts:
            await session.commit()

        for row in [*tombstones, *candidates]:
            # Read before the commit below. Both session factories here are
            # ``expire_on_commit=False``, but an expiring one would turn this
            # attribute access into a lazy refresh with no ``await`` in front of
            # it — a ``MissingGreenlet`` that would only ever appear in production.
            target = _object_path_of(row)
            if row.state == STATE_DELETING:
                report.tombstones += 1
            else:
                row.state = STATE_DELETING
                await session.commit()
            try:
                await _file_work(_unlink_blob, target)
            except PathTraversalError as exc:
                # The one refusal here that can never heal itself: the row points
                # outside the spool, so no pass will ever unlink it, and because a
                # ``deleting`` row answers busy before it is verified, every future
                # capture of THESE bytes gets 503 for as long as it stands. Only a
                # human can resolve that, so it is an error, not a warning.
                logger.error(
                    "Queue source %s points outside the spool (%s) and cannot be collected — "
                    "its tombstone will refuse every capture of these bytes until it is removed: %s",
                    row.id,
                    row.relative_path,
                    exc,
                )
                report.failed += 1
                continue
            except OSError as exc:
                logger.warning("Queue source %s could not be unlinked, leaving its tombstone: %s", row.id, exc)
                report.failed += 1
                continue
            try:
                await session.delete(row)
                await session.commit()
            except IntegrityError as exc:
                # Only reachable if a reference appeared between the re-check and
                # here, which the guard makes impossible — but an aborted pass
                # would take every remaining candidate with it, and the row is
                # already a tombstone the next pass will retry (and mark broken if
                # it now has an owner). One row's impossible state is not a reason
                # to stop collecting the rest.
                await session.rollback()
                logger.warning("Queue source %s could not be deleted, leaving its tombstone: %s", row.id, exc)
                report.failed += 1
                continue
            report.released += 1

        # Rebuilt from what survived, rather than bookkept: a file a row still
        # names is not an orphan, and the rows are the authority on that.
        known = frozenset(
            _fs_key(Path(settings.base_dir) / relative)  # SEC-PATH-OK: compared as a key, never opened
            for relative in await session.scalars(select(QueueSource.relative_path))
        )

    await _sweep_orphans(report, moment, known, part_grace_seconds)
    return report


async def _sweep_orphans(
    report: GcReport,
    moment: datetime,
    known: frozenset[str],
    part_grace_seconds: float | None,
) -> None:
    """Files inside the spool that no row names (§9's orphan inventory)."""
    scan = await _file_work(_scan_spool, known)
    report.skipped_links = scan.links
    report.skipped_unexpected = scan.unexpected
    # ⚠️ Asked AFTER the walk, on purpose. Admission does not hold the guard, so a
    # capture can start beside this pass — but a worker sets ``record.part``
    # before it creates the file, so any ``.part`` the walk could possibly have
    # seen was already registered by the time this reads the set.
    in_use = {_fs_key(path) for path in staging_in_use()}
    now_ts = moment.replace(tzinfo=timezone.utc).timestamp()
    object_cutoff = _age_cutoff(now_ts, ORPHAN_GRACE_SECONDS)
    part_cutoff = _age_cutoff(now_ts, ORPHAN_GRACE_SECONDS if part_grace_seconds is None else part_grace_seconds)

    for path, mtime in scan.orphan_objects:
        if object_cutoff is not None and mtime > object_cutoff:
            continue
        try:
            await _file_work(_unlink_blob, path)
        except (OSError, PathTraversalError) as exc:
            logger.warning("Orphan queue-source object %s could not be removed: %s", path, exc)
            report.failed += 1
            continue
        report.orphan_objects += 1

    for path, mtime in scan.stray_parts:
        if _fs_key(path) in in_use:
            continue
        if part_cutoff is not None and mtime > part_cutoff:
            continue
        try:
            await _file_work(_unlink_part, path)
        except (OSError, PathTraversalError) as exc:
            logger.warning("Stray queue-source staging file %s could not be removed: %s", path, exc)
            report.failed += 1
            continue
        report.orphan_parts += 1


async def sweep_after_restart(*, session_factory: async_sessionmaker | None = None) -> None:
    """Move the legacy root, then adopt what the previous process left — §9's tail and §11.

    Three kinds of leftovers, not two:

    * a ``deleting`` tombstone — the GC was unlinking when the process died;
    * a stray ``staging/*.part`` — a capture that never finished;
    * **a fully renamed object with no row at all** — a publication moved the
      staged file and died before its commit, and a cancellation inside the
      install leaves exactly that by design. §5 step 7 hands those bytes to
      cleanup, and this is the cleanup.

    ``.part`` files skip the grace: at boot the writer of every one of them is
    provably dead — this process holds no capture slots — so waiting an hour only
    keeps a crash's litter on disk. **Objects keep the full grace**: they are
    verified bytes, an hour costs nothing and a wrong unlink costs a print. Both
    still refuse anything pinned, and the whole pass runs under the storage guard,
    so background hydration starting beside this sweep cannot lose its file.

    A referenced blob is never deleted here, no failed job is reactivated and no
    print is restarted (§11) — the sweep is one ordinary :func:`collect` pass with
    the interval and the ``.part`` grace waived, so there is only one set of rules
    to be right about.
    """
    await migrate_legacy_spool(session_factory=session_factory)
    report = await collect(session_factory=session_factory, force=True, part_grace_seconds=0.0)
    if report.touched():
        logger.info(
            "Queue-source sweep: released %d blob(s), %d orphan object(s), %d stray staging file(s); "
            "%d tombstone(s), %d revived, %d broken, %d failed, %d skipped",
            report.released,
            report.orphan_objects,
            report.orphan_parts,
            report.tombstones,
            report.revived,
            report.broken,
            report.failed,
            report.skipped_links + report.skipped_unexpected,
        )
