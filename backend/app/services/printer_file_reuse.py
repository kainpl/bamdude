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
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial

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


def stored_time(value):
    """A listed time as the table keeps it: naive UTC (the tunnel lists an aware instant, the card a wall time)."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def proof_holds(record, entry: dict | None) -> bool:
    """Whether the listing ``entry`` still shows the bytes our upload left (spec §2)."""
    if entry is None or record.proof_void or record.proof_size is None or record.proof_mtime is None:
        return False
    if record.proof_mtime_quality not in PROOF_QUALITIES:
        return False
    return (
        entry.get("size") == record.proof_size
        and entry.get("mtime_quality") == record.proof_mtime_quality
        and stored_time(entry.get("mtime")) == stored_time(record.proof_mtime)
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
#: printer id -> how many movers are waiting for that lock (a try never queues behind one).
_waiting: dict[int, int] = {}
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
    if timeout is not None and timeout <= 0:
        # Only a try: a waiter just woken by a release has not run yet, and ``acquire`` would queue behind it.
        if not lock.locked() and not _waiting.get(printer_id):
            await lock.acquire()
            acquired = True
    else:
        _waiting[printer_id] = _waiting.get(printer_id, 0) + 1
        try:
            if timeout is None:
                await lock.acquire()
            else:
                await asyncio.wait_for(lock.acquire(), timeout)
            acquired = True
        except TimeoutError:
            acquired = False
        finally:
            _waiting[printer_id] -= 1
            if not _waiting[printer_id]:
                del _waiting[printer_id]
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


async def note_live_end(printer_id: int, archive_id: int, archive_identity: str | None = None) -> None:
    """``on_print_complete`` of this run: its record's end is proven (spec §4, §7 (a)).

    ``archive_identity``, when known, pins the execution: an archive id can be issued again.
    """
    table = _table()
    where = [table.c.printer_id == printer_id, table.c.archive_id == archive_id, table.c.state == STARTED]
    if archive_identity is not None:
        where.append(table.c.archive_identity == archive_identity)
    async with _session() as db:
        await db.execute(update(table).where(*where).values(state=ENDED, updated_at=_now()))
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


async def note_refused_start(record_id: int, archive_id: int | None) -> None:
    """The printer would not start these bytes: they are never reused (any doubt is an upload, spec §2 goal 4)."""
    expect = {} if archive_id is None else {"archive_id": archive_id}
    if await cas(record_id, expect=expect, proof_void=True):
        logger.info("Record %s: the printer refused to start its file; it is not reused", record_id)


async def drop_unwritten(record_id: int) -> bool:
    """The guard refused our STOR: the file under the name is not ours, and its obligation goes."""
    return await drop(record_id, expect={"state": STAGED, "proof_size": None})


async def note_person_closed(db, archive_id: int, archive_identity: str | None = None) -> None:
    """A person closed this attempt through Info (``close_interrupted_attempt``): its end is proven (§7 (c)).

    In the caller's transaction; ``archive_identity``, when known, pins the execution.
    """
    table = _table()
    where = [table.c.archive_id == archive_id]
    if archive_identity is not None:
        where.append(table.c.archive_identity == archive_identity)
    await db.execute(update(table).where(*where).values(person_closed=True, updated_at=_now()))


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
                proof_mtime=stored_time(entry["mtime"]),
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


# ---------------------------------------------------------------------------
# The file operations (spec §2, §5-§8). ``repair``, ``park`` and ``delete_owned`` need the caller to
# hold the printer's lock; ``take_for_dispatch``, ``upload_obligation``, ``settle_unstarted`` and
# ``sweep_printer`` take it themselves. Every command goes through ``gate(path)`` -- the file guard,
# asked in the FTP lane right before the command.
# ---------------------------------------------------------------------------

EXTERNAL = "external"
INTERNAL = "internal"

#: What a listing said about one path: an entry, nothing there, or no answer at all.
UNREADABLE = "unreadable"


@dataclass(frozen=True)
class PrinterFiles:
    """Where one printer's files are reached: the card over FTP, or internal storage through its tunnel."""

    printer_id: int
    storage: str
    ip: str
    access_code: str
    model: str | None
    timeout: float | None = None
    transport: object | None = None
    #: The card's FTP calls; ``None`` is ``bambu_ftp``. The dispatcher hands in its own module's
    #: calls, so everything it sends to a printer goes through one set of names.
    ftp: object | None = None

    @classmethod
    def for_printer(cls, printer, storage: str, *, timeout: float | None = None) -> PrinterFiles:
        transport = None
        if storage == INTERNAL:
            from backend.app.services.printer_files.factory import transport_for

            transport = transport_for(printer, storage)
        return cls(printer.id, storage, printer.ip_address, printer.access_code, printer.model, timeout, transport)


