"""The files of a taken request, loaded in the background into the person's folder (spec drukarmy-orders, §2 and §3).

The one writer of ``drukarmy_file_copies``.

A copy is one person's library file of one of DrukArmy's. :func:`plan` says inside the order's
transaction which are missing and where they go; after the commit the runtime loads them one by one.
It holds the signed links, which live an hour, in memory only, and never a token: what was cut off
waits for its person, who asks for fresh links.

``waiting`` and ``loading`` are true only while this process holds the copy. Read at any other moment
they say that the work was cut off (:func:`copies`), so nothing has to be put right after a crash, a
restart or a restore.

DrukArmy changes a file after it was taken too. ``da_updated_at`` is the time of the version a copy has,
empty when its library file was changed by anybody else (:func:`not_theirs`), ``newest_at`` the time of the
one DrukArmy was seen to have (:func:`compare`). A newer one is loaded when its person asks and becomes the
next version of the same library file (``library_versions``); until then, and when it does not come, the
copy stays ``ready`` with the file it has, and ``error`` says why.

What a ready 3MF holds is read before it goes into the library and kept in the same transaction: from then on it
is a matter of ``drukarmy_unpack``.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import traceback
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core import database
from backend.app.core.permissions import Permission
from backend.app.core.websocket import ws_manager
from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyProduct, DrukArmyProductFile, DrukArmyVariant
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.user import User
from backend.app.services import drukarmy, drukarmy_catalog, drukarmy_folders, product_files
from backend.app.services.domain_authority import guard
from backend.app.services.drukarmy_lists import version_key
from backend.app.services.drukarmy_reading import SpecFile
from backend.app.services.library_file_preparation import Held, plate_objects
from backend.app.services.library_folder_access import FolderActor
from backend.app.services.library_helpers import detect_file_type, sync_system_tags
from backend.app.services.library_identity import LibraryIdentity
from backend.app.services.library_ingest import LibraryReadAccess, read_access, visible_clause
from backend.app.services.library_versions import VersionRefused, write_version
from backend.app.services.model_import import ensure_space, import_slot, new_staging_file, staging
from backend.app.utils.image_type import image_type

logger = logging.getLogger(__name__)

#: The system tag of a file DrukArmy took off (m341).
WITHDRAWN = "drukarmy_withdrawn"
MAX_FILE_BYTES = 512 * 1024 * 1024
_LONGEST_DOWNLOAD = 30 * 60.0
_HEAD_BYTES = 512
_PAGES = (b"<!doctype html", b"<html", b"<?xml")
_MARKUP = (".html", ".htm", ".xml", ".svg")
_PICTURE_ENDINGS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
#: Why what DrukArmy has now can be no version of the file here. True until its list says otherwise.
_NO_VERSION = ("unlisted", "other_type")
_REFUSED = {"version_folder_readonly": "refused", "share_changed_unscanned": "share_changed"}

type _Holds = list[Held] | None


@dataclass(frozen=True)
class Wanted:
    """A file to load."""

    copy_id: int
    name: str
    size: int | None  # as DrukArmy says
    url: str = field(repr=False)
    updated_at: datetime | None = None
    #: The library file this becomes the next version of.
    replaces: int | None = None


@dataclass(frozen=True)
class Job:
    """What one order waits for."""

    user_id: int
    authority: Any = field(repr=False)
    files: tuple[Wanted, ...] = ()
    #: Copy → the folder it goes to; also for a copy an earlier order is waiting for.
    folders: Mapping[int, int] = field(default_factory=dict)
    #: Library file → the variant's folder it lies in and the product's it belongs in now.
    moves: Mapping[int, tuple[int, int]] = field(default_factory=dict)
    #: The code of a product just made (``drukarmy_products.id``), and its pictures.
    da_product_id: int | None = None
    pictures: tuple[str, ...] = field(default=(), repr=False)


class _NotLoaded(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


# --- What an order needs ---------------------------------------------------------------


async def plan(
    db: AsyncSession,
    actor: FolderActor,
    authority: Any,
    files: Iterable[tuple[DrukArmyProductFile, SpecFile | None]],
    folders: Mapping[int | None, LibraryFolder],
    variant: DrukArmyVariant | None,
    *,
    newer: bool = False,
) -> Job:
    """The job of these files. ``folders`` – the variant's by its number, the product's own under None.
    A file without what is said of it now is one DrukArmy does not list any more. Flushes; :func:`start`
    the job after the commit.

    A copy that is in the library already is left alone, but for its place: what several variants
    need lies in the product's folder. It is moved there by :func:`start` too: the caller holds the
    product, and a library file is waited for before a product, never after it.
    ``newer`` – one that DrukArmy has changed since is loaded again.
    """
    user_id = actor.user.id
    listed: dict[int, tuple[DrukArmyProductFile, SpecFile | None]] = {}
    for row, said in files:
        listed.setdefault(row.id, (row, said))
    known = await _library_files(db, user_id, listed)
    of_variants = await drukarmy_folders.variant_folders(db, folders[None].id)
    access = await read_access(db, user_id=user_id)

    places: list[tuple[DrukArmyFileCopy, int]] = []
    moves: dict[int, tuple[int, int]] = {}
    wanted: list[tuple[DrukArmyFileCopy, DrukArmyProductFile, SpecFile, int | None]] = []
    for row, said in listed.values():
        alone = variant is not None and set(row.counts or {}) == {variant.set_key}
        folder = folders[variant.id if alone else None]
        copy, here = known.get(row.id, (None, None))
        if here is not None:
            if not alone and here.folder_id in of_variants and not here.is_external:
                moves[here.id] = (here.folder_id, folder.id)
            if newer and _copy(copy, here).can_update:
                copy.error = "withheld" if said.url is None else None if may_change(actor.user, here) else "no_right"
                if copy.error is None:
                    wanted.append((copy, row, said, here.id))
                    places.append((copy, folder.id))
            continue
        if copy is not None and file_runtime.holds(copy.id):
            places.append((copy, folder.id))
            continue
        state, error, theirs = "withheld", None, None
        if said is not None and _other_type(said, detect_file_type(row.library_name)):
            state, error = "failed", "other_type"
        elif said is not None and said.url is not None:
            theirs = await _in_folder(db, row, said, folder.id, access)
            state = "waiting" if theirs is None else "ready"
        if copy is None:
            copy = DrukArmyFileCopy(file_id=row.id, user_id=user_id)
            db.add(copy)
        copy.state, copy.error, copy.library_file_id = state, error, theirs
        copy.da_updated_at = copy.newest_at = said.updated_at if said else None
        if state == "waiting":
            wanted.append((copy, row, said, None))
            places.append((copy, folder.id))
    await db.flush()
    return Job(
        user_id=user_id,
        authority=authority,
        files=tuple(
            Wanted(copy.id, row.library_name, said.size, said.url, said.updated_at, replaces)
            for copy, row, said, replaces in wanted
        ),
        folders={copy.id: folder_id for copy, folder_id in places},
        moves=moves,
    )


async def start(db: AsyncSession, da_product_id: int, job: Job | None) -> None:
    """After the commit of what :func:`plan` was asked for: the files that are here find their place and their mark,
    and the ones that are not begin to load."""
    for file_id, (was, folder_id) in sorted(job.moves.items()) if job is not None else ():
        try:
            await _put(db, file_id, was, folder_id)
        except Exception:  # it lies where it was, and moves at the next look
            logger.exception("DrukArmy: library file %s was not moved to folder %s", file_id, folder_id)
            await db.rollback()
    await retag(db, da_product_id)
    if job is not None:
        file_runtime.submit(job)


async def _put(db: AsyncSession, file_id: int, was: int, folder_id: int) -> None:
    """Move a library file to another folder, unless somebody has moved or deleted it, or that folder, meanwhile.
    In a transaction of its own, that locks nothing else."""
    there = exists().where(LibraryFolder.id == folder_id)
    await db.execute(
        update(LibraryFile)
        .where(LibraryFile.id == file_id, LibraryFile.folder_id == was, LibraryFile.deleted_at.is_(None), there)
        .values(folder_id=folder_id)
    )
    await db.commit()


def may_change(user: User, file: LibraryFile) -> bool:
    """The right the library asks before a file takes a new version."""
    own = file.created_by_id == user.id and user.has_permission(Permission.LIBRARY_UPDATE_OWN)
    return own or user.has_permission(Permission.LIBRARY_UPDATE_ALL)


def _with_library_files():
    """Copies, each with its library file unless that one is gone or in the trash."""
    return (
        select(DrukArmyFileCopy, LibraryFile)
        .outerjoin(
            LibraryFile,
            and_(LibraryFile.id == DrukArmyFileCopy.library_file_id, LibraryFile.deleted_at.is_(None)),
        )
        .execution_options(populate_existing=True)
    )


async def _library_files(
    db: AsyncSession, user_id: int | None, file_ids: Iterable[int]
) -> dict[int, tuple[DrukArmyFileCopy, LibraryFile | None]]:
    """This person's copies."""
    rows = await db.execute(
        _with_library_files().where(DrukArmyFileCopy.user_id == user_id, DrukArmyFileCopy.file_id.in_(list(file_ids)))
    )
    return {copy.file_id: (copy, file) for copy, file in rows}


