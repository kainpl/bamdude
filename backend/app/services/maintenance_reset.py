"""A maintenance task is reset in one place.

The web route (``POST /maintenance/items/{id}/perform``, which the Printers page's bulk
dialog also calls), the Telegram bot's «done» button and a downtime record of the extended
maintenance all reset a task through :func:`record_reset`. The route and the bot used to
build the history row and move the counter each in its own code, and the two copies had
already drifted: the bot stamped ``performed_at``, the route left it to the server default.

:func:`record_reset` writes the history row with the names as they are now (N09: they
outlive the printer, the task, the user and the chat) and moves ``last_performed_at`` /
``last_performed_hours`` and the print and filament counters ``last_performed_prints`` /
``last_performed_grams`` (N47). It flushes and never commits: the caller owns the transaction,
and after its commit sends :func:`announce_reset`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.maintenance import MaintenanceHistory, PrinterMaintenance
from backend.app.models.printer import Printer

if TYPE_CHECKING:
    from backend.app.models.telegram_chat import TelegramChat
    from backend.app.models.user import User

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Performer:
    """Who a maintenance write is recorded against: a user, a Telegram chat, or nobody."""

    user_id: int | None
    chat_id: int | None
    name: str | None

    @classmethod
    def of_user(cls, user: User | None) -> Performer:
        if user is None:
            return NOBODY
        return cls(user_id=user.id, chat_id=None, name=user.username)

    @classmethod
    def of_chat(cls, chat: TelegramChat | None, user_name: str | None) -> Performer:
        """A chat bound to a user carries the user's name, else its own label."""
        if chat is None:
            return NOBODY
        return cls(user_id=chat.user_id or None, chat_id=chat.id, name=user_name or chat.label)


NOBODY = Performer(user_id=None, chat_id=None, name=None)


def _naive_utc(at: datetime) -> datetime:
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


async def record_reset(
    db: AsyncSession,
    item: PrinterMaintenance,
    *,
    performer: Performer,
    notes: str | None = None,
    hours: float | None = None,
    prints: int | None = None,
    grams: float | None = None,
    at: datetime | None = None,
    downtime_record_id: int | None = None,
) -> MaintenanceHistory:
    """Reset ``item`` (its ``maintenance_type`` loaded): one history row, the counters moved.

    ``hours`` None reads the printer's hours now, and ``prints`` / ``grams`` None its print and
    filament counters now (N47); ``at`` dates a reset done in the past (a naive value is UTC), None
    is now — the counters move only when the reset is not older than the item's last one.
    ``downtime_record_id`` names the downtime record the reset was done in («Extended
    maintenance»). Flushes; the caller commits.
    """
    if hours is None:
        from backend.app.api.routes.maintenance import get_printer_total_hours

        hours = await get_printer_total_hours(db, item.printer_id)
    if prints is None or grams is None:
        from backend.app.services.printer_counters import counters_of

        now_prints, now_grams = await counters_of(db, item.printer_id) or (0, 0.0)
        prints = now_prints if prints is None else prints
        grams = now_grams if grams is None else grams
    printer_name = await db.scalar(select(Printer.name).where(Printer.id == item.printer_id))
    when = datetime.now(timezone.utc) if at is None else at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    history = MaintenanceHistory(
        printer_maintenance_id=item.id,
        printer_id=item.printer_id,
        printer_name=printer_name or "",
        maintenance_type_name=(item.maintenance_type.name if item.maintenance_type else "") or "",
        performed_at=when,
        hours_at_maintenance=hours,
        notes=notes,
        performed_by_user_id=performer.user_id,
        performed_by_chat_id=performer.chat_id,
        performed_by_name=performer.name,
        downtime_record_id=downtime_record_id,
    )
    db.add(history)
    if at is None or item.last_performed_at is None or _naive_utc(when) >= _naive_utc(item.last_performed_at):
        item.last_performed_at = when
        item.last_performed_hours = hours
        item.last_performed_prints = prints
        item.last_performed_grams = grams
    await db.flush()
    return history


async def announce_reset(printer_id: int, printer_name: str, type_name: str) -> None:
    """The MQTT relay's maintenance-reset event, after the caller's commit. Never raises."""
    try:
        from backend.app.services.mqtt_relay import mqtt_relay

        await mqtt_relay.on_maintenance_reset(
            printer_id=printer_id, printer_name=printer_name, maintenance_type=type_name
        )
    except Exception:  # noqa: BLE001 -- the task is already reset
        logger.debug("MQTT relay maintenance reset failed for printer %s", printer_id, exc_info=True)