class RecordedGate:
    """``gate(path)`` that remembers whether it refused: only a recorded refusal proves a command never ran.

    ``rename_file_async`` answers ``False`` both for a refusal before the command and for an error in
    the middle of it, so a step that did not record the refusal itself does not know the outcome.
    """

    def __init__(self, gate: Callable[[str], Callable[[], bool]]) -> None:
        self._gate = gate
        self.refused = False

    def __call__(self, path: str) -> Callable[[], bool]:
        check = self._gate(path)

        def run() -> bool:
            if check():
                return True
            self.refused = True
            return False

        return run


def _name(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1]


class BambuFtp:
    """The card's three FTP calls, looked up in ``bambu_ftp`` when they are made."""

    @staticmethod
    def _module():
        from backend.app.services import bambu_ftp

        return bambu_ftp

    async def list_checked(self, target: PrinterFiles, directory: str):
        return await self._module().list_files_checked_async(
            target.ip, target.access_code, directory, socket_timeout=target.timeout, printer_model=target.model
        )

    async def rename(self, target: PrinterFiles, src: str, dst: str, may_run):
        return await self._module().rename_file_async(
            target.ip,
            target.access_code,
            src,
            dst,
            socket_timeout=target.timeout,
            printer_model=target.model,
            may_run=may_run,
        )

    async def delete(self, target: PrinterFiles, path: str, may_run):
        return await self._module().delete_file_async(
            target.ip,
            target.access_code,
            path,
            socket_timeout=target.timeout,
            printer_model=target.model,
            may_run=may_run,
        )


_BAMBU_FTP = BambuFtp()


def _ftp(target: PrinterFiles):
    return target.ftp if target.ftp is not None else _BAMBU_FTP


def entry_named(entries, path: str) -> dict | None:
    """The file ``path`` names in one directory's listing, or ``None``."""
    name = _name(path)
    for entry in entries:
        if entry.get("name") == name and not entry.get("is_directory"):
            return entry
    return None


async def list_entry(target: PrinterFiles, path: str) -> dict | None | str:
    """The listed ``{size, mtime, mtime_quality}`` of ``path``, ``None`` when it is not there, or ``UNREADABLE``."""
    name = _name(path)
    try:
        if target.storage == INTERNAL:
            for entry in await target.transport.list_files("/"):
                if entry.name == name and not entry.is_directory:
                    return {
                        "size": entry.size,
                        "mtime": entry.mtime,
                        "mtime_quality": entry.mtime_quality,
                        "path": entry.path,
                    }
            return None
        directory = path.rsplit("/", 1)[0] or "/"
        entries, answered = await _ftp(target).list_checked(target, directory)
    except Exception as exc:  # noqa: BLE001 -- an unreachable printer is no answer, never a failure of ours
        logger.info("Printer %s: listing for %s failed (%s)", target.printer_id, path, exc)
        return UNREADABLE
    if not answered:
        return UNREADABLE
    return entry_named(entries, path)


async def _rename(target: PrinterFiles, src: str, dst: str, gate) -> bool | None:
    return await _ftp(target).rename(target, src, dst, gate(dst))


async def _delete(target: PrinterFiles, path: str, gate) -> bool:
    """Delete one file; true when it is gone (deleted now or not there)."""
    from backend.app.services.bambu_ftp import DeleteResult

    if target.storage == INTERNAL:
        entry = await list_entry(target, path)
        if entry == UNREADABLE:
            return False
        if entry is None:
            return True
        result = await target.transport.delete(entry["path"], may_run=gate(entry["path"]))
    else:
        result = await _ftp(target).delete(target, path, gate(path))
    return result in (DeleteResult.DELETED, DeleteResult.NOT_FOUND)


