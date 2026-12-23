"""The downtime waits journal's one writer («Extended maintenance», spec downtime-waits).

A wait is a stretch a printer that had work stood waiting for a person: paused mid-print — a
runout, an open door, a pause in the file, a person's pause, BamDude's own plate check — holding
its next job behind a plate nobody cleared or behind a swap plate changer with no plate left, or
holding work it could take while the farm stands on its startup hold. It is no incident: the failure
figures never see it, but the statistics count the time the printer stood.

**Every pause is an incident or a wait, never both.** No wait opens while the printer has an open
downtime record, and opening a record — or joining an open one — closes the printer's open wait
at that moment (``downtime_records`` calls :func:`close_open`). The printer's own AI pause is an
incident (:func:`pause_reason` gives None for it). A record a person ends — closes or dismisses
«not downtime» — while the printer still stands paused leaves the rest of the pause a wait
(``downtime_records`` calls :func:`rest_of_pause`). At most one wait is open per printer: the
partial unique index ``ix_downtime_waits_one_open``; a racing second INSERT is refused by it and
opens nothing. A wait shorter than :data:`MIN_SECONDS` is deleted when it closes — the A1 mini's
two-second «check the nozzle» pause after a refill, or a wait an incident replaced at once. A
plate wait of the same print — or a farm-hold wait — that closed at most :data:`PLATE_RESUME_SECONDS`
ago, with no record in between, goes on rather than a new one: a restart of BamDude or a short drop
of the connection made the queue say «offline» for a pass or two. A plate wait of a print whose end BamDude did not
see (the reconcile closed it on the first status after a connect, :func:`note_unseen_end`), opened
within :data:`UNSEEN_END_SECONDS`, starts at that end, approximate — never over the printer's last
wait or a record.

Switched off (``extended_maintenance_enabled``) nothing opens, and an open wait still closes. A
person only marks a wait «not counted» and writes a note: the bounds and the reason are the
printer's facts. Every writer flushes; the caller commits.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.archive import PrintArchive
from backend.app.models.downtime import DowntimeWait
from backend.app.models.printer import Printer
from backend.app.services import downtime_records
from backend.app.services.downtime_records import UNSET

logger = logging.getLogger(__name__)

#: The reasons, closed: named by the frontend's locales.
REASONS: tuple[str, ...] = (
    "filament_runout",
    "door_open",
    "slicer_pause",
    "person_pause",
    "plate_check",
    "printer_message",
    "unknown",
    "plate_not_cleared",
    "farm_startup_hold",
    "plate_changer_empty",
)
#: The printer holds its next job behind a plate nobody cleared.
PLATE = "plate_not_cleared"
#: The printer holds work it could take while the farm stands on its startup hold (2026-12-11).
FARM_HOLD = "farm_startup_hold"
#: A swap printer holds its next job behind a plate changer with no plate left (upstream #3575, G02 N14).
CHANGER = "plate_changer_empty"
#: The reasons of a pause mid-print.
PAUSE_REASONS: frozenset[str] = frozenset(REASONS) - {PLATE, FARM_HOLD, CHANGER}
#: A wait shorter than this is deleted when it closes.
MIN_SECONDS = 60
#: A plate wait of the same print (owner, 2026-12-10) or a farm-hold wait (2026-12-11) that closed this
#: recently goes on instead of a new one: BamDude's restart or a short drop of the connection is no
#: end of the wait.
PLATE_RESUME_SECONDS = 300
#: ``hms_errors.classify_pause_reason`` keys of the printer's own detection — an incident.
PRINTER_DETECTION = frozenset({"ai_first_layer_defect", "ai_spaghetti", "foreign_object"})

#: How long a noted unseen end waits for its print's plate wait (s): the reconcile notes it before it
#: releases the run's claim, and the job behind the plate shows on the next pass or two.
UNSEEN_END_SECONDS = 300
#: The ends of prints BamDude did not see, by printer: ``(archive_id, ended_at, noted_at)``, naive UTC —
#: the reconcile's (:func:`note_unseen_end`), spent by the plate wait it starts.
_unseen_ends: dict[int, tuple[int, datetime, datetime]] = {}

#: BamDude's own plate-check pauses (the hint planted before its pause command).
_PLATE_CHECK_HINTS = frozenset({"plate_objects", "plate_check_unavailable"})
#: The runout kinds that pause and wait for a person (an autoswitch does not).
_RUNOUT_KINDS = frozenset({"pause", "external", "ambiguous"})
_FROM_PAUSE = {
    "user": "person_pause",
    "filament_runout": "filament_runout",
    "door_open": "door_open",
    "presence_check": "plate_check",
    "file_pause_command": "slicer_pause",
    "hms_other": "printer_message",
}


def _utc(at: datetime) -> datetime:
    """The journal's clock: naive UTC."""
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def pause_reason(reason_code: str, hms_code: str | None, full_codes: Sequence[str]) -> tuple[str, str | None] | None:
    """The wait reason and code of a pause ``hms_errors.classify_pause_reason`` classified as
    ``reason_code`` / ``hms_code``, with ``full_codes`` standing. None — the printer's own detection,
    an incident.

    BamDude's own plate-check pause keeps its reason; otherwise a runout the filament classifier
    recognises among the standing codes comes first (it knows the A1's tangled-or-stuck end of reel
    and the external spools the pause classifier does not); the rest maps from the key."""
    from backend.app.services.hms_errors import classify_runout_ecode

    if reason_code in PRINTER_DETECTION:
        return None
    if reason_code in _PLATE_CHECK_HINTS:
        return "plate_check", None
    for code in full_codes:
        match = classify_runout_ecode(code)
        if match is not None and match.kind in _RUNOUT_KINDS:
            return "filament_runout", code
    return _FROM_PAUSE.get(reason_code, "unknown"), hms_code


