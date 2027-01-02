"""The videos of a test print: taken in, made into what goes to DrukArmy, and kept beside its photos (spec
drukarmy-quality, §1а).

Like a photo, a video is never kept as it was sent: a telephone writes the place into it, and often in a format the
curator's browser does not play. What comes lies in ``DATA_DIR/drukarmy-video-in`` – not in a backup – until ffmpeg
has made an ordinary MP4 of it, then it goes, whatever became of it. The row and the files that stay are
``drukarmy_photos``'s.

* **What was sent is never trusted.** ffprobe and ffmpeg open it as one of a few video containers and nothing else,
  and no protocol but a file's: a playlist by that name would have them read other files, or ask other servers.
* **One encoder for the whole server** (``encoder_slot``), shared with the timelapses, and each child is owned to its
  end (``media_child``).
* **A row is ``ready`` only when its files are in their place.** Cut off anywhere before, it is made from the
  beginning at the next start; without what it was made of it is ``failed``, and its person adds it again.
* **Whoever deletes the row stops the work** (``drukarmy_photos.making``).
* **A full restore stops the work and proves it** (:meth:`VideoRuntime.quiesce_for_restore`): what comes in meanwhile
  is refused.

Routes decide who may ask.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import shutil
import threading
from collections.abc import AsyncIterator, Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.core.config import settings
from backend.app.models.user import User
from backend.app.schemas.drukarmy import DrukArmyPhotoOut
from backend.app.services import drukarmy_photos, drukarmy_samples, drukarmy_sync, drukarmy_takes, media_child
from backend.app.services.camera import get_ffmpeg_path
from backend.app.services.drukarmy_connection import _refusal
from backend.app.services.drukarmy_photos import making, photo_writes
from backend.app.services.encoder_slot import encoder_slot
from backend.app.services.order_fulfilment import lock_order
from backend.app.services.preview_artifacts import disk
from backend.app.services.timelapse_processor import ENCODER_THREADS, ffprobe_beside, parse_progress_seconds

logger = logging.getLogger(__name__)

#: The folder under ``DATA_DIR``; a backup leaves it out.
RECEIVED_DIRECTORY = "drukarmy-video-in"

MAX_BYTES = 500 * 1024 * 1024
MAX_SECONDS = 180
#: Of a frame, asked before it is decoded: a little over 8K.
MAX_PIXELS = 40_000_000
#: More than what comes of the longest one.
MADE_BYTES = 95 * 1024 * 1024
LONG_SIDE, SMALL_SIDE, FRAMES = 1280, 480, 30

ENCODE_SECONDS, IDLE_SECONDS, PROBE_SECONDS = 2 * 3600.0, 120.0, 60.0
_BLOCK = 4 * 1024 * 1024
_STOPS_WITHIN = 20.0

# What a file by a person may make these programs read: itself, as a video.
_ONLY_A_VIDEO = ("-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm")

RESTORE_CLOSED = "Videos cannot be added from the start of a data restore until BamDude restarts"
# What a video that came to nothing says of itself.
NO_ROOM = "There is no room on the BamDude server's disk for this video."
NO_FFMPEG = "Videos need ffmpeg on the BamDude server. Photos can be added without it."
DAMAGED = "This video could not be read to its end: it may be damaged."


def received_root() -> Path:
    return Path(settings.base_dir) / RECEIVED_DIRECTORY  # SEC-PATH-OK: a module constant, never input


def _received(stored_name: str) -> Path:
    """What was sent for the video of this name (the photo writer's own)."""
    return received_root() / f"{Path(stored_name).stem}.part"


def _made(stored_name: str) -> tuple[Path, Path]:
    """The video being made and its picture, before they are moved."""
    return received_root() / f"{Path(stored_name).stem}.mp4", received_root() / f"{Path(stored_name).stem}.jpg"


def _programs() -> tuple[str, str] | None:
    """ffmpeg and ffprobe, when both are there."""
    ffmpeg = get_ffmpeg_path()
    probe = shutil.which(ffprobe_beside(ffmpeg)) if ffmpeg else None
    return (ffmpeg, probe) if probe else None


def available() -> bool:
    return _programs() is not None


def _free_bytes() -> int:
    return shutil.disk_usage(settings.base_dir).free


# --- What was sent ----------------------------------------------------------------------------------


class _Seen(NamedTuple):
    seconds: float
    #: As a person sees it: upright.
    width: int
    height: int
    #: None – it does not say, or it changes.
    frames: float | None


def _unreadable() -> HTTPException:
    return _refusal(
        422, "drukarmy_video_unreadable", "This file is not a video BamDude can read. Choose an MP4, MOV, WebM or MKV."
    )


async def _asked(path: Path, *what: str, on_line=None) -> bytes:
    """What ffprobe says of a file."""
    programs = _programs()
    if programs is None:
        raise _unavailable()
    argv = [programs[1], "-v", "error", *_ONLY_A_VIDEO, "-select_streams", "V:0", *what, str(path)]
    said = await media_child.run(
        argv, name="drukarmy-video-probe", hard_seconds=PROBE_SECONDS, stdout_limit=65536, on_line=on_line
    )
    if not said.ok:
        raise _unreadable()
    return said.stdout


async def _probe(path: Path) -> _Seen:
    """Raises when it is no video."""
    wanted = "format=duration:stream=width,height,avg_frame_rate:stream_tags=rotate:stream_side_data=rotation"
    try:
        said = json.loads(await _asked(path, "-show_entries", wanted, "-of", "json"))
        (stream,) = said["streams"]
        width, height = int(stream["width"]), int(stream["height"])
        turned = [part["rotation"] for part in stream.get("side_data_list", []) if "rotation" in part]
        turned += [stream.get("tags", {}).get("rotate", 0)]  # as older versions tell it
        if round(float(turned[0])) % 180:
            width, height = height, width
        frames, _, per = stream["avg_frame_rate"].partition("/")
        rate = float(frames) / float(per or 1) if float(per or 1) else None
        seconds = float(said["format"].get("duration") or 0) or await _last_frame(path)
    except (KeyError, TypeError, ValueError) as e:
        raise _unreadable() from e
    if not (0 < width * height <= MAX_PIXELS and seconds > 0):
        raise _unreadable()
    return _Seen(seconds, width, height, rate or None)


async def _last_frame(path: Path) -> float:
    """How long a video is that does not say so – a browser's own recording: when its last frame is."""
    last = 0.0

    def on_line(line: str) -> None:
        nonlocal last
        last = max(last, float(line.strip(",") or 0))

    await _asked(path, "-show_entries", "packet=pts_time", "-of", "csv=p=0", on_line=on_line)
    return last


def _fitted(width: int, height: int) -> tuple[int, int]:
    """The size it is made in, as the command below works it out."""
    by = min(1.0, LONG_SIDE / max(width, height))
    return max(2, round(width * by / 2) * 2), max(2, round(height * by / 2) * 2)


def _unavailable() -> HTTPException:
    return _refusal(503, "drukarmy_video_unavailable", NO_FFMPEG)


def _too_large() -> HTTPException:
    return _refusal(413, "drukarmy_video_large", f"A video may be at most {MAX_BYTES // 1024**2} MB")


def _no_room() -> HTTPException:
    return _refusal(507, "drukarmy_video_no_room", NO_ROOM)


async def receive(
    db: AsyncSession, project_id: int, name: str | None, chunks: AsyncIterator[bytes], length: int | None, actor: User
) -> DrukArmyPhotoOut:
    """Take in one video of an order made of a request, and have it made. All or nothing; no transaction is open
    while it comes. ``length`` – how long the body says it is."""
    if not available():
        raise _unavailable()
    if (length or 0) > MAX_BYTES:
        raise _too_large()
    uploader = actor.id
    with videos.receiving():
        await _is_wanted(db, project_id)  # a first look, before a telephone sends for minutes
        if await disk(_free_bytes) < (length or 0) + MADE_BYTES:
            raise _no_room()
        stored_name = f"{uuid4().hex}.mp4"
        received = _received(stored_name)
        try:
            await _written(chunks, received)
            seen = await _probe(received)
            if seen.seconds > MAX_SECONDS + 0.5:
                raise _refusal(422, "drukarmy_video_long", f"A video may be at most {MAX_SECONDS // 60} minutes long")
            await _is_wanted(db, project_id)
        except BaseException as e:
            await disk(_erase, [received])
            if isinstance(e, OSError) and e.errno == errno.ENOSPC:
                raise _no_room() from e
            raise
        seconds = max(1, round(seen.seconds))
        out = await drukarmy_photos.add_video(
            db,
            project_id,
            stored_name=stored_name,
            received=received,
            name=name,
            seconds=seconds,
            size=_fitted(seen.width, seen.height),
            uploader=uploader,
        )
        videos.submit(out.id, stored_name, seconds)
    return out


async def _is_wanted(db: AsyncSession, project_id: int) -> None:
    await drukarmy_samples.is_wanted(db, await drukarmy_takes.made_of(db, project_id))
    await drukarmy_photos.room_for_video(db, project_id)
    await db.commit()


async def _written(chunks: AsyncIterator[bytes], path: Path) -> None:
    await disk(received_root().mkdir, parents=True, exist_ok=True)
    size, held = 0, bytearray()
    async for chunk in _while_open(chunks):
        size += len(chunk)
        if size > MAX_BYTES:
            raise _too_large()
        held += chunk
        if len(held) >= _BLOCK:
            await disk(_append, path, bytes(held))
            held.clear()
    await disk(_append, path, bytes(held))


async def _while_open(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """The body as it comes, until a restore begins: that one does not wait for a telephone."""
    body = aiter(chunks)
    while True:
        part = asyncio.ensure_future(anext(body, None))
        try:
            while not (await asyncio.wait({part}, timeout=0.2))[0]:
                if videos.closed:
                    raise HTTPException(503, RESTORE_CLOSED)
        finally:
            part.cancel()
        if (chunk := part.result()) is None:
            return
        yield chunk


def _append(path: Path, data: bytes) -> None:
    with path.open("ab") as out:
        out.write(data)


def _erase(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            logger.warning("DrukArmy: %s of a video was not removed: %s", path.suffix, type(e).__name__)


# --- What is made of it -------------------------------------------------------------------------------


def _command(ffmpeg: str, source: Path, target: Path, frames: float | None) -> list[str]:
    """An MP4 every browser plays, upright, with the picture and the sound and nothing else of what was sent."""
    filters = [_scale(LONG_SIDE)]
    if frames is None or frames > FRAMES + 0.5:
        filters.insert(0, f"fps={FRAMES}")
    return [
        *(ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-progress", "pipe:1"),
        *(*_ONLY_A_VIDEO, "-threads", str(ENCODER_THREADS), "-i", str(source)),
        *("-map", "0:V:0", "-map", "0:a:0?", "-t", str(MAX_SECONDS + 1)),
        *("-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1"),
        *("-vf", ",".join(filters), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23"),
        *("-maxrate", "3M", "-bufsize", "6M", "-pix_fmt", "yuv420p", "-threads", str(ENCODER_THREADS)),
        *("-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", str(target)),
    ]


def _scale(side: int) -> str:
    """No longer than ``side`` either way, both of them even."""
    long = f"trunc(min({side},max(iw,ih))/2)*2"
    return f"scale='if(gt(iw,ih),{long},-2)':'if(gt(iw,ih),-2,{long})'"


def _still(ffmpeg: str, source: Path, target: Path, at: float) -> list[str]:
    return [
        *(ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *_ONLY_A_VIDEO),
        *("-ss", f"{at:.2f}", "-i", str(source), "-frames:v", "1", "-update", "1", "-q:v", "4"),
        *("-vf", _scale(SMALL_SIDE), str(target)),
    ]


class VideoNotMade(Exception):
    """Why a video came to nothing: an English sentence for its person, translated where it is shown."""


class _Stopped(Exception):
    """It was stopped; what was sent waits for the next start, unless the row is gone."""


class _Job:
    """One video being made."""

    def __init__(self, photo_id: int, stored_name: str, seconds: int):
        self.photo_id, self.stored_name, self.seconds = photo_id, stored_name, seconds
        #: None – it waits for the encoder.
        self.percent: int | None = None
        self.stop, self.done, self.gone = asyncio.Event(), asyncio.Event(), False

    async def drop(self) -> None:
        """Its row is gone: stop, and leave nothing of it."""
        self.gone = True
        self.stop.set()
        await self.done.wait()


class VideoRuntime:
    """What comes in and what is being made."""

    def __init__(self) -> None:
        self.closed = False
        self._coming = 0
        self._tasks: set[asyncio.Task] = set()
        #: The ends of encoders that were not seen to end.
        self._unended: list[threading.Event] = []

    @contextmanager
    def receiving(self):
        if self.closed:
            raise HTTPException(503, RESTORE_CLOSED)
        self._coming += 1
        try:
            yield
        finally:
            self._coming -= 1

    async def start(self) -> None:
        """Take up what was being made when BamDude ended, and erase what no video is made of."""
        self.closed = False
        async with database.async_session() as db:
            waiting = await drukarmy_photos.unmade(db)
        await disk(_swept, {_received(photo.stored_name).name for photo in waiting})
        for photo in waiting:
            self.submit(photo.id, photo.stored_name, photo.seconds)

    def submit(self, photo_id: int, stored_name: str, seconds: int) -> None:
        """Have a video made. Closed, the next start does it."""
        if self.closed or stored_name in making:
            return
        job = making[stored_name] = _Job(photo_id, stored_name, seconds)
        task = asyncio.create_task(self._run(job), name="drukarmy-video")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def quiesce_for_restore(self, timeout: float = 60.0) -> bool:
        """Take nothing in, stop what is being made and see its end. False – something of it may still write."""
        self.closed = True
        for job in list(making.values()):
            job.stop.set()
        try:
            async with asyncio.timeout(timeout):
                while self._coming or self._tasks:
                    await asyncio.sleep(0.05)
        except TimeoutError:
            return False
        self._unended = [ended for ended in self._unended if not ended.is_set()]
        return not self._unended

    async def stop(self) -> None:
        """BamDude ends: what is being made is made from the beginning at the next start."""
        if not await self.quiesce_for_restore(_STOPS_WITHIN):
            logger.warning("DrukArmy: a video is still being made at shutdown")
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=5)

    # --- one video ---

    async def _run(self, job: _Job) -> None:
        over = False
        try:
            await self._carried_out(job)
            over = True
        except _Stopped:
            pass
        except Exception:
            logger.exception("DrukArmy: video %s is to be made again", job.photo_id)
        finally:
            await disk(_erase, [*_made(job.stored_name), *([_received(job.stored_name)] if over or job.gone else [])])
            making.pop(job.stored_name, None)
            job.done.set()

    async def _carried_out(self, job: _Job) -> None:
        """Make it and keep what came of it. After this nothing more is made of what was sent."""
        reason, size = None, None
        try:
            size = await self._encoded(job)
        except VideoNotMade as e:
            reason = str(e)
        except OSError as e:
            reason = NO_ROOM if e.errno == errno.ENOSPC else DAMAGED
        if size is None:
            logger.info("DrukArmy: video %s was not made: %s", job.photo_id, reason)
            await self._settled(job, reason=reason)
            return
        if photo_writes.closed:
            raise _Stopped
        async with photo_writes.admit():
            await _moved(job.stored_name)
            await self._settled(job, size=size)  # a row that is gone takes the files along: it waits for us

    async def _encoded(self, job: _Job) -> tuple[int, int]:
        source, (target, still) = _received(job.stored_name), _made(job.stored_name)
        programs = _programs()
        if programs is None:
            raise VideoNotMade(NO_FFMPEG)
        if not await disk(source.is_file):
            raise VideoNotMade("This video is not on the BamDude server any more. Add it again.")
        try:
            sent = await _probe(source)
        except HTTPException:
            raise VideoNotMade(DAMAGED) from None

        def on_line(line: str) -> None:
            if (made := parse_progress_seconds(line)) is not None:
                job.percent = max(job.percent or 0, min(99, int(made / job.seconds * 100)))

        ticket, unended = await encoder_slot.acquire(job.stop), []
        try:
            if ticket is None or job.stop.is_set():
                raise _Stopped
            await self._child(
                _command(programs[0], source, target, sent.frames),
                hard_seconds=ENCODE_SECONDS,
                idle_seconds=IDLE_SECONDS,
                stop=job.stop,
                on_line=on_line,
                on_unreaped=unended.append,
            )
        finally:
            if unended:
                self._unended += unended
                encoder_slot.keep_until_reaped(ticket, unended[0])
            else:
                encoder_slot.release(ticket)
        try:
            kept = await _probe(target)
        except HTTPException:
            raise VideoNotMade(DAMAGED) from None
        await self._child(
            _still(programs[0], target, still, min(1.0, kept.seconds / 2)), hard_seconds=PROBE_SECONDS, stop=job.stop
        )
        if not await disk(still.is_file):
            raise VideoNotMade(DAMAGED)
        return kept.width, kept.height

    @staticmethod
    async def _child(argv: list[str], **how) -> None:
        result = await media_child.run(argv, name="drukarmy-video", **how)
        if result.status == media_child.CANCELLED:
            raise _Stopped
        if result.status in (media_child.TIMEOUT, media_child.STALLED):
            raise VideoNotMade("Making this video took too long. Add a shorter one.")
        if "No space left" in (result.reason or ""):
            raise VideoNotMade(NO_ROOM)
        if not result.ok:
            raise VideoNotMade(DAMAGED)

    @staticmethod
    async def _settled(job: _Job, *, size: tuple[int, int] | None = None, reason: str | None = None) -> None:
        """Write down what became of it, and let the test print that waited for it go."""
        async with database.async_session() as db:
            project_id = await drukarmy_photos.order_of_video(db, job.photo_id)
            await db.commit()
            if project_id is None:
                return
            # The order first, as whoever deletes it or presses something of its test print takes them.
            await lock_order(db, project_id)
            if size is not None:
                kept = await drukarmy_photos.video_ready(db, job.photo_id, size)
            else:
                kept = await drukarmy_photos.video_failed(db, job.photo_id, reason)
            waited = await drukarmy_samples.video_settled(db, job.photo_id) if kept else None
            await db.commit()
        if waited is not None:
            take_id, sample_id = waited
            drukarmy_sync.sync_runtime.hurry(take_id, ("sample", sample_id))


async def _moved(stored_name: str) -> None:
    """Put what was made in its place, and see it on the disk before a row says it is there."""
    await disk(_move, list(zip(_made(stored_name), drukarmy_photos.paths_of(stored_name), strict=True)))


def _move(pairs: list[tuple[Path, Path]]) -> None:
    for source, target in pairs:
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb+") as made:
            os.fsync(made.fileno())
        shutil.move(source, target)


def _swept(wanted: set[str]) -> None:
    if received_root().is_dir():
        _erase(path for path in received_root().iterdir() if path.name not in wanted and path.is_file())


videos = VideoRuntime()
