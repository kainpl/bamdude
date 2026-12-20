"""Our files on the printers: reuse instead of a new upload, park instead of delete (spec reprint-from-printer-storage).

The ONE writer of ``printer_file_records`` and the one reader of the hold and the proof.

- **Reuse.** A dispatch whose bytes already lie on this printer, proven ours, takes them back into
  the card root with a RENAME (or prints them in place on internal storage) and sends the ordinary
  start command, with no upload. Any doubt about the content is an ordinary upload.
- **The proof.** Taken once, from the listing right after our own upload, and only when the listed
  size is the size of the file we sent: every later step must find the same size and minute again.
  A RENAME keeps the minute; a baseline is never retaken from a listing, so bytes somebody else put
  under our name (Bambu Studio's «Send») never become ours.
- **The rule.** Our file is in the card root only while our print runs: every way a run ends
  without a print parks or deletes it, and a crash is closed on the next connect. A run's end is
  proven only by our live end, a newer observed start of another file, or a person's Info close --
  never by the reconcile's close, which is also what a printer offering to resume looks like.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import and_, delete, insert, or_, select, update

logger = logging.getLogger(__name__)

#: In the root, the start provably not sent (dispatch phase ``prepared``).
STAGED = "staged"
#: The start may have gone out: written in the transaction of the dispatch phase ``sending``.
STARTED = "started"
#: Our live end of that run: ``on_print_complete`` reached the cleanup for its archive.
ENDED = "ended"
#: Outside the root (``/cache``), or left in place on internal storage after its print.
PARKED = "parked"

#: Listing qualities whose minute is a proof. ``date_only`` and ``unknown`` never are.
PROOF_QUALITIES = frozenset({"year_inferred", "exact"})

CACHE_PREFIX = "/cache/"


def _is_cache_path(path: str | None) -> bool:
    return bool(path) and path.startswith(CACHE_PREFIX)


def root_path(name: str) -> str:
    return "/" + name.lstrip("/").rsplit("/", 1)[-1]


def cache_path(name: str) -> str:
    return CACHE_PREFIX + name.lstrip("/").rsplit("/", 1)[-1]


def proof_holds(record, entry: dict | None) -> bool:
    """Whether the listing ``entry`` still shows the bytes our upload left (spec §2)."""
    if entry is None or record.proof_void or record.proof_size is None or record.proof_mtime is None:
        return False
    if record.proof_mtime_quality not in PROOF_QUALITIES:
        return False
    return (
        entry.get("size") == record.proof_size
        and entry.get("mtime_quality") == record.proof_mtime_quality
        and entry.get("mtime") == record.proof_mtime
    )


@dataclass(frozen=True)
class RepairDecision:
    """What a record left with ``moving_to`` becomes, by where the listing found the file."""

    #: The record's path after the repair; ``None`` = the record goes.
    path: str | None
    state: str | None
    void: bool
    delete_cache_copy: bool


def repair_decision(record, *, in_root: bool, in_cache: bool) -> RepairDecision:
    """The spec's repair table (§2): outside the root a record is always ``parked``.

    A move toward the root is a *return*; toward ``/cache`` a *park*. A file found in the root after
    a return waits for a start that will never come (``staged``); after a park it did not move and
    keeps its state. Found in both places, the proof is void and the ``/cache`` copy goes.
    """
    paths = (record.path, record.moving_to)
    root = next((p for p in paths if p and not _is_cache_path(p)), None) or root_path(record.path)
    cache = next((p for p in paths if _is_cache_path(p)), None) or cache_path(record.path)
    is_return = record.moving_to is not None and not _is_cache_path(record.moving_to)
    root_state = STAGED if is_return else record.state
    if in_root and in_cache:
        return RepairDecision(root, root_state, True, True)
    if in_root:
        return RepairDecision(root, root_state, False, False)
    if in_cache:
        return RepairDecision(cache, PARKED, False, False)
    return RepairDecision(None, None, False, False)


def start_names(gcode_file: str | None, subtask_name: str | None) -> set[str]:
    """The stems a start's names stand for, the guard's way; the H2 / X archive member names nothing."""
    from backend.app.services.printer_file_guard import _is_archive_member, _stems

    if _is_archive_member(gcode_file):
        gcode_file = None
    return _stems(gcode_file, subtask_name)


def start_supersedes(
    record, *, started_archive_id: int | None, gcode_file: str | None, subtask_name: str | None
) -> bool:
    """Whether an observed start proves the end of ``record``'s run (spec §7 (b)).

    Only a ``started`` record, only a start of another execution, and only of another file: a start
    of the same file is the printer resuming that run, and a start it cannot name proves nothing.
    """
    from backend.app.services.printer_file_guard import _stems

    if record.state != STARTED:
        return False
    if started_archive_id is not None and started_archive_id == record.archive_id:
        return False
    started = start_names(gcode_file, subtask_name)
    if not started:
        return False
    return not (started & _stems(record.path))


def end_is_proven(record) -> bool:
    """Our live end, a newer start of another file, or a person's Info close (spec §7)."""
    return record.state == ENDED or bool(record.superseded) or bool(record.person_closed)


