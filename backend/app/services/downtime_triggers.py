"""The downtime triggers («Extended maintenance») — called from the hook sites that already exist.

Each opens its own session and commits and never raises; an opening trigger returns at once
when the journal is off (``downtime_records.is_enabled``), a close still closes a record left
open. The writing itself is ``downtime_records``'. The sites:

- an HMS error the notification path announces (``main._deliver_hms_notifications``) — only
  while the printer is not RUNNING: a printer that keeps printing is not down;
- a failed print (``main._on_print_complete_impl``) — not one cancelled on the printer's
  screen, not a calibration run (it talks to nobody);
- an AI detection that pauses (``obico_actions.execute_action``, Obico and OctoEverywhere);
- the printer going offline mid-print, past the notification's debounce
  (``main._maybe_notify_printer_offline``);
- a pause over a standing serious fault (``main._downtime_status_edges``): a fault announced
  while the printer still showed RUNNING opens the record when the printer pauses;
- the close: an observed edge into RUNNING, or a reconnect while RUNNING (``may_close``) —
  never a plain RUNNING frame, since an AI pause takes a few frames to show PAUSE, and never
  while the printer is in the maintenance mode.

The maintenance mode opens and closes in the printer route's own transaction, and a printer
delete detaches — both call ``downtime_records`` directly.

The waits (``downtime_waits``, spec downtime-waits) — every pause is an incident or a wait:

- a RUNNING → PAUSE edge (``main._downtime_status_edges``) calls :func:`paused` with the reason
  the pause edge classified it with: a wait opens — or, for the printer's own AI detection
  (spaghetti, a first-layer defect, a foreign object), a downtime record of an ``ai_detection``
  event with the detector ``printer``;
- any way out of PAUSE calls :func:`pause_ended`; a reconnect out of it marks the end approximate;
- the first frame after BamDude started finds the printer still paused (:func:`paused` with
  ``observed``: the start approximate, an open wait goes on) or no longer paused (the wait left
  open closes, its end approximate);
- after each queue pass the scheduler calls :func:`plate_pass`: a plate wait follows the printers
  a job waits for behind an uncleared plate; the gate's release calls :func:`plate_released`;
- while a person's startup pause holds the farm the pass judges no job, so :func:`plate_pass` reads
  the printers as it would have judged them: a plate wait as it would have marked one, and a
  ``farm_startup_hold`` wait for a printer with work it could take; a person's release of the pause
  (``api/routes/farm_startup.resume``) calls :func:`farm_released`. BamDude starting or stopping
  waits for no person: no farm-hold wait opens or closes then;
- the reconcile that closes a print BamDude did not see end notes that end
  (``downtime_waits.note_unseen_end``): the print's plate wait, opened within minutes, starts there.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from backend.app.core import database
from backend.app.services import downtime_records
from backend.app.services.downtime_records import Trigger

logger = logging.getLogger(__name__)

#: The states a printer was printing in when it dropped off the network.
WAS_PRINTING = frozenset({"RUNNING", "PAUSE", "PREPARE"})


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _open(printer_id: int, trigger: Trigger) -> int | None:
    try:
        async with database.async_session() as db:
            result = await downtime_records.open_or_attach(db, printer_id, trigger)
            if result is None:
                return None
            await db.commit()
            return result[1].id
    except Exception:  # noqa: BLE001 — a trigger never breaks the path that called it
        logger.warning("Downtime trigger %s failed for printer %s", trigger.kind, printer_id, exc_info=True)
        return None


async def hms_raised(printer_id: int, errors: list[tuple[str, str | None]]) -> list[int]:
    """New HMS errors ``(full_code, description)`` while the printer is not RUNNING; the event ids."""
    if not errors:
        return []
    from backend.app.services.printer_manager import printer_manager

    status = printer_manager.get_status(printer_id)
    if status is not None and getattr(status, "state", None) == "RUNNING":
        return []
    at = _now()
    ids: list[int] = []
    try:
        async with database.async_session() as db:
            if not await downtime_records.is_enabled(db):
                return []
            for full_code, text in errors:
                trigger = Trigger(
                    kind="hms",
                    at=at,
                    hms_code=(full_code or "").upper()[:16] or None,
                    hms_text=(text or None) and text[:500],
                )
                result = await downtime_records.open_or_attach(db, printer_id, trigger)
                if result is not None:
                    ids.append(result[1].id)
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Downtime HMS trigger failed for printer %s", printer_id, exc_info=True)
        return []
    return ids


def opens_on_completion(status: str, *, cancelled_on_printer: bool, silent: bool) -> bool:
    """Whether a print's end opens a downtime: it failed, nobody cancelled it on the screen, it
    was no calibration run."""
    return status == "failed" and not cancelled_on_printer and not silent


async def print_failed(printer_id: int, *, archive_id: int | None, print_name: str | None) -> None:
    await _open(
        printer_id,
        Trigger(
            kind="print_failed", at=_now(), archive_id=archive_id, print_name=(print_name or None) and print_name[:255]
        ),
    )


async def ai_detected(printer_id: int, *, detector: str, frame: bytes | None) -> None:
    """An AI detection paused the print (``detector`` ``obico`` / ``octoeverywhere``); the frame it
    judged becomes the event's picture."""
    event_id = await _open(printer_id, Trigger(kind="ai_detection", at=_now(), detector=detector))
    if event_id is not None:
        await attach_frame([event_id], frame)