async def _in_folder(
    db: AsyncSession, row: DrukArmyProductFile, said: SpecFile, folder_id: int, access: LibraryReadAccess
) -> int | None:
    """A colleague's copy of the same version in the folder this one goes to: theirs is used."""
    if said.updated_at is None:
        return None
    return await db.scalar(
        LibraryFile.active()
        .with_only_columns(LibraryFile.id)
        .join(DrukArmyFileCopy, DrukArmyFileCopy.library_file_id == LibraryFile.id)
        .where(
            DrukArmyFileCopy.file_id == row.id,
            DrukArmyFileCopy.state == "ready",
            DrukArmyFileCopy.da_updated_at == said.updated_at,
            LibraryFile.folder_id == folder_id,
            visible_clause(access),
        )
        .order_by(LibraryFile.id)
        .limit(1)
    )


@dataclass(frozen=True)
class CopyState:
    """How a person's copy stands."""

    state: str
    error: str | None = None
    file: LibraryFile | None = None
    #: DrukArmy has another version than the library.
    newer: bool = False
    #: That one is on its way.
    updating: bool = False
    #: DrukArmy's version of the file here; None – it is not theirs, or nobody knows of which moment.
    updated_at: datetime | None = None

    @property
    def can_update(self) -> bool:
        return self.newer and not self.updating and self.error not in _NO_VERSION


