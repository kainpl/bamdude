"""The one writer of a downtime record's photos («Extended maintenance»).

``downtime_photos`` and the folder ``DATA_DIR/downtime-photos/<record_id>/`` are written here
and nowhere else. It follows the rules of ``services/library_file_photos`` one for one, in its own
code (that store is the library's and is not shared, owner 2026-12-09):

* **A photo is never stored as sent.** It is decoded (PNG, JPEG, WebP only, the header checked
  first), turned upright and saved again with only its colour profile — no EXIF, XMP or
  comments — and a 480 px JPEG copy is made from the same pixels. Decoding runs in a thread, at
  most two at a time, server-wide.
* **A name on disk is the writer's** (``<32 hex>.<ext>``); the client's file name is kept for
  display only.
* **Rows are the authority, the folder is named by the record's id.** A file no row names is
  never served.
* **Files follow the commit.** :func:`forget_record` only notes the files on the session: they
  leave after the ROOT commit; a rolled-back savepoint takes its notes with it; a rollback, or
  a commit that raised, removes nothing.
* **All or nothing.** :func:`add_photo` writes the files, inserts the row and commits; whatever
  stops it before the commit removes the files it wrote; a commit of unknown outcome is read
  back.
* **A full restore owns them while it replaces the storage** (:data:`photo_writes`): it closes
  admission (an add or a delete answers 503), waits for the admitted work and the started
  removals, and a removal whose purge commits after the closure is skipped.

Routes decide WHO may ask (the record's printer scope, ``maintenance:update``); this module
decides what is stored and what is removed.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from collections.abc import Iterable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image, ImageOps
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.database import take_write_lock
from backend.app.models.downtime import DowntimeEvent, DowntimePhoto, DowntimeRecord
from backend.app.services.part_images import PHOTO_FORMATS, _saved_again
from backend.app.services.preview_artifacts import disk
from backend.app.utils.safe_path import safe_join_under

logger = logging.getLogger(__name__)

#: The folder under ``DATA_DIR``. Only this module (and the backup's map) names it.
PHOTOS_DIRECTORY = "downtime-photos"

MAX_PHOTO_BYTES = 20 * 1024 * 1024
#: Checked from the header, before a pixel is decoded.
MAX_PHOTO_PIXELS = 40_000_000
MAX_PHOTOS_PER_RECORD = 30
#: The frames triggers take for one record (``downtime_triggers.attach_frame``) stop here, short of
#: :data:`MAX_PHOTOS_PER_RECORD`: a record that stays open and keeps collecting HMS errors leaves
#: room for the person's own photos.
MAX_TRIGGER_FRAMES_PER_RECORD = 10
PHOTO_DECODES_AT_ONCE = 2
CAPTION_MAX_LENGTH = 500
THUMBNAIL_SIDE = 480

_DECODERS = ("PNG", "JPEG", "WEBP")
MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
THUMBNAIL_MEDIA_TYPE = "image/jpeg"
STORED_NAME = re.compile(r"[0-9a-f]{32}\.(png|jpg|webp)\Z")
_ORIGINAL_NAME_MAX = 255


# -- where things are ------------------------------------------------------------


def photos_root() -> Path:
    return Path(settings.base_dir) / PHOTOS_DIRECTORY  # SEC-PATH-OK: a module constant, never input


def photos_dir(record_id: int) -> Path:
    """The folder of one record's photos. The id is an integer or nothing."""
    return safe_join_under(photos_root(), str(int(record_id)), http=False)


def thumbnail_name(stored_name: str) -> str:
    return f"{stored_name.split('.', 1)[0]}.sm.jpg"


def photo_file(photo: DowntimePhoto, *, small: bool = False) -> Path | None:
    """The file behind a row, or ``None`` for a row whose name is not one of ours."""
    if not STORED_NAME.fullmatch(photo.stored_name or ""):
        return None
    name = thumbnail_name(photo.stored_name) if small else photo.stored_name
    return safe_join_under(photos_dir(photo.record_id), name, http=False)


