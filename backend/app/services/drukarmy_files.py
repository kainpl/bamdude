"""The files of a taken request, loaded in the background into the person's folder (spec drukarmy-orders, §2 and §3).

The one writer of ``drukarmy_file_copies``.

A copy is one person's library file of one of DrukArmy's. :func:`plan` says inside the order's
transaction which are missing and where they go; after the commit the runtime loads them one by one.
It holds the signed links, which live an hour, in memory only, and never a token: what was cut off
waits for its person, who asks for fresh links.

``waiting`` and ``loading`` are true only while this process holds the copy. Read at any other moment
they say that the work was cut off (:func:`copies`), so nothing has to be put right after a crash, a
restart or a restore.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import traceback
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core import database
from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyProductFile, DrukArmyVariant
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.product import Product
from backend.app.services import drukarmy, drukarmy_folders, product_files
from backend.app.services.drukarmy_reading import SpecFile
from backend.app.services.library_folder_access import FolderActor
from backend.app.services.library_ingest import LibraryReadAccess, read_access, visible_clause
from backend.app.services.model_import import ensure_space, import_slot, new_staging_file, staging
from backend.app.utils.image_type import image_type

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 512 * 1024 * 1024
_LONGEST_DOWNLOAD = 30 * 60.0
_HEAD_BYTES = 512
_PAGES = (b"<!doctype html", b"<html", b"<?xml")
_MARKUP = (".html", ".htm", ".xml", ".svg")
_PICTURE_ENDINGS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


@dataclass(frozen=True)
class Wanted:
    """A file to load."""

    copy_id: int
    name: str
    size: int | None  # as DrukArmy says
    url: str = field(repr=False)


@dataclass(frozen=True)
class Job:
    """What one order waits for."""

    user_id: int
    authority: Any = field(repr=False)
    files: tuple[Wanted, ...] = ()
    #: Copy → the folder it goes to; also for a copy an earlier order is waiting for.
    folders: Mapping[int, int] = field(default_factory=dict)
    #: A product just made, and its pictures.
    product_id: int | None = None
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
) -> tuple[Job, list[dict[str, Any]]]:
    """The job of these files, and what the person should know. ``folders`` – the variant's by its
    number, the product's own under None. A file without what is said of it now is one DrukArmy
    does not list any more. Flushes; submit the job after the commit.

    A copy that is in the library already is left alone, but for its place: what several variants
    need lies in the product's folder.
    """
    user_id = actor.user.id
    listed: dict[int, tuple[DrukArmyProductFile, SpecFile | None]] = {}
    for row, said in files:
        listed.setdefault(row.id, (row, said))
    known = await _library_files(db, user_id, listed)
    of_variants = await drukarmy_folders.variant_folders(db, folders[None].id)
    access = await read_access(db, user_id=user_id)

    places: list[tuple[DrukArmyFileCopy, int]] = []
    wanted: list[tuple[DrukArmyFileCopy, DrukArmyProductFile, SpecFile]] = []
    notes: list[dict[str, Any]] = []
    for row, said in listed.values():
        alone = variant is not None and set(row.counts or {}) == {variant.set_key}
        folder = folders[variant.id if alone else None]
        copy, here = known.get(row.id, (None, None))
        if here is not None:
            if not alone and here.folder_id in of_variants and not here.is_external:
                here.folder_id = folder.id
            if said and said.updated_at and copy.da_updated_at and said.updated_at > copy.da_updated_at:
                notes.append({"code": "file_changed", "file": row.library_name})
            continue
        if copy is not None and file_runtime.holds(copy.id):
            places.append((copy, folder.id))
            continue
        state, theirs = "withheld", None
        if said is not None and said.url is not None:
            theirs = await _in_folder(db, row, said, folder.id, access)
            state = "waiting" if theirs is None else "ready"
        if copy is None:
            copy = DrukArmyFileCopy(file_id=row.id, user_id=user_id)
            db.add(copy)
        copy.state, copy.error, copy.library_file_id = state, None, theirs
        copy.da_updated_at = said.updated_at if said else None
        if state == "waiting":
            wanted.append((copy, row, said))
            places.append((copy, folder.id))
    await db.flush()
    job = Job(
        user_id=user_id,
        authority=authority,
        files=tuple(Wanted(copy.id, row.library_name, said.size, said.url) for copy, row, said in wanted),
        folders={copy.id: folder_id for copy, folder_id in places},
    )
    return job, notes


async def _library_files(
    db: AsyncSession, user_id: int | None, file_ids: Iterable[int]
) -> dict[int, tuple[DrukArmyFileCopy, LibraryFile | None]]:
    """This person's copies, each with its library file unless that one is gone or in the trash."""
    rows = await db.execute(
        select(DrukArmyFileCopy, LibraryFile)
        .outerjoin(
            LibraryFile,
            and_(LibraryFile.id == DrukArmyFileCopy.library_file_id, LibraryFile.deleted_at.is_(None)),
        )
        .where(DrukArmyFileCopy.user_id == user_id, DrukArmyFileCopy.file_id.in_(list(file_ids)))
        .execution_options(populate_existing=True)
    )
    return {copy.file_id: (copy, file) for copy, file in rows}


