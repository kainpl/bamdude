"""The one writer of ``drukarmy_photos`` and of the folder ``DATA_DIR/drukarmy-photos`` (specs drukarmy-shipping, §2,
and drukarmy-quality).

A parcel's report needs photos of the batch, and they are taken before it: with a telephone, over the
packed box. So a photo is the order's from the moment it is added, and a report's or a test print's once one is
written with it. A row may be a video too (``video``): a test print's, never a report's. What is sent for one is
taken in and made by ``drukarmy_videos``, which writes its row and puts its files here through this module.

* **It is never kept as sent.** PNG, JPEG and WebP are decoded (the header is asked first), turned upright,
  made at most 2000 px and saved as a JPEG with nothing but the colour profile. What is kept is what goes to
  DrukArmy: no place, no camera, no preview of the picture before it was cropped.
* **The folder is flat and the names are the writer's.** An order's number may be gone while its report still
  waits for the photos.
* **A photo of a report that has not arrived stays**, whoever deletes what: the photo, or the whole order. One of
  a test print on its way stays too, but goes with its order: there is nobody to show it to any more.
* **Files follow the commit.** They are noted on the session and leave after its ROOT commit; a rolled-back
  savepoint takes its notes with it, a rollback removes nothing.
* **A full restore owns them while it replaces the storage** (:data:`photo_writes`).

The rules of ``services/downtime_photos``, in its own code. Routes decide who may ask.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from PIL import Image, ImageOps
from sqlalchemy import and_, delete as delete_rows, event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.database import take_write_lock
from backend.app.i18n.api_errors import refusal_language, translate_sentence
from backend.app.models.drukarmy import (
    FINISHED_REPORTS,
    FINISHED_SAMPLES,
    DrukArmyPhoto,
    DrukArmyReport,
    DrukArmySample,
)
from backend.app.models.project import Project
from backend.app.models.user import User
from backend.app.schemas.drukarmy import DrukArmyPhotoOut, DrukArmyVideo
from backend.app.services import drukarmy_takes
from backend.app.services.preview_artifacts import disk
from backend.app.utils.safe_path import safe_join_under

logger = logging.getLogger(__name__)

#: The folder under ``DATA_DIR``. Only this module (and the backup's map) names it.
PHOTOS_DIRECTORY = "drukarmy-photos"

MAX_PHOTO_BYTES = 20 * 1024 * 1024
#: Asked of the header, before a pixel is decoded.
MAX_PHOTO_PIXELS = 40_000_000
#: Of one order, and with no report or test print yet.
MAX_WAITING, MAX_WAITING_VIDEOS = 30, 3
SIDE, SMALL_SIDE = 2000, 480
DECODES_AT_ONCE = 2

_DECODERS = ("PNG", "JPEG", "WEBP")
_STORED_NAME = re.compile(r"[0-9a-f]{32}\.(?:jpg|mp4)\Z")
_ORIGINAL_NAME_MAX = 255

NOT_A_PICTURE = "The photo must be a PNG, JPEG or WebP picture"
NOT_THESE = "These photos are not this order's, or belong to another report. Open it again."
NOT_ITS = "These files are not this order's, or belong to another test print or a report. Open it again."


# --- where things are ------------------------------------------------------------------------


def photos_root() -> Path:
    return Path(settings.base_dir) / PHOTOS_DIRECTORY  # SEC-PATH-OK: a module constant, never input


def _small(stored_name: str) -> str:
    return f"{stored_name.rpartition('.')[0]}.sm.jpg"


def paths_of(stored_name: str) -> list[Path]:
    """The file and its small picture; nothing for a name that is not the writer's."""
    if not _STORED_NAME.fullmatch(stored_name or ""):
        return []
    return [safe_join_under(photos_root(), name, http=False) for name in (stored_name, _small(stored_name))]


class Making(Protocol):
    """A video being made."""

    #: None – it waits for its turn.
    percent: int | None

    async def drop(self) -> None:
        """Its row is gone: stop, and leave nothing of it."""


#: The videos being made now, by their files' names. ``drukarmy_videos`` keeps it.
making: dict[str, Making] = {}


def file_of(photo: DrukArmyPhoto, *, small: bool = False) -> Path | None:
    """Of a video: the MP4, and its picture when ``small``."""
    paths = paths_of(photo.stored_name)
    return paths[small] if paths else None