def _copy(copy: DrukArmyFileCopy, file: LibraryFile | None) -> CopyState:
    if copy.state == "ready":
        if file is None:
            return CopyState("failed", "deleted")
        theirs, newest = copy.da_updated_at, copy.newest_at
        newer = newest is not None and (theirs is None or theirs < newest)
        return CopyState("ready", copy.error, file, newer, file_runtime.renews(copy.id), theirs)
    if copy.state in ("waiting", "loading") and not file_runtime.holds(copy.id):
        return CopyState("failed", "interrupted", file)
    return CopyState(copy.state, copy.error, file)


async def copies(db: AsyncSession, user_id: int | None, file_ids: Sequence[int]) -> dict[int, CopyState]:
    """This person's copies, by their files."""
    return {file_id: _copy(*found) for file_id, found in (await _library_files(db, user_id, file_ids)).items()}


async def everybodys(db: AsyncSession, file_ids: Sequence[int]) -> dict[int, dict[int, CopyState]]:
    """How everybody's copies of these files stand: file → person → copy."""
    out: dict[int, dict[int, CopyState]] = {file_id: {} for file_id in file_ids}
    for copy, file in await db.execute(_with_library_files().where(DrukArmyFileCopy.file_id.in_(list(file_ids)))):
        out[copy.file_id][copy.user_id] = _copy(copy, file)
    return out


@dataclass(frozen=True)
class Here:
    """A person's copy that lies in the library as DrukArmy has it, or had it."""

    updated_at: datetime
    library_file_id: int
    path: str
    file_hash: str | None


async def here(db: AsyncSession, file_ids: Iterable[int]) -> dict[tuple[int, int], Here]:
    """The copies of these files whose version is known: (file, person) → copy."""
    rows = await db.execute(
        _with_library_files().where(
            DrukArmyFileCopy.file_id.in_(sorted(file_ids)),
            DrukArmyFileCopy.state == "ready",
            DrukArmyFileCopy.da_updated_at.is_not(None),
        )
    )
    return {
        (copy.file_id, copy.user_id): Here(copy.da_updated_at, file.id, file.file_path, file.file_hash)
        for copy, file in rows
        if file is not None
    }