def _caption(event) -> str | None:
    """A frame's caption: the event's own text (an HMS code and its description)."""
    parts = [part for part in (event.hms_code, event.hms_text) if part]
    return " – ".join(parts) or None


async def attach_frame(event_ids: list[int], frame: bytes | None) -> None:
    """A frame the trigger's path already took (the HMS notification's snapshot, the AI's judged
    frame) becomes a photo of each event's record — one photo per record, every event of it
    pointing at it. No new camera capture. A record holding ``MAX_TRIGGER_FRAMES_PER_RECORD``
    frames already takes no more. Own session; never raises; nothing for ``None``."""
    if not frame or not event_ids:
        return
    from sqlalchemy import distinct, func, select

    from backend.app.models.downtime import DowntimeEvent, DowntimeRecord
    from backend.app.services import downtime_photos

    try:
        async with database.async_session() as db:
            events = list(
                (
                    await db.execute(
                        select(DowntimeEvent).where(DowntimeEvent.id.in_(event_ids)).order_by(DowntimeEvent.id)
                    )
                )
                .scalars()
                .all()
            )
            by_record: dict[int, list] = {}
            for event in events:
                by_record.setdefault(event.record_id, []).append(event)
            for record_id, record_events in by_record.items():
                record = await db.get(DowntimeRecord, record_id)
                if record is None:
                    continue
                frames = await db.scalar(
                    select(func.count(distinct(DowntimeEvent.photo_id))).where(
                        DowntimeEvent.record_id == record_id, DowntimeEvent.photo_id.is_not(None)
                    )
                )
                if int(frames or 0) >= downtime_photos.MAX_TRIGGER_FRAMES_PER_RECORD:
                    logger.info("Downtime frame of record %s not kept: the record has its frames", record_id)
                    continue
                caption = _caption(record_events[0])
                try:
                    photo = await downtime_photos.add_photo(
                        db, record, frame, original_name=None, caption=caption, uploader_id=None
                    )
                except Exception as exc:  # noqa: BLE001 — a full record, a closed store, a broken frame
                    logger.info("Downtime frame of record %s not kept: %s", record_id, getattr(exc, "detail", exc))
                    continue
                await downtime_records.illustrate(db, [event.id for event in record_events], photo.id)
                await db.commit()
    except Exception:  # noqa: BLE001 — a trigger never breaks the path that called it
        logger.warning("Downtime frame was not attached to events %s", event_ids, exc_info=True)


async def went_offline(printer_id: int, *, at: datetime | None = None) -> None:
    """The printer dropped off the network mid-print and stayed off past the debounce; ``at`` —
    when it dropped."""
    await _open(printer_id, Trigger(kind="offline", at=at or _now()))