def content_type_of(photo: DrukArmyPhoto) -> str:
    return "image/jpeg" if photo.video is None else "video/mp4"


def _unlink_all(paths: Iterable[Path]) -> None:
    """In a thread, through ``disk``."""
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("PrintArmy: photo file %s was not removed: %s", path.name, type(exc).__name__)


async def _clear(paths: Sequence[Path]) -> None:
    """Their rows are gone. A video still being made is stopped first: it would put its files there again."""
    for path in paths:
        if (video := making.get(path.name)) is not None:
            await video.drop()
    await disk(_unlink_all, paths)


# --- after the commit ------------------------------------------------------------------------

_STATE = "drukarmy_photos_after_commit"
_tasks: set[asyncio.Task] = set()
_SHUTDOWN_GRACE_SECONDS = 5.0

RESTORE_CLOSED = "Photos of a batch are unavailable from the start of a data restore until BamDude restarts"


class _PhotoWriteOwner:
    """Admission of photo disk work, closed by a full restore before it replaces the storage."""

    def __init__(self) -> None:
        self.closed = False
        self.active = 0

    def reopen(self) -> None:
        """A new process (tests): admission open again."""
        if self.active or _tasks:
            raise RuntimeError("photo work is still running")
        self.closed = False

    @asynccontextmanager
    async def admit(self):
        """One add or delete, from its first file operation to its last."""
        if self.closed:
            raise HTTPException(503, RESTORE_CLOSED)
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1

    async def quiesce(self, seconds: float = 30.0) -> bool:
        """Close admission, then wait for admitted work and started removals; False when they did not end in
        time (the restore refuses then; nothing is cancelled and admission stays closed)."""
        self.closed = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while self.active or _tasks:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            if _tasks:
                await asyncio.wait(set(_tasks), timeout=min(remaining, 0.25))
            else:
                await asyncio.sleep(min(remaining, 0.05))
        return True


photo_writes = _PhotoWriteOwner()


class _Pending:
    def __init__(self) -> None:
        self.paths: list[Path] = []
        self.marks: dict = {}  # savepoint -> how many paths were noted when it opened


def _remove_after_commit(db: AsyncSession, names: Iterable[str]) -> None:
    info = db.sync_session.info
    state = info.get(_STATE)
    if state is None:
        state = info[_STATE] = _Pending()
    for name in names:
        state.paths += paths_of(name)


@event.listens_for(Session, "after_transaction_create")
def _savepoint_opened(session, transaction) -> None:
    state = session.info.get(_STATE)
    if transaction.nested and state is not None:
        state.marks[transaction] = len(state.paths)


@event.listens_for(Session, "after_soft_rollback")
def _savepoint_rolled_back(session, previous_transaction) -> None:
    state = session.info.get(_STATE)
    if previous_transaction.nested and state is not None:
        # No mark: it was opened before the first note, so every one of them is its own.
        del state.paths[state.marks.pop(previous_transaction, 0) :]


@event.listens_for(Session, "after_commit")
def _committed(session) -> None:
    if session.in_nested_transaction():
        return  # a savepoint released: its notes stay with the transaction around it
    state = session.info.pop(_STATE, None)
    if state is None or not state.paths:
        return
    if photo_writes.closed:
        logger.info("PrintArmy: photo files left to the restore that is replacing the storage")
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("PrintArmy: photo files were not removed after their commit: no running event loop")
        return
    task = loop.create_task(_clear(list(state.paths)))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@event.listens_for(Session, "after_transaction_end")
def _root_ended(session, transaction) -> None:
    if transaction.parent is None:
        session.info.pop(_STATE, None)