def media_type(photo: DowntimePhoto, *, small: bool = False) -> str:
    if small:
        return THUMBNAIL_MEDIA_TYPE
    return MEDIA_TYPES.get((photo.stored_name or "").rsplit(".", 1)[-1], "application/octet-stream")


def _files_of(directory: Path, stem: str) -> list[Path]:
    return [directory / f"{stem}.{ext}" for ext in MEDIA_TYPES] + [directory / f"{stem}.sm.jpg"]


# -- the disk (always in a thread, through ``disk``) -------------------------------


def _unlink_all(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Downtime photo file %s was not removed: %s", path.name, type(exc).__name__)


def _remove_folder_if_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass  # not empty, or already gone


def _remove_forgotten(paths: list[Path]) -> None:
    _unlink_all(paths)
    for folder in sorted({path.parent for path in paths}):
        _remove_folder_if_empty(folder)


# -- after the commit ---------------------------------------------------------------

_STATE = "downtime_photos_after_commit"
_tasks: set[asyncio.Task] = set()
_SHUTDOWN_GRACE_SECONDS = 5.0

RESTORE_CLOSED = "Downtime photos are unavailable from the start of a data restore until BamDude restarts"


class _PhotoWriteOwner:
    """Admission of photo disk work, closed by a full restore before it replaces the storage."""

    def __init__(self) -> None:
        self.closed = False
        self.active = 0

    def reopen(self) -> None:
        """A new process (lifespan start, tests): admission open again."""
        if self.active or _tasks:
            raise RuntimeError("downtime photo work is still running")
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
        """Close admission, then wait for admitted work and started removals; False when they did not
        end in time (the restore refuses then; nothing is cancelled and admission stays closed)."""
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


def _remove_after_commit(db, paths: list[Path]) -> None:
    info = getattr(db, "sync_session", db).info
    state = info.get(_STATE)
    if state is None:
        state = info[_STATE] = _Pending()
    state.paths.extend(paths)


@event.listens_for(Session, "after_transaction_create")
def _savepoint_opened(session, transaction) -> None:
    state = session.info.get(_STATE)
    if transaction.nested and state is not None:
        state.marks[transaction] = len(state.paths)


@event.listens_for(Session, "after_soft_rollback")
def _savepoint_rolled_back(session, previous_transaction) -> None:
    state = session.info.get(_STATE)
    if not previous_transaction.nested or state is None:
        return
    del state.paths[state.marks.pop(previous_transaction, 0) :]


@event.listens_for(Session, "after_commit")
def _committed(session) -> None:
    if session.in_nested_transaction():
        return  # a savepoint released: its notes stay with the transaction around it
    state = session.info.pop(_STATE, None)
    if state is None or not state.paths:
        return
    if photo_writes.closed:
        logger.info("Downtime photo files of a purge left to the restore that is replacing the storage")
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("Downtime photo files were not removed after their purge: no running event loop")
        return
    task = loop.create_task(disk(_remove_forgotten, list(state.paths)))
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


# -- encoding -------------------------------------------------------------------------


class _Refused(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _encode(content: bytes) -> tuple[str, bytes, bytes, int, int]:
    """``(ext, photo, small, width, height)`` — the photo saved again and its small copy.
    Nothing is decoded before the header says it is one of ours and within the pixel cap."""
    try:
        with Image.open(io.BytesIO(content), formats=_DECODERS) as probe:
            fmt, (width, height) = probe.format, probe.size
    except Image.DecompressionBombError as exc:
        raise _Refused("pixels") from exc
    except (OSError, ValueError, SyntaxError) as exc:
        raise _Refused("format") from exc
    ext = PHOTO_FORMATS.get(fmt or "")
    if ext is None:
        raise _Refused("format")
    if width * height > MAX_PHOTO_PIXELS:
        raise _Refused("pixels")
    try:
        with Image.open(io.BytesIO(content), formats=_DECODERS) as image:
            image.load()
            upright = ImageOps.exif_transpose(image)
            profile = upright.info.get("icc_profile")
            size = upright.size
            photo = _saved_again(image, upright, ext)
            small = upright
            small.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE))
            if small.mode in ("RGBA", "LA", "PA") or "transparency" in small.info:
                rgba = small.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
                small = flat
            elif small.mode != "RGB":
                small = small.convert("RGB")
            small.info = {}
            buffer = io.BytesIO()
            small.save(buffer, "JPEG", quality=82, optimize=True, **({"icc_profile": profile} if profile else {}))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise _Refused("format") from exc
    if len(photo) > MAX_PHOTO_BYTES:
        raise _Refused("bytes")
    return ext, photo, buffer.getvalue(), size[0], size[1]