# ---------------------------------------------------------------------------
# The reservation (spec §5.2): a dispatch's name, from before its search until its ``finally``.
# The file guard reads it as the next print's file (one file and the bulk card clear alike), the
# post-print cleanup leaves it alone, and no start is ever adopted from it -- unlike
# ``main.register_expected_print``, which would act for the whole upload, with its TTL, and be
# taken by any start of the same name. Keyed by printer id, so a deleted printer's entries go
# with it (``printer_deletion._ID_KEYED``).
# ---------------------------------------------------------------------------

#: printer id -> file stem -> the execution archive that reserved it.
_reservations: dict[int, dict[str, int]] = {}
#: printer id -> the lock of every write that moves a file or writes its obligation (spec §2).
_locks: dict[int, asyncio.Lock] = {}
#: printer id -> the live background sweep of that printer (spec §8).
_idle_tasks: dict[int, asyncio.Task] = {}


def _name_stems(path: str) -> set[str]:
    from backend.app.services.printer_file_guard import _stems

    return _stems(path)


def reserve(printer_id: int, name: str, archive_id: int) -> None:
    """Reserve ``name`` (root and ``/cache`` alike) for the dispatch of ``archive_id``."""
    entries = _reservations.setdefault(printer_id, {})
    for stem in _name_stems(name):
        entries[stem] = archive_id


def release(printer_id: int, name: str, archive_id: int) -> None:
    """Take back this dispatch's own entries; another dispatch's stay."""
    entries = _reservations.get(printer_id)
    if not entries:
        return
    for stem in _name_stems(name):
        if entries.get(stem) == archive_id:
            del entries[stem]
    if not entries:
        _reservations.pop(printer_id, None)


def reserved_archive(printer_id: int, path: str) -> int | None:
    """The archive whose dispatch reserved this file's name, if any."""
    entries = _reservations.get(printer_id)
    if not entries:
        return None
    for stem in _name_stems(path):
        if stem in entries:
            return entries[stem]
    return None


def has_reservation(printer_id: int) -> bool:
    return bool(_reservations.get(printer_id))


# ---------------------------------------------------------------------------
# The lock (spec §2): outside the FTP lane, never awaited with a written transaction open. Dispatch
# steps wait for it, the post-print cleanup within its budget, the passes only try it.
# ---------------------------------------------------------------------------


@asynccontextmanager
async def printer_lock(printer_id: int, *, timeout: float | None) -> AsyncIterator[bool]:
    """Hold the printer's move lock; yields whether it was taken (``None`` waits, ``0`` only tries)."""
    lock = _locks.setdefault(printer_id, asyncio.Lock())
    acquired = False
    if timeout is None:
        await lock.acquire()
        acquired = True
    elif timeout <= 0:
        if not lock.locked():
            await lock.acquire()
            acquired = True
    else:
        try:
            await asyncio.wait_for(lock.acquire(), timeout)
            acquired = True
        except TimeoutError:
            acquired = False
    try:
        yield acquired
    finally:
        if acquired:
            lock.release()


# ---------------------------------------------------------------------------
# The writers. Events: one statement in the caller's transaction (or a session of their own), no
# lock -- they always win. Moves: a short committed transaction each, compare-and-set.
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _table():
    from backend.app.models.printer_file_record import PrinterFileRecord

    return PrinterFileRecord.__table__


def _session():
    from backend.app.core import database

    return database.async_session()