async def source_names(db: AsyncSession, library_file_ids: Sequence[int]) -> dict[int, str]:
    """What DrukArmy calls the files that came from it: library file → name."""
    rows = await db.execute(
        select(DrukArmyFileCopy.library_file_id, DrukArmyProductFile.library_name)
        .join(DrukArmyProductFile, DrukArmyProductFile.id == DrukArmyFileCopy.file_id)
        .where(DrukArmyFileCopy.library_file_id.in_(list(library_file_ids)))
    )
    return dict(rows.tuples().all())


async def detach_library_file(db: AsyncSession, file_id: int) -> None:
    """The library's file is gone for good (a file in the trash may still come back): the order says
    so and offers to load it again."""
    await db.execute(
        update(DrukArmyFileCopy)
        .where(DrukArmyFileCopy.library_file_id == file_id)
        .values(library_file_id=None, state="failed", error="deleted")
    )


# --- Whose version it is ----------------------------------------------------------------


async def compare(
    db: AsyncSession, user_id: int, files: Iterable[tuple[DrukArmyProductFile, SpecFile | None]]
) -> list[str]:
    """Keep beside this person's copies what DrukArmy has now; the names of those it has changed since it
    was last asked. Flushes."""
    said = {row.id: (row, now) for row, now in files}
    changed = []
    for file_id, (copy, here) in (await _library_files(db, user_id, said)).items():
        row, now = said[file_id]
        if here is None:  # it comes with what is said of it then
            continue
        no_version = "unlisted" if now is None else "other_type" if _other_type(now, here.file_type) else None
        if no_version or copy.error in _NO_VERSION:
            copy.error = no_version
        if now is None or now.updated_at is None:
            continue
        known, copy.newest_at = copy.newest_at, now.updated_at
        theirs = copy.da_updated_at
        if known is not None and known < now.updated_at and (theirs is None or theirs < now.updated_at):
            changed.append(row.library_name)
    await db.flush()
    return changed


def _other_type(now: SpecFile, file_type: str) -> bool:
    return detect_file_type(now.da_name) != file_type


async def is_theirs(db: AsyncSession, library_file_id: int) -> bool:
    """Whether a library file came from DrukArmy, whatever was made of it since."""
    return await db.scalar(select(exists().where(DrukArmyFileCopy.library_file_id == library_file_id)))


async def products_told(db: AsyncSession, library_file_id: int) -> set[int]:
    """The products a list of DrukArmy's asks for with this library file: their parts are said by the list and by
    what stands in the file (``drukarmy_unpack``), never guessed from its plates."""
    of = (
        select(DrukArmyProduct.product_id)
        .join(DrukArmyProductFile, DrukArmyProductFile.da_product_id == DrukArmyProduct.id)
        .join(DrukArmyFileCopy, DrukArmyFileCopy.file_id == DrukArmyProductFile.id)
    )
    of = of.where(DrukArmyFileCopy.library_file_id == library_file_id, DrukArmyProduct.product_id.is_not(None))
    return set(await db.scalars(of))


async def withdrawn(db: AsyncSession, library_file_id: int) -> bool:
    """Whether a library file is a copy of one DrukArmy took off. What a person put in its place is theirs."""
    of = select(DrukArmyFileCopy.id).join(DrukArmyProductFile, DrukArmyProductFile.id == DrukArmyFileCopy.file_id)
    of = of.where(
        DrukArmyFileCopy.library_file_id == library_file_id,
        DrukArmyFileCopy.da_updated_at.is_not(None),
        DrukArmyProductFile.withdrawn.is_(True),
    )
    return await db.scalar(select(of.exists()))


async def retag(db: AsyncSession, da_product_id: int) -> None:
    """Mark the library's copies of what DrukArmy took off of a product, and only those. After the commit that says
    so: a library file is locked before anything of DrukArmy's. One file a transaction; one that failed is marked at
    the next look."""
    try:
        of = select(
            LibraryFile.id, LibraryFile.file_tags, DrukArmyFileCopy.da_updated_at, DrukArmyProductFile.withdrawn
        )
        of = of.join(DrukArmyFileCopy, DrukArmyFileCopy.library_file_id == LibraryFile.id)
        of = of.join(DrukArmyProductFile, DrukArmyProductFile.id == DrukArmyFileCopy.file_id)
        marked: dict[int, bool] = {}
        wanted: dict[int, bool] = {}
        for number, tags, theirs, off in await db.execute(of.where(DrukArmyProductFile.da_product_id == da_product_id)):
            marked[number] = WITHDRAWN in (tags or ())
            wanted[number] = wanted.get(number, False) or (off and theirs is not None)
        await db.commit()
        for number in sorted(number for number in wanted if wanted[number] != marked[number]):
            row = await db.get(LibraryFile, number, populate_existing=True, with_for_update=True)
            if row is not None:
                await sync_system_tags(db, row)
            await db.commit()
            if row is not None:
                await ws_manager.send_library_file_details_changed(number)
    except Exception:
        logger.exception("DrukArmy: the library's files of code %s were not marked", da_product_id)
        await db.rollback()


