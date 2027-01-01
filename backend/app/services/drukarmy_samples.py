"""The one writer of ``drukarmy_samples``: a test print for the take's curator (spec drukarmy-quality, §2, §3).

Like a parcel's report it is an intent first: :func:`press` writes it, and :func:`advance` carries it out for
whoever has just read the take. What goes next is decided by ``drukarmy_sampling.next_step``; here it is done,
one step at a time, and the take is read again before the following one.

* **A file goes once.** ``sent_at`` is written before it goes and taken back only when it is known that nothing
  got there. While it is set, nothing else goes: the file is looked for by its name, the one BamDude gave it,
  and no sooner than :data:`PAUSE` after is it sent again.
* **Nothing goes to a curator who has answered.** A file would send an accepted take back to them and take the
  passed check away, and a kit they have refused would be shown to them again. What is left behind stays with
  its sample, marked: free, it would get into the next one.
* **The answer is the latest sample's** that they have something of and that has none yet.
* **A file that is going out can be cut off** (:func:`no_files`): a video goes for minutes, and its person may
  think better of it, or its order may go. Only the sending itself is cancelled, never what is around it: a
  fresh pair of tokens could be lost with it.

Whoever sends holds the take's ``drukarmy_takes.lock``, and a person's door does too. Persons' doors commit;
:func:`press` and :func:`video_settled` do not.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Coroutine, Iterable, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.drukarmy import FINISHED_SAMPLES, DrukArmyPhoto, DrukArmySample, DrukArmyTake
from backend.app.models.project import Project
from backend.app.models.user import User
from backend.app.schemas.drukarmy_sample import DrukArmySampleIn
from backend.app.services import drukarmy, drukarmy_connection, drukarmy_photos, drukarmy_takes
from backend.app.services.drukarmy_connection import _refusal, code_of, words_of
from backend.app.services.drukarmy_reading import Check, TakeFacts, kept_reasons
from backend.app.services.drukarmy_reports import OF_THE_CONNECTION, PAUSE, held_row, is_ahead, is_due
from backend.app.services.drukarmy_sampling import (
    OPEN,
    File,
    Pressed,
    arrived,
    at_least,
    fresh_words,
    next_step,
)

logger = logging.getLogger(__name__)

#: A sample that has not gone for so long is told of.
_SILENT = timedelta(hours=1)
MOST_PHOTOS = 10
#: A file that was cut off is closed within so many seconds.
_CLOSED_WITHIN = 5.0

# A refusal the person has to do something about; after any other the sample waits and goes by itself.
_FOR_GOOD = ("drukarmy_sample_refused", "drukarmy_request_gone", "drukarmy_photo_lost")


# --- The file that is going out ----------------------------------------------------------------------


class _Uploads:
    """What is being sent right now, and whose files may not go."""

    def __init__(self) -> None:
        self.closed = False
        self.barred: Counter[int] = Counter()
        self.last: dict[int, int] = {}  # the file of each sample that went last; after a restart it is not known
        self._going: dict[int, asyncio.Task[None]] = {}

    def may_go(self, sample_id: int) -> bool:
        return not self.closed and not self.barred[sample_id]

    async def run(self, sample_id: int, file_id: int, sending: Coroutine[Any, Any, None]) -> bool:
        """Send one file. False – it was cut off; whether it got there is not known."""
        if not self.may_go(sample_id):
            sending.close()
            return False
        self.last[sample_id] = file_id
        task = self._going[sample_id] = asyncio.ensure_future(sending)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            await self._cut({task})
            raise
        finally:
            del self._going[sample_id]
        if task.cancelled():
            return False
        task.result()
        return True

    async def interrupt(self, sample_ids: Iterable[int] | None = None) -> None:
        """Cut off the files of these samples (None – of every one), and wait until they are closed."""
        wanted = set(self._going) if sample_ids is None else self._going.keys() & set(sample_ids)
        await self._cut({self._going[number] for number in wanted})

    @staticmethod
    async def _cut(tasks: set[asyncio.Task[None]]) -> None:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=_CLOSED_WITHIN)


uploads = _Uploads()


@asynccontextmanager
async def no_files(sample_ids: Iterable[int]) -> AsyncIterator[None]:
    """No file of these samples goes while this is held; the one going out is cut off."""
    numbers = list(sample_ids)
    uploads.barred.update(numbers)
    try:
        await uploads.interrupt(numbers)
        yield
    finally:
        uploads.barred.subtract(numbers)


@asynccontextmanager
async def no_files_of(db: AsyncSession, project_id: int) -> AsyncIterator[None]:
    """The same for an order that is about to go: its files could not be erased otherwise, open as they are."""
    found = select(DrukArmySample.id).where(DrukArmySample.project_id == project_id, _ON_THE_WAY)
    numbers = list(await db.scalars(found))
    await db.commit()
    async with no_files(numbers):
        yield


async def close_uploads() -> None:
    """No file goes until :func:`open_uploads`; those going out are cut off, and looked for before they go again."""
    uploads.closed = True
    await uploads.interrupt()


def open_uploads() -> None:
    uploads.closed = False


# --- What is on its way ------------------------------------------------------------------------------

_ON_THE_WAY = DrukArmySample.state.not_in(FINISHED_SAMPLES)


async def of_take(db: AsyncSession, take_id: int) -> list[DrukArmySample]:
    """Every sample of a take (its number there), the oldest first."""
    take = select(DrukArmyTake.id).where(DrukArmyTake.da_id == take_id).scalar_subquery()
    query = select(DrukArmySample).where(DrukArmySample.take_id == take).order_by(DrukArmySample.id)
    return list(await db.scalars(query.execution_options(populate_existing=True)))


async def on_the_way(db: AsyncSession, take_id: int) -> DrukArmySample | None:
    """The sample of a take (its number there) that PrintArmy does not have yet."""
    return _going(await of_take(db, take_id))


def _going(rows: Iterable[DrukArmySample]) -> DrukArmySample | None:
    return next((row for row in rows if row.state not in FINISHED_SAMPLES), None)


async def left(db: AsyncSession, take_id: int) -> int:
    """How many steps the sample on its way still needs: each of them comes after a reading."""
    row = await on_the_way(db, take_id)
    files = await drukarmy_photos.of_sample(db, row.id) if row is not None else ()
    return sum(not file.arrived for file in files) + 1 if row is not None else 0


async def due(db: AsyncSession) -> dict[int, int]:
    """The samples with something to send now: the take's number there → the sample. Not one whose video is not
    ready: it is looked at when it is."""
    processing = select(DrukArmyPhoto.sample_id).where(
        DrukArmyPhoto.video == "processing", DrukArmyPhoto.sample_id.is_not(None)
    )
    rows = await db.execute(
        select(DrukArmyTake.da_id, DrukArmySample)
        .join(DrukArmySample, DrukArmySample.take_id == DrukArmyTake.id)
        .where(DrukArmySample.state == "waiting", DrukArmySample.id.not_in(processing))
        .execution_options(populate_existing=True)
    )
    now = drukarmy_takes._now()
    return {take_id: row.id for take_id, row in rows if is_due(row, now)}


async def end_closed(db: AsyncSession, project_id: int | None = None) -> None:
    """A sample of an order that is not in work any more does not go, whether PrintArmy answers or not: the order
    may be opened again. Asked where an order is closed (``project_id``), and of all of them at every pass. The
    caller commits."""
    closed = select(Project.id).where(
        Project.status != "active", True if project_id is None else Project.id == project_id
    )
    await db.execute(
        update(DrukArmySample)
        .where(_ON_THE_WAY, DrukArmySample.project_id.in_(closed))
        .values(state="ended", reason=None, try_after=None)
        .execution_options(synchronize_session=False)
    )


async def unsent(db: AsyncSession) -> list[tuple[int, DrukArmySample]]:
    """What nobody was told of yet: the samples PrintArmy refused and those that have not gone for an hour, each
    with its take's number there. With this they are told of; the caller commits."""
    rows = await db.execute(
        select(DrukArmyTake.da_id, DrukArmySample)
        .join(DrukArmySample, DrukArmySample.take_id == DrukArmyTake.id)
        .where(_ON_THE_WAY)
        .order_by(DrukArmySample.id)
        .execution_options(populate_existing=True)
    )
    late = drukarmy_takes._now() - _SILENT
    found = []
    for take_id, row in rows.tuples().all():
        if row.told or (row.state != "refused" and (row.since > late or await _processing(db, row.id))):
            continue
        found.append((take_id, row))
        await _put(db, row, told={"unsent": True})
    return found