async def drain() -> None:
    """Wait for every removal already started (tests, shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


async def shutdown() -> None:
    """Lifespan end: let removals that started finish briefly, then cancel the rest."""
    try:
        await asyncio.wait_for(drain(), _SHUTDOWN_GRACE_SECONDS)
    except TimeoutError:
        for task in list(_tasks):
            task.cancel()
        await asyncio.gather(*list(_tasks), return_exceptions=True)


# --- the picture -----------------------------------------------------------------------------


class _Refused(Exception):
    pass


def _plain(image: Image.Image) -> Image.Image:
    """RGB, on white where it was clear, and nothing beside the pixels."""
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        clear = image.convert("RGBA")
        image = Image.new("RGB", clear.size, (255, 255, 255))
        image.paste(clear, mask=clear.getchannel("A"))
    elif image.mode != "RGB":
        image = image.convert("RGB")
    image.info = {}
    return image


def _encoded(content: bytes) -> tuple[bytes, bytes, tuple[int, int]]:
    """The picture to keep, its small copy and its size."""
    try:
        with Image.open(io.BytesIO(content), formats=_DECODERS) as probe:
            width, height = probe.size
        if width * height > MAX_PHOTO_PIXELS:
            raise _Refused(f"The photo may have at most {MAX_PHOTO_PIXELS} pixels")
        with Image.open(io.BytesIO(content), formats=_DECODERS) as image:
            # The profile of a picture that is not RGB says nothing of the one it is turned into.
            profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
            image.draft("RGB", (SIDE, SIDE))  # a large JPEG is decoded no larger than it is needed
            image.load()  # a file cut short is refused here
            picture = _plain(ImageOps.exif_transpose(image))
        found = []
        size = None
        for side, quality in ((SIDE, 88), (SMALL_SIDE, 82)):
            picture.thumbnail((side, side), Image.Resampling.LANCZOS)
            size = size or picture.size
            buffer = io.BytesIO()
            picture.save(buffer, "JPEG", quality=quality, optimize=True, icc_profile=profile)
            found.append(buffer.getvalue())
    except Image.DecompressionBombError as exc:
        raise _Refused(f"The photo may have at most {MAX_PHOTO_PIXELS} pixels") from exc
    except (OSError, ValueError, SyntaxError) as exc:
        raise _Refused(NOT_A_PICTURE) from exc
    return found[0], found[1], size


def _write(content: bytes, stored_name: str) -> tuple[int, int]:
    photo, small, size = _encoded(content)
    photos_root().mkdir(parents=True, exist_ok=True)
    for path, data in zip(paths_of(stored_name), (photo, small), strict=True):
        path.write_bytes(data)
    return size


_slots: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


async def _decoded(content: bytes, stored_name: str) -> tuple[int, int]:
    """In a thread, two at a time for the whole server."""
    global _slots
    loop = asyncio.get_running_loop()
    if _slots is None or _slots[0] is not loop:
        _slots = (loop, asyncio.Semaphore(DECODES_AT_ONCE))
    async with _slots[1]:
        return await disk(_write, content, stored_name)


# --- reading ---------------------------------------------------------------------------------


def _out(photo: DrukArmyPhoto, report: str | None = None, sample: str | None = None) -> DrukArmyPhotoOut:
    """``report``, ``sample`` – the state of the one it goes with."""
    video = None
    if photo.video is not None:
        job = making.get(photo.stored_name)
        video = DrukArmyVideo(
            state=photo.video,
            seconds=photo.seconds,
            percent=job.percent if job is not None else None,
            failure=translate_sentence(photo.failure, refusal_language()) if photo.failure else None,
        )
    return DrukArmyPhotoOut(
        id=photo.id,
        name=photo.original_name,
        width=photo.width,
        height=photo.height,
        report_id=photo.report_id,
        sample_id=photo.sample_id,
        arrived=photo.arrived,
        removable=report in (None, *FINISHED_REPORTS) and sample in (None, *FINISHED_SAMPLES),
        video=video,
        created_at=photo.created_at,
    )


async def of_order(db: AsyncSession, project_id: int) -> list[DrukArmyPhotoOut]:
    """An order's photos and videos, in the order they came."""
    rows = await db.execute(
        select(DrukArmyPhoto, DrukArmyReport.state, DrukArmySample.state)
        .outerjoin(DrukArmyReport, DrukArmyReport.id == DrukArmyPhoto.report_id)
        .outerjoin(DrukArmySample, DrukArmySample.id == DrukArmyPhoto.sample_id)
        .where(DrukArmyPhoto.project_id == project_id)
        .order_by(DrukArmyPhoto.id)
    )
    return [_out(photo, report, sample) for photo, report, sample in rows]


async def shown(db: AsyncSession, photo_id: int) -> DrukArmyPhoto:
    """A photo of an order that is there."""
    photo = await db.scalar(
        select(DrukArmyPhoto).where(DrukArmyPhoto.id == photo_id, DrukArmyPhoto.project_id.is_not(None))
    )
    if photo is None:
        raise HTTPException(404, "Photo not found")
    return photo


