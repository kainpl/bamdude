"""Telegram chat model for multi-chat bot authorization."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from backend.app.core.database import Base
from backend.app.models._channel_failure import ChannelFailureColumns

# Default notification events for new chats (when notify_events is NULL)
DEFAULT_NOTIFY_EVENTS = [
    "print_complete",
    "print_failed",
    "print_stopped",
    "print_paused",
    "plate_not_empty",
    "filament_deficit",
    "queue_job_waiting",
    "queue_job_skipped",
    "queue_job_failed",
    "printer_queue_completed",
    # A swap printer's plate changer is empty (upstream #3575, on by default there): the queue stops sending it
    # work, and silence would read as "the farm is printing".
    "plate_changer_empty",
    # Reports that auto-drying has STOPPED acting on a unit. Silence there reads
    # as "still drying", which is exactly how the reported re-arm loop went
    # unnoticed for two days — so an unconfigured chat hears it too.
    "ams_drying_suspended",
    # Reports that a drying the operator scheduled did not happen — the same
    # reasoning as ams_drying_suspended: silence would read as "it dried".
    "scheduled_drying_failed",
]

# All available notification event types
ALL_NOTIFY_EVENTS = [
    # Print lifecycle
    "print_start",
    "print_complete",
    "print_failed",
    "print_stopped",
    "print_progress",
    "print_paused",
    "print_resumed",
    "print_missing_spool_assignment",
    # Printer status
    "printer_offline",
    "printer_error",
    "ai_failure_detection",
    "filament_low",
    "filament_deficit",
    # One chat toggle covers BOTH runout flavours (waiting for filament /
    # switched to backup) — the sender normalises the event_type.
    "filament_runout",
    "maintenance_due",
    # AMS environmental
    "ams_humidity_high",
    "ams_temperature_high",
    "ams_ht_humidity_high",
    "ams_ht_temperature_high",
    # Reports that auto-drying has STOPPED acting, so it joins the defaults —
    # a chat that has never been configured still needs to hear this one.
    "ams_drying_suspended",
    # A drying cycle that ran to term (upstream #3714). Not in DEFAULT_NOTIFY_EVENTS: a chat asks for it.
    "ams_drying_complete",
    # Scheduled drying (only the failure joins the defaults above).
    "scheduled_drying_started",
    "scheduled_drying_completed",
    "scheduled_drying_failed",
    # Zigbee sensor alerts (cycle A). Five here against two provider columns on
    # purpose: the column says whether at all, the chat says which ones — which
    # is m045's whole position. Deliberately NOT in DEFAULT_NOTIFY_EVENTS:
    # existing chats must not start receiving something new unasked.
    "sensor_above_max",
    "sensor_below_min",
    "sensor_back_in_range",
    "sensor_silent",
    "sensor_speaking_again",
    # Print events
    "plate_not_empty",
    "plate_changer_empty",
    "bed_cooled",
    "first_layer_complete",
    # A heads-up before a slicer pause. Not in DEFAULT_NOTIFY_EVENTS: a chat asks for it.
    "pause_coming_up",
    # A reminder about a finished print nobody has checked. Not in DEFAULT_NOTIFY_EVENTS either.
    "print_outcome_unchecked",
    # Queue
    "queue_job_added",
    "queue_job_started",
    "queue_job_waiting",
    # A filament the inventory has none of (upstream #3590). Not in DEFAULT_NOTIFY_EVENTS: a chat asks for it.
    "filament_out_of_stock",
    "queue_job_skipped",
    "queue_job_failed",
    "queue_completed",
    "printer_queue_completed",
    # Stock forecasting (upstream #1184). Live since m118/m119 —
    # ``stock_forecast_alerts`` fires both; see that service.
    "stock_reorder_alert",
    "stock_break_alert",
    # A spare part below its minimum. Not in DEFAULT_NOTIFY_EVENTS: a chat asks for it.
    "spare_parts_low",
    # Another program's message (spec external-app-messages-spec). Not in DEFAULT_NOTIFY_EVENTS: a chat asks.
    "external_app_message",
    # What became of a PrintArmy take. Not in DEFAULT_NOTIFY_EVENTS: a chat asks.
    "drukarmy_take",
]


# ``TelegramChat.printer_scope`` before ``core/printer_scope.load_chat_scope`` ran.
_UNLOADED = object()


class TelegramChat(ChannelFailureColumns, Base):
    """Telegram chat authorized to use the bot.

    Each chat has a group (role) that defines its permissions.
    Optionally linked to a system user for tracking.
    """

    __tablename__ = "telegram_chats"
    # A chat's identity is the pair (bot, chat_id): Telegram's private chat
    # id is the user's id, identical in every bot they start, so the same
    # person is a different chat in each bot — one row per bot (m180).
    __table_args__ = (Index("ix_telegram_chats_provider_chat", "provider_id", "chat_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # The bot this chat wrote to (m180). A Telegram chat exists for exactly
    # one bot — the one whose token registered it — and a provider row IS a
    # bot, so the binding is the provider's id and it is never NULL: the
    # middleware fills it from the running bot at registration, the manual
    # route from the provider named or the running one, and a chat that
    # writes to a DIFFERENT bot is re-bound to it on contact. Every reader
    # that fans a provider's message out to "its chats" filters on this
    # column; without it two telegram providers sent every message to every
    # chat, one of them into "chat not found". ⚠️ SQLite never gets
    # ``PRAGMA foreign_keys``: the provider delete route removes its chats in
    # code; the CASCADE is the PostgreSQL backstop.
    provider_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("notification_providers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Role - defines permissions. NULL only for auto-registered chats pending setup.
    group_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("groups.id", ondelete="RESTRICT"), nullable=True)

    # Optional link to system user (does NOT override group permissions)
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    is_active: Mapped[bool] = mapped_column(Boolean, default=False)

    # Notification preferences - JSON list of enabled event types
    # NULL = use DEFAULT_NOTIFY_EVENTS, [] = none, [...] = custom selection
    notify_events: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    # Daily digest - receive daily summary
    daily_digest: Mapped[bool] = mapped_column(Boolean, default=False)
    digest_format: Mapped[str] = mapped_column(String(16), default="full", server_default="full")
    digest_finance: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Only the details button reads this. Never hydrate past messages for every bot update.
    digest_details: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)

    # Printer scope (m157): which printers this chat sees — notifications AND
    # bot control alike. NULL = all printers, [id, ...] = only those. Moved
    # here from NotificationProvider.printer_id (the last provider-level
    # telegram knob): a farm admin's chat watches everything while a
    # partner's chat on the same bot watches only their machines.
    printer_ids: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)

    # Per-chat floor for progress milestones (#28): NULL or 0 = always send,
    # N mutes prints estimated shorter than N minutes. Per chat because that
    # is telegram's whole authority model (m045) — an admin's 60-minute floor
    # must not decide for an operator's chat that wants 10. There is no
    # global fallback: every chat carries its own value.
    progress_min_duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Quiet hours - suppress notifications during these hours
    quiet_hours_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    quiet_hours_start: Mapped[str | None] = mapped_column(String(5), nullable=True)  # HH:MM
    quiet_hours_end: Mapped[str | None] = mapped_column(String(5), nullable=True)  # HH:MM

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    group = relationship("Group", lazy="selectin")
    user = relationship("User", lazy="selectin")

    def get_permissions(self) -> set[str]:
        """Get permissions from the chat's assigned group."""
        if self.group:
            return set(self.group.permissions or [])
        return set()

    def has_permission(self, permission: str) -> bool:
        """Check if this chat has a specific permission."""
        return permission in self.get_permissions()

    def printer_scope(self) -> frozenset[int] | None:
        """The chat's printer scope: its own list ∩ its group's reach when the group is restricted
        (N62 D4) — worked out by ``core/printer_scope.load_chat_scope`` where the chat is loaded.

        ⚠️ Not loaded and the group restricted → no printer: the group's reach needs the database
        and this is synchronous, so an unloaded scope fails closed rather than open.
        """
        loaded = self.__dict__.get("_loaded_printer_scope", _UNLOADED)
        if loaded is not _UNLOADED:
            return loaded
        if self.group is not None and self.group.restrict_printers:
            return frozenset()
        return None if self.printer_ids is None else frozenset(int(pid) for pid in self.printer_ids)

    def allows_printer(self, printer_id: int | None) -> bool:
        """Is this printer inside the chat's scope (:meth:`printer_scope`)?

        An event with no printer attribution (a test message, farm-wide news) passes for
        every chat — filtering happens only where there is a printer to filter by.
        """
        if printer_id is None:
            return True
        scope = self.printer_scope()
        return scope is None or printer_id in scope

    def should_notify(self, event_type: str) -> bool:
        """Check if this chat should receive a notification for the given event."""
        if not self.is_active:
            return False
        if self.is_quiet_hours():
            return False
        events = self.notify_events if self.notify_events is not None else DEFAULT_NOTIFY_EVENTS
        return event_type in events

    def is_quiet_hours(self) -> bool:
        """Check if current time falls within quiet hours."""
        if not self.quiet_hours_enabled or not self.quiet_hours_start or not self.quiet_hours_end:
            return False
        from datetime import datetime

        now = datetime.now()
        try:
            start_h, start_m = map(int, self.quiet_hours_start.split(":"))
            end_h, end_m = map(int, self.quiet_hours_end.split(":"))
        except (ValueError, AttributeError):
            return False
        now_minutes = now.hour * 60 + now.minute
        start_minutes = start_h * 60 + start_m
        end_minutes = end_h * 60 + end_m
        if start_minutes <= end_minutes:
            return start_minutes <= now_minutes < end_minutes
        else:
            # Overnight: e.g. 22:00 - 07:00
            return now_minutes >= start_minutes or now_minutes < end_minutes

    def __repr__(self) -> str:
        return f"<TelegramChat {self.chat_id} label={self.label!r} active={self.is_active}>"