async def _move_row(record_id: int, *, expect: dict, path: str, **values) -> bool:
    """CAS the record onto ``path``: the row another file left under that path goes in the same transaction.

    Used only by a step that has just moved this record's file to ``path`` (or found it there): the
    older row names a file that is no longer under it (spec §2, «Переходи»).
    """
    table = _table()
    async with _session() as db:
        row = (await db.execute(select(table).where(table.c.id == record_id))).first()
        if row is None:
            return False
        await db.execute(
            delete(table).where(
                table.c.printer_id == row.printer_id,
                table.c.storage == row.storage,
                table.c.path == path,
                table.c.id != record_id,
            )
        )
        result = await db.execute(
            update(table)
            .where(table.c.id == record_id, *_expectation(table, expect))
            .values(path=path, **values, updated_at=_now())
        )
        if result.rowcount != 1:
            await db.rollback()
            return False
        await db.commit()
        return True


async def _void(record_id: int) -> None:
    await cas(record_id, expect={}, proof_void=True)


def _mismatch(record, entry) -> bool:
    """A listed file that is not the one our baseline saw (a failed listing is never one)."""
    return isinstance(entry, dict) and record.proof_size is not None and not proof_holds(record, entry)


async def repair(target: PrinterFiles, record_id: int, *, gate) -> None:
    """Settle a ``moving_to`` left by a dead or failed step: list both paths and apply the repair table."""
    record = await load(record_id)
    if record is None or record.moving_to is None:
        return
    paths = {record.path, record.moving_to}
    root = next((p for p in paths if not _is_cache_path(p)), None)
    cache = next((p for p in paths if _is_cache_path(p)), None)
    in_root = await list_entry(target, root) if root else None
    in_cache = await list_entry(target, cache) if cache else None
    if UNREADABLE in (in_root, in_cache):
        logger.info("Printer %s: repair of %s waits, the listing failed", target.printer_id, record.path)
        return
    decision = repair_decision(record, in_root=isinstance(in_root, dict), in_cache=isinstance(in_cache, dict))
    expect = {"path": record.path, "moving_to": record.moving_to}
    if decision.path is None:
        await drop(record_id, expect=expect)
        logger.info("Printer %s: record of %s goes, its file is on neither path", target.printer_id, record.path)
        return
    if decision.delete_cache_copy and cache and not await _delete(target, cache, gate):
        # The copy stays: so does the record of it, and the next repair tries again.
        logger.info("Printer %s: repair of %s waits, %s was not deleted", target.printer_id, record.path, cache)
        return
    values = {"moving_to": None}
    if decision.state is not None:
        values["state"] = decision.state
    if decision.void:
        values["proof_void"] = True
    if not await _move_row(record_id, expect=expect, path=decision.path, **values):
        logger.info("Printer %s: repair of %s lost to a newer write", target.printer_id, record.path)
        return
    logger.info(
        "Printer %s: repaired record %s -> %s (%s)", target.printer_id, record_id, decision.path, values.get("state")
    )


async def _rows(printer_id: int, storage: str, *paths: str):
    from backend.app.models.printer_file_record import PrinterFileRecord

    async with _session() as db:
        return (
            (
                await db.execute(
                    select(PrinterFileRecord).where(
                        PrinterFileRecord.printer_id == printer_id,
                        PrinterFileRecord.storage == storage,
                        or_(PrinterFileRecord.path.in_(paths), PrinterFileRecord.moving_to.in_(paths)),
                    )
                )
            )
            .scalars()
            .all()
        )


async def _repair_paths(target: PrinterFiles, gate, *paths: str) -> None:
    for row in await _rows(target.printer_id, target.storage, *paths):
        if row.moving_to is not None:
            await repair(target, row.id, gate=gate)


async def _row_at(printer_id: int, storage: str, path: str):
    from backend.app.models.printer_file_record import PrinterFileRecord

    async with _session() as db:
        return (
            (
                await db.execute(
                    select(PrinterFileRecord).where(
                        PrinterFileRecord.printer_id == printer_id,
                        PrinterFileRecord.storage == storage,
                        PrinterFileRecord.path == path,
                    )
                )
            )
            .scalars()
            .first()
        )


def _could_be_these_bytes(record, content_hash: str) -> bool:
    """Asked before any listing: a record of other bytes, or with no proof, is never taken."""
    return (
        record.content_hash == content_hash
        and record.proof_size is not None
        and not record.proof_void
        and record.moving_to is None
    )


def _unlike_these_bytes(record, content_hash: str) -> str:
    """Why ``_could_be_these_bytes`` said no, for the log."""
    if record.moving_to is not None:
        return "an earlier move of our file is not settled"
    if record.content_hash != content_hash:
        return "our file under this name holds other bytes"
    if record.proof_void:
        return "our file there is no longer trusted: it changed, or the printer refused to start it"
    return "our last upload of it could not be confirmed by the printer's listing"