def standing_runout_codes(status: object | None) -> list[str]:
    """The runout codes a printer paused for filament holds now; empty when it does not stand paused for
    filament: not connected, not in PAUSE, or :func:`pause_reason` names no runout among its codes. The long
    ``hms`` codes come first: they name the slot, ``print_error`` only says that filament ran out. Asks the
    printer's live state only, so it answers with the waits' journal off too; a pause met already standing
    (a restart, a new connection) has no reason yet and is classified from its codes, as the waits do."""
    from backend.app.services.hms_errors import classify_pause_reason

    if status is None or not getattr(status, "connected", False) or getattr(status, "state", None) != "PAUSE":
        return []
    errors = list(getattr(status, "hms_errors", None) or [])
    codes = [error.full_code or error.short_code.replace("_", "") for error in errors]
    reason = getattr(status, "pause_reason", None) or classify_pause_reason([e.short_code for e in errors])[0]
    runouts = [code for code in codes if pause_reason(reason, None, [code]) == ("filament_runout", code)]
    return sorted(runouts, key=len, reverse=True)


def code_and_text(
    printer_id: int, code: str | None, own_code: str | None, own_label: str
) -> tuple[str | None, str | None]:
    """A wait's code in the records' form, and the text of THAT code: the pause classifier's label
    when the code is the one it named (``own_code``), else the catalogue's line — a runout found
    among the standing codes is not the code the classifier named, nor is its label that code's."""
    from backend.app.i18n import current_language
    from backend.app.services import hms_catalogue

    code = code.replace("_", "").upper() if code else None
    own = own_code.replace("_", "").upper() if own_code else None
    text = own_label if code is not None and code == own else None
    if code is not None and text is None:
        text = hms_catalogue.describe(hms_catalogue.device_of(printer_id), code, code, current_language())
    return code, text[:500] if text else None


async def _open_wait(db: AsyncSession, printer_id: int) -> DowntimeWait | None:
    return await db.scalar(
        select(DowntimeWait).where(DowntimeWait.printer_id == printer_id, DowntimeWait.ended_at.is_(None))
    )