async def mark_started(
    db,
    *,
    printer_id: int,
    storage: str,
    path: str,
    archive_id: int,
    archive_identity: str | None,
    source_hash: str | None,
    content_hash: str | None,
) -> None:
    """In the transaction of the dispatch phase ``sending``: this root file's start may go out now.

    An upsert of the row under ``path`` for this execution; it never refuses the send (spec §2).
    """
    table = _table()
    values = {
        "state": STARTED,
        "moving_to": None,
        "archive_id": archive_id,
        "archive_identity": archive_identity,
        "source_hash": source_hash,
        "content_hash": content_hash,
        "superseded": False,
        "person_closed": False,
        "updated_at": _now(),
    }
    where = and_(table.c.printer_id == printer_id, table.c.storage == storage, table.c.path == path)
    found = (await db.execute(select(table.c.id, table.c.content_hash).where(where))).first()
    if found is None:
        await db.execute(insert(table).values(printer_id=printer_id, storage=storage, path=path, **values))
        return
    if found.content_hash != content_hash:
        values["proof_void"] = True
    await db.execute(update(table).where(table.c.id == found.id).values(**values))


async def note_live_end(printer_id: int, archive_id: int) -> None:
    """``on_print_complete`` of this run: its record's end is proven (spec §4, §7 (a))."""
    table = _table()
    async with _session() as db:
        await db.execute(
            update(table)
            .where(table.c.printer_id == printer_id, table.c.archive_id == archive_id, table.c.state == STARTED)
            .values(state=ENDED, updated_at=_now())
        )
        await db.commit()


async def note_observed_start(
    printer_id: int, *, archive_id: int | None, gcode_file: str | None, subtask_name: str | None
) -> None:
    """An observed start of another file proves the end of the printer's older started runs (spec §7 (b))."""
    table = _table()
    async with _session() as db:
        started = (
            await db.execute(select(table).where(table.c.printer_id == printer_id, table.c.state == STARTED))
        ).all()
        ids = [
            row.id
            for row in started
            if start_supersedes(row, started_archive_id=archive_id, gcode_file=gcode_file, subtask_name=subtask_name)
        ]
        if not ids:
            return
        await db.execute(
            update(table)
            .where(table.c.id.in_(ids), table.c.state == STARTED)
            .values(superseded=True, updated_at=_now())
        )
        await db.commit()
        logger.info("Printer file records %s superseded by a start on printer %s", ids, printer_id)


async def note_person_closed(db, archive_id: int) -> None:
    """A person closed this attempt through Info (``close_interrupted_attempt``): its end is proven (§7 (c))."""
    table = _table()
    await db.execute(
        update(table).where(table.c.archive_id == archive_id).values(person_closed=True, updated_at=_now())
    )


async def write_upload_obligation(
    printer_id: int,
    storage: str,
    path: str,
    *,
    archive_id: int,
    archive_identity: str | None,
    source_hash: str | None,
    content_hash: str | None,
) -> int:
    """Before the STOR: the file about to lie under ``path`` is ours to take away (spec §2).

    Replaces every row of the printer whose ``path`` or ``moving_to`` is this path: the file under it
    was just removed by this dispatch's ``_clear_remote_name``.
    """
    table = _table()
    async with _session() as db:
        await db.execute(
            delete(table).where(
                table.c.printer_id == printer_id,
                table.c.storage == storage,
                or_(table.c.path == path, table.c.moving_to == path),
            )
        )
        result = await db.execute(
            insert(table).values(
                printer_id=printer_id,
                storage=storage,
                path=path,
                state=STAGED,
                archive_id=archive_id,
                archive_identity=archive_identity,
                source_hash=source_hash,
                content_hash=content_hash,
                proof_void=False,
                superseded=False,
                person_closed=False,
                updated_at=_now(),
            )
        )
        await db.commit()
        return int(result.inserted_primary_key[0])


async def record_upload_proof(record_id: int, entry, local_size: int) -> bool:
    """The baseline, once: only when the listing shows the size of the file we sent (spec §2)."""
    if not isinstance(entry, dict) or entry.get("size") != local_size:
        return False
    if entry.get("mtime_quality") not in PROOF_QUALITIES or entry.get("mtime") is None:
        return False
    table = _table()
    async with _session() as db:
        result = await db.execute(
            update(table)
            .where(table.c.id == record_id, table.c.proof_size.is_(None), table.c.proof_void.is_(False))
            .values(
                proof_size=local_size,
                proof_mtime=entry["mtime"],
                proof_mtime_quality=entry["mtime_quality"],
                updated_at=_now(),
            )
        )
        await db.commit()
        return result.rowcount == 1


def _expectation(table, expect: dict):
    clauses = []
    for name, value in expect.items():
        column = table.c[name]
        clauses.append(column.is_(None) if value is None else column == value)
    return clauses