def _changed(record, entry: dict) -> str:
    return (
        "the file there is not the one we uploaded: "
        f"{entry.get('size')} bytes, {entry.get('mtime')} ({entry.get('mtime_quality')}) listed, "
        f"{record.proof_size} bytes, {record.proof_mtime} ({record.proof_mtime_quality}) recorded"
    )


def _uploads(target: PrinterFiles, root: str, archive_id: int, reason: str) -> None:
    """The one log line that says why a dispatch uploads; a refusal of the file guard is not an upload."""
    logger.info("Printer %s: %s is uploaded for archive %s – %s", target.printer_id, root, archive_id, reason)


_NO_RECORD = "no earlier upload of ours is recorded there (the first one, or deleted since)"
_NO_LISTING = "the printer did not list its files"
_NOT_THERE = "our earlier upload is no longer there"
_RECORD_MOVED = "the record of our file changed meanwhile"


def _for_this_run(job_archive_id: int, archive_identity, source_hash) -> dict:
    return {
        "archive_id": job_archive_id,
        "archive_identity": archive_identity,
        "source_hash": source_hash,
        "superseded": False,
        "person_closed": False,
    }


async def take_for_dispatch(
    target: PrinterFiles,
    *,
    name: str,
    job_archive_id: int,
    archive_identity: str | None,
    source_hash: str | None,
    content_hash: str,
    gate,
) -> int | None:
    """Spec §5.3-§5.7: the record id when this dispatch takes our file already on the printer, else ``None``.

    Never raises for a doubt about the content: every doubt is the ordinary upload. A refusal of the
    file guard is no doubt -- the dispatcher's gate keeps it, and the dispatch ends as an upload would.
    Every doubt names itself in the log (``_uploads``).
    """
    root, cache = root_path(name), cache_path(name)
    this_run = _for_this_run(job_archive_id, archive_identity, source_hash)
    uploads = partial(_uploads, target, root, job_archive_id)
    async with printer_lock(target.printer_id, timeout=None):
        if target.storage == INTERNAL:
            return await _take_internal(target, root, content_hash, this_run)
        await _repair_paths(target, gate, root, cache)
        if getattr(gate, "refused", None):
            return None

        record = await _row_at(target.printer_id, target.storage, root)
        if record is not None and not _could_be_these_bytes(record, content_hash):
            # An upload of other bytes, or of no proof, writes over it.
            return uploads(_unlike_these_bytes(record, content_hash))
        absent = _NO_RECORD
        if record is not None:
            entry = await list_entry(target, root)
            if entry == UNREADABLE:
                return uploads(_NO_LISTING)
            if isinstance(entry, dict):
                # §5.6: the previous cleanup has not got to it yet -- taken where it lies.
                if _mismatch(record, entry):
                    await _void(record.id)
                    return uploads(_changed(record, entry))
                if record.content_hash != content_hash or not proof_holds(record, entry):
                    return uploads(_unlike_these_bytes(record, content_hash))
                taken = await cas(
                    record.id,
                    expect={"path": root, "moving_to": None, "state": record.state, "archive_id": record.archive_id},
                    state=STAGED,
                    **this_run,
                )
                if taken:
                    logger.info("Printer %s: %s taken in place for archive %s", target.printer_id, root, job_archive_id)
                    return record.id
                return uploads(_RECORD_MOVED)
            # Not in the root: a cleanup without our record may have moved it between two listings.
            found = await list_entry(target, cache)
            if found == UNREADABLE:
                return uploads(_NO_LISTING)
            if found is None:
                absent = _NOT_THERE
                await drop(record.id, expect={"path": root, "moving_to": None})
            elif not await _move_row(record.id, expect={"path": root, "moving_to": None}, path=cache, state=PARKED):
                return uploads(_RECORD_MOVED)

        record = await _row_at(target.printer_id, target.storage, cache)
        if record is None:
            return uploads(absent)
        if not _could_be_these_bytes(record, content_hash):
            return uploads(_unlike_these_bytes(record, content_hash))
        entry = await list_entry(target, cache)
        if entry == UNREADABLE:
            return uploads(_NO_LISTING)
        if entry is None:
            await drop(record.id, expect={"path": cache, "moving_to": None})
            return uploads(_NOT_THERE)
        if _mismatch(record, entry):
            await _void(record.id)
            return uploads(_changed(record, entry))
        if record.content_hash != content_hash or not proof_holds(record, entry):
            return uploads(_unlike_these_bytes(record, content_hash))
        return await _return_to_root(target, record, root, cache, this_run, gate)


