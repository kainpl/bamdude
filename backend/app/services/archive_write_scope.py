"""Short, archive-scoped write guards shared by completion and archive facts.

Archive facts are edited from the archive page, the completion card and the
Telegram draft.  PostgreSQL needs an explicit transaction-scoped guard; SQLite
needs to obtain its sole writer before its authoritative read.  Call this
before loading the archive whose facts will be changed and keep filesystem,
MQTT and Telegram I/O outside the scope.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.lock_ledger import PRINT, before_lock, ledger
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart

_archive_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_archive_file_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


@asynccontextmanager
async def archive_write_scope(
    db: AsyncSession, archive_id: int, *, first: Callable[[], Awaitable[object]] | None = None
):
    """Serialize one archive's short fact mutation until the caller commits.

    The local lock closes the in-process SQLite window.  A file-backed SQLite
    deployment additionally obtains ``BEGIN IMMEDIATE`` before any
    authoritative read, so a second process cannot read a stale snapshot and
    later overwrite it.  PostgreSQL uses a transaction-scoped advisory lock;
    the row lock in :func:`load_active_archive_for_write` is the durable
    backstop and makes the order visible to normal SQL writers too.

    SQLite callers must enter before their first authoritative read.  If an
    explicit caller-owned transaction already exists, this helper preserves it;
    public archive-fact writers are responsible for taking that transaction
    before their own read.

    ``first`` takes the locks of a LOWER class the caller needs before the print's
    own (WS-13 E13 V04: the orders a print leaves or joins). It runs after the
    process lock and SQLite's writer, before PostgreSQL's archive guard and the
    caller's ``FOR UPDATE``; it may read, and the caller reads the archive again
    under the guard.
    """
    async with _archive_locks[archive_id]:
        dialect = db.get_bind().dialect.name
        if dialect == "sqlite" and not db.in_transaction():
            await db.execute(text("BEGIN IMMEDIATE"))
        # Otherwise the active transaction may be an explicit caller-owned write
        # transaction (safe), or a deferred read (unsafe).  SQLAlchemy cannot
        # distinguish those portably, so the public writers all enter before
        # reading and tests pin that discipline.
        if first is not None:
            await first()
        await archive_db_guard(db, archive_id)
        yield


def archive_process_lock(archive_id: int) -> asyncio.Lock:
    """The archive's in-process lock, for a writer that must take it BEFORE SQLite's writer because it takes
    other in-process locks first (``queue_ops.claim_lanes``): never entered on top of :func:`archive_write_scope`
    for the same archive -- the lock is not reentrant."""
    return _archive_locks[archive_id]


async def archive_db_guard(db: AsyncSession, archive_id: int) -> None:
    """The archive's database guard: PostgreSQL's transaction-scoped advisory lock (namespace 182, reserved for
    completion/archive fact writers); SQLite's writer is the caller's already."""
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(182, :archive_id)"), {"archive_id": archive_id})


@asynccontextmanager
async def archive_file_reference_scope(db: AsyncSession, file_path: str):
    """Serialize attach reuse with deletion's final shared-file refcount.

    Callers already own their archive scope, so the lock order is always
    archive-id then file-path.  SQLite's enclosing writer transaction is the
    cross-process guard; PostgreSQL needs a stable advisory key for rows that
    share bytes but not an archive id.
    """

    async with _archive_file_locks[file_path]:
        if db.get_bind().dialect.name == "postgresql":
            lock_key = int.from_bytes(hashlib.sha256(file_path.encode()).digest()[:8], "big", signed=True)
            await db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})
        yield


async def load_active_archive_for_write(db: AsyncSession, archive_id: int) -> PrintArchive | None:
    """Read the current non-trashed archive under :func:`archive_write_scope`."""
    return await locked_print(
        db,
        archive_id,
        select(PrintArchive)
        .where(PrintArchive.id == archive_id, PrintArchive.deleted_at.is_(None))
        .with_for_update()
        .execution_options(populate_existing=True),
    )


async def locked_print(db: AsyncSession, archive_id: int, statement):
    """Run ``statement`` — one print's ``SELECT … FOR UPDATE`` — as a lock of the protocol's
    PRINT class (WS-13 E13 V04): the order monitor sees it, so an order or a line taken
    after it is the programmer's error the monitor names. Returns the one object."""
    before_lock(db, "print_archives", archive_id, PRINT)
    found = (await db.execute(statement)).scalar_one_or_none()
    ledger(db).note("print_archives", archive_id, PRINT)
    return found


async def lock_order_prints(db: AsyncSession, project_id: int, *, wait: bool = True) -> None:
    """Every print of the order, held as :func:`lock_prints` holds them, and their part rows read fresh: a receipt
    writes on them what it takes (``print_pieces``). The caller holds the order's row, so none joins or leaves.

    ``wait=False`` for a door that holds prints already: a print of a lower id somebody else holds is not waited
    for – they may wait for one of ours – but refused (``product_gate.ProductBusy``). Whoever only writes a row
    that names one – a spool's usage, a pause – does not hold it so: only the part rows are written here."""
    prints = select(PrintArchive).where(PrintArchive.project_id == project_id)
    ids = list(await db.scalars(prints.with_only_columns(PrintArchive.id)))
    if wait:
        await lock_prints(db, ids)
    else:
        from backend.app.services.product_gate import lock_nowait

        await lock_nowait(db, PrintArchive.__table__, ids, key_share=True)
        await db.execute(prints.execution_options(populate_existing=True))
    await fresh_parts(db, project_id)


async def fresh_parts(db: AsyncSession, project_id: int) -> None:
    """The part rows of the order's prints as they are now, over what the session read before the prints were held."""
    prints = select(PrintArchive.id).where(PrintArchive.project_id == project_id)
    rows = select(PrintArchivePart).where(PrintArchivePart.archive_id.in_(prints))
    await db.execute(rows.execution_options(populate_existing=True))


async def lock_prints(db: AsyncSession, archive_ids, *, filed_under: int | None = None) -> list[PrintArchive]:
    """The prints a batch moves, ``FOR UPDATE`` in ascending id, read fresh (WS-13 E13 V04).

    After the orders they leave or join — the class order every exit keeps, so a batch and
    the archive editor never hold what the other waits for, and two batches never cross
    over their prints. ``filed_under``: only the prints still filed under that order."""
    ids = sorted({archive_id for archive_id in archive_ids if archive_id is not None})
    if not ids:
        return []
    for archive_id in ids:
        before_lock(db, "print_archives", archive_id, PRINT)
    statement = (
        select(PrintArchive)
        .where(PrintArchive.id.in_(ids))
        .order_by(PrintArchive.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if filed_under is not None:
        statement = statement.where(PrintArchive.project_id == filed_under)
    rows = list((await db.execute(statement)).scalars())
    for archive_id in ids:
        ledger(db).note("print_archives", archive_id, PRINT)
    return rows
