"""What a page is told of the quality check of a take (spec drukarmy-quality, §1, §3, §5): whose turn it is, why a test
print was returned, what became of each try, and what this reader may do about it. From what is kept: nothing is asked
for or written.

The state is the take's own, however its test print got there. A refusal is shown while the take is returned and no
longer: PrintArmy leaves the reasons and the words of it there when a new one is sent, and they would read as an
answer to that one. An older refusal stays with its own try.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.permissions import Permission
from backend.app.i18n.api_errors import refusal_language, translate_sentence
from backend.app.models.archive import PrintArchive
from backend.app.models.drukarmy import FINISHED_SAMPLES, DrukArmySample, DrukArmyTake
from backend.app.models.printer import Printer
from backend.app.models.project import Project
from backend.app.models.user import User
from backend.app.schemas.drukarmy import DrukArmyCheck, DrukArmyPhotoOut, DrukArmyReason, DrukArmySampleOut
from backend.app.schemas.drukarmy_sample import DrukArmySampleWindow
from backend.app.services import drukarmy_photos, drukarmy_samples, drukarmy_videos
from backend.app.services.drukarmy_reading import Check, CheckFile, Reason, read_check, read_reasons
from backend.app.services.drukarmy_sampling import OPEN, at_least, fresh_words
from backend.app.utils.printer_configs import load_printer_config


async def of_order(
    db: AsyncSession, row: DrukArmyTake, reader: User, *, connected: bool, goes: bool, sends: bool
) -> DrukArmyCheck | None:
    """The check of an order's take; None – nobody checks it, and nothing of it went from here. ``connected`` –
    PrintArmy can be asked for who took it; ``goes`` – and a test print on its way is being looked after;
    ``sends`` – something of it is being sent this very moment."""
    rows = [one for one in await drukarmy_samples.of_take(db, row.da_id) if one.project_id == row.project_id]
    if not rows and row.da_state not in OPEN:
        return None
    photos = await drukarmy_photos.of_order(db, row.project_id)
    files: dict[int | None, list[DrukArmyPhotoOut]] = defaultdict(list)
    for photo in photos:
        files[photo.sample_id].append(photo)
    check, last = read_check(row.quality), rows[-1] if rows else None
    state = _state(row, last, check)
    current = last if last is not None and _is_about(state, last, files[last.id], check) else None
    may = reader.has_permission(Permission.ORDERS_UPDATE)
    people = await _names(db, rows)
    shown = [
        _sample(one, files[one.id], people.get(one.created_by_id), may=may, connected=connected, goes=goes)
        for one in rows
    ]
    if last is not None and _moves(shown[-1], goes=goes):
        there = await drukarmy_samples.lying_there(db, last, check)
        shown[-1] = shown[-1].model_copy(update=_going(last, files[last.id], there, sends=sends))
    status = await db.scalar(select(Project.status).where(Project.id == row.project_id))
    action = {"needed": "send", "rejected": "send", "curator": "more"}.get(state)
    returned = check if state == "rejected" else None
    there = _before_the_curator(check, current)
    return DrukArmyCheck(
        state=state,
        photos_there=sum(not file.video for file in there),
        videos_there=sum(file.video for file in there),
        reasons=_reasons(returned.reasons) if returned is not None else [],
        words=fresh_words(returned.words, row.quality["words_before"]) if returned is not None else None,
        passed=check is not None and check.passed,
        has_video=check is not None and check.has_video,
        at_least=_at_least(row, check),
        sample=shown[-1] if current is not None else None,
        earlier=shown[:-1] if current is not None else shown,
        videos=_videos(files[None]),
        actions=[action] if action is not None and may and status == "active" else [],
    )


def _state(row: DrukArmyTake, last: DrukArmySample | None, check: Check | None) -> str:
    if last is not None and last.state not in FINISHED_SAMPLES:
        return "going"
    match row.da_state:
        case "application":
            return "curator" if check is not None and check.files else "needed"
        case "accepted" | "fulfilled":
            return "accepted"
        case "rejected":
            return "rejected"
    return "over"


def _is_about(state: str, last: DrukArmySample, files: Sequence[DrukArmyPhotoOut], check: Check | None) -> bool:
    """Whether the state is the last try's: another one may have been handed in on the site since, or the product
    passed by another take."""
    if state == "curator":
        return last.verdict is None and any(file.arrived for file in files)
    if state == "rejected":
        return last.verdict == state and check is not None and read_reasons(last.reasons) == check.reasons
    return state == "going" or last.verdict == state


def _before_the_curator(check: Check | None, current: DrukArmySample | None) -> Sequence[CheckFile]:
    """What they look at now. A kit they returned stays at PrintArmy beside the new one."""
    if check is None:
        return ()
    returned = current.known or () if current is not None and current.rejected_then else ()
    return [file for file in check.files if file.number not in returned]


def _at_least(row: DrukArmyTake, check: Check | None) -> int:
    passed, there = (check.passed, len(check.files)) if check is not None else (False, 0)
    return at_least(state=row.da_state, passed=passed, there=there)


def _videos(free: Iterable[DrukArmyPhotoOut]) -> Literal["yes", "full", "unavailable"]:
    if not drukarmy_videos.available():
        return "unavailable"
    waiting = sum(file.video is not None for file in free)
    return "full" if waiting >= drukarmy_photos.MAX_WAITING_VIDEOS else "yes"


def _reasons(reasons: Iterable[Reason]) -> list[DrukArmyReason]:
    return [DrukArmyReason(text=reason.text, article=reason.article) for reason in reasons]


async def _names(db: AsyncSession, rows: Iterable[DrukArmySample]) -> dict[int, str]:
    rows = await db.execute(select(User.id, User.username).where(User.id.in_({row.created_by_id for row in rows})))
    return dict(rows.tuples().all())


def _sample(
    row: DrukArmySample,
    files: Sequence[DrukArmyPhotoOut],
    created_by: str | None,
    *,
    may: bool,
    connected: bool,
    goes: bool,
) -> DrukArmySampleOut:
    waits = row.state == "waiting" and any(file.video and file.video.state == "processing" for file in files)
    actions: list[str] = []
    if row.state not in FINISHED_SAMPLES:
        # What goes by itself needs no button: one that waits for a better time does, or for a person's word.
        again = row.state == "refused" or row.reason is not None or (connected and not goes)
        actions = [*(["retry"] if again else []), "change", "drop"]
    elif row.state == "ended" and not any(file.arrived for file in files):
        actions = ["drop"]  # its files are free again
    return DrukArmySampleOut(
        id=row.id,
        state=row.state,
        created_at=row.created_at,
        created_by=created_by,
        minutes=row.minutes,
        comment=row.comment,
        files=files,
        going=None,
        number=None,
        of=None,
        waits_for_video=waits,
        reason=translate_sentence(row.reason, refusal_language()) if row.reason else None,
        verdict=row.verdict,
        reasons=_reasons(read_reasons(row.reasons)),
        words=row.words,
        answered_at=row.answered_at,
        actions=actions if may else [],
    )


def _moves(sample: DrukArmySampleOut, *, goes: bool) -> bool:
    return sample.state == "waiting" and sample.reason is None and goes and not sample.waits_for_video


def _going(
    row: DrukArmySample, files: Sequence[DrukArmyPhotoOut], there: Collection[int], *, sends: bool
) -> dict[str, Any]:
    """What of it is sent now, in the order of ``drukarmy_sampling.next_step``."""
    if row.sent_at is not None and not sends:
        return {"going": "answer"}  # a file nobody answered about: it is looked for before anything else goes
    if not row.fields_there:
        return {"going": "fields"}
    left = [file for file in files if not file.arrived and file.id not in there]
    if any(file.video is not None for file in left):
        return {"going": "video"}
    photos = sum(file.video is None for file in files)
    return {"going": "photo", "number": photos - len(left) + 1, "of": photos} if left else {}


async def window(
    db: AsyncSession,
    row: DrukArmyTake,
    *,
    not_read: Literal["held", "no_answer", "disconnected"] | None,
    printers: Collection[int] | None,
) -> DrukArmySampleWindow:
    """What the window opens with. ``printers`` – the ones its person may know of; None – every one."""
    check = read_check(row.quality)
    return DrukArmySampleWindow(
        not_read=not_read,
        comment=(check.comment or "") if check is not None else "",
        minutes=check.minutes if check is not None else None,
        passed=check is not None and check.passed,
        at_least=_at_least(row, check),
        printer=await _printed_on(db, row.project_id, printers),
    )


async def _printed_on(db: AsyncSession, project_id: int, printers: Collection[int] | None) -> str | None:
    """The model the order was last printed on, as its maker calls it."""
    model = await db.scalar(
        select(Printer.model)
        .join(PrintArchive, PrintArchive.printer_id == Printer.id)
        .where(PrintArchive.project_id == project_id, True if printers is None else Printer.id.in_(printers))
        .order_by(func.coalesce(PrintArchive.started_at, PrintArchive.created_at).desc(), PrintArchive.id.desc())
        .limit(1)
    )
    return (load_printer_config(model) or {}).get("display_name") or model