async def not_theirs(db: AsyncSession, library_file_id: int) -> None:
    """The file has other bytes now, and nobody says they are DrukArmy's: for everybody whose copy it is
    there is another version. In the caller's transaction."""
    await db.execute(
        update(DrukArmyFileCopy).where(DrukArmyFileCopy.library_file_id == library_file_id).values(da_updated_at=None)
    )


async def _theirs(db: AsyncSession, library_file_id: int, at: datetime | None, *where: ColumnElement[bool]) -> None:
    """The file is DrukArmy's version of that moment, for everybody whose copy it is."""
    await db.execute(
        update(DrukArmyFileCopy)
        .where(DrukArmyFileCopy.library_file_id == library_file_id, *where)
        .values(da_updated_at=at, newest_at=at, error=None)
    )


# --- Loading ----------------------------------------------------------------------------


class FileRuntime:
    """The owner of every download: one file at a time, in the order the orders were made."""

    def __init__(self) -> None:
        self.admitting = False
        self._jobs: deque[Job] = deque()
        self._folders: dict[int, int] = {}  # what is held: copy → where it goes
        self._renewed: set[int] = set()  # of these copies, those whose file is here already
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self.admitting = True

    def holds(self, copy_id: int) -> bool:
        return copy_id in self._folders

    def renews(self, copy_id: int) -> bool:
        """Whether a new version is on its way. One is till its orders are compared with it, too."""
        return copy_id in self._renewed

    def submit(self, job: Job) -> None:
        """Take a job whose order is committed. A closed runtime takes none: its files read as cut off."""
        _tell_of_loaded()  # a colleague's copy may be there already
        for copy_id, folder_id in job.folders.items():
            if self.holds(copy_id):
                self._folders[copy_id] = folder_id
        if not self.admitting or not (job.files or job.pictures):
            return
        self._folders.update((wanted.copy_id, job.folders[wanted.copy_id]) for wanted in job.files)
        self._renewed.update(wanted.copy_id for wanted in job.files if wanted.replaces is not None)
        self._jobs.append(job)
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="drukarmy-files")

    async def idle(self) -> None:
        if self._task is not None:
            await asyncio.wait({self._task})

    def close_admission(self) -> None:
        """No other file is begun until the process starts anew."""
        self.admitting = False

    async def quiesce_for_restore(self, timeout: float = 30.0) -> bool:
        """Wait for the file being loaded; the rest are given up. False – it is still going."""
        self.close_admission()
        if self._task is None:
            return True
        _, pending = await asyncio.wait({self._task}, timeout=timeout)
        return not pending

    async def stop(self) -> None:
        self.close_admission()
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=5)
        self._forget()  # a task cancelled before its first step never ran its own end

    async def _run(self) -> None:
        try:
            while self._jobs and self.admitting:
                await self._load(self._jobs.popleft())
        finally:
            self._forget()

    def _forget(self) -> None:
        self._jobs.clear()
        self._folders.clear()
        self._renewed.clear()
        self._task = None

    async def _load(self, job: Job) -> None:
        for wanted in job.files:
            if not self.admitting:
                return
            try:
                await self._bring(job, wanted)
            except Exception:
                logger.exception("DrukArmy: how file copy %s ended was not written", wanted.copy_id)
            finally:
                self._folders.pop(wanted.copy_id, None)
                self._renewed.discard(wanted.copy_id)
            _tell_of_loaded()
        if self.admitting and job.da_product_id is not None:
            await _add_pictures(job.da_product_id, job.pictures)

    async def _bring(self, job: Job, wanted: Wanted) -> None:
        fresh = wanted.replaces is None  # a new version changes nothing of the copy before it is written
        if fresh and not await _mark(wanted.copy_id, "waiting", state="loading"):
            return  # its person was deleted
        try:
            if await self._fetch(job, wanted):
                await _compare_again(wanted.copy_id)
        except Exception as e:
            why = _why(e)
            if why == "failed":
                _log_unexpected(f"{wanted.name!r} was not loaded", e)
            else:
                logger.info("DrukArmy: %r was not loaded: %s", wanted.name, why)
            if fresh:
                await _mark(wanted.copy_id, "loading", state="failed", error=why)
            else:
                await _mark(wanted.copy_id, "ready", state="ready", error=why)

    async def _fetch(self, job: Job, wanted: Wanted) -> _Holds:
        """Load a file into the library; what it holds, of a 3MF."""
        limit = MAX_FILE_BYTES if wanted.size is None else wanted.size
        if limit > MAX_FILE_BYTES:
            raise _NotLoaded("too_large")
        async with staging(await asyncio.to_thread(new_staging_file)) as staged:
            async with import_slot():
                await asyncio.to_thread(ensure_space, wanted.size)
                try:
                    async with asyncio.timeout(_LONGEST_DOWNLOAD):
                        size = await drukarmy.download_file(wanted.url, staged, limit=limit)
                except drukarmy.TooLarge as e:
                    raise _NotLoaded("too_large" if wanted.size is None else "damaged") from e
            if not size or wanted.size not in (None, size):
                raise _NotLoaded("damaged")
            await asyncio.to_thread(_check, wanted.name, staged)
            holds = await asyncio.to_thread(_contents, wanted.name, staged)
            if wanted.replaces is None or not await _renew(job, wanted, staged, holds):
                await self._store(job, wanted, staged, holds)
            return holds

    async def _store(self, job: Job, wanted: Wanted, staged: Path, holds: _Holds) -> None:
        from backend.app.api.routes.library import store_library_upload

        async def ready(db: AsyncSession, file: LibraryFile) -> None:
            await _keep_contents(db, wanted, holds)
            await db.execute(
                update(DrukArmyFileCopy)
                .where(DrukArmyFileCopy.id == wanted.copy_id)
                .values(state="ready", library_file_id=file.id)
            )
            await _theirs(db, file.id, wanted.updated_at)

        async with database.async_session() as db:
            folder = await db.scalar(
                select(LibraryFolder)
                .where(LibraryFolder.id == self._folders[wanted.copy_id])
                .options(selectinload(LibraryFolder.products))
            )
            if folder is None:
                raise _NotLoaded("refused")
            await store_library_upload(
                db,
                filename=wanted.name,
                staged=staged,
                target_folder=folder,
                created_by_id=job.user_id,
                authority=job.authority,
                reuse=False,
                on_created=ready,
            )