async def open_wait(
    db: AsyncSession,
    printer_id: int,
    *,
    reason: str,
    at: datetime,
    hms_code: str | None = None,
    hms_text: str | None = None,
    archive_id: int | None = None,
    start_approximate: bool = False,
) -> DowntimeWait | None:
    """Open a wait for ``printer_id``. None — the journal is off, the printer is gone, it has an open
    downtime record or an open wait (a racing one included)."""
    if reason not in REASONS:
        raise ValueError(f"Unknown downtime wait reason: {reason}")
    if not await downtime_records.is_enabled(db):
        return None
    printer_name = await db.scalar(select(Printer.name).where(Printer.id == printer_id))
    if printer_name is None:
        return None
    if await downtime_records.open_record_id(db, printer_id) is not None:
        return None
    if await _open_wait(db, printer_id) is not None:
        return None
    print_name = None
    if archive_id is not None:
        row = (
            await db.execute(
                select(PrintArchive.print_name, PrintArchive.filename).where(PrintArchive.id == archive_id)
            )
        ).first()
        if row is None:
            archive_id = None
        else:
            name = row.print_name or row.filename
            print_name = name[:255] if name else None
    wait = DowntimeWait(
        printer_id=printer_id,
        printer_name=printer_name,
        started_at=_utc(at),
        reason=reason,
        hms_code=(hms_code or None) and hms_code[:16],
        hms_text=(hms_text or None) and hms_text[:500],
        archive_id=archive_id,
        print_name=print_name,
        start_approximate=start_approximate,
    )
    try:
        async with db.begin_nested():
            db.add(wait)
            await db.flush()
    except IntegrityError:
        # Another writer opened one between the read and the INSERT: the index refused ours.
        return None
    return wait


async def close_open(
    db: AsyncSession,
    printer_id: int,
    *,
    at: datetime,
    reasons: Collection[str] = REASONS,
    end_approximate: bool = False,
) -> DowntimeWait | None:
    """Close the printer's open wait when its reason is one of ``reasons`` — whatever the switch.
    None — nothing such was open, or it was shorter than :data:`MIN_SECONDS` and is deleted."""
    wait = await _open_wait(db, printer_id)
    if wait is None or wait.reason not in reasons:
        return None
    end = max(_utc(at), wait.started_at)
    if (end - wait.started_at).total_seconds() < MIN_SECONDS:
        await db.delete(wait)
        await db.flush()
        return None
    wait.ended_at = end
    wait.end_approximate = end_approximate
    await db.flush()
    return wait


async def rest_of_pause(db: AsyncSession, printer_id: int, *, at: datetime) -> DowntimeWait | None:
    """A person ended the printer's record at ``at`` — closed it or dismissed it «not downtime» — and
    the printer still stands paused: from then on it waits for a person, so the rest of the pause is
    a wait. The reason is the standing pause's, classified as the pause edge classifies it; the
    printer's own detection, an incident no more, is the printer's message it waits on. None — not
    seen paused now (another state, the connection down), or no wait opened (``open_wait``)."""
    from backend.app.services import hms_catalogue, hms_errors
    from backend.app.services.print_usage_journal import active_archive_id
    from backend.app.services.printer_manager import printer_manager

    status = printer_manager.get_status(printer_id)
    if status is None or not getattr(status, "connected", False) or getattr(status, "state", None) != "PAUSE":
        return None
    errors = list(getattr(status, "hms_errors", None) or [])
    try:
        reason_code, reason_label, hms_code = hms_errors.classify_pause_reason(
            [error.short_code for error in errors], None, hms_catalogue.device_of(printer_id)
        )
    except Exception:  # noqa: BLE001 — a person's door never breaks on the waits
        logger.warning("The rest of the pause was not classified for printer %s", printer_id, exc_info=True)
        return None
    full_codes = [error.full_code or error.short_code.replace("_", "") for error in errors]
    verdict = pause_reason(reason_code, hms_code, full_codes)
    reason, code = verdict if verdict is not None else ("printer_message", hms_code)
    code, text = code_and_text(printer_id, code, hms_code, reason_label)
    return await open_wait(
        db,
        printer_id,
        reason=reason,
        at=at,
        hms_code=code,
        hms_text=text,
        archive_id=await active_archive_id(db, printer_id),
    )


async def held(db: AsyncSession, reasons: Collection[str]) -> set[int]:
    """The printers with an open wait of one of ``reasons``."""
    rows = await db.execute(
        select(DowntimeWait.printer_id).where(
            DowntimeWait.ended_at.is_(None),
            DowntimeWait.reason.in_(tuple(reasons)),
            DowntimeWait.printer_id.is_not(None),
        )
    )
    return set(rows.scalars().all())


async def plate_held(db: AsyncSession) -> set[int]:
    """The printers with an open plate wait."""
    return await held(db, {PLATE})


