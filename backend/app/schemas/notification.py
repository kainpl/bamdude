"""Pydantic schemas for notification providers."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field, field_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns


class ExternalMessageIn(BaseModel):
    """``POST /notifications/external-message`` (spec external-app-messages-spec): plain text from another
    program. Control characters are dropped and ``*`` is neutralised BEFORE the bounds are checked, so a title
    of nothing but control characters is empty and refused."""

    title: str
    message: str
    level: Literal["info", "warning", "error"] = "info"
    link: str | None = None

    @field_validator("title")
    @classmethod
    def _plain_title(cls, value: str) -> str:
        from backend.app.services.external_messages import MAX_TITLE, plain

        text = plain(value)
        if not 1 <= len(text) <= MAX_TITLE:
            raise ValueError(f"title must be 1 to {MAX_TITLE} characters of text")
        return text

    @field_validator("message")
    @classmethod
    def _plain_message(cls, value: str) -> str:
        from backend.app.services.external_messages import MAX_MESSAGE, plain

        text = plain(value)
        if not 1 <= len(text) <= MAX_MESSAGE:
            raise ValueError(f"message must be 1 to {MAX_MESSAGE} characters of text")
        return text

    @field_validator("link")
    @classmethod
    def _http_link(cls, value: str | None) -> str | None:
        from urllib.parse import urlsplit

        from backend.app.services.external_messages import MAX_LINK

        if value is None or not value.strip():
            return None
        link = value.strip()
        parts = urlsplit(link)
        if len(link) > MAX_LINK or parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            raise ValueError(f"link must be an http or https address of at most {MAX_LINK} characters")
        return link


class ExternalMessageOut(BaseModel):
    """Whom the message reached: people whose inbox took it, and providers that were asked to send it."""

    inbox_recipients: int
    channels: int


class ProviderType(StrEnum):
    """Supported notification provider types."""

    CALLMEBOT = "callmebot"
    NTFY = "ntfy"
    PUSHOVER = "pushover"
    BARK = "bark"
    TELEGRAM = "telegram"
    EMAIL = "email"
    DISCORD = "discord"
    WEBHOOK = "webhook"
    HOMEASSISTANT = "homeassistant"
    SIGNAL = "signal"
    GOTIFY = "gotify"
    NOTIFY = "notify"


# The events that can carry a camera frame: those whose sender passes ``image_data``
# (``notification_service``). A channel can leave the frame out of any of them (upstream #2877).
PhotoEvent = Literal[
    "print_start",
    "print_complete",
    "print_failed",
    "print_stopped",
    "print_progress",
    "first_layer_complete",
    "printer_error",
    "ai_failure_detection",
    "plate_not_empty",
]
PHOTO_EVENTS: frozenset[str] = frozenset(get_args(PhotoEvent))


class NotificationProviderBase(BaseModel):
    """Base schema for notification providers."""

    name: str = Field(..., min_length=1, max_length=100, description="User-defined name")
    provider_type: ProviderType = Field(..., description="Type of notification provider")
    enabled: bool = Field(default=True, description="Whether notifications are enabled")
    config: dict[str, Any] = Field(..., description="Provider-specific configuration")
    secret_actions: dict[str, Literal["keep", "clear", "replace"]] | None = Field(default=None, exclude=True)

    # Event triggers - print lifecycle
    on_print_start: bool = Field(default=False, description="Notify on print start")
    on_print_complete: bool = Field(default=True, description="Notify on print complete")
    on_print_failed: bool = Field(default=True, description="Notify on print failed")
    on_print_stopped: bool = Field(default=True, description="Notify when print is stopped/cancelled")
    on_print_progress: bool = Field(default=False, description="Notify at 25%, 50%, 75% progress")
    on_print_missing_spool_assignment: bool = Field(
        default=False,
        description="Notify when a print starts with required trays missing spool assignments",
    )
    on_print_paused: bool = Field(default=True, description="Notify when print transitions RUNNING→PAUSE")
    on_print_resumed: bool = Field(default=True, description="Notify when print transitions PAUSE→RUNNING")

    # Event triggers - printer status
    on_printer_offline: bool = Field(default=False, description="Notify when printer goes offline")
    on_printer_error: bool = Field(default=False, description="Notify on printer errors (AMS, etc.)")
    on_ai_failure_detection: bool = Field(
        default=False,
        description="Notify when Obico AI detects a possible print failure (spaghetti)",
    )
    on_filament_low: bool = Field(default=False, description="Notify when filament is running low")
    on_filament_runout: bool = Field(default=False, description="Notify when a spool runs out mid-print")
    on_filament_deficit: bool = Field(
        default=True, description="Notify when a print needs more filament than the mapped slot holds"
    )
    on_maintenance_due: bool = Field(default=False, description="Notify when maintenance is due")

    # Event triggers - AMS environmental alarms (regular AMS)
    on_ams_humidity_high: bool = Field(default=False, description="Notify when AMS humidity exceeds threshold")
    on_ams_temperature_high: bool = Field(default=False, description="Notify when AMS temperature exceeds threshold")
    on_ams_drying_suspended: bool = Field(default=True, description="Notify when auto-drying gives up on an AMS unit")
    on_ams_drying_complete: bool = Field(
        default=False, description="Notify when an AMS drying cycle runs to completion"
    )
    on_scheduled_drying_started: bool = Field(default=False, description="Notify when a scheduled drying starts")
    on_scheduled_drying_completed: bool = Field(default=False, description="Notify when a scheduled drying finishes")
    on_scheduled_drying_failed: bool = Field(default=True, description="Notify when a scheduled drying does not happen")

    # Event triggers - AMS-HT environmental alarms
    on_ams_ht_humidity_high: bool = Field(default=False, description="Notify when AMS-HT humidity exceeds threshold")
    on_ams_ht_temperature_high: bool = Field(
        default=False, description="Notify when AMS-HT temperature exceeds threshold"
    )

    # Event triggers - Zigbee sensor alerts
    on_sensor_threshold: bool = Field(
        default=False, description="Notify when a sensor reading leaves or returns to its limits"
    )
    on_sensor_silent: bool = Field(default=False, description="Notify when a sensor stops or resumes reporting")
    on_ha_sensor_alert: bool = Field(default=False, description="Notify when a printer HA sensor alerts")
    on_location_ha_sensor_alert: bool = Field(default=False, description="Notify when a storage HA sensor alerts")

    # Event triggers - Build plate detection
    on_plate_not_empty: bool = Field(default=True, description="Notify when objects detected on plate before print")
    on_plate_changer_empty: bool = Field(
        default=True, description="Notify when a swap printer's plate changer has used its last plate"
    )

    # Event triggers - Bed cooled
    on_bed_cooled: bool = Field(default=False, description="Notify when bed cools after print")

    # Event triggers - First layer complete
    on_first_layer_complete: bool = Field(default=False, description="Notify when first layer completes")

    # Event triggers - a pause the slicer put into the print is coming up
    on_pause_coming_up: bool = Field(default=False, description="Notify shortly before a pause added in the slicer")

    # Event triggers - a finished print whose result nobody has checked yet
    on_print_outcome_unchecked: bool = Field(
        default=False, description="Remind about a completed print whose result has not been checked"
    )

    # Event triggers - a message another program sent through the external-message API
    on_external_app_message: bool = Field(default=False, description="Messages from external apps")

    # Event triggers - what became of a request taken from PrintArmy
    on_drukarmy_take: bool = Field(default=False, description="Notify about changes of a PrintArmy request")

    # Event triggers - Print queue
    on_queue_job_added: bool = Field(default=False, description="Notify when job is added to queue")
    on_queue_job_started: bool = Field(default=False, description="Notify when queue job starts printing")
    on_queue_job_waiting: bool = Field(
        default=True, description="Notify about actionable AutoQueue obstacles, not ordinary printer occupancy"
    )
    on_filament_out_of_stock: bool = Field(
        default=False,
        description="Notify when a queued job waits for a filament with none left in the inventory",
    )
    on_queue_job_skipped: bool = Field(default=True, description="Notify when job is skipped")
    on_queue_job_failed: bool = Field(default=True, description="Notify when job fails to start")
    on_queue_completed: bool = Field(default=False, description="Notify when every printer's queue is empty")
    on_printer_queue_completed: bool = Field(default=True, description="Notify when a single printer's queue drains")

    # Event triggers - Stock forecasting (scaffold, upstream #1184)
    on_stock_reorder_alert: bool = Field(default=False, description="Notify when an SKU crosses its reorder point")
    on_stock_break_alert: bool = Field(default=False, description="Notify when an SKU will run out within lead time")

    # Event triggers - a spare part below its minimum (extended maintenance)
    on_spare_parts_low: bool = Field(default=False, description="Notify when a spare part falls below its minimum")

    # Quiet hours
    progress_min_duration_minutes: int | None = Field(
        default=None,
        ge=0,
        le=10080,
        description="Mute 25/50/75% milestones for prints shorter than this (null or 0 = always send; ignored for telegram – chats carry their own)",
    )
    quiet_hours_enabled: bool = Field(default=False, description="Enable quiet hours")
    quiet_hours_start: str | None = Field(default=None, description="Start time in HH:MM format")
    quiet_hours_end: str | None = Field(default=None, description="End time in HH:MM format")

    attach_photo: bool = Field(default=True, description="Send camera frames to this channel")
    photo_skip_events: list[PhotoEvent] = Field(
        default_factory=list,
        description="Events sent without the camera frame although attach_photo is on",
    )

    # Daily digest
    daily_digest_enabled: bool = Field(default=False, description="Batch notifications into daily digest")
    daily_digest_time: str | None = Field(default=None, description="Time to send digest in HH:MM format")

    # Printer filter
    printer_ids: list[int] | None = Field(
        default=None, description="Printer scope: null = all printers, [ids] = only those"
    )

    @field_validator("quiet_hours_start", "quiet_hours_end", "daily_digest_time")
    @classmethod
    def validate_time_format(cls, v: str | None) -> str | None:
        if v is None:
            return v
        try:
            parts = v.split(":")
            if len(parts) != 2:
                raise ValueError("Invalid time format")
            hour, minute = int(parts[0]), int(parts[1])
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError("Invalid time range")
            return f"{hour:02d}:{minute:02d}"
        except (ValueError, TypeError):
            raise ValueError("Time must be in HH:MM format (e.g., 22:00)")


class NotificationProviderCreate(NotificationProviderBase):
    """Schema for creating a notification provider."""

    pass


class NotificationProviderUpdate(IgnoresNullForRequiredColumns):
    """Schema for updating a notification provider (all fields optional)."""

    __orm_table__ = "notification_providers"

    name: str | None = Field(default=None, min_length=1, max_length=100)
    provider_type: ProviderType | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = None
    secret_actions: dict[str, Literal["keep", "clear", "replace"]] | None = Field(default=None, exclude=True)

    # Event triggers - print lifecycle
    on_print_start: bool | None = None
    on_print_complete: bool | None = None
    on_print_failed: bool | None = None
    on_print_stopped: bool | None = None
    on_print_progress: bool | None = None
    on_print_missing_spool_assignment: bool | None = None
    on_print_paused: bool | None = None
    on_print_resumed: bool | None = None

    # Event triggers - printer status
    on_printer_offline: bool | None = None
    on_printer_error: bool | None = None
    on_ai_failure_detection: bool | None = None
    on_filament_low: bool | None = None
    on_filament_runout: bool | None = None
    on_filament_deficit: bool | None = None
    on_maintenance_due: bool | None = None

    # Event triggers - AMS environmental alarms (regular AMS)
    on_ams_humidity_high: bool | None = None
    on_ams_temperature_high: bool | None = None
    on_ams_drying_suspended: bool | None = None
    on_ams_drying_complete: bool | None = None
    on_scheduled_drying_started: bool | None = None
    on_scheduled_drying_completed: bool | None = None
    on_scheduled_drying_failed: bool | None = None

    # Event triggers - AMS-HT environmental alarms
    on_ams_ht_humidity_high: bool | None = None
    on_ams_ht_temperature_high: bool | None = None

    # Event triggers - Zigbee sensor alerts
    on_sensor_threshold: bool | None = None
    on_sensor_silent: bool | None = None
    on_ha_sensor_alert: bool | None = None
    on_location_ha_sensor_alert: bool | None = None

    # Event triggers - Build plate detection
    on_plate_not_empty: bool | None = None
    on_plate_changer_empty: bool | None = None

    # Event triggers - Bed cooled
    on_bed_cooled: bool | None = None

    # Event triggers - First layer complete
    on_first_layer_complete: bool | None = None
    on_pause_coming_up: bool | None = None
    on_print_outcome_unchecked: bool | None = None
    on_external_app_message: bool | None = None
    on_drukarmy_take: bool | None = None

    # Event triggers - Print queue
    on_queue_job_added: bool | None = None
    on_queue_job_started: bool | None = None
    on_queue_job_waiting: bool | None = None
    on_filament_out_of_stock: bool | None = None
    on_queue_job_skipped: bool | None = None
    on_queue_job_failed: bool | None = None
    on_queue_completed: bool | None = None
    on_printer_queue_completed: bool | None = None

    # Event triggers - Stock forecasting
    on_stock_reorder_alert: bool | None = None
    on_stock_break_alert: bool | None = None

    # Event triggers - a spare part below its minimum
    on_spare_parts_low: bool | None = None

    # Quiet hours
    progress_min_duration_minutes: int | None = Field(default=None, ge=0, le=10080)
    quiet_hours_enabled: bool | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None

    attach_photo: bool | None = None
    photo_skip_events: list[PhotoEvent] | None = None

    # Daily digest
    daily_digest_enabled: bool | None = None
    daily_digest_time: str | None = None

    # Printer filter
    printer_ids: list[int] | None = None


class ChannelFailureFields(BaseModel):
    """A failure that is going on, of a channel or of a Telegram chat; every field is null when nothing is failing."""

    failing_since: datetime | None = None
    # The last message that did not get through; null while only the bot itself fails, or its integration is off.
    failure_last_at: datetime | None = None
    failure_kind: Literal["delivery", "bot_refused", "bot_silent", "integration_off"] | None = None
    failure_reason: str | None = None


class NotificationProviderResponse(ChannelFailureFields, NotificationProviderBase):
    """Schema for notification provider API responses."""

    id: int
    secrets_configured: dict[str, bool] = Field(default_factory=dict)
    destination_display: dict[str, str] = Field(default_factory=dict)
    last_success: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    # Whether an enabled telegram provider's bot takes commands: notifications go out without it too,
    # so ``last_success`` says nothing about it. None for every other provider.
    bot_state: Literal["running", "connecting", "refused", "conflict"] | None = None
    bot_error: str | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class NotificationTestRequest(BaseModel):
    """Schema for testing notification configuration."""

    provider_type: ProviderType
    config: dict[str, Any]
    provider_id: int | None = Field(default=None, gt=0)
    secret_actions: dict[str, Literal["keep", "clear", "replace"]] | None = None


class NotificationTestResponse(BaseModel):
    """Schema for test notification response."""

    success: bool
    message: str


# Provider-specific config schemas for documentation/validation reference
class CallMeBotConfig(BaseModel):
    """CallMeBot/WhatsApp configuration."""

    phone: str = Field(..., description="Phone number with country code (e.g., +1234567890)")
    apikey: str = Field(..., description="API key from CallMeBot")


class NtfyConfig(BaseModel):
    """ntfy configuration."""

    server: str = Field(default="https://ntfy.sh", description="ntfy server URL")
    topic: str = Field(..., description="Topic name to publish to")
    auth_token: str | None = Field(default=None, description="Optional authentication token")


class GotifyConfig(BaseModel):
    """Gotify configuration (upstream Bambuddy #2743)."""

    server: str = Field(..., description="Gotify server URL")
    app_token: str = Field(..., description="Token of the Gotify application to post as")
    event_priorities: dict[str, int] | None = Field(
        default=None,
        description=(
            "Per-event priority override, keyed like ntfy's event_priorities. Values are "
            "levels 1-5 (min, low, default, high, urgent), sent to Gotify as 0, 2, 5, 8 and 10. "
            "Events without an entry are sent at 5."
        ),
    )


class PushoverConfig(BaseModel):
    """Pushover configuration."""

    user_key: str = Field(..., description="Your Pushover user key")
    app_token: str = Field(..., description="Your Pushover application token")
    priority: int = Field(default=0, ge=-2, le=2, description="Message priority (-2 to 2)")
    # Emergency priority (2) only: how often to re-alert and when to stop.
    # Pushover requires retry >= 30s and expire <= 10800s (3h).
    retry: int = Field(default=60, ge=30, le=10800, description="Emergency re-alert interval in seconds (priority 2)")
    expire: int = Field(default=3600, ge=30, le=10800, description="Emergency alert expiry in seconds (priority 2)")


class TelegramConfig(BaseModel):
    """Telegram bot configuration."""

    bot_token: str = Field(..., description="Bot token from @BotFather")
    chat_id: str = Field(..., description="Chat ID to send messages to")


class EmailConfig(BaseModel):
    """Email/SMTP configuration."""

    smtp_server: str = Field(..., description="SMTP server hostname")
    smtp_port: int = Field(default=587, description="SMTP port (587 for TLS, 465 for SSL)")
    username: str = Field(..., description="SMTP username/email")
    password: str = Field(..., description="SMTP password or app password")
    from_email: str = Field(..., description="From email address")
    to_email: str = Field(..., description="Recipient email address")
    use_tls: bool = Field(default=True, description="Use TLS encryption")


class SignalConfig(BaseModel):
    """Signal configuration (via a self-hosted signal-cli-rest-api instance)."""

    server: str = Field(..., description="Base URL of your signal-cli-rest-api instance, e.g. http://localhost:8080")
    sender_number: str = Field(..., description="Signal number registered with signal-cli, in E.164 format")
    recipient_type: str = Field(
        default="numbers",
        description="'numbers' or 'group' - signal-cli-rest-api cannot mix individual recipients and a group in one request",
    )
    numbers: str | None = Field(
        default=None, description="Comma-separated recipient phone numbers, used when recipient_type='numbers'"
    )
    group_id: str | None = Field(default=None, description="Signal group ID, used when recipient_type='group'")
    auth_header: str | None = Field(
        default=None,
        description="Optional Authorization header value if signal-cli-rest-api sits behind an authenticating reverse proxy",
    )


class ProviderEventInfo(BaseModel):
    """One event a provider can subscribe to, as the UI needs to render it.

    The provider form and the provider card build their toggles from this list
    rather than from a list of their own — three hand-kept copies on the
    frontend had drifted to 18 of the 34 flags, and six of the missing ones
    default to ON, so a new provider sent events nobody had seen offered.
    """

    flag: str = Field(..., description="The provider column, e.g. 'on_print_start'")
    event_types: list[str] = Field(
        ..., description="Catalog events this flag governs – one, or several for the sensor aggregates"
    )
    group: str = Field(..., description="Catalog group: print / printer / filament / ams / queue / inventory / sensors")
    severity: str = Field(..., description="Catalog severity; for an aggregate, the strictest of its events")
    default: bool = Field(..., description="Whether a new provider subscribes to it")
    photo: bool = Field(
        default=False,
        description="Whether the event can carry a camera frame, which a channel may leave out (photo_skip_events)",
    )


# Notification Log schemas
class NotificationLogResponse(BaseModel):
    """Schema for notification log API responses."""

    id: int
    provider_id: int
    provider_name: str | None = None
    provider_type: str | None = None
    event_type: str
    title: str
    message: str
    success: bool
    error_message: str | None = None
    # The single printer this LOG ROW was about — unrelated to the
    # provider's ``printer_ids`` scope.
    printer_id: int | None = None
    printer_name: str | None = None
    created_at: datetime

    class Config:
        from_attributes = True


class NotificationLogStats(BaseModel):
    """Statistics for notification logs."""

    total: int
    success_count: int
    failure_count: int
    by_event_type: dict[str, int]
    by_provider: dict[str, int]
