"""«N jobs on the previous version» — the one reader (spec library-file-new-version r3, §5).

A waiting job is ON THE PREVIOUS VERSION when its own captured copy (``queue_sources``) has a hash other than its
file's current ``file_hash``; a waiting job without its own copy prints whatever the file is at dispatch and is
counted apart (``prints_current_file``). Waiting = a printer job ``pending``, an AutoQueue job ``pending`` and not
handed to a printer. Only the caller's printers count; an AutoQueue job belongs to no printer yet and always does.

A file on a share is hashed by the scan: between a change on disk and the scan that hashes it
(``library_ingest.external_hash_is_stale``) its stored hash says nothing, so its lag is unknown — ``None``, never a
number computed against the old hash. The figures are one query per page and no 3MF is ever opened.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import and_, case, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.printer_scope import Scope
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.queue_source import QueueSource
from backend.app.services.order_queue import awaiting_auto_row_conditions


@dataclass(frozen=True)
class VersionLag:
    #: Waiting jobs whose own copy is not the file's current bytes.
    pending_on_previous: int
    #: Waiting jobs without a copy of their own: they print the current file.
    prints_current_file: int

    def __add__(self, other: VersionLag) -> VersionLag:
        return VersionLag(
            self.pending_on_previous + other.pending_on_previous,
            self.prints_current_file + other.prints_current_file,
        )


ZERO = VersionLag(0, 0)


def _counts(table, file_column, source_column, waiting, printer_filter=None):
    previous = case(
        (and_(source_column.is_not(None), QueueSource.sha256 != LibraryFile.file_hash), literal(1)), else_=literal(0)
    )
    current = case((source_column.is_(None), literal(1)), else_=literal(0))
    stmt = (
        select(file_column.label("file_id"), previous.label("previous"), current.label("current"))
        .select_from(table)
        .join(LibraryFile, LibraryFile.id == file_column)
        .outerjoin(QueueSource, QueueSource.id == source_column)
        .where(waiting)
    )
    return stmt if printer_filter is None else printer_filter(stmt)


async def lag_for_files(db: AsyncSession, file_ids: Iterable[int], scope: Scope) -> dict[int, VersionLag | None]:
    """``file_id → VersionLag`` for every asked file (zero when nothing waits); ``None`` while a share's stored
    hash may be stale."""
    ids = sorted(set(file_ids))
    if not ids:
        return {}

    def in_scope(stmt):
        if scope is None:
            return stmt
        return stmt.join(PrinterQueue, PrinterQueue.id == PrintQueueItem.queue_id).where(
            PrinterQueue.printer_id.in_(sorted(scope))
        )

    printer = _counts(
        PrintQueueItem,
        PrintQueueItem.library_file_id,
        PrintQueueItem.queue_source_id,
        and_(PrintQueueItem.status == "pending", PrintQueueItem.library_file_id.in_(ids)),
        in_scope,
    )
    auto = _counts(
        AutoQueueItem,
        AutoQueueItem.library_file_id,
        AutoQueueItem.queue_source_id,
        and_(*awaiting_auto_row_conditions(), AutoQueueItem.library_file_id.in_(ids)),
    )
    jobs = union_all(printer, auto).subquery()
    # The files themselves ride on the same statement: a share's size and mtime decide whether its hash stands.
    stmt = (
        select(
            LibraryFile.id,
            LibraryFile.is_external,
            LibraryFile.file_path,
            LibraryFile.file_hash,
            LibraryFile.file_size,
            LibraryFile.fs_modified_at,
            func.coalesce(func.sum(jobs.c.previous), 0),
            func.coalesce(func.sum(jobs.c.current), 0),
        )
        .outerjoin(jobs, jobs.c.file_id == LibraryFile.id)
        .where(LibraryFile.id.in_(ids))
        .group_by(
            LibraryFile.id,
            LibraryFile.is_external,
            LibraryFile.file_path,
            LibraryFile.file_hash,
            LibraryFile.file_size,
            LibraryFile.fs_modified_at,
        )
    )
    rows = (await db.execute(stmt)).all()
    result: dict[int, VersionLag | None] = {}
    shares = []
    for file_id, external, path, file_hash, size, mtime, previous, current in rows:
        result[file_id] = VersionLag(int(previous), int(current))
        if external and (previous or current):
            shares.append((file_id, path, file_hash, size, mtime))
    for file_id in await stale_shares(shares):
        result[file_id] = None
    return result


def _stale(path: str | None, file_hash: str | None, size: int | None, mtime) -> bool:
    from types import SimpleNamespace

    from backend.app.api.routes.library import _mtime_to_utc, to_absolute_path
    from backend.app.services.library_ingest import external_hash_is_stale

    try:
        absolute = to_absolute_path(path)
        stat = absolute.stat() if absolute is not None else None
    except OSError:
        stat = None
    if stat is None:
        return True
    row = SimpleNamespace(file_hash=file_hash, file_size=size, fs_modified_at=mtime)
    return external_hash_is_stale(row, size=stat.st_size, mtime=_mtime_to_utc(stat.st_mtime_ns / 1e9))


#: How long a page waits for its share stats before it calls them unknown (no mark). The queue pages are polled.
SHARE_STAT_SECONDS = 2.0
#: The stat thread of the last check, while it runs: a share that stalls holds this one thread, never another.
_running: threading.Thread | None = None


def _settle(done: asyncio.Future, result: set[int] | None, error: BaseException | None) -> None:
    if done.done():
        return
    if error is not None:
        done.set_exception(error)
    else:
        done.set_result(result)


async def stale_shares(files: list[tuple[int, str | None, str | None, int | None, object]]) -> set[int]:
    """The share files (``(id, file_path, file_hash, file_size, fs_modified_at)``) whose stored hash may be stale.

    ⚠️ **A share that does not answer is unknown, never a held page.** The stats run on one daemon thread of their
    own — not the event loop, not the shared executor, and never a reason to wait at shutdown — bounded by
    :data:`SHARE_STAT_SECONDS`; past it every file of the page counts as stale (no mark). While a stat still hangs,
    the next poll starts none and answers unknown at once."""
    global _running
    if not files:
        return set()
    every = {file_id for file_id, *_ in files}
    if _running is not None and _running.is_alive():
        return every
    loop = asyncio.get_running_loop()
    done: asyncio.Future = loop.create_future()

    def check() -> None:
        result, error = None, None
        try:
            result = {file_id for file_id, *facts in files if _stale(*facts)}
        except BaseException as exc:  # noqa: BLE001 — handed to the waiting request
            error = exc
        try:
            loop.call_soon_threadsafe(_settle, done, result, error)
        except RuntimeError:
            pass  # the loop is gone: nobody waits any more

    _running = threading.Thread(target=check, name="version-lag-share-stat", daemon=True)
    _running.start()
    try:
        return await asyncio.wait_for(asyncio.shield(done), SHARE_STAT_SECONDS)
    except TimeoutError:
        return every


async def fresh_shares(items: Iterable) -> frozenset[int]:
    """The share files of a page of queue rows (their ``library_file`` loaded) whose stored hash stands."""
    files = {}
    for item in items:
        file = getattr(item, "library_file", None)
        if file is not None and file.is_external:
            files[file.id] = (file.id, file.file_path, file.file_hash, file.file_size, file.fs_modified_at)
    stale = await stale_shares(list(files.values()))
    return frozenset(files) - stale


def on_previous_version(item, fresh: frozenset[int] = frozenset()) -> bool:
    """A waiting queue row whose own copy is not its file's current bytes. A share file counts only when ``fresh``
    (from :func:`fresh_shares`) vouches for its stored hash; a single row answered without it is never marked."""
    status = getattr(item, "status", None)
    if status != "pending" or getattr(item, "assigned_to_item_id", None) is not None:
        return False
    source = item.__dict__.get("queue_source")
    file = item.__dict__.get("library_file")
    if source is None or file is None or not file.file_hash:
        return False
    if file.is_external and file.id not in fresh:
        return False
    return source.sha256 != file.file_hash


def total(lags: Iterable[VersionLag | None]) -> VersionLag | None:
    """The sum over a product's or a line's files; unknown when any of them is unknown and nothing else lags."""
    lags = list(lags)
    summed = sum((lag for lag in lags if lag is not None), ZERO)
    if None in lags and summed == ZERO:
        return None
    return summed


__all__ = ["VersionLag", "ZERO", "fresh_shares", "lag_for_files", "on_previous_version", "stale_shares", "total"]