#: With no report and no test print.
_FREE = and_(DrukArmyPhoto.report_id.is_(None), DrukArmyPhoto.sample_id.is_(None))
_UNMADE = (DrukArmyPhoto.video == "processing", DrukArmyPhoto.project_id.is_not(None))


# --- adding ----------------------------------------------------------------------------------


def _display_name(name: str | None) -> str | None:
    text = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = "".join(ch for ch in text if ch.isprintable()).strip()
    return text[:_ORIGINAL_NAME_MAX] or None


async def _with_room(db: AsyncSession, project_id: int) -> None:
    await drukarmy_takes.made_of(db, project_id)
    waiting = await db.scalar(
        select(func.count())
        .select_from(DrukArmyPhoto)
        .where(DrukArmyPhoto.project_id == project_id, _FREE, DrukArmyPhoto.video.is_(None))
    )
    if waiting >= MAX_WAITING:
        raise HTTPException(409, f"An order may have at most {MAX_WAITING} photos that belong to no parcel yet")


async def room_for_video(db: AsyncSession, project_id: int) -> None:
    waiting = await db.scalar(
        select(func.count())
        .select_from(DrukArmyPhoto)
        .where(DrukArmyPhoto.project_id == project_id, _FREE, DrukArmyPhoto.video.is_not(None))
    )
    if waiting >= MAX_WAITING_VIDEOS:
        raise HTTPException(409, f"An order may have at most {MAX_WAITING_VIDEOS} videos that belong to no test print")


async def add(db: AsyncSession, project_id: int, upload: UploadFile, actor: User) -> DrukArmyPhotoOut:
    """Keep one photo of an order made of a request, and commit it. All or nothing."""
    uploader = actor.id
    async with photo_writes.admit():
        await _with_room(db, project_id)  # a first look, before anything is decoded; it decides nothing
        content = await upload.read(MAX_PHOTO_BYTES + 1)
        if len(content) > MAX_PHOTO_BYTES:
            raise HTTPException(413, f"A photo may be at most {MAX_PHOTO_BYTES} bytes")
        photo = DrukArmyPhoto(
            project_id=project_id,
            stored_name=f"{uuid4().hex}.jpg",
            original_name=_display_name(upload.filename),
            uploaded_by_id=uploader,
        )

        async def made() -> None:
            try:
                photo.width, photo.height = await _decoded(content, photo.stored_name)
            except _Refused as refused:
                raise HTTPException(422, str(refused)) from refused

        return await _kept(db, photo, paths_of(photo.stored_name), _with_room, made)


async def add_video(
    db: AsyncSession,
    project_id: int,
    *,
    stored_name: str,
    received: Path,
    name: str | None,
    seconds: int,
    size: tuple[int, int],
    uploader: int,
) -> DrukArmyPhotoOut:
    """Keep the row of a video that is to be made of ``received``, and commit it. All or nothing."""
    photo = DrukArmyPhoto(
        project_id=project_id,
        stored_name=stored_name,
        original_name=_display_name(name),
        width=size[0],
        height=size[1],
        video="processing",
        seconds=seconds,
        uploaded_by_id=uploader,
    )
    return await _kept(db, photo, [received], room_for_video)


async def _kept(
    db: AsyncSession,
    photo: DrukArmyPhoto,
    files: Sequence[Path],
    has_room: Callable[[AsyncSession, int], Awaitable[None]],
    made: Callable[[], Awaitable[None]] | None = None,
) -> DrukArmyPhotoOut:
    """Write the row of ``files``, which ``made`` makes, and commit it. Without the row they go."""
    stored_name, project_id, sent = photo.stored_name, photo.project_id, False
    try:
        if made is not None:
            await made()
        await take_write_lock(db, Project.__table__, project_id)
        await db.execute(select(Project.id).where(Project.id == project_id).with_for_update())
        await has_room(db, project_id)
        db.add(photo)
        await db.flush()
        out = _out(photo)
        sent = True
        await db.commit()
    except BaseException as error:
        if not await _landed(db, stored_name, files, sent):
            raise
        if not isinstance(error, Exception):
            raise
        logger.warning("PrintArmy: a photo was kept although its commit raised %s", type(error).__name__)
    return out


