"""Telegram chat management API routes."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.group import Group
from backend.app.models.notification import NotificationProvider
from backend.app.models.telegram_chat import (
    ALL_NOTIFY_EVENTS,
    DEFAULT_NOTIFY_EVENTS,
    TelegramChat,
)
from backend.app.models.user import User
from backend.app.schemas.telegram import (
    NotifyEventInfo,
    TelegramChatCreate,
    TelegramChatResponse,
    TelegramChatUpdate,
)
from backend.app.services import channel_failures

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/telegram", tags=["telegram"])


def _to_response(chat: TelegramChat) -> TelegramChatResponse:
    """Convert model to response schema."""
    return TelegramChatResponse(
        id=chat.id,
        chat_id=chat.chat_id,
        provider_id=chat.provider_id,
        label=chat.label,
        group_id=chat.group_id,
        group_name=chat.group.name if chat.group else None,
        user_id=chat.user_id,
        username=chat.user.username if chat.user else None,
        is_active=chat.is_active,
        notify_events=chat.notify_events,
        daily_digest=chat.daily_digest,
        digest_format=chat.digest_format,
        digest_finance=chat.digest_finance,
        quiet_hours_enabled=chat.quiet_hours_enabled,
        quiet_hours_start=chat.quiet_hours_start,
        quiet_hours_end=chat.quiet_hours_end,
        progress_min_duration_minutes=chat.progress_min_duration_minutes,
        printer_ids=chat.printer_ids,
        **channel_failures.shown(chat),
        created_at=chat.created_at,
        updated_at=chat.updated_at,
    )


async def _provider_for_new_chat(db: AsyncSession, requested: int | None) -> int:
    """The bot a manually added chat belongs to (m180).

    Named explicitly — which is what the provider card does, adding chats to
    ITS bot. Unnamed is only answerable when the install has exactly one
    Telegram provider; with several, guessing would file the chat under a bot
    it never wrote to, and that chat would simply never be messaged. With
    none there is no bot at all to bind to.
    """
    if requested is not None:
        provider = await db.get(NotificationProvider, requested)
        if provider is None:
            raise HTTPException(404, "Notification provider not found")
        if provider.provider_type != "telegram":
            raise HTTPException(400, "Provider is not a Telegram provider")
        return provider.id

    rows = (
        (
            await db.execute(
                select(NotificationProvider)
                .where(NotificationProvider.provider_type == "telegram")
                .order_by(NotificationProvider.id)
            )
        )
        .scalars()
        .all()
    )
    if len(rows) == 1:
        return rows[0].id
    if rows:
        raise HTTPException(400, "Name the Telegram provider this chat belongs to")
    raise HTTPException(409, "No Telegram provider to bind the chat to. Add a Telegram provider first.")


# Event type metadata for the frontend
EVENT_CATEGORIES = {
    "print_lifecycle": {
        "label": "Print Lifecycle",
        "events": [
            "print_start",
            "print_complete",
            "print_failed",
            "print_stopped",
            "print_paused",
            "print_resumed",
            "print_progress",
            "print_missing_spool_assignment",
        ],
    },
    "printer_status": {
        "label": "Printer Status",
        "events": [
            "printer_offline",
            "printer_error",
            "ai_failure_detection",
            "filament_low",
            "filament_deficit",
            "filament_runout",
            "maintenance_due",
        ],
    },
    "ams": {
        "label": "AMS Environmental",
        "events": [
            "ams_humidity_high",
            "ams_temperature_high",
            "ams_ht_humidity_high",
            "ams_ht_temperature_high",
            "ams_drying_suspended",
            "ams_drying_complete",
            "scheduled_drying_started",
            "scheduled_drying_completed",
            "scheduled_drying_failed",
        ],
    },
    "sensors": {
        "label": "Sensor Alerts",
        "events": [
            "sensor_above_max",
            "sensor_below_min",
            "sensor_back_in_range",
            "sensor_silent",
            "sensor_speaking_again",
        ],
    },
    "print_events": {
        "label": "Print Events",
        "events": [
            "plate_not_empty",
            "plate_changer_empty",
            "bed_cooled",
            "first_layer_complete",
            "pause_coming_up",
            "print_outcome_unchecked",
        ],
    },
    "inventory": {
        "label": "Inventory",
        "events": [
            "stock_break_alert",
            "stock_reorder_alert",
            "spare_parts_low",
        ],
    },
    "queue": {
        "label": "Queue",
        "events": [
            "queue_job_added",
            "queue_job_started",
            "queue_job_waiting",
            "filament_out_of_stock",
            "queue_job_skipped",
            "queue_job_failed",
            "queue_completed",
            "printer_queue_completed",
        ],
    },
    "external": {
        "label": "External apps",
        "events": [
            "external_app_message",
            "drukarmy_take",
        ],
    },
}

EVENT_LABELS = {
    "print_start": "Print started",
    "print_complete": "Print completed",
    "print_failed": "Print failed",
    "print_stopped": "Print stopped",
    "print_paused": "Print paused",
    "print_resumed": "Print resumed",
    "print_progress": "Print progress (25/50/75%)",
    "print_missing_spool_assignment": "Missing spool assignment",
    "printer_offline": "Printer offline",
    "printer_error": "Printer error",
    "ai_failure_detection": "AI failure detection",
    "filament_low": "Filament low",
    "filament_deficit": "Filament will run out mid-print",
    "filament_runout": "Filament runout",
    "maintenance_due": "Maintenance due",
    "ams_humidity_high": "AMS humidity high",
    "ams_temperature_high": "AMS temperature high",
    "ams_ht_humidity_high": "AMS-HT humidity high",
    "ams_ht_temperature_high": "AMS-HT temperature high",
    "ams_drying_suspended": "Auto-drying suspended",
    "ams_drying_complete": "AMS drying complete",
    "scheduled_drying_started": "Scheduled drying started",
    "scheduled_drying_completed": "Scheduled drying finished",
    "scheduled_drying_failed": "Scheduled drying did not happen",
    "sensor_above_max": "Reading above limit",
    "sensor_below_min": "Reading below limit",
    "sensor_back_in_range": "Reading back in range",
    "sensor_silent": "Sensor silent",
    "sensor_speaking_again": "Sensor reporting again",
    "plate_not_empty": "Plate not empty",
    "plate_changer_empty": "Plate changer empty",
    "bed_cooled": "Bed cooled",
    "first_layer_complete": "First layer complete",
    "pause_coming_up": "Pause coming up",
    "print_outcome_unchecked": "Print result not checked",
    "stock_break_alert": "Stock break risk",
    "stock_reorder_alert": "Stock reorder point",
    "spare_parts_low": "Spare part below minimum",
    "queue_job_added": "Queue job added",
    "queue_job_started": "Queue job started",
    "queue_job_waiting": "Queue needs attention",
    "filament_out_of_stock": "Filament out of stock",
    "queue_job_skipped": "Queue job skipped",
    "queue_job_failed": "Queue job failed",
    "queue_completed": "Queue completed",
    "printer_queue_completed": "Printer queue completed",
    "external_app_message": "Message from an external app",
    "drukarmy_take": "PrintArmy request",
}


@router.get("/chats", response_model=list[TelegramChatResponse])
async def list_chats(
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """List all registered Telegram chats."""
    result = await db.execute(select(TelegramChat).order_by(TelegramChat.created_at))
    chats = list(result.scalars().all())
    return [_to_response(c) for c in chats]


@router.post("/chats", response_model=TelegramChatResponse, status_code=201)
async def create_chat(
    data: TelegramChatCreate,
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Register a new Telegram chat."""
    provider_id = await _provider_for_new_chat(db, data.provider_id)

    # Check duplicate — per BOT (m180): the same chat id under another
    # provider is a different chat, the same person talking to another bot.
    existing = await db.execute(
        select(TelegramChat).where(
            TelegramChat.provider_id == provider_id,
            TelegramChat.chat_id == data.chat_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(400, "Chat ID already registered")

    # Validate group
    if data.group_id:
        group = await db.get(Group, data.group_id)
        if not group:
            raise HTTPException(400, "Group not found")

    # Validate user
    if data.user_id:
        user = await db.get(User, data.user_id)
        if not user:
            raise HTTPException(400, "User not found")

    # Validate notify_events
    if data.notify_events is not None:
        invalid = set(data.notify_events) - set(ALL_NOTIFY_EVENTS)
        if invalid:
            raise HTTPException(400, f"Invalid event types: {', '.join(invalid)}")

    chat = TelegramChat(
        chat_id=data.chat_id,
        provider_id=provider_id,
        label=data.label,
        group_id=data.group_id,
        user_id=data.user_id,
        is_active=data.is_active,
        notify_events=data.notify_events,
        # The schema has carried these four since the chat refactor, and the
        # dialog sends them on create — the row never took them (only an
        # update did), so a chat added with its digest on had it off.
        daily_digest=data.daily_digest,
        digest_format=data.digest_format,
        digest_finance=data.digest_finance,
        quiet_hours_enabled=data.quiet_hours_enabled,
        quiet_hours_start=data.quiet_hours_start,
        quiet_hours_end=data.quiet_hours_end,
        progress_min_duration_minutes=data.progress_min_duration_minutes,
        printer_ids=data.printer_ids,
    )
    db.add(chat)
    await db.commit()
    await db.refresh(chat)
    return _to_response(chat)


@router.put("/chats/{chat_db_id}", response_model=TelegramChatResponse)
async def update_chat(
    chat_db_id: int,
    data: TelegramChatUpdate,
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Update a Telegram chat."""
    chat = await db.get(TelegramChat, chat_db_id)
    if not chat:
        raise HTTPException(404, "Chat not found")

    update_data = data.model_dump(exclude_unset=True)
    access = {"group_id", "printer_ids", "daily_digest", "digest_format", "is_active"}
    if any(getattr(chat, key) != update_data[key] for key in access.intersection(update_data)):
        chat.digest_details = None

    if "group_id" in update_data and update_data["group_id"] is not None:
        group = await db.get(Group, update_data["group_id"])
        if not group:
            raise HTTPException(400, "Group not found")

    if "user_id" in update_data and update_data["user_id"] is not None:
        user = await db.get(User, update_data["user_id"])
        if not user:
            raise HTTPException(400, "User not found")

    if "notify_events" in update_data and update_data["notify_events"] is not None:
        invalid = set(update_data["notify_events"]) - set(ALL_NOTIFY_EVENTS)
        if invalid:
            raise HTTPException(400, f"Invalid event types: {', '.join(invalid)}")

    was_active = chat.is_active
    for key, value in update_data.items():
        setattr(chat, key, value)
    if chat.is_active != was_active:
        await channel_failures.reset_chat(db, chat_db_id)

    await db.commit()
    await db.refresh(chat)
    return _to_response(chat)


@router.delete("/chats/{chat_db_id}", status_code=204)
async def delete_chat(
    chat_db_id: int,
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Remove a Telegram chat."""
    chat = await db.get(TelegramChat, chat_db_id)
    if not chat:
        raise HTTPException(404, "Chat not found")
    await db.delete(chat)
    await db.commit()


@router.post("/chats/{chat_db_id}/test")
async def test_chat(
    chat_db_id: int,
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Send a test message to a Telegram chat."""
    chat = await db.get(TelegramChat, chat_db_id)
    if not chat:
        raise HTTPException(404, "Chat not found")

    from backend.app.i18n import escape_md
    from backend.app.services.telegram_bot import send_message

    text = escape_md("Test message from BamDude. If you see this, the chat is connected!")
    provider_id, chat_id = chat.provider_id, chat.chat_id
    # No transaction over the network: what is written below starts one of its own.
    await db.commit()
    # As the chat's own bot: no other bot can reach it (m180).
    ok = await send_message(provider_id, chat_id, f"\u2705 {text}")
    if not ok:
        raise HTTPException(500, "Failed to send message. Is the bot running?")
    await channel_failures.chat_tested(db, provider_id, chat_db_id, chat_id)
    await db.commit()

    return {"status": "sent"}


@router.get("/events", response_model=list[NotifyEventInfo])
async def list_events(
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    """List all available notification event types with labels and categories."""
    result = []
    for _category_key, category_data in EVENT_CATEGORIES.items():
        for event_type in category_data["events"]:
            result.append(
                NotifyEventInfo(
                    event_type=event_type,
                    category=category_data["label"],
                    label=EVENT_LABELS.get(event_type, event_type),
                    default=event_type in DEFAULT_NOTIFY_EVENTS,
                )
            )
    return result