async def _processing(db: AsyncSession, sample_id: int) -> bool:
    return any(file.video == "processing" for file in await drukarmy_photos.of_sample(db, sample_id))


async def _put(db: AsyncSession, row: DrukArmySample, **values: Any) -> None:
    """Write some columns of a sample, and nothing else of it. The caller commits."""
    await db.execute(update(DrukArmySample).where(DrukArmySample.id == row.id).values(**values))


async def _put_waiting(db: AsyncSession, row: DrukArmySample, **values: Any) -> None:
    """The same, and only while it still waits: its order may have been closed, or its person may have given it up,
    while it was being sent."""
    still = (DrukArmySample.id == row.id, DrukArmySample.state == "waiting")
    await db.execute(update(DrukArmySample).where(*still).values(**values))


# --- The press ---------------------------------------------------------------------------------------


async def is_wanted(db: AsyncSession, take: DrukArmyTake) -> None:
    """Raises when nobody waits for a test print of this take, or for more of one."""
    status = await db.scalar(select(Project.status).where(Project.id == take.project_id))
    if take.da_state not in OPEN or status != "active":
        raise _refusal(409, "drukarmy_sample_not_needed", "PrintArmy does not wait for a test print of this order.")


async def press(db: AsyncSession, take: DrukArmyTake, data: DrukArmySampleIn, *, actor: User) -> DrukArmySample:
    """Write down that these files are to go to the take's curator. In the caller's transaction, the order's row
    held. They join the sample the curator looks at now; else it is a new one."""
    await is_wanted(db, take)
    rows, quality, now = await of_take(db, take.da_id), take.quality, drukarmy_takes._now()
    if _going(rows) is not None:
        raise _refusal(
            409, "drukarmy_sample_on_its_way", "A test print of this order is already on its way to PrintArmy."
        )
    row = rows[-1] if rows and await _joins(db, take, rows[-1]) else None
    if row is None:
        row = DrukArmySample(take_id=take.id, project_id=take.project_id, created_by_id=actor.id, created_at=now)
        row.rejected_then = take.da_state == "rejected"
        if quality is not None:  # else the first reading says what was there
            row.known, row.words_then = [number for number, *_ in quality["files"]], quality["words"]
        db.add(row)
    _anew(row)
    row.since, row.sent_at, row.told = now, None, None
    await _says(db, row, data, take, new=True)
    return row


