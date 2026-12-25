"""Main-only preview publication. The service never sees a DB or final path."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import shutil
import time
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.database import take_write_lock
from backend.app.models.library import LibraryFile
from backend.app.services import preview_protocol
from backend.app.services.library_view_mesh import ViewMesh
from backend.app.services.mesh_preview_types import CAD_TYPES, is_pdf
from backend.app.services.preview_artifacts import disk, owned
from backend.app.services.preview_protocol import ACTIVE_SECONDS, PREVIEW_OWNER
from backend.app.services.preview_runtime import preview_attempt

logger = logging.getLogger(__name__)

#: what one attach did (spec §5): attached; superseded (the CAS matched no row: trash, new bytes or type, a newer
#: picture); unavailable (the PNG could not be written, or the commit's outcome is unknown); authority_missing
ATTACH_RESULTS = ("attached", "superseded", "unavailable", "authority_missing")


class _Lease:
    def __init__(self, gate: PublicationGate):
        self._gate = gate

    def release(self) -> None:
        gate, self._gate = self._gate, None
        if gate is not None:
            gate._released()


class PublicationBusy(RuntimeError):
    """A library picture publication did not finish within the pause's budget: the backup is not complete."""


class PublicationGate:
    """Every library preview publication in main holds a lease from its hand-off to the end of its attach. A
    restore closes the gate -- a result reaching its hand-off afterwards is revoked -- and waits for the leases
    already given to drain before any file or database is replaced (spec §4.3, §5). Closed for good: a restore
    is followed by a restart.

    A backup PAUSES it while it copies the library's pictures (Codex A-R5): the leases already given finish
    first, no new lease is given, and the pause is lifted whatever ends the copy. A publisher never waits for it
    holding the preview slot: its attempt is deferred and its owner waits here (``until_unpaused``), outside, before
    a fresh attempt (Codex A-r3). A pause never reopens a gate a restore closed."""

    def __init__(self):
        self.open = True
        self.leases = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._pauses = 0
        self._changed = asyncio.Event()  # pulsed when a pause ends or the gate closes

    def acquire(self) -> _Lease | None:
        if not self.open or self._pauses:
            return None  # closed (a restore), or a backup copying the pictures: no new publication now
        self.leases += 1
        self._idle.clear()
        return _Lease(self)

    def paused(self) -> bool:
        return self._pauses > 0

    async def until_unpaused(self) -> None:
        """Wait while a backup copies the pictures. Returns when no pause holds — or when a restore closed the gate,
        whose resume can never come (the caller reads ``open``). Holds no lease, slot or session."""
        while self._pauses and self.open:
            await self._changed.wait()

    def _notify(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    @contextlib.asynccontextmanager
    async def pause(self, drain_seconds: float):
        self._pauses += 1
        try:
            if not await self.drain(drain_seconds):
                raise PublicationBusy("a library picture was still being published")
            yield
        finally:
            self._pauses -= 1
            if not self._pauses:
                self._notify()

    def _released(self) -> None:
        self.leases -= 1
        if self.leases == 0:
            self._idle.set()

    def close(self) -> None:
        self.open = False
        self._notify()  # a publisher waiting out a pause learns at once that nothing will be published

    async def drain(self, timeout: float) -> bool:
        """True once no lease is held; False after ``timeout`` with one still held (no proof)."""
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
        except TimeoutError:
            return False
        return self.leases == 0


publication = PublicationGate()


@dataclass(frozen=True)
class Source:
    id: int
    filename: str
    file_type: str
    file_path: str
    file_hash: str | None
    thumbnail_path: str | None
    fs_modified_at: datetime | None
    authority: object | None = None
    permission: str = "library:update_all"
    # Set for an actor who may touch only their OWN files (``library:update_own``):
    # the picture attaches only while the row is still theirs.
    owner_id: int | None = None
    # The row's own identity (m253, G03 B A32): id, path, hash and mtime alone can be the next row's on
    # SQLite (a file on a share registered again in the same second), so the picture attaches only to this row.
    recovery_identity: str | None = None

    @classmethod
    def capture(cls, row: LibraryFile, *, authority=None, permission="library:update_all", owner_id=None):
        fields = {
            name: getattr(row, name)
            for name in cls.__dataclass_fields__
            if name not in ("authority", "permission", "owner_id")
        }
        return cls(**fields, authority=authority, permission=permission, owner_id=owner_id)


def _publish(source: Path, target: Path):
    temporary = target.with_suffix(".part")
    try:
        with source.open("rb") as reader, temporary.open("xb") as writer:
            shutil.copyfileobj(reader, writer, 128 * 1024)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


async def attach_result(
    db: AsyncSession, source: Source, png: Path, *, authorize=None, view_mesh: ViewMesh | None = None
) -> str:
    """Own a fresh short transaction; never commit the caller's pending work. The CAS -- live row, same path,
    bytes, type, mtime and picture -- and, when given, ``authorize(session)`` (the actor's rights read again) run
    inside that one transaction before the write. Returns one of ATTACH_RESULTS.

    A STEP source's picture carries its view mesh (spec step-3d-viewer-mesh §5): the mesh file is written beside
    the PNG and the same UPDATE writes ``view_mesh_path`` / ``view_mesh_identity`` — or NULL into both when there is
    no mesh, so a new picture never stands beside an older picture's mesh. The mesh is optional: a mesh that cannot
    be written is dropped, the picture still attaches. This is the ONLY run-time writer of the mesh columns; other
    types' attaches leave them untouched. Every new file is kept only while a row refers to it."""
    from backend.app.api.routes.library import get_library_thumbnails_dir, to_relative_path

    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    try:
        final = get_library_thumbnails_dir() / f"{uuid.uuid4().hex}.png"
        relative = to_relative_path(final)
        await disk(_publish, png, final)
    except OSError:
        logger.warning("Preview picture could not be written for library file %s", source.id)
        return "unavailable"  # a publication failure, never file_missing: the source was read

    step = source.file_type in CAD_TYPES
    mesh_final = mesh_relative = None

    async def write_mesh():
        """Inside the owned tail: a cancel never separates the second write from the reference checks."""
        nonlocal mesh_final, mesh_relative
        if not step or view_mesh is None:
            return
        target = final.parent / f"{uuid.uuid4().hex}.stl"  # beside the picture: no second lookup (mkdir)
        try:
            await disk(_publish, view_mesh.path, target)
        except OSError as exc:
            logger.warning(
                "Preview view_mesh_dropped why=write file=%s error=%s (the picture is published without it)",
                source.id,
                type(exc).__name__,
            )
            return
        mesh_final, mesh_relative = target, to_relative_path(target)

    async def finish():
        outcome = "unavailable"
        await write_mesh()
        values = {"thumbnail_path": relative}
        if step:
            values["view_mesh_path"] = mesh_relative
            values["view_mesh_identity"] = view_mesh.identity if mesh_relative is not None else None
        try:
            async with factory() as session:
                if source.authority is not None:
                    from backend.app.services.domain_authority import guard

                    await guard(session, source.authority, permissions=(source.permission,))
                # Receipt callbacks reserve their account guards before any domain row.
                if authorize is not None and not await authorize(session):
                    outcome = "authority_missing"
                else:
                    # The row is locked before the rights are read (SQLite: the write lock, as pysqlite would only
                    # open the transaction at the UPDATE; PostgreSQL: FOR UPDATE), so the recheck and the CAS write
                    # are one transaction in fact, not only in name.
                    await take_write_lock(session, LibraryFile.__table__, source.id)
                    await session.execute(select(LibraryFile.id).where(LibraryFile.id == source.id).with_for_update())
                    if authorize is not None and not await authorize(session):
                        outcome = "authority_missing"
                    else:
                        result = await session.execute(
                            update(LibraryFile)
                            .where(
                                LibraryFile.id == source.id,
                                LibraryFile.deleted_at.is_(None),
                                LibraryFile.file_type == source.file_type,
                                LibraryFile.file_path == source.file_path,
                                LibraryFile.file_hash == source.file_hash,
                                LibraryFile.fs_modified_at == source.fs_modified_at,
                                LibraryFile.thumbnail_path == source.thumbnail_path,
                                *(
                                    [LibraryFile.recovery_identity == source.recovery_identity]
                                    if source.recovery_identity is not None
                                    else []
                                ),
                                *(
                                    [LibraryFile.created_by_id == source.owner_id]
                                    if source.owner_id is not None
                                    else []
                                ),
                            )
                            .values(**values)
                            .execution_options(synchronize_session=False)
                        )
                        await session.commit()
                        outcome = "attached" if result.rowcount == 1 else "superseded"
        except Exception:
            logger.warning("Preview attachment uncertain for library file %s", source.id)
        # Each new file on its own. Includes trash: a concurrently trashed row is still a durable owner.
        written = [(final, LibraryFile.thumbnail_path, relative)]
        if mesh_final is not None:
            written.append((mesh_final, LibraryFile.view_mesh_path, mesh_relative))
        for path, column, stored in written:
            try:
                async with factory() as session:
                    referenced = await session.scalar(select(LibraryFile.id).where(column == stored).limit(1))
                if referenced is None:
                    await disk(path.unlink, True)
            except Exception:
                logger.warning("Retaining preview with unknown durable reference for library file %s", source.id)
        return outcome

    return await owned(finish())


async def attach(db: AsyncSession, source: Source, png: Path) -> bool:
    """The existing callers' answer: attached or not."""
    return await attach_result(db, source, png) == "attached"


#: how long the pictures of one request may wait, in all, for a backup's pause of the library pictures before they
#: give up (the scale a request already allowed one attempt)
PAUSE_WAIT_SECONDS = ACTIVE_SECONDS


class PauseBudget:
    """One request's bound on waiting out backup pauses, shared by all its pictures (a ZIP, the batch button), so
    a long backup costs the request that bound once, never once per file. It starts at the first wait."""

    def __init__(self):
        self.until: float | None = None

    def left(self) -> float:
        if self.until is None:
            self.until = time.monotonic() + PAUSE_WAIT_SECONDS
        return self.until - time.monotonic()


async def generate(db: AsyncSession, source: Source, *, pause_budget: PauseBudget | None = None) -> bool:
    """Make and attach an STL/OBJ picture, or a PDF's first page. A backup pausing the pictures defers the attempt,
    which then holds nothing; this caller's own task waits for the pause, within the request's ``pause_budget``, and
    a fresh attempt reads the file again and attaches only through the row's CAS (Codex A-r3)."""
    from backend.app.api.routes.library import to_absolute_path

    path = to_absolute_path(source.file_path)
    if path is None:
        return False
    if is_pdf(source.file_type) and not await _pdf_admitted(source, path):
        return False
    budget = pause_budget or PauseBudget()
    # The kind is the row's file_type (a rename never changes it), never the display name's suffix.
    owner = PREVIEW_OWNER.set(f"file={source.id}")  # the attempt's log lines name the file it serves
    try:
        while True:
            outcome = await _generate(db, source, path)
            if outcome != "publication_deferred":
                return outcome == "attached"
            left = budget.left()
            if left <= 0 or not await _until_unpaused_within(left):
                logger.info("Preview for library file %s not made: the library pictures stayed paused", source.id)
                return False
    finally:
        PREVIEW_OWNER.reset(owner)


async def _until_unpaused_within(seconds: float) -> bool:
    """True when the pause lifted in time and the gate is still open (a restore closes it for good)."""
    try:
        await asyncio.wait_for(publication.until_unpaused(), seconds)
    except TimeoutError:
        return False
    return publication.open


#: this process's child could not load the PDF renderer (a broken install): said once, then not asked again
_pdf_renderer_missing = False


async def _pdf_admitted(source: Source, path: Path) -> bool:
    """Main's own refusals of a PDF, before any slot, copy or child: a renderer already known to be missing, and
    an input over its budget. Each is said in the parent log."""
    if _pdf_renderer_missing:
        return False
    try:
        size = await disk(lambda: path.stat().st_size)
    except OSError:
        return True  # the attempt's own read names a missing or unreadable source
    if size > preview_protocol.PDF_INPUT_BYTES:
        logger.info(
            "Preview for library file %s not made: outcome=resource_limit why=pdf_input_bytes size=%d limit=%d",
            source.id,
            size,
            preview_protocol.PDF_INPUT_BYTES,
        )
        return False
    return True


def _pdf_deadline() -> int:
    """The PDF attempt's own time budget, counted from the moment its slot is granted."""
    return time.monotonic_ns() + int(preview_protocol.PDF_SECONDS * 1e9)


async def _generate(db: AsyncSession, source: Source, path: Path) -> str:
    global _pdf_renderer_missing
    pdf = is_pdf(source.file_type)
    role = "document" if pdf else "mesh"
    budget = {"on_admit": _pdf_deadline} if pdf else {}
    async with preview_attempt(
        {role: (path, "pdf" if pdf else source.file_type)}, publication=publication, **budget
    ) as result:
        if result.outcome == "publication_deferred":
            return result.outcome
        if pdf and result.why == "pdf_renderer_missing" and not _pdf_renderer_missing:
            _pdf_renderer_missing = True
            logger.warning(
                "PDF thumbnails are unavailable: the preview child could not load its PDF renderer (pypdfium2). "
                "Uploads and every other preview continue; reinstall the Python requirements and restart BamDude."
            )
        png = result.files.get("preview")
        if not png or result.outcome != "ok" or not result.publishable:
            return result.outcome
        # Snapshot digest binds this result to the DB source, not merely its name; a STEP needs that binding.
        digest = result.input_digests.get(role)
        if (source.file_hash or source.file_type in CAD_TYPES) and digest != source.file_hash:
            return "superseded"
        return await attach_result(db, source, png)


async def sliced_preview(
    db: AsyncSession,
    content: bytes,
    *,
    model_bytes: bytes | None = None,
    source: Source | None = None,
    redraw: Collection[int] = (),
) -> bytes:
    """``content``, a sliced 3MF, with a picture on every plate; ``redraw`` names the plates whose picture,
    carried over from the source, shows what this slice changed."""
    from backend.app.api.routes.library import to_absolute_path

    inputs = {"sliced": (content, "3mf")}
    if source and model_bytes is not None and source.filename.lower().endswith(".stl"):
        # The immutable bytes are exactly what went to the slicer. Never render
        # a newly replaced library path for an already finished old slice.
        digest = await disk(lambda: hashlib.sha256(model_bytes).hexdigest())
        if source.file_hash == digest:
            inputs["mesh"] = (model_bytes, "stl")
            if source.thumbnail_path:
                png = to_absolute_path(source.thumbnail_path)
                if png and await disk(png.is_file):
                    inputs["source_png"] = (png, "png")
        else:
            source = None
    # The slicing output needs no publication right: a backup's pause (or a restore's close) hands it off without
    # a lease. Attaching the source's library picture needs that lease and nothing else grants it — not a ready
    # PNG, not a timeout's checkpoint (Codex A3-R1). Without it the source keeps its picture.
    async with preview_attempt(inputs, publication=publication, publication_optional=True, redraw=redraw) as result:
        if source and "preview" in result.files and not result.publishable:
            logger.info(
                "Source preview for library file %s not attached: no publication right (outcome=%s)",
                source.id,
                result.outcome,
            )
        elif source and "preview" in result.files:
            try:
                await attach_result(db, source, result.files["preview"])
            except Exception:
                logger.warning("Source preview attachment skipped for library file %s", source.id)
        output = result.files.get("output") or result.files.get("checkpoint")
        try:
            return await disk(output.read_bytes) if output else content
        except OSError:
            return content