async def _return_to_root(target, record, root, cache, this_run, gate) -> int | None:
    """§5.5: the write-ahead, the RENAME through the dispatch gate, the record in the root."""
    previous = {"archive_id": record.archive_id, "archive_identity": record.archive_identity}
    ahead = await cas(
        record.id,
        expect={"path": cache, "moving_to": None, "state": PARKED},
        moving_to=root,
        archive_id=this_run["archive_id"],
        archive_identity=this_run["archive_identity"],
    )
    if not ahead:
        # The write-ahead lost: no RENAME, the ordinary upload.
        return _uploads(target, root, this_run["archive_id"], _RECORD_MOVED)
    step = RecordedGate(gate)
    try:
        moved = await _rename(target, cache, root, step)
    except Exception as exc:  # noqa: BLE001 -- an unknown outcome, settled by the listing below
        logger.info("Printer %s: return of %s failed (%s)", target.printer_id, cache, exc)
        moved = False
    if moved is True:
        if await _move_row(
            record.id, expect={"path": cache, "moving_to": root}, path=root, state=STAGED, moving_to=None, **this_run
        ):
            logger.info(
                "Printer %s: %s returned to %s for archive %s", target.printer_id, cache, root, this_run["archive_id"]
            )
            return record.id
    elif moved is False and step.refused:
        await cas(record.id, expect={"path": cache, "moving_to": root}, moving_to=None, **previous)
        return None
    await repair(target, record.id, gate=gate)
    return _uploads(target, root, this_run["archive_id"], "our file could not be moved back from the cache folder")


async def _take_internal(target, root, content_hash, this_run) -> int | None:
    """§5.7: internal storage keeps the file in place; the command names it ``brtc://emmc/<name>``."""
    uploads = partial(_uploads, target, root, this_run["archive_id"])
    record = await _row_at(target.printer_id, target.storage, root)
    if record is None:
        return uploads(_NO_RECORD)
    if not _could_be_these_bytes(record, content_hash):
        return uploads(_unlike_these_bytes(record, content_hash))
    entry = await list_entry(target, root)
    if entry == UNREADABLE:
        return uploads(_NO_LISTING)
    if entry is None:
        await drop(record.id, expect={"path": root})
        return uploads(_NOT_THERE)
    if _mismatch(record, entry):
        await _void(record.id)
        return uploads(_changed(record, entry))
    if record.content_hash != content_hash or not proof_holds(record, entry):
        return uploads(_unlike_these_bytes(record, content_hash))
    if await cas(record.id, expect={"path": root, "state": record.state}, state=STAGED, **this_run):
        logger.info("Printer %s: internal %s taken for archive %s", target.printer_id, root, this_run["archive_id"])
        return record.id
    return uploads(_RECORD_MOVED)


@dataclass
class UploadObligation:
    target: PrinterFiles
    record_id: int
    path: str

    async def prove(self, local_size: int) -> bool:
        """The baseline from the listing right after our STOR (spec §2); a failed listing leaves none."""
        entry = await list_entry(self.target, self.path)
        proven = await record_upload_proof(self.record_id, entry if isinstance(entry, dict) else None, local_size)
        logger.info(
            "Printer %s: upload of %s %s", self.target.printer_id, self.path, "proven" if proven else "has no proof"
        )
        return proven


@asynccontextmanager
async def upload_obligation(
    target: PrinterFiles,
    *,
    name: str,
    job_archive_id: int,
    archive_identity: str | None,
    source_hash: str | None,
    content_hash: str | None,
) -> AsyncIterator[UploadObligation]:
    """Hold the printer's lock across the upload; the obligation is committed before the STOR (spec §2)."""
    path = root_path(name)
    async with printer_lock(target.printer_id, timeout=None):
        if target.storage == EXTERNAL:
            from backend.app.services import printer_file_guard

            await _repair_paths(
                target,
                lambda p: printer_file_guard.may_delete(target.printer_id, p, own_archive_id=job_archive_id),
                path,
                cache_path(name),
            )
        record_id = await write_upload_obligation(
            target.printer_id,
            target.storage,
            path,
            archive_id=job_archive_id,
            archive_identity=archive_identity,
            source_hash=source_hash,
            content_hash=content_hash,
        )
        yield UploadObligation(target, record_id, path)