def _write_files(directory: Path, stem: str, ext: str, photo: bytes, small: bytes) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{stem}.{ext}").write_bytes(photo)
    (directory / f"{stem}.sm.jpg").write_bytes(small)


def _encode_and_write(content: bytes, directory: Path, stem: str) -> tuple[str, int, int, int]:
    ext, photo, small, width, height = _encode(content)
    _write_files(directory, stem, ext, photo, small)
    return ext, len(photo), width, height


_decode_slots: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _slots() -> asyncio.Semaphore:
    global _decode_slots
    loop = asyncio.get_running_loop()
    if _decode_slots is None or _decode_slots[0] is not loop:
        _decode_slots = (loop, asyncio.Semaphore(PHOTO_DECODES_AT_ONCE))
    return _decode_slots[1]


async def _decoded(content: bytes, directory: Path, stem: str) -> tuple[str, int, int, int]:
    async with _slots():
        return await disk(_encode_and_write, content, directory, stem)


async def _lock_record(db, record_id: int) -> bool:
    """The record row, locked for the count and the insert; ``False`` when it is gone."""
    await take_write_lock(db, DowntimeRecord.__table__, record_id)
    return (
        await db.scalar(select(DowntimeRecord.id).where(DowntimeRecord.id == record_id).with_for_update()) is not None
    )


# -- reads -----------------------------------------------------------------------------


async def list_photos(db, record_id: int) -> list[DowntimePhoto]:
    rows = await db.execute(
        select(DowntimePhoto)
        .where(DowntimePhoto.record_id == record_id)
        .order_by(DowntimePhoto.created_at, DowntimePhoto.id)
    )
    return list(rows.scalars())


async def get_photo(db, record_id: int, photo_id: int) -> DowntimePhoto | None:
    """The photo, only as a photo OF THIS RECORD — the record is what the caller was allowed to see."""
    return await db.scalar(
        select(DowntimePhoto).where(DowntimePhoto.id == photo_id, DowntimePhoto.record_id == record_id)
    )


# -- writes ----------------------------------------------------------------------------


def _display_name(name: str | None) -> str | None:
    text = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = "".join(ch for ch in text if ch.isprintable()).strip()
    return text[:_ORIGINAL_NAME_MAX] or None


def clean_caption(caption: str | None) -> str | None:
    text = " ".join((caption or "").split())
    if len(text) > CAPTION_MAX_LENGTH:
        raise HTTPException(422, f"A caption may be at most {CAPTION_MAX_LENGTH} characters")
    return text or None


async def _read_back(db, record_id: int, stored_name: str) -> DowntimePhoto | None:
    return await db.scalar(
        select(DowntimePhoto).where(DowntimePhoto.record_id == record_id, DowntimePhoto.stored_name == stored_name)
    )