async def _joins(db: AsyncSession, take: DrukArmyTake, last: DrukArmySample) -> bool:
    """Whether the curator has this one before them, whole. To one with files left behind nothing is added: they
    would go with it."""
    if (last.state, last.verdict, take.da_state, last.project_id) != ("there", None, "application", take.project_id):
        return False
    return all(file.arrived for file in await drukarmy_photos.of_sample(db, last.id))


def _anew(row: DrukArmySample) -> None:
    """It may be tried now. A file that nobody answered about keeps its pause: that one may still arrive."""
    row.state, row.try_after, row.reason = "waiting", None, None


async def _says(
    db: AsyncSession, row: DrukArmySample, data: DrukArmySampleIn, take: DrukArmyTake, *, new: bool
) -> None:
    """The files of a sample and what is said of it. ``new`` – what is chosen now has to be enough by itself."""
    row.minutes, row.comment, row.fields_there = data.minutes, data.comment.strip(), False
    await db.flush()
    await drukarmy_photos.take_along(db, row.id, data.photos, row.project_id)
    files = await drukarmy_photos.of_sample(db, row.id)
    going = [file for file in files if not file.arrived]
    if any(file.video == "failed" for file in going):
        raise HTTPException(422, "This video could not be processed. Choose another one, or none.")
    if sum(file.video is not None for file in going) > 1:
        raise HTTPException(422, "A test print takes one video at a time.")
    if sum(file.video is None for file in going) > MOST_PHOTOS:
        raise HTTPException(422, f"A test print takes at most {MOST_PHOTOS} photos at a time.")
    quality = take.quality or {"files": (), "passed": False}
    need = at_least(state=take.da_state, passed=quality["passed"], there=len(quality["files"]))
    counted = going if new else files
    if need == 1 and not counted:
        raise HTTPException(422, "Choose a photo or a video for the curator.")
    if need > 1 and sum(file.video is None for file in counted) < need:
        raise HTTPException(422, "A test print needs at least 2 photos.")