async def park(target: PrinterFiles, record_id: int, *, gate, keep_unproven: bool) -> str:
    """Out of the root: ``parked`` / ``deleted`` / ``gone`` / ``kept`` / ``unknown``. Caller holds the lock.

    A file that is not ours any more by the proof is parked only with ``keep_unproven`` (the «keep
    the file» mode); otherwise it is deleted -- the root rule matters more than a repeat. A park
    that fails deletes the file (spec §4).
    """
    record = await load(record_id)
    if record is None:
        return "gone"
    if record.moving_to is not None:
        await repair(target, record_id, gate=gate)
        record = await load(record_id)
        if record is None:
            return "gone"
    if _is_cache_path(record.path):
        return "parked"
    if target.storage == INTERNAL:
        await cas(record_id, expect={"path": record.path}, state=PARKED)
        return "parked"
    root, cache = record.path, cache_path(record.path)
    entry = await list_entry(target, root)
    if entry == UNREADABLE:
        return "unknown"
    if entry is None:
        await drop(record_id, expect={"path": root, "moving_to": None})
        return "gone"
    if _mismatch(record, entry):
        await _void(record_id)
        record = await load(record_id)
    proven = record.proof_size is not None and not record.proof_void
    if not proven and not keep_unproven:
        return "deleted" if await delete_owned(target, record_id, gate=gate) else "unknown"

    ahead = await cas(
        record_id,
        expect={"path": root, "moving_to": None, "archive_id": record.archive_id},
        moving_to=cache,
    )
    if not ahead:
        return "unknown"  # another execution took the row: its file, not ours to move
    step = RecordedGate(gate)
    try:
        moved = await _rename(target, root, cache, step)
    except Exception as exc:  # noqa: BLE001 -- an unknown outcome, settled by the listing below
        logger.info("Printer %s: park of %s failed (%s)", target.printer_id, root, exc)
        moved = False
    if moved is True:
        if await _move_row(
            record_id, expect={"path": root, "moving_to": cache}, path=cache, state=PARKED, moving_to=None
        ):
            logger.info("Printer %s: %s parked in %s (archive %s)", target.printer_id, root, cache, record.archive_id)
            return "parked"
        await repair(target, record_id, gate=gate)
    elif moved is False and step.refused:
        await cas(record_id, expect={"path": root, "moving_to": cache}, moving_to=None)
        logger.info("Printer %s: %s stays, the file guard refused its park", target.printer_id, root)
        return "kept"
    else:
        await repair(target, record_id, gate=gate)
    after = await load(record_id)
    if after is None:
        return "gone"
    if _is_cache_path(after.path):
        return "parked"
    logger.info("Printer %s: park of %s failed -- deleting it", target.printer_id, root)
    return "deleted" if await delete_owned(target, record_id, gate=gate) else "unknown"


async def delete_owned(target: PrinterFiles, record_id: int, *, gate) -> bool:
    """Delete the record's file through the guard; the record goes with it. Caller holds the lock."""
    record = await load(record_id)
    if record is None:
        return True
    if record.moving_to is not None:
        await repair(target, record_id, gate=gate)
        record = await load(record_id)
        if record is None:
            return True
    try:
        gone = await _delete(target, record.path, gate)
    except Exception as exc:  # noqa: BLE001 -- the record stays and the next pass tries again
        logger.info("Printer %s: delete of %s failed (%s)", target.printer_id, record.path, exc)
        return False
    if not gone:
        logger.info("Printer %s: %s stays (delete refused or failed)", target.printer_id, record.path)
        return False
    await drop(record_id, expect={"path": record.path, "moving_to": None})
    logger.info("Printer %s: deleted %s (archive %s)", target.printer_id, record.path, record.archive_id)
    if target.storage == EXTERNAL and _is_cache_path(record.path):
        await _delete_print_parameters(target, record.path, gate)
    return True


async def _delete_print_parameters(target: PrinterFiles, path: str, gate) -> None:
    """The ``.bbl`` a park neutralised beside a parked file goes with it (the dispatcher's own match)."""
    name = _name(path)
    base = name[:-4] if name.endswith(".3mf") else name
    try:
        entries, answered = await _ftp(target).list_checked(target, "/cache")
        if not answered:
            return
        for entry in entries:
            fname = entry.get("name", "")
            if not entry.get("is_directory") and fname.endswith(f"_{base}.bbl"):
                await _delete(target, CACHE_PREFIX + fname, gate)
    except Exception as exc:  # noqa: BLE001 -- the next dispatch of the name clears it as before
        logger.info("Printer %s: the print parameters of %s stay (%s)", target.printer_id, path, exc)