async def cas(record_id: int, *, expect: dict, **values) -> bool:
    """``UPDATE … WHERE id AND <expect>``: true when this writer's expectation still held."""
    table = _table()
    async with _session() as db:
        result = await db.execute(
            update(table)
            .where(table.c.id == record_id, *_expectation(table, expect))
            .values(**values, updated_at=_now())
        )
        await db.commit()
        return result.rowcount == 1


async def drop(record_id: int, *, expect: dict | None = None) -> bool:
    """The record goes with its file."""
    table = _table()
    async with _session() as db:
        result = await db.execute(delete(table).where(table.c.id == record_id, *_expectation(table, expect or {})))
        await db.commit()
        return result.rowcount == 1


async def load(record_id: int):
    from backend.app.models.printer_file_record import PrinterFileRecord

    async with _session() as db:
        return await db.get(PrinterFileRecord, record_id)


async def record_for_archive(db, printer_id: int, archive_id: int, archive_identity: str | None):
    """The record of this execution on this printer, pinned by the archive's ``recovery_identity``."""
    from backend.app.models.printer_file_record import PrinterFileRecord

    identity = (
        PrinterFileRecord.archive_identity.is_(None)
        if archive_identity is None
        else PrinterFileRecord.archive_identity == archive_identity
    )
    return (
        (
            await db.execute(
                select(PrinterFileRecord)
                .where(
                    PrinterFileRecord.printer_id == printer_id,
                    PrinterFileRecord.archive_id == archive_id,
                    identity,
                )
                .order_by(PrinterFileRecord.id.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )


# ---------------------------------------------------------------------------
# The hold (spec §3): an advisory over-estimate. A wrong «hold» costs room in /cache, a wrong
# «release» an ordinary upload.
# ---------------------------------------------------------------------------


async def _own_archive(db, record):
    """The record's archive when it is still the same execution (an id can be issued again)."""
    from backend.app.models.archive import PrintArchive

    if record.archive_id is None:
        return None
    archive = await db.get(PrintArchive, record.archive_id)
    if archive is None or getattr(archive, "recovery_identity", None) != record.archive_identity:
        return None
    return archive


async def holds(db, printer_id: int, record) -> bool:
    """Whether another job of this printer needs the record's file (spec §3)."""
    from backend.app.models.auto_queue import AutoQueueItem
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer import Printer
    from backend.app.models.printer_queue import PrinterQueue
    from backend.app.models.queue_source import QueueSource
    from backend.app.services import order_auto_eject, plate_hold
    from backend.app.services.print_execution import repeat_refusal_code
    from backend.app.services.printer_manager import printer_manager
    from backend.app.utils.model_compatibility import model_compatibility
    from backend.app.utils.printer_models import normalize_model_name

    printer = await db.get(Printer, printer_id)
    if printer is None:
        return False

    if record.source_hash:
        pending_here = await db.scalar(
            select(PrintQueueItem.id)
            .join(PrinterQueue, PrintQueueItem.queue_id == PrinterQueue.id)
            .join(QueueSource, PrintQueueItem.queue_source_id == QueueSource.id)
            .where(
                PrinterQueue.printer_id == printer_id,
                PrintQueueItem.status == "pending",
                QueueSource.sha256 == record.source_hash,
            )
            .limit(1)
        )
        if pending_here is not None:
            return True
        # The router's own comparison (auto_queue_eligibility.printers_for_item), read as an over-estimate:
        # only a verdict of «incompatible» lets go of the file.
        model = printer_manager.effective_model_for(printer_id, printer.model)
        targets = (
            await db.execute(
                select(AutoQueueItem.target_model)
                .join(QueueSource, AutoQueueItem.queue_source_id == QueueSource.id)
                .where(AutoQueueItem.status == "pending", QueueSource.sha256 == record.source_hash)
            )
        ).scalars()
        for target in targets:
            if target is None or model_compatibility(normalize_model_name(target) or target, model) != "incompatible":
                return True

    archive = await _own_archive(db, record)
    if archive is None:
        return False
    own = (
        (
            await db.execute(
                select(PrintQueueItem)
                .where(PrintQueueItem.archive_id == archive.id)
                .order_by(PrintQueueItem.id.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if (
        own is not None
        and own.status == "printing"
        and repeat_refusal_code(own) is None
        and (printer.require_plate_clear or order_auto_eject.archive_mode(archive))
    ):
        return True
    if printer_manager.is_awaiting_plate_clear(printer_id) is not True:
        return False
    waiting = await plate_hold.waiting_row(db, printer_id)
    return waiting is not None and waiting.archive_id == archive.id and repeat_refusal_code(waiting) is None