# --- One step ----------------------------------------------------------------------------------------


async def advance(
    db: AsyncSession, user: User, facts: TakeFacts, *, may_send: bool = True, only: int | None = None
) -> bool:
    """What a take just read says of its samples is kept, and the one on its way makes a step (``only`` – that one
    and no other). True – PrintArmy was written to, and the take is to be read again. Under the take's lock;
    raises when PrintArmy does not answer, as a reading does."""
    check = facts.check
    rows = await of_take(db, facts.take_id) if check is not None else []
    if not rows:
        await db.commit()
        return False
    photos = {row.id: await drukarmy_photos.of_sample(db, row.id) for row in rows}
    files = {row.id: await _arrivals(db, row, photos[row.id], check) for row in rows}
    await _answered(db, rows, files, facts)
    row = _going(rows)
    if row is None:
        await db.commit()
        return False
    if row.known is None:
        ours = {file.name for file in files[row.id]}
        known = [file.number for file in check.files if file.name not in ours]
        await _put(db, row, known=known, words_then=check.words)
        await db.refresh(row)
    if not row.fields_there and _are_said(row, check):  # also after an answer that was lost: no pause is left
        await _put(db, row, fields_there=True, try_after=None)
        row.fields_there, row.try_after = True, None
    now = drukarmy_takes._now()
    pressed = Pressed(
        rejected_then=row.rejected_then,
        known=frozenset(row.known),
        fields_there=row.fields_there,
        unanswered=row.sent_at is not None and is_ahead(row.sent_at + PAUSE, now),
    )
    status = await db.scalar(select(Project.status).where(Project.id == row.project_id))
    step = next_step(pressed, files[row.id], check, state=facts.state, order_active=status == "active")
    if step.what in ("there", "end"):
        state = "there" if step.what == "there" else "ended"
        if state == "there":  # also those that lay there before it
            await drukarmy_photos.mark_arrived(db, [file.id for file in files[row.id]])
        await _put(db, row, state=state, sent_at=None, try_after=None, reason=None)
        logger.info("DrukArmy: test print %s of take %s: %s %s", row.id, facts.take_id, state, step.why or "")
    elif step.what == "failed" and row.state == "waiting":
        (failed,) = (photo for photo in photos[row.id] if photo.id == step.file)
        await _put_waiting(db, row, state="refused", reason=failed.failure, try_after=None)
    goes = step.what in ("fields", "file") and row.state == "waiting" and is_due(row, now)
    await db.commit()
    if not goes or not may_send or only not in (None, row.id) or not uploads.may_go(row.id):
        return False
    if step.what == "fields":
        return await _send_words(db, user, facts.take_id, row)
    (photo,) = (photo for photo in photos[row.id] if photo.id == step.file)
    return await _send_file(db, user, facts.take_id, row, photo)


def _files(photos: Iterable[DrukArmyPhoto]) -> list[File]:
    return [File(p.id, p.stored_name, p.video is not None, p.video or "ready", p.arrived) for p in photos]


async def lying_there(db: AsyncSession, row: DrukArmySample, check: Check | None) -> frozenset[int]:
    """Its files PrintArmy has, whatever test print they got there with: none of them goes."""
    if check is None:
        return frozenset()
    return arrived(_files(await drukarmy_photos.of_sample(db, row.id)), check)