async def paused(
    printer_id: int,
    *,
    reason_code: str,
    reason_label: str,
    hms_code: str | None,
    full_codes: list[str],
    observed: bool = False,
) -> None:
    """The printer paused (``hms_errors.classify_pause_reason`` gave ``reason_code`` / ``reason_label``
    / ``hms_code``, with ``full_codes`` standing): a wait opens — or a downtime record, for the
    printer's own AI detection. ``observed``: not the edge but the first frame after BamDude started —
    the wait's start is approximate, and a record opens only when none is open yet."""
    from backend.app.services import downtime_waits
    from backend.app.services.print_usage_journal import active_archive_id

    verdict = downtime_waits.pause_reason(reason_code, hms_code, full_codes)
    at = _now()
    if verdict is None:
        if observed:
            try:
                async with database.async_session() as db:
                    if await downtime_records.open_record_id(db, printer_id) is not None:
                        return
            except Exception:  # noqa: BLE001
                logger.warning("Downtime detection check failed for printer %s", printer_id, exc_info=True)
                return
        code = hms_code.replace("_", "").upper() if hms_code else None
        await _open(
            printer_id,
            Trigger(kind="ai_detection", at=at, detector="printer", hms_code=code, hms_text=reason_label[:500]),
        )
        return
    reason, code = verdict
    try:
        code, text = downtime_waits.code_and_text(printer_id, code, hms_code, reason_label)
        async with database.async_session() as db:
            archive_id = await active_archive_id(db, printer_id)
            wait = await downtime_waits.open_wait(
                db,
                printer_id,
                reason=reason,
                at=at,
                hms_code=code,
                hms_text=text,
                archive_id=archive_id,
                start_approximate=observed,
            )
            if wait is not None:
                await db.commit()
    except Exception:  # noqa: BLE001 — a trigger never breaks the path that called it
        logger.warning("Downtime wait did not open for printer %s", printer_id, exc_info=True)


async def pause_ended(printer_id: int, *, approximate: bool) -> None:
    """The printer left PAUSE (resumed, stopped, finished): its pause wait closes now — whatever the
    switch. ``approximate``: BamDude saw it only now (a reconnect, a restart)."""
    from backend.app.services import downtime_waits

    try:
        async with database.async_session() as db:
            await downtime_waits.close_open(
                db, printer_id, at=_now(), reasons=downtime_waits.PAUSE_REASONS, end_approximate=approximate
            )
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Downtime wait did not close for printer %s", printer_id, exc_info=True)


#: The states a printer takes its next job from.
_STANDING = frozenset({"IDLE", "FINISH", "FAILED"})


async def _waiting_under_the_hold(db, at: datetime) -> tuple[dict[int, int | None], set[int], set[int]]:
    """The printers as ``check_queue`` would judge them, while the farm's startup pause keeps it from
    judging any (spec downtime-waits §5.4, §5.8): ``(plate, farm_hold, changer)``.

    A swap printer whose plate changer is empty waits for its refill (``changer``), as the pass holds it
    before anything else it would ask (N14).

    Each printer's head is its first due row (pending, due, no manual start) of its own queue —
    neither paused, nor stopped, nor in error — as the pass takes it. A printer sits out when the
    pass would give it no person's reason: out of service, a durable claim on it (the run before is
    not settled yet), a sensor interlock, an order that may not use it, not connected – unless the pass
    leaves it off for its plate (``scheduler.left_off_for_its_plate``), which is a plate wait. Then, as the
    pass decides: not idle (``scheduler.printer_is_idle``, an auto-eject run's automatic answer
    counted idle), it waits for its plate when the gate is armed, it asks for a cleared plate, it
    stands and no drying cycle holds its queue — else for nothing; idle, it waits for the pause
    unless a previous run's context blocks the start or a drying cycle holds its queue with
    ``queue_drying_block`` on (``scheduler.drying_held_printer_ids``)."""
    from sqlalchemy import select

    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer import Printer
    from backend.app.models.printer_queue import PrinterQueue
    from backend.app.services.ha_sensor_manager import ha_sensor_manager
    from backend.app.services.order_auto_eject import automatic_predecessor
    from backend.app.services.order_resources import allowed
    from backend.app.services.print_run_binding import prepared_print_run_conflicts
    from backend.app.services.print_scheduler import scheduler
    from backend.app.services.print_storage_hold import storage_hold
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.printer_occupancy import active_claim_printer_ids, row_holds_printer

    rows = (
        await db.execute(
            select(
                Printer.id,
                Printer.model,
                Printer.awaiting_plate_clear_archive_id,
                Printer.require_plate_clear,
                PrintQueueItem.status,
                PrintQueueItem.manual_start,
                PrintQueueItem.scheduled_time,
                PrintQueueItem.project_id,
                PrintQueueItem.project_line_id,
            )
            .join(PrinterQueue, PrinterQueue.printer_id == Printer.id)
            .join(PrintQueueItem, PrintQueueItem.queue_id == PrinterQueue.id)
            .where(
                Printer.is_active.is_(True),
                Printer.archived.is_(False),
                PrinterQueue.is_paused.is_(False),
                PrinterQueue.status.not_in(("paused", "error")),
                PrintQueueItem.status == "pending",
            )
            .order_by(PrintQueueItem.queue_id, PrintQueueItem.position, PrintQueueItem.id)
        )
    ).all()
    heads = {}
    for row in rows:
        if row.id not in heads and row_holds_printer(row, at):
            heads[row.id] = row
    if not heads:
        return {}, set(), set()
    from backend.app.services import plate_changer

    claimed = await active_claim_printer_ids(db)
    interlocked = await ha_sensor_manager.blocked_printers(db)
    drying_held = await scheduler.drying_held_printer_ids(db)
    plates_empty = await plate_changer.empty_printer_ids(db, heads)
    plate: dict[int, int | None] = {}
    farm_hold: set[int] = set()
    changer: set[int] = set()
    for printer_id, head in sorted(heads.items()):
        if printer_id in claimed or printer_id in interlocked:
            continue
        if printer_id in plates_empty:
            # The pass holds it for the refill before anything else; a printer that is off waits for nobody.
            if printer_manager.is_connected(printer_id):
                changer.add(printer_id)
            continue
        if storage_hold(printer_id, head.model) is not None:
            # The pass would hold it for the SD card, not for the pause.
            continue
        if not await allowed(db, head.project_id, printer_id, project_line_id=head.project_line_id):
            continue
        require_plate_clear = head.require_plate_clear is not False
        idle = scheduler.printer_is_idle(printer_id, require_plate_clear=require_plate_clear)
        if not idle and printer_manager.is_awaiting_plate_clear(printer_id):
            printer = await db.get(Printer, printer_id)
            idle = bool(printer and await automatic_predecessor(db, printer))
        if not printer_manager.is_connected(printer_id):
            if require_plate_clear and not idle and await scheduler.left_off_for_its_plate(db, printer_id):
                plate[printer_id] = head.awaiting_plate_clear_archive_id
            continue
        if not idle:
            status = printer_manager.get_status(printer_id)
            if (
                not scheduler.drying_holds_queue(printer_id)
                and require_plate_clear
                and printer_manager.is_awaiting_plate_clear(printer_id)
                and getattr(status, "state", None) in _STANDING
            ):
                plate[printer_id] = head.awaiting_plate_clear_archive_id
            continue
        if prepared_print_run_conflicts(printer_manager, printer_id) or printer_id in drying_held:
            continue
        farm_hold.add(printer_id)
    return plate, farm_hold, changer