def note_unseen_end(printer_id: int, archive_id: int, ended_at: datetime, *, noted_at: datetime | None = None) -> None:
    """The reconcile closed ``archive_id`` as ended at ``ended_at`` — while BamDude was stopped or the
    printer out of reach — and armed its plate: the print's plate wait, opened within
    :data:`UNSEEN_END_SECONDS`, starts there. Later, a job that comes waits from when it came."""
    _unseen_ends[printer_id] = (archive_id, _utc(ended_at), _utc(noted_at or datetime.now(timezone.utc)))


def unseen_ends() -> dict[int, tuple[int, datetime]]:
    """The noted ends not spent yet, by printer: ``(archive_id, ended_at)``."""
    return {printer_id: (archive_id, ended) for printer_id, (archive_id, ended, _) in _unseen_ends.items()}


def forget_unseen_ends() -> None:
    """Drop every noted end (a test's clean slate)."""
    _unseen_ends.clear()


def _spend_unseen_end(printer_id: int, archive_id: int | None, at: datetime) -> datetime | None:
    """The noted end of ``archive_id`` on the printer, spent — None when there is none, it is
    another print's (the gate holds another plate now) or it waited past :data:`UNSEEN_END_SECONDS`."""
    note = _unseen_ends.pop(printer_id, None)
    if note is None:
        return None
    noted_archive, ended, noted_at = note
    if archive_id is None or noted_archive != archive_id:
        return None
    if (_utc(at) - noted_at).total_seconds() > UNSEEN_END_SECONDS:
        return None
    return ended


async def _last_wait_end(db: AsyncSession, printer_id: int) -> datetime | None:
    """When the printer's latest closed wait ended."""
    from sqlalchemy import func

    return await db.scalar(
        select(func.max(DowntimeWait.ended_at)).where(
            DowntimeWait.printer_id == printer_id, DowntimeWait.ended_at.is_not(None)
        )
    )


async def _resume_wait(db: AsyncSession, printer_id: int, reason: str, archive_id: int | None, *, at: datetime) -> bool:
    """The printer's last wait goes on when it is a ``reason`` wait (a plate wait: of this print),
    closed at most :data:`PLATE_RESUME_SECONDS` before ``at`` with no downtime record in the gap (an
    incident owns its time). True — it goes on, or a racing writer's open wait stands; False — open
    a new one."""
    at = _utc(at)
    if not await downtime_records.is_enabled(db) or await downtime_records.open_record_id(db, printer_id):
        return False
    last = await db.scalar(
        select(DowntimeWait)
        .where(DowntimeWait.printer_id == printer_id)
        .order_by(DowntimeWait.started_at.desc(), DowntimeWait.id.desc())
        .limit(1)
    )
    if last is None or last.ended_at is None or last.reason != reason or last.archive_id != archive_id:
        return False
    if not 0 <= (at - last.ended_at).total_seconds() <= PLATE_RESUME_SECONDS:
        return False
    if await downtime_records.covers(db, printer_id, last.ended_at, at):
        return False
    try:
        async with db.begin_nested():
            last.ended_at = None
            last.end_approximate = False
            await db.flush()
    except IntegrityError:
        # Another writer opened one between the read and the UPDATE: the index refused ours.
        return True
    return True


async def settle_plate(db: AsyncSession, waiting: Mapping[int, int | None], *, at: datetime) -> None:
    """The plate waits follow ``waiting`` — the printers a job waits for behind an uncleared plate,
    each with the print whose plate it holds: each without an open plate wait has its last one go on
    (:func:`_resume_plate`) or opens one (when it may), every other printer's plate wait closes. A
    new one of a print whose end BamDude did not see (:func:`note_unseen_end`) starts at that end,
    approximate — nothing changed while nobody watched — never over the printer's last wait or a
    record."""
    open_now = await plate_held(db)
    for printer_id, archive_id in sorted(waiting.items()):
        if printer_id in open_now or await _resume_wait(db, printer_id, PLATE, archive_id, at=at):
            continue
        start, approximate = _utc(at), False
        ended = _spend_unseen_end(printer_id, archive_id, at)
        if ended is not None:
            last_end = await _last_wait_end(db, printer_id)
            ended = max(ended, last_end) if last_end is not None else ended
            if ended < start and not await downtime_records.covers(db, printer_id, ended, start):
                start, approximate = ended, True
        await open_wait(db, printer_id, reason=PLATE, at=start, archive_id=archive_id, start_approximate=approximate)
    for printer_id in sorted(open_now - set(waiting)):
        await close_open(db, printer_id, at=at, reasons={PLATE})