async def _arrivals(db: AsyncSession, row: DrukArmySample, photos: Sequence[DrukArmyPhoto], check: Check) -> list[File]:
    """The files of a sample, and which of them got there with it. Of a finished one too: the last file may have
    got there after all. One that lay there at the press is of a sample that was given up while it went: it is not
    sent again, and the curator's answer to it is not this one's."""
    files = _files(photos)
    before = {file.name for file in check.files if file.number in (row.known or ())}
    there = arrived(files, check)
    if new := {file.id for file in files if file.id in there and not file.arrived and file.name not in before}:
        await drukarmy_photos.mark_arrived(db, new)
        await _put(db, row, sent_at=None)
        row.sent_at = None
    return [file._replace(arrived=file.arrived or file.id in new) for file in files]


async def _answered(
    db: AsyncSession, rows: Sequence[DrukArmySample], files: dict[int, list[File]], facts: TakeFacts
) -> None:
    """The curator's answer stays with the sample it is about."""
    if facts.state not in ("accepted", "rejected"):
        return
    seen = [row for row in rows if row.state == "there" or any(file.arrived for file in files[row.id])]
    if not seen or seen[-1].verdict is not None:
        return
    row, check = seen[-1], facts.check
    reasons = kept_reasons(check.reasons) if facts.state == "rejected" else None
    words = fresh_words(check.words, row.words_then)
    await _put(
        db, row, verdict=facts.state, reasons=reasons, words=words, answered_at=drukarmy_takes._now(), sent_at=None
    )
    logger.info("DrukArmy: test print %s of take %s is %s", row.id, facts.take_id, facts.state)


def _are_said(row: DrukArmySample, check: Check) -> bool:
    """Whether the time and the comment are there as they are to be: nothing is written for nothing, and an
    answer that was lost is found so."""
    return (check.comment or "") == row.comment and row.minutes in (None, check.minutes)


async def _send_words(db: AsyncSession, user: User, take_id: int, row: DrukArmySample) -> bool:
    async def send(token: str) -> bool:
        try:
            await drukarmy.change(token, take_id, minutes=row.minutes, comment=row.comment)
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: take %s: %s", take_id, e)
            return False
        return True

    try:
        _, done = await drukarmy_connection.ask(db, user, send)
    except HTTPException as e:
        await _held_up(db, row, e)
        if code_of(e) in OF_THE_CONNECTION:
            raise
        return False
    now = drukarmy_takes._now()
    await _put(db, row, **({"fields_there": True, "reason": None} if done else {"try_after": now + PAUSE}))
    await db.commit()
    return True


async def _send_file(db: AsyncSession, user: User, take_id: int, row: DrukArmySample, photo: DrukArmyPhoto) -> bool:
    """Send one file of a sample. True – what became of it is to be read."""
    before, path, kind = row.sent_at, drukarmy_photos.file_of(photo), drukarmy_photos.content_type_of(photo)
    sent_at = drukarmy_takes._now()
    await _put(db, row, sent_at=sent_at, reason=None, try_after=None)
    await db.commit()

    async def send(token: str) -> bool | None:
        """None – it was cut off."""
        try:
            if path is None:
                raise FileNotFoundError
            sending = drukarmy.attach(token, take_id, path, content_type=kind)
            return await uploads.run(row.id, photo.id, sending) or None
        except drukarmy.AnswerLost as e:
            logger.warning("DrukArmy: test print %s of take %s: %s", row.id, take_id, e)
            return False
        except OSError as e:
            logger.warning("DrukArmy: a file of test print %s was not read: %s", row.id, type(e).__name__)
            raise _refusal(
                409, "drukarmy_photo_lost", "A file of this test print cannot be read. Choose its files again."
            ) from None

    try:
        _, done = await drukarmy_connection.ask(db, user, send)
    except HTTPException as e:  # nothing got there
        await _held_up(db, row, e, sent_at=before)
        if code_of(e) in OF_THE_CONNECTION:
            raise
        return False
    if done:
        await drukarmy_photos.mark_arrived(db, [photo.id])
        await _put(db, row, sent_at=None)
        await db.commit()
        logger.info("DrukArmy: a file of test print %s of take %s is there", row.id, take_id)
    return done is not None