async def _landed(db: AsyncSession, stored_name: str, files: Sequence[Path], sent: bool) -> bool:
    """After a failure: is the row there all the same? If it is not, its files go. An answer nobody can give
    leaves them: a file no row names is never shown, a row without its file is a photo lost."""
    try:
        await db.rollback()
        if sent and await db.scalar(select(DrukArmyPhoto.id).where(DrukArmyPhoto.stored_name == stored_name)):
            return True
    except BaseException as error:
        logger.warning("PrintArmy: what became of a photo is not known (%s); its files stay", type(error).__name__)
        return False
    await disk(_unlink_all, files)
    return False


# --- a video is made ---------------------------------------------------------------------------


async def unmade(db: AsyncSession) -> list[DrukArmyPhoto]:
    """The videos still to be made, in the order they came."""
    return list(await db.scalars(select(DrukArmyPhoto).where(*_UNMADE).order_by(DrukArmyPhoto.id)))


async def order_of_video(db: AsyncSession, photo_id: int) -> int | None:
    """The order of a video still to be made; None – there is no such video any more."""
    return await db.scalar(select(DrukArmyPhoto.project_id).where(DrukArmyPhoto.id == photo_id, *_UNMADE))


async def video_ready(db: AsyncSession, photo_id: int, size: tuple[int, int]) -> bool:
    """Its files are in their place. False – its row is gone. The caller commits, and holds the order's row."""
    return await _say_of_video(db, photo_id, video="ready", width=size[0], height=size[1])


async def video_failed(db: AsyncSession, photo_id: int, reason: str) -> bool:
    """It could not be made. The same."""
    return await _say_of_video(db, photo_id, video="failed", failure=reason)


async def _say_of_video(db: AsyncSession, photo_id: int, **values) -> bool:
    done = await db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id == photo_id, *_UNMADE).values(**values))
    return done.rowcount > 0


# --- a report's ------------------------------------------------------------------------------


async def _locked(db: AsyncSession, *where) -> list[DrukArmyPhoto]:
    return list(
        await db.scalars(
            select(DrukArmyPhoto)
            .where(*where)
            .order_by(DrukArmyPhoto.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


async def pictures(db: AsyncSession, report_id: int) -> list[Path]:
    """What goes to DrukArmy with a report, in the order it was added."""
    rows = await db.scalars(
        select(DrukArmyPhoto.stored_name).where(DrukArmyPhoto.report_id == report_id).order_by(DrukArmyPhoto.id)
    )
    return [paths_of(name)[0] for name in rows]


async def bind(db: AsyncSession, report_id: int, photo_ids: Sequence[int], project_id: int | None) -> None:
    """Make these, and only these, the photos of a report. Its own and the order's free ones may be chosen,
    but no video. The caller commits; it holds the report's row or has just made it."""
    wanted = set(photo_ids)
    chosen = [
        photo
        for photo in await _locked(db, DrukArmyPhoto.id.in_(wanted))
        if photo.report_id == report_id or (photo.video is None and _free(photo, project_id))
    ]
    if len(chosen) != len(wanted):
        raise HTTPException(404, NOT_THESE)
    await _give_back(db, DrukArmyPhoto.report_id == report_id, DrukArmyPhoto.id.not_in(wanted))
    await db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id.in_(wanted)).values(report_id=report_id))


def _free(photo: DrukArmyPhoto, project_id: int | None) -> bool:
    """Whether it waits on this order for somebody to take it along."""
    return photo.report_id is None and photo.sample_id is None and photo.project_id == project_id is not None


async def unbind(db: AsyncSession, report_id: int) -> None:
    """The report is given up: its photos wait on the order again, or go with an order that is gone."""
    await _give_back(db, DrukArmyPhoto.report_id == report_id)


async def _give_back(db: AsyncSession, *where) -> None:
    photos = await _locked(db, *where)
    back = [photo.id for photo in photos if photo.project_id is not None]
    await db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id.in_(back)).values(report_id=None))
    await _remove(db, [photo for photo in photos if photo.project_id is None])


async def released(db: AsyncSession, report_id: int) -> None:
    """The report is there: the photos of an order that is gone have nothing more to wait for. In the
    transaction that says so, with the report's row held."""
    await _remove(db, await _locked(db, DrukArmyPhoto.report_id == report_id, DrukArmyPhoto.project_id.is_(None)))


# --- a test print's --------------------------------------------------------------------------