def _farm_state() -> str:
    from backend.app.services.farm_startup_guard import farm_startup_guard

    return farm_startup_guard.status()["state"]


async def plate_pass() -> None:
    """After each queue pass (``print_scheduler.run``): the plate waits follow the printers a job
    waits for behind an uncleared plate — a pending job of the printer's own, unpaused queue marked
    ``plate_not_cleared`` while its plate-clear gate is armed, the printer in service (active, not
    archived). The gate alone is no wait (nobody is waited for at night); a paused queue is none
    either. Every other plate wait closes. With the journal off and no plate or farm-hold wait open
    the pass reads no queue: nothing can open, nothing is left to close.

    While a person's startup pause holds the farm (``farm_startup_guard`` ``held``: ready, the pause
    awaiting its release) the pass judged no job and marked none, so the printers are read as it
    would have judged them (:func:`_waiting_under_the_hold`): the plate waits and the
    ``farm_startup_hold`` waits follow that. Running with no pause, no farm-hold wait stays open.
    Starting, stopping or otherwise held by BamDude itself, the farm-hold waits are left as they are
    and none opens — no person is waited for. A plate wait of a print the reconcile closed unseen
    starts at that print's end (``downtime_waits.note_unseen_end``).

    The plate-changer waits (N14) follow the printers whose own queue holds a job marked
    ``plate_changer_empty`` while their swap plate changer is still empty — connected and not running a
    print: a printer switched off, or printing its last plate, waits for nobody."""
    from sqlalchemy import select

    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer import Printer
    from backend.app.models.printer_queue import PrinterQueue
    from backend.app.services import downtime_waits
    from backend.app.services.printer_manager import printer_manager

    try:
        state = _farm_state()
        async with database.async_session() as db:
            if not await downtime_waits.held(
                db, {downtime_waits.PLATE, downtime_waits.FARM_HOLD, downtime_waits.CHANGER}
            ) and not await downtime_records.is_enabled(db):
                return
            at = _now()
            farm_hold: set[int] | None = None
            if state == "held":
                plate, farm_hold, changer = await _waiting_under_the_hold(db, at)
            else:
                rows = (
                    await db.execute(
                        select(Printer.id, Printer.awaiting_plate_clear_archive_id)
                        .join(PrinterQueue, PrinterQueue.printer_id == Printer.id)
                        .join(PrintQueueItem, PrintQueueItem.queue_id == PrinterQueue.id)
                        .where(
                            Printer.is_active.is_(True),
                            Printer.archived.is_(False),
                            PrinterQueue.is_paused.is_(False),
                            PrintQueueItem.status == "pending",
                            PrintQueueItem.waiting_reason_code == downtime_waits.PLATE,
                        )
                        .distinct()
                    )
                ).all()
                plate = {
                    printer_id: archive_id
                    for printer_id, archive_id in rows
                    if printer_manager.is_awaiting_plate_clear(printer_id)
                }
                if state == "running":
                    farm_hold = set()
                changer = await _waiting_for_plates(db)
            await downtime_waits.settle_queue_waits(
                db,
                plate=plate,
                farm_hold=farm_hold,
                at=at,
                still_held=lambda: _farm_state() == "held",
                changer=changer,
            )
            await db.commit()
    except Exception:  # noqa: BLE001 — a trigger never breaks the path that called it
        logger.warning("Downtime plate waits were not settled", exc_info=True)


