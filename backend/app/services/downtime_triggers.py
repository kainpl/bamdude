"""The downtime triggers («Extended maintenance») — called from the hook sites that already exist.

Each opens its own session and commits, never raises and returns at once when the journal is
off (``downtime_records.is_enabled``); the writing itself is ``downtime_records``'. The sites:

- an HMS error the notification path announces (``main._deliver_hms_notifications``) — only
  while the printer is not RUNNING: a printer that keeps printing is not down;
- a failed print (``main._on_print_complete_impl``) — not one cancelled on the printer's
  screen, not a calibration run (it talks to nobody);
- an AI detection that pauses (``obico_actions.execute_action``, Obico and OctoEverywhere);
- the printer going offline mid-print, past the notification's debounce
  (``main._maybe_notify_printer_offline``);
- the close: an observed edge into RUNNING, or a reconnect while RUNNING (``may_close``) —
  never a plain RUNNING frame, since an AI pause takes a few frames to show PAUSE.

The maintenance mode opens and closes in the printer route's own transaction, and a printer
delete detaches — both call ``downtime_records`` directly.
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
    """An AI detection paused the print (``detector`` ``obico`` / ``octoeverywhere``)."""
    await _open(printer_id, Trigger(kind="ai_detection", at=_now(), detector=detector))


async def went_offline(printer_id: int, *, at: datetime | None = None) -> None:
    """The printer dropped off the network mid-print and stayed off past the debounce; ``at`` —
    when it dropped."""
    await _open(printer_id, Trigger(kind="offline", at=at or _now()))


def may_close(prev_state: str | None, state: str | None, *, reconnected: bool) -> bool:
    """An observed edge into RUNNING, or a reconnect while RUNNING."""
    return state == "RUNNING" and (prev_state != "RUNNING" or reconnected)


async def printing_again(printer_id: int) -> None:
    """The printer prints again: its open record closes now."""
    try:
        async with database.async_session() as db:
            if await downtime_records.close_open(db, printer_id, at=_now()) is not None:
                await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Downtime close failed for printer %s", printer_id, exc_info=True)