async def of_sample(db: AsyncSession, sample_id: int) -> list[DrukArmyPhoto]:
    """Its photos and its video, in the order they came."""
    found = await db.scalars(
        select(DrukArmyPhoto)
        .where(DrukArmyPhoto.sample_id == sample_id)
        .order_by(DrukArmyPhoto.id)
        .execution_options(populate_existing=True)
    )
    return list(found)


async def take_along(db: AsyncSession, sample_id: int, photo_ids: Sequence[int], project_id: int) -> None:
    """Make these the files of a test print, beside what of it is there already: that stays. The order's free ones
    and its own may be chosen, and what is its own and not there is free again when it is not. The caller commits;
    it holds the sample's row or has just made it."""
    wanted = set(photo_ids)
    chosen = [
        photo
        for photo in await _locked(db, DrukArmyPhoto.id.in_(wanted))
        if photo.sample_id == sample_id or _free(photo, project_id)
    ]
    if len(chosen) != len(wanted):
        raise HTTPException(404, NOT_ITS)
    left_out = [DrukArmyPhoto.sample_id == sample_id, DrukArmyPhoto.arrived.is_(False), DrukArmyPhoto.id.not_in(wanted)]
    await db.execute(update(DrukArmyPhoto).where(*left_out).values(sample_id=None))
    await db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id.in_(wanted)).values(sample_id=sample_id))


async def mark_arrived(db: AsyncSession, photo_ids: Iterable[int]) -> None:
    """DrukArmy has these. The caller commits."""
    await db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id.in_(list(photo_ids))).values(arrived=True))


async def set_free(db: AsyncSession, sample_id: int) -> None:
    """The test print is given up, and nothing of it is there: its files wait on the order again."""
    await db.execute(
        update(DrukArmyPhoto)
        .where(DrukArmyPhoto.sample_id == sample_id, DrukArmyPhoto.arrived.is_(False))
        .values(sample_id=None)
    )


# --- they go ---------------------------------------------------------------------------------


async def _remove(db: AsyncSession, photos: Sequence[DrukArmyPhoto]) -> None:
    """The rows now, the files after the commit."""
    names = [photo.stored_name for photo in photos]
    await db.execute(delete_rows(DrukArmyPhoto).where(DrukArmyPhoto.id.in_([photo.id for photo in photos])))
    _remove_after_commit(db, names)


async def delete(db: AsyncSession, photo_id: int) -> None:
    """Delete one photo and commit; not one a report or a test print still has to take along."""
    async with photo_writes.admit():
        await take_write_lock(db, DrukArmyPhoto.__table__, photo_id)
        found = await _locked(db, DrukArmyPhoto.id == photo_id, DrukArmyPhoto.project_id.is_not(None))
        if not found:
            raise HTTPException(404, "Photo not found")
        state = await db.scalar(select(DrukArmyReport.state).where(DrukArmyReport.id == found[0].report_id))
        if state is not None and state not in FINISHED_REPORTS:
            raise HTTPException(409, "PrintArmy does not have the report of this photo yet")
        state = await db.scalar(select(DrukArmySample.state).where(DrukArmySample.id == found[0].sample_id))
        if state is not None and state not in FINISHED_SAMPLES:
            raise HTTPException(409, "PrintArmy does not have the test print of this photo yet")
        await _remove(db, found)
        await db.commit()
        await drain()


async def forget_project(db: AsyncSession, project_id: int) -> None:
    """The order is about to go, and its photos with it; those of a report on its way wait for it without an
    order. In the deleting transaction; the files leave after its commit."""
    # The reports first: one that arrives meanwhile either is seen here or sees its photos without an order.
    of_reports = select(DrukArmyPhoto.report_id).where(DrukArmyPhoto.project_id == project_id)
    reports = await db.execute(
        select(DrukArmyReport.id, DrukArmyReport.state)
        .where(DrukArmyReport.id.in_(of_reports))
        .order_by(DrukArmyReport.id)
        .with_for_update()
    )
    on_their_way = {report_id for report_id, state in reports if state not in FINISHED_REPORTS}
    photos = await _locked(db, DrukArmyPhoto.project_id == project_id)
    kept = [photo.id for photo in photos if photo.report_id in on_their_way]
    await db.execute(update(DrukArmyPhoto).where(DrukArmyPhoto.id.in_(kept)).values(project_id=None))
    await _remove(db, [photo for photo in photos if photo.id not in kept])