async def _waiting_for_plates(db) -> set[int]:
    """The printers whose own unpaused queue holds a job the pass marked ``plate_changer_empty``, whose swap
    plate changer is still empty, connected and running no print (N14)."""
    from sqlalchemy import select

    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer import Printer
    from backend.app.models.printer_queue import PrinterQueue
    from backend.app.services import downtime_waits, plate_changer
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.printer_occupancy import active_claim_printer_ids

    marked = set(
        (
            await db.execute(
                select(Printer.id)
                .join(PrinterQueue, PrinterQueue.printer_id == Printer.id)
                .join(PrintQueueItem, PrintQueueItem.queue_id == PrinterQueue.id)
                .where(
                    Printer.is_active.is_(True),
                    Printer.archived.is_(False),
                    PrinterQueue.is_paused.is_(False),
                    PrintQueueItem.status == "pending",
                    PrintQueueItem.waiting_reason_code == downtime_waits.CHANGER,
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not marked:
        return set()
    empty = await plate_changer.empty_printer_ids(db, marked)
    claimed = await active_claim_printer_ids(db)
    return {pid for pid in empty if pid not in claimed and printer_manager.is_connected(pid)}


async def plates_refilled(printer_id: int) -> None:
    """The printer's plate changer was refilled: its plate-changer wait closes now, not on the next pass."""
    from backend.app.services import downtime_waits

    try:
        async with database.async_session() as db:
            await downtime_waits.close_open(db, printer_id, at=_now(), reasons={downtime_waits.CHANGER})
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Downtime plate-changer wait did not close for printer %s", printer_id, exc_info=True)


async def plate_released(printer_id: int) -> None:
    """The printer's plate-clear gate was released: its plate wait closes now, not on the next pass."""
    from backend.app.services import downtime_waits

    try:
        async with database.async_session() as db:
            await downtime_waits.close_open(db, printer_id, at=_now(), reasons={downtime_waits.PLATE})
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Downtime plate wait did not close for printer %s", printer_id, exc_info=True)


async def farm_released() -> None:
    """A person released the farm's startup hold: every farm-hold wait closes now, not on the next pass."""
    from backend.app.services import downtime_waits

    try:
        async with database.async_session() as db:
            await downtime_waits.close_farm_hold(db, at=_now())
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Downtime farm-hold waits did not close", exc_info=True)


def may_close(prev_state: str | None, state: str | None, *, reconnected: bool) -> bool:
    """An observed edge into RUNNING, or a reconnect while RUNNING."""
    return state == "RUNNING" and (prev_state != "RUNNING" or reconnected)


async def printing_again(printer_id: int) -> None:
    """The printer prints again: its open record closes now — not while it is in the maintenance
    mode (a test print from its screen ends no downtime; leaving the mode does)."""
    from sqlalchemy import select

    from backend.app.models.printer import Printer

    try:
        async with database.async_session() as db:
            if await db.scalar(select(Printer.is_active).where(Printer.id == printer_id)) is False:
                return
            if await downtime_records.close_open(db, printer_id, at=_now()) is not None:
                await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Downtime close failed for printer %s", printer_id, exc_info=True)
