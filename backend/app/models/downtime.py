"""The downtime journal of «Extended maintenance» (spec maintenance-downtime-and-spare-parts).

A record is one stretch a printer could not print: opened by a trigger (an HMS error, a failed
print, an AI detection, the maintenance mode, the printer going offline) or by a person,
closed when the printer runs again or by a person. Its events are what the triggers saw while
it was open. Written only by ``services/downtime_records.py``; a record outlives its printer
under the name it had (``printer_id`` is detached, ``printer_name`` stays).

A wait (:class:`DowntimeWait`) is the other kind of stop: a printer that had work stood waiting for
a person — paused mid-print, or holding its next job behind an uncleared plate. Every pause is an
incident or a wait, never both. Written only by ``services/downtime_waits.py``.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow


class DowntimeCause(Base):
    """A reason a printer stood — seeded ones carry a ``cause_code`` and are named by the locale."""

    __tablename__ = "downtime_causes"

    id: Mapped[int] = mapped_column(primary_key=True)
    #: The seeded cause's stable code; its name comes from ``downtime_causes_{lang}.json``. NULL — the farm's own.
    cause_code: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    #: A planned stop (scheduled maintenance) — counted apart from failures.
    planned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    #: A cause in use is archived, never deleted.
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    #: The printer models it is offered for, a JSON list of model names (as a maintenance type's);
    #: ``["*"]`` — every model. Read through ``services.downtime_causes``.
    printer_models: Mapped[str] = mapped_column(Text, nullable=False, default='["*"]', server_default='["*"]')
    #: Offered only for a printer with Swap Mode on.
    swap_mode_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class DowntimeHmsExclusion(Base):
    """An HMS code that is not a downtime (a runout, a routine notice): it opens no record."""

    __tablename__ = "downtime_hms_exclusions"

    id: Mapped[int] = mapped_column(primary_key=True)
    #: 8 or 16 characters of ``0-9A-F?``; ``?`` matches any one character.
    pattern: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: Put there by the migration — the farm may still remove it.
    seeded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class DowntimeRecord(Base):
    __tablename__ = "downtime_records"
    __table_args__ = (
        # One open record per printer; a detached record (its printer deleted) is not counted.
        Index(
            "ix_downtime_records_one_open",
            "printer_id",
            unique=True,
            sqlite_where=text("ended_at IS NULL AND printer_id IS NOT NULL"),
            postgresql_where=text("ended_at IS NULL AND printer_id IS NOT NULL"),
        ),
        Index("ix_downtime_records_started_at", "started_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int | None] = mapped_column(
        ForeignKey("printers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The printer's name when the record was opened; what every reader shows.
    printer_name: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: What the triggers decided, kept when a person moves the bounds.
    auto_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    auto_ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hours_at_start: Mapped[float | None] = mapped_column(Float, nullable=True)
    hours_at_end: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: The printer's print and filament counters at the end (m294), beside ``hours_at_end``: a
    #: task completed in the record later resets to them.
    prints_at_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    grams_at_end: Mapped[float | None] = mapped_column(Float, nullable=True)
    cause_id: Mapped[int | None] = mapped_column(ForeignKey("downtime_causes.id"), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: A person said this was no downtime: kept, counted nowhere.
    not_downtime: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    #: ``"system"`` (a trigger) or ``"person"``.
    opened_by: Mapped[str] = mapped_column(String(8), nullable=False, default="system", server_default="system")
    opened_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    handled_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    handled_by_chat_id: Mapped[int | None] = mapped_column(
        ForeignKey("telegram_chats.id", ondelete="SET NULL"), nullable=True
    )
    handled_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class DowntimeWait(Base):
    """A stretch a printer that had work stood waiting for a person — no incident (spec downtime-waits)."""

    __tablename__ = "downtime_waits"
    __table_args__ = (
        # One open wait per printer; a detached wait (its printer deleted) is not counted.
        Index(
            "ix_downtime_waits_one_open",
            "printer_id",
            unique=True,
            sqlite_where=text("ended_at IS NULL AND printer_id IS NOT NULL"),
            postgresql_where=text("ended_at IS NULL AND printer_id IS NOT NULL"),
        ),
        Index("ix_downtime_waits_started_at", "started_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int | None] = mapped_column(
        ForeignKey("printers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The printer's name when the wait opened; what every reader shows.
    printer_name: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    #: One of ``downtime_waits.REASONS``, decided when the wait opened.
    reason: Mapped[str] = mapped_column(String(24), nullable=False)
    hms_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    hms_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The print it waited in or after; detached when the archive is deleted, ``print_name`` stays.
    archive_id: Mapped[int | None] = mapped_column(ForeignKey("print_archives.id", ondelete="SET NULL"), nullable=True)
    print_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: BamDude was not watching at the bound: it is the moment it saw it (a restart, a reconnect).
    start_approximate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("FALSE")
    )
    end_approximate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    #: A person said not to count it: kept, counted nowhere.
    not_counted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class DowntimeEvent(Base):
    """What a trigger saw while its record was open."""

    __tablename__ = "downtime_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_id: Mapped[int] = mapped_column(
        ForeignKey("downtime_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: ``hms`` / ``print_failed`` / ``ai_detection`` / ``maintenance_mode`` / ``offline`` — a trigger's;
    #: ``printer_reminder`` — the printer's own maintenance reminder a person recorded.
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    hms_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    hms_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: The failed print; detached when the archive is deleted, ``print_name`` stays.
    archive_id: Mapped[int | None] = mapped_column(ForeignKey("print_archives.id", ondelete="SET NULL"), nullable=True)
    print_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detector: Mapped[str | None] = mapped_column(String(24), nullable=True)
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("downtime_photos.id", ondelete="SET NULL"), nullable=True)


class DowntimePhoto(Base):
    """A record's photo — its own store (``services/downtime_photos.py``), not a library file's."""

    __tablename__ = "downtime_photos"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_id: Mapped[int] = mapped_column(
        ForeignKey("downtime_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stored_name: Mapped[str] = mapped_column(String(64), nullable=False)
    original_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    caption: Mapped[str | None] = mapped_column(String(500), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uploaded_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class DowntimeRecordPart(Base):
    """A spare part used in a record — a count, no money (stage A)."""

    __tablename__ = "downtime_record_parts"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_id: Mapped[int] = mapped_column(
        ForeignKey("downtime_records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_id: Mapped[int] = mapped_column(ForeignKey("spare_part_items.id"), nullable=False, index=True)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