async def _held_up(db: AsyncSession, row: DrukArmySample, error: HTTPException, **before: Any) -> None:
    """Why it did not go, and when it may be tried again: by itself, or when its person says so."""
    for_good = code_of(error) in _FOR_GOOD
    state, try_after = ("refused", None) if for_good else ("waiting", drukarmy_takes._now() + PAUSE)
    await _put_waiting(db, row, state=state, try_after=try_after, reason=words_of(error)[:500], **before)
    await db.commit()
    logger.info("DrukArmy: test print %s did not go (%s)", row.id, code_of(error))


async def not_read(db: AsyncSession, take_id: int, error: HTTPException) -> None:
    """Its take could not be read, so nothing of it was sent."""
    row = await on_the_way(db, take_id)
    if row is not None and row.state == "waiting" and is_due(row, drukarmy_takes._now()):
        await _held_up(db, row, error)
    await db.commit()


# --- What a person decides, and what becomes of its video -------------------------------------------------


def _changed() -> HTTPException:
    return _refusal(409, "drukarmy_sample_changed", "This test print has changed since. Look at it again.")


def _pressed(db: AsyncSession, sample_id: int, *states: str):
    missing = HTTPException(status_code=404, detail="Test print not found")
    return held_row(db, DrukArmySample, sample_id, states, missing=missing, changed=_changed())


async def retry(db: AsyncSession, sample_id: int) -> None:
    """Send it again as it is."""
    async with _pressed(db, sample_id, "waiting", "refused") as row:
        _anew(row)


async def change(db: AsyncSession, sample_id: int, data: DrukArmySampleIn) -> None:
    """Send it as it is said now, with these files beside those that are there. What is going is cut off: it may be
    the very file its person takes out, and then nobody waits to learn what became of it."""
    async with no_files([sample_id]), _pressed(db, sample_id, "waiting", "refused") as row:
        take = await db.get(DrukArmyTake, row.take_id, populate_existing=True)
        _anew(row)
        await _says(db, row, data, take, new=False)
        went = uploads.last.get(sample_id)
        if went is not None and went not in {file.id for file in await drukarmy_photos.of_sample(db, sample_id)}:
            row.sent_at = None


async def drop(db: AsyncSession, sample_id: int) -> None:
    """Send no more of it, and cut off what is going. With nothing there it was no sample, and its files are free."""
    async with no_files([sample_id]), _pressed(db, sample_id, "waiting", "refused", "ended") as row:
        if not any(file.arrived for file in await drukarmy_photos.of_sample(db, sample_id)):
            await drukarmy_photos.set_free(db, sample_id)
            await db.execute(delete(DrukArmySample).where(DrukArmySample.id == sample_id))
        elif row.state == "ended":
            raise _changed()
        else:
            row.state, row.try_after, row.reason = "there", None, None


async def video_settled(db: AsyncSession, photo_id: int) -> tuple[int, int] | None:
    """A video is ready, or could not be made. The take (its number there) and the sample that waited for it and
    may go now; the hour it may take is counted from here. The caller commits."""
    found = await db.execute(
        select(DrukArmyTake.da_id, DrukArmySample, DrukArmyPhoto)
        .join(DrukArmySample, DrukArmySample.take_id == DrukArmyTake.id)
        .join(DrukArmyPhoto, DrukArmyPhoto.sample_id == DrukArmySample.id)
        .where(DrukArmyPhoto.id == photo_id, DrukArmySample.state == "waiting")
        .execution_options(populate_existing=True)
    )
    if (waited := found.tuples().one_or_none()) is None:
        return None
    take_id, row, photo = waited
    if photo.video == "failed":
        await _put_waiting(db, row, state="refused", reason=photo.failure, try_after=None)
        return None
    await _put(db, row, since=drukarmy_takes._now(), try_after=None)
    return take_id, row.id


async def forget_project(db: AsyncSession, project_id: int) -> None:
    """The order is about to go, and its test prints with it: nobody has to be told of a parcel here, and what
    was not sent is not. After its photos, in the deleting transaction."""
    await db.execute(delete(DrukArmySample).where(DrukArmySample.project_id == project_id))