async def _settle_unstarted_locked(target: PrinterFiles, record_id: int, gate) -> None:
    record = await load(record_id)
    if record is None:
        return
    if record.state == STARTED:
        await cas(record_id, expect={"state": STARTED, "archive_id": record.archive_id}, state=STAGED)
    if record.moving_to is not None:
        await repair(target, record_id, gate=gate)
    record = await load(record_id)
    if record is None or _is_cache_path(record.path):
        return
    if target.storage == INTERNAL:
        await cas(record_id, expect={"path": record.path}, state=PARKED)
        return
    if record.proof_size is not None and not record.proof_void:
        await park(target, record_id, gate=gate, keep_unproven=False)
    else:
        await delete_owned(target, record_id, gate=gate)


async def settle_unstarted(target: PrinterFiles, *, record_id: int, gate, archive_id: int | None = None) -> None:
    """Spec §6: the file of a dispatch whose start was never published -- proven parked, else deleted.

    ``archive_id``: the dispatch's own execution; a record another execution has taken since is not its to settle.
    """
    async with printer_lock(target.printer_id, timeout=None):
        if archive_id is not None:
            record = await load(record_id)
            if record is None or record.archive_id != archive_id:
                return
        await _settle_unstarted_locked(target, record_id, gate)


# ---------------------------------------------------------------------------
# The printer sweep (spec §7-§8): only tries the lock, acts only with the guard's leave.
# ---------------------------------------------------------------------------


async def _printer_records(printer_id: int):
    from backend.app.models.printer_file_record import PrinterFileRecord

    async with _session() as db:
        return (
            (
                await db.execute(
                    select(PrinterFileRecord)
                    .where(PrinterFileRecord.printer_id == printer_id)
                    .order_by(PrinterFileRecord.id)
                )
            )
            .scalars()
            .all()
        )


async def _held(printer_id: int, record) -> bool:
    async with _session() as db:
        return await holds(db, printer_id, record)


async def after_print(target: PrinterFiles, record_id: int, *, gate, delete_mode: bool) -> str:
    """As after a print (spec §4), for a record whose run has a proven end. Caller holds the lock."""
    record = await load(record_id)
    if record is None:
        return "gone"
    held = await _held(target.printer_id, record)
    if target.storage == INTERNAL:
        if held or not delete_mode:
            await cas(record_id, expect={"path": record.path}, state=PARKED)
            return "parked"
        return "deleted" if await delete_owned(target, record_id, gate=gate) else "unknown"
    if held:
        return await park(target, record_id, gate=gate, keep_unproven=not delete_mode)
    if delete_mode:
        return "deleted" if await delete_owned(target, record_id, gate=gate) else "unknown"
    return await park(target, record_id, gate=gate, keep_unproven=True)


async def settle_after_print(
    printer,
    record_id: int,
    *,
    archive_id: int,
    archive_identity: str | None,
    gate,
    delete_mode: bool,
    timeout: float,
) -> str | None:
    """The post-print cleanup's step for its own record (spec §4); ``None`` = the lock did not come in time.

    The record is acted on only while it is still this execution's and its end is proven: a
    dispatch that took the file while the cleanup waited has made it another run's.
    """
    async with printer_lock(printer.id, timeout=timeout) as got:
        if not got:
            return None
        record = await load(record_id)
        if record is None:
            return "gone"
        if record.archive_id != archive_id or record.archive_identity != archive_identity:
            return "not_ours"
        if not (record.state in (ENDED, PARKED) or (record.state == STARTED and end_is_proven(record))):
            return "not_ended"
        target = PrinterFiles.for_printer(printer, record.storage)
        return await after_print(target, record_id, gate=gate, delete_mode=delete_mode)