async def add_photo(
    db,
    record: DowntimeRecord,
    content: bytes,
    *,
    original_name: str | None,
    caption: str | None,
    uploader_id: int | None,
) -> DowntimePhoto:
    """Store one photo of ``record`` and commit it. All or nothing."""
    record_id = record.id
    text = clean_caption(caption)
    if not content:
        raise HTTPException(422, "The photo must be a PNG, JPEG or WebP picture")
    if len(content) > MAX_PHOTO_BYTES:
        raise HTTPException(413, f"A photo may be at most {MAX_PHOTO_BYTES} bytes")
    full = HTTPException(409, f"A downtime record may have at most {MAX_PHOTOS_PER_RECORD} photos")
    count = select(func.count()).select_from(DowntimePhoto).where(DowntimePhoto.record_id == record_id)
    # A first look, so a full record is refused before anything is decoded. It decides nothing.
    if int(await db.scalar(count) or 0) >= MAX_PHOTOS_PER_RECORD:
        raise full

    async with photo_writes.admit():
        directory = photos_dir(record_id)
        stem = uuid4().hex
        files = _files_of(directory, stem)
        sent = False
        try:
            try:
                ext, stored_bytes, width, height = await _decoded(content, directory, stem)
            except _Refused as refused:
                if refused.reason == "bytes":
                    raise HTTPException(
                        413, f"Saved again without its metadata, the photo would be larger than {MAX_PHOTO_BYTES} bytes"
                    ) from refused
                if refused.reason == "pixels":
                    raise HTTPException(422, f"The photo may have at most {MAX_PHOTO_PIXELS} pixels") from refused
                raise HTTPException(422, "The photo must be a PNG, JPEG or WebP picture") from refused
            # The cap is decided HERE, under the record's lock and after the slow decode.
            if not await _lock_record(db, record_id):
                raise HTTPException(404, "Downtime record not found")
            if int(await db.scalar(count) or 0) >= MAX_PHOTOS_PER_RECORD:
                raise full
            photo = DowntimePhoto(
                record_id=record_id,
                stored_name=f"{stem}.{ext}",
                original_name=_display_name(original_name),
                caption=text,
                width=width,
                height=height,
                size_bytes=stored_bytes,
                uploaded_by_user_id=uploader_id,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            db.add(photo)
            await db.flush()
            stored_name = photo.stored_name
            sent = True
            await db.commit()
        except BaseException as error:
            landed: DowntimePhoto | None = None
            known = not sent
            try:
                await db.rollback()
                if sent:
                    # The commit raised: it may have landed all the same. Ask before deleting.
                    landed = await _read_back(db, record_id, stored_name)
                    known = True
            except BaseException:
                logger.warning(
                    "Photo of downtime record %s: the outcome of its commit is not known (%s); its files are kept",
                    record_id,
                    type(error).__name__,
                )
            if landed is None:
                if known:
                    await disk(_unlink_all, files)
                    await disk(_remove_folder_if_empty, directory)
                raise
            if not isinstance(error, Exception):
                raise
            logger.warning(
                "Photo of downtime record %s was committed although its commit raised %s",
                record_id,
                type(error).__name__,
            )
            photo = landed
    await db.refresh(photo)
    return photo


async def set_caption(db, photo: DowntimePhoto, caption: str | None) -> DowntimePhoto:
    photo.caption = clean_caption(caption)
    await db.commit()
    await db.refresh(photo)
    return photo


async def delete_photo(db, photo: DowntimePhoto) -> None:
    """Remove one photo: the row first (the events it illustrated keep their text), its files once
    the row is gone for good."""
    record_id = photo.record_id
    paths = [p for p in (photo_file(photo), photo_file(photo, small=True)) if p is not None]
    async with photo_writes.admit():
        await db.execute(update(DowntimeEvent).where(DowntimeEvent.photo_id == photo.id).values(photo_id=None))
        await db.delete(photo)
        await db.commit()
        await disk(_unlink_all, paths)
        await disk(_remove_folder_if_empty, photos_dir(record_id))


async def forget_record(db, record_id: int) -> None:
    """The record is being deleted: its photo rows go, and their files after the commit.

    Called in the deleting transaction and does not commit. Nothing leaves the disk here — the
    transaction may still roll back; the files are noted on the session and removed once its
    root commit has landed.
    """
    rows = (
        await db.execute(
            select(DowntimePhoto.id, DowntimePhoto.stored_name).where(DowntimePhoto.record_id == record_id)
        )
    ).all()
    if not rows:
        return
    folder = photos_dir(record_id)
    paths: list[Path] = []
    for _photo_id, stored_name in rows:
        if STORED_NAME.fullmatch(stored_name or ""):
            paths += [folder / stored_name, folder / thumbnail_name(stored_name)]
    await db.execute(update(DowntimeEvent).where(DowntimeEvent.record_id == record_id).values(photo_id=None))
    await db.execute(delete(DowntimePhoto).where(DowntimePhoto.record_id == record_id))
    _remove_after_commit(db, paths)