async def settle_changer(db: AsyncSession, waiting: Collection[int], *, at: datetime) -> None:
    """The plate-changer waits follow ``waiting`` — the printers a job waits for behind an empty swap plate
    changer: each without an open one has its last one go on (:func:`_resume_wait`, a restart or a short drop
    of the connection) or opens one (when it may), every other printer's closes."""
    open_now = await held(db, {CHANGER})
    for printer_id in sorted(set(waiting) - open_now):
        if not await _resume_wait(db, printer_id, CHANGER, None, at=at):
            await open_wait(db, printer_id, reason=CHANGER, at=at)
    for printer_id in sorted(open_now - set(waiting)):
        await close_open(db, printer_id, at=at, reasons={CHANGER})


async def settle_queue_waits(
    db: AsyncSession,
    *,
    plate: Mapping[int, int | None],
    farm_hold: Collection[int] | None,
    at: datetime,
    still_held: Callable[[], bool] | None = None,
    changer: Collection[int] = (),
) -> None:
    """A queue pass's waits: the plate waits follow ``plate`` (:func:`settle_plate`) and the farm-hold
    waits follow ``farm_hold`` — the printers with work they could take while a person's startup
    pause holds the farm; None leaves them as they are (BamDude starting or stopping waits for no
    person). A hold wait no longer seen closes first, so a printer that turned to its plate gets its
    plate wait in the same pass; a new one opens last, behind any other open wait, and only while
    ``still_held`` says the pause stands — a release while the pass read the queue opens none. The
    plate-changer waits follow ``changer`` (:func:`settle_changer`), after the plate waits."""
    if farm_hold is not None:
        for printer_id in sorted(await held(db, {FARM_HOLD}) - set(farm_hold)):
            await close_open(db, printer_id, at=at, reasons={FARM_HOLD})
    await settle_plate(db, plate, at=at)
    await settle_changer(db, changer, at=at)
    if not farm_hold or (still_held is not None and not still_held()):
        return
    open_now = await held(db, {FARM_HOLD})
    for printer_id in sorted(set(farm_hold) - open_now):
        if not await _resume_wait(db, printer_id, FARM_HOLD, None, at=at):
            await open_wait(db, printer_id, reason=FARM_HOLD, at=at)


async def close_farm_hold(db: AsyncSession, *, at: datetime) -> None:
    """A person released the farm's startup hold at ``at``: every farm-hold wait closes then."""
    for printer_id in sorted(await held(db, {FARM_HOLD})):
        await close_open(db, printer_id, at=at, reasons={FARM_HOLD})


async def edit(db: AsyncSession, wait: DowntimeWait, *, not_counted=UNSET, note=UNSET) -> DowntimeWait:
    """A person's marks: «not counted» (kept, counted nowhere) and a note; what was not sent stays."""
    if not_counted is not UNSET:
        wait.not_counted = bool(not_counted)
    if note is not UNSET:
        wait.note = note or None
    await db.flush()
    return wait


async def forget_printer(db: AsyncSession, printer_id: int, *, at: datetime) -> None:
    """A printer about to be deleted: its open wait closes (kept, whatever its length), every wait
    stays under its name. Whatever the switch: the waits must not point at a printer that is gone."""
    wait = await _open_wait(db, printer_id)
    if wait is not None:
        wait.ended_at = max(_utc(at), wait.started_at)
    await db.execute(update(DowntimeWait).where(DowntimeWait.printer_id == printer_id).values(printer_id=None))
    await db.flush()


async def detach_archive(db: AsyncSession, archive_id: int) -> None:
    """An archive about to be deleted: its waits keep the print's name; only the link goes (SQLite
    keeps FK actions off)."""
    await db.execute(
        update(DowntimeWait)
        .where(DowntimeWait.archive_id == archive_id)
        .values(archive_id=None)
        .execution_options(synchronize_session=False)
    )
    await db.flush()