async def sweep_printer(printer_id: int) -> None:
    """Settle what this printer's records still owe; skip the printer when its lock is held."""
    from backend.app.models.printer import Printer
    from backend.app.services import printer_file_guard

    async with printer_lock(printer_id, timeout=0) as got:
        if not got:
            logger.debug("Printer %s: file sweep skipped, a move holds the lock", printer_id)
            return
        refusal = printer_file_guard.wide_refusal(printer_id)
        if refusal is not None:
            logger.debug("Printer %s: file sweep waits (%s)", printer_id, refusal)
            return
        async with _session() as db:
            printer = await db.get(Printer, printer_id)
        if printer is None:
            return
        delete_mode = bool(getattr(printer, "cleanup_after_print", True))

        def gate(path: str):
            return printer_file_guard.may_delete(printer_id, path)

        targets: dict[str, PrinterFiles] = {}
        for record in await _printer_records(printer_id):
            if printer_file_guard.wide_refusal(printer_id) is not None:
                return  # a dispatch reserved a name, or a print began, while we were at it
            target = targets.get(record.storage)
            if target is None:
                target = targets[record.storage] = PrinterFiles.for_printer(printer, record.storage)
            try:
                await _sweep_record(target, record, gate=gate, delete_mode=delete_mode)
            except Exception:  # noqa: BLE001 -- one record's failure never stops the others
                logger.exception("Printer %s: file sweep of record %s failed", printer_id, record.id)


async def _sweep_record(target: PrinterFiles, record, *, gate, delete_mode: bool) -> None:
    if record.moving_to is not None:
        await repair(target, record.id, gate=gate)
        record = await load(record.id)
        if record is None:
            return
    if record.state == STAGED and not _is_cache_path(record.path):
        await _settle_unstarted_locked(target, record.id, gate)
    elif record.state == ENDED or (record.state == STARTED and end_is_proven(record)):
        await after_print(target, record.id, gate=gate, delete_mode=delete_mode)
    elif record.state == PARKED and delete_mode and not await _held(target.printer_id, record):
        await delete_owned(target, record.id, gate=gate)


def spawn_sweep(printer_id: int) -> None:
    """Start this printer's sweep in the background unless one is already running."""
    running = _idle_tasks.get(printer_id)
    if running is not None and not running.done():
        return
    task = asyncio.get_running_loop().create_task(sweep_printer(printer_id), name=f"printer-file-sweep-{printer_id}")
    _idle_tasks[printer_id] = task

    def _done(finished: asyncio.Task) -> None:
        if _idle_tasks.get(printer_id) is finished:
            del _idle_tasks[printer_id]

    task.add_done_callback(_done)


async def printers_with_work() -> list[int]:
    """One cheap query: printers whose records still owe a step (a kept parked file owes none)."""
    from backend.app.models.printer import Printer
    from backend.app.models.printer_file_record import PrinterFileRecord as R

    owes = or_(
        R.moving_to.is_not(None),
        R.state.in_((STAGED, ENDED)),
        and_(R.state == STARTED, or_(R.superseded.is_(True), R.person_closed.is_(True))),
        and_(R.state == PARKED, Printer.cleanup_after_print.is_not(False)),
    )
    async with _session() as db:
        return list(
            (
                await db.execute(
                    select(R.printer_id)
                    .join(Printer, Printer.id == R.printer_id)
                    .where(owes)
                    .distinct()
                    .order_by(R.printer_id)
                )
            ).scalars()
        )


async def schedule_sweeps() -> None:
    """The scheduler's tick: spawn the sweep of every printer with work; never waits for one."""
    for printer_id in await printers_with_work():
        spawn_sweep(printer_id)


async def cancel_sweeps() -> None:
    """Shutdown: cancel the running sweeps and wait for them to end."""
    tasks = [task for task in _idle_tasks.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _idle_tasks.clear()


# ---------------------------------------------------------------------------
# The table's life (spec §10): it follows the printer and the database it describes.
# ---------------------------------------------------------------------------


async def forget_printer(db, printer_id: int) -> None:
    """The printer is deleted: its records go in the delete's transaction (SQLite keeps foreign keys off).

    Its files on the printer stay as they lie; they are no longer ours to settle.
    """
    table = _table()
    await db.execute(delete(table).where(table.c.printer_id == printer_id))


def clear_in_prepared_copy(path) -> None:
    """In the restore's prepared SQLite copy: every record goes (a file in a worker thread, ``_file_work``).

    A backup knows nothing of what lies on the printers now; a record from it would name a file
    another print may have put there since. A copy from before the table has nothing to clear.
    """
    import sqlite3

    conn = sqlite3.connect(path)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'printer_file_records'"
        ).fetchone()
        if exists is None:
            return
        with conn:
            conn.execute("DELETE FROM printer_file_records")
        logger.info("Restore: the printer file records of the restored database are cleared")
    finally:
        conn.close()