async def _in_folder(
    db: AsyncSession, row: DrukArmyProductFile, said: SpecFile, folder_id: int, access: LibraryReadAccess
) -> int | None:
    """A colleague's copy of the same version in the folder this one goes to: theirs is used."""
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


async def copies(
    db: AsyncSession, user_id: int | None, file_ids: Sequence[int]
) -> dict[int, tuple[str, str | None, LibraryFile | None]]:
    """How this person's copies stand: state, what went wrong, the library's file."""
    found = {}
    for file_id, (copy, file) in (await _library_files(db, user_id, file_ids)).items():
        state, error = copy.state, copy.error
        if state == "ready" and file is None:
            state, error = "failed", "deleted"
        elif state in ("waiting", "loading") and not file_runtime.holds(copy.id):
            state, error = "failed", "interrupted"
        found[file_id] = state, error, file
    return found


async def detach_library_file(db: AsyncSession, file_id: int) -> None:
    """The library's file is gone for good (a file in the trash may still come back): the order says
    so and offers to load it again."""
    await db.execute(
        update(DrukArmyFileCopy)
        .where(DrukArmyFileCopy.library_file_id == file_id)
        .values(library_file_id=None, state="failed", error="deleted")
    )


# --- Loading ----------------------------------------------------------------------------


class FileRuntime:
    """The owner of every download: one file at a time, in the order the orders were made."""

    def __init__(self) -> None:
        self.admitting = False
        self._jobs: deque[Job] = deque()
        self._folders: dict[int, int] = {}  # what is held: copy → where it goes
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self.admitting = True

    def holds(self, copy_id: int) -> bool:
        return copy_id in self._folders

    def submit(self, job: Job) -> None:
        """Take a job whose order is committed. A closed runtime takes none: its files read as cut off."""
        for copy_id, folder_id in job.folders.items():
            if self.holds(copy_id):
                self._folders[copy_id] = folder_id
        if not self.admitting or not (job.files or job.pictures):
            return
        self._folders.update((wanted.copy_id, job.folders[wanted.copy_id]) for wanted in job.files)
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
        if self.admitting and job.product_id is not None:
            await _add_pictures(job.product_id, job.pictures)

    async def _bring(self, job: Job, wanted: Wanted) -> None:
        if not await _mark(wanted.copy_id, "waiting", state="loading"):
            return  # its person was deleted
        try:
            await self._fetch(job, wanted)
        except Exception as e:
            why = _why(e)
            if why == "failed":
                _log_unexpected(f"{wanted.name!r} was not loaded", e)
            else:
                logger.info("DrukArmy: %r was not loaded: %s", wanted.name, why)
            await _mark(wanted.copy_id, "loading", state="failed", error=why)

    async def _fetch(self, job: Job, wanted: Wanted) -> None:
        """Load a file into the library."""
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
            await self._store(job, wanted, staged)

    async def _store(self, job: Job, wanted: Wanted, staged: Path) -> None:
        from backend.app.api.routes.library import store_library_upload

        async def ready(db: AsyncSession, file: LibraryFile) -> None:
            await db.execute(
                update(DrukArmyFileCopy)
                .where(DrukArmyFileCopy.id == wanted.copy_id)
                .values(state="ready", error=None, library_file_id=file.id)
            )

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


def _why(error: Exception) -> str:
    """The code the order's block puts into words."""
    if isinstance(error, _NotLoaded):
        return error.why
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


async def _add_pictures(product_id: int, urls: Sequence[str]) -> None:
    """The pictures of a product just made. One that does not come is not asked for again."""
    for number, url in enumerate(urls, 1):
        try:
            data = await drukarmy.download_picture(url)
            ending = _PICTURE_ENDINGS.get(image_type(data[:12]) or "")
            if ending is None:
                raise drukarmy.DrukArmyError("picture: not an image")
            async with database.async_session() as db:
                product = await db.get(Product, product_id)
                if product is None:
                    return
                await product_files.add_attachment(
                    product, "pictures", f"{number}{ending}", data, product_files.SOURCE_IMPORT
                )
                await db.commit()
        except drukarmy.DrukArmyError as e:
            logger.info("DrukArmy: product %s is without a picture: %s", product_id, e)
        except Exception as e:
            _log_unexpected(f"product {product_id} is without a picture", e)