file_runtime = FileRuntime()


def _tell_of_loaded() -> None:
    """A ready 3MF that is here is taken apart for its orders (``drukarmy_unpack``)."""
    from backend.app.services import drukarmy_unpack

    drukarmy_unpack.runtime.wake()


async def _compare_again(copy_id: int) -> None:
    """What this version of a ready 3MF holds is known only now, and may be another thing than its orders have."""
    from backend.app.services import drukarmy_takes

    async with database.async_session() as db:
        file_id = await db.scalar(select(DrukArmyFileCopy.file_id).where(DrukArmyFileCopy.id == copy_id))
        await drukarmy_takes.look_again(db, file_id)


async def _keep_contents(db: AsyncSession, wanted: Wanted, holds: _Holds) -> None:
    """Before the copy's own row, as whoever makes an order takes them."""
    if holds is None or wanted.updated_at is None:
        return
    file_id = await db.scalar(select(DrukArmyFileCopy.file_id).where(DrukArmyFileCopy.id == wanted.copy_id))
    if file_id is not None:
        await drukarmy_catalog.keep_contents(db, file_id, version_key(wanted.updated_at), holds)


async def _renew(job: Job, wanted: Wanted, staged: Path, holds: _Holds) -> bool:
    """Make what was loaded the next version of the library file. False – that one was deleted meanwhile."""
    async with database.async_session() as db:
        row = await db.scalar(LibraryFile.active().where(LibraryFile.id == wanted.replaces))
        if row is None:
            return False

        async def ready(db: AsyncSession, file: LibraryFile) -> None:
            _, principal = await guard(db, job.authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
            if not may_change(principal.user, file):
                raise _NotLoaded("no_right")
            await _keep_contents(db, wanted, holds)
            await _theirs(db, file.id, wanted.updated_at)

        outcome = await write_version(
            db,
            identity=LibraryIdentity.capture(row),
            staged=staged,
            access=await read_access(db, authority=job.authority),
            actor=await db.get(User, job.user_id),
            origin="upload",
            before_commit=ready,
            theirs=True,
            authority=job.authority,
        )
        if outcome.kind == "same_bytes":
            same = exists().where(LibraryFile.id == row.id, LibraryFile.file_hash == outcome.file.file_hash)
            await _keep_contents(db, wanted, holds)
            await _theirs(db, row.id, wanted.updated_at, same)
            await db.commit()
    return True


async def _mark(copy_id: int, was: str, *, state: str, error: str | None = None) -> bool:
    async with database.async_session() as db:
        done = await db.execute(
            update(DrukArmyFileCopy)
            .where(DrukArmyFileCopy.id == copy_id, DrukArmyFileCopy.state == was)
            .values(state=state, error=error)
        )
        await db.commit()
    return bool(done.rowcount)


def _check(name: str, staged: Path) -> None:
    """Whether these bytes can be what the name says. The storage's own pages come with a 200 too."""
    from backend.app.api.routes.library import validate_print_file_upload

    with staged.open("rb") as file:
        head = file.read(_HEAD_BYTES)
    ending = name.lower()
    if head.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith(_PAGES) and not ending.endswith(_MARKUP):
        raise _NotLoaded("damaged")
    try:
        validate_print_file_upload(name, head)
    except HTTPException as e:
        raise _NotLoaded("damaged" if ending.endswith(".3mf") else "unsupported") from e


def _contents(name: str, staged: Path) -> _Holds:
    """What stands on the plates of a 3MF; nothing – it does not say. None – no 3MF."""
    return (plate_objects(staged) or []) if name.lower().endswith(".3mf") else None


def _why(error: Exception) -> str:
    """The code the order's block puts into words."""
    if isinstance(error, _NotLoaded):
        return error.why
    if isinstance(error, VersionRefused):
        return _REFUSED.get(error.code, "failed")
    if isinstance(error, drukarmy.DrukArmyError | TimeoutError):
        return "unreachable"
    if isinstance(error, HTTPException):
        if error.status_code == 409 and isinstance(error.detail, str):
            return "name_taken"  # on a share
        return {507: "storage_full", 503: "busy"}.get(error.status_code, "refused")
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return "storage_full"
    return "failed"


def _log_unexpected(what: str, error: Exception) -> None:
    """Where it broke, without what the error says: a transport's may hold the link."""
    where = "".join(traceback.format_tb(error.__traceback__))
    logger.error("DrukArmy: %s: %s\n%s", what, type(error).__name__, where)


async def _add_pictures(da_product_id: int, urls: Sequence[str]) -> None:
    """The pictures of a product just made. One that does not come is not asked for again."""
    for number, url in enumerate(urls, 1):
        try:
            data = await drukarmy.download_picture(url)
            ending = _PICTURE_ENDINGS.get(image_type(data[:12]) or "")
            if ending is None:
                raise drukarmy.DrukArmyError("picture: not an image")
            if not await _add_picture(da_product_id, f"{number}{ending}", data):
                return
        except drukarmy.DrukArmyError as e:
            logger.info("DrukArmy: the product of code %s is without a picture: %s", da_product_id, e)
        except Exception as e:
            _log_unexpected(f"the product of code {da_product_id} is without a picture", e)


async def _add_picture(da_product_id: int, name: str, data: bytes) -> bool:
    """Into the product the code belongs to now: a merge may have made it a part of another one since it was
    made, or do so between the question and the gate – hence the second try. False – it is deleted."""
    for _ in range(2):
        async with database.async_session() as db:
            product_id = await db.scalar(select(DrukArmyProduct.product_id).where(DrukArmyProduct.id == da_product_id))
            await db.commit()
            if product_id is None:
                return False
            if await product_files.add_attachment(db, product_id, "pictures", name, data, product_files.SOURCE_IMPORT):
                await db.commit()
                return True
    return False
