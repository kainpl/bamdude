"""Pydantic schemas for Telegram chat management."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.schemas.notification import ChannelFailureFields

DigestFormat = Literal["full", "compact", "production"]


class TelegramChatCreate(BaseModel):
    """Create a new Telegram chat."""

    chat_id: int = Field(description="Telegram chat ID")
    label: str | None = Field(default=None, description="Display name")
    group_id: int | None = Field(default=None, description="Group (role) ID")
    user_id: int | None = Field(default=None, description="Linked system user ID")
    is_active: bool = Field(default=False, description="Whether the chat is active")
    notify_events: list[str] | None = Field(default=None, description="Notification event types (null = defaults)")
    daily_digest: bool = Field(default=False, description="Receive daily digest")
    digest_format: DigestFormat = "full"
    digest_finance: bool = False
    quiet_hours_enabled: bool = Field(default=False, description="Enable quiet hours")
    quiet_hours_start: str | None = Field(default=None, description="Quiet hours start (HH:MM)")
    quiet_hours_end: str | None = Field(default=None, description="Quiet hours end (HH:MM)")
    progress_min_duration_minutes: int | None = Field(
        default=None,
        ge=0,
        le=10080,
        description="Mute 25/50/75% milestones for prints estimated shorter than this (null or 0 = always send)",
    )
    printer_ids: list[int] | None = Field(
        default=None,
        description="Printer scope for notifications and bot control (null = all printers)",
    )
    provider_id: int | None = Field(
        default=None,
        description="The Telegram provider (bot) this chat belongs to; null = the bot that is running",
    )


class TelegramChatUpdate(IgnoresNullForRequiredColumns):
    """Update a Telegram chat."""

    __orm_table__ = "telegram_chats"

    label: str | None = None
    group_id: int | None = None
    user_id: int | None = None
    is_active: bool | None = None
    notify_events: list[str] | None = None
    daily_digest: bool | None = None
    digest_format: DigestFormat | None = None
    digest_finance: bool | None = None
    quiet_hours_enabled: bool | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    progress_min_duration_minutes: int | None = Field(default=None, ge=0, le=10080)
    printer_ids: list[int] | None = None


class TelegramChatResponse(ChannelFailureFields):
    """Response schema for a Telegram chat."""

    id: int
    chat_id: int
    provider_id: int
    label: str | None
    group_id: int | None
    group_name: str | None = None
    user_id: int | None
    username: str | None = None
    is_active: bool
    notify_events: list[str] | None
    daily_digest: bool
    digest_format: DigestFormat = "full"
    digest_finance: bool = False
    quiet_hours_enabled: bool
    quiet_hours_start: str | None
    quiet_hours_end: str | None
    progress_min_duration_minutes: int | None = None
    printer_ids: list[int] | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class NotifyEventInfo(BaseModel):
    """Info about a notification event type."""

    event_type: str
    category: str
    label: str
    default: bool = False
