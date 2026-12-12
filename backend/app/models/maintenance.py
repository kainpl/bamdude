"""Maintenance tracking models."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base


class MaintenanceType(Base):
    """Defines a type of maintenance task with default interval."""

    __tablename__ = "maintenance_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    default_interval_hours: Mapped[float] = mapped_column(Float, default=100.0)
    # Interval type: "hours" (print hours) or "days" (calendar days)
    interval_type: Mapped[str] = mapped_column(String(20), default="hours")
    icon: Mapped[str | None] = mapped_column(String(50))  # Icon name for UI
    wiki_url: Mapped[str | None] = mapped_column(String(500))  # Documentation link
    # Which printer models this type applies to - JSON array, e.g. '["*"]' or '["X1C", "P1S"]'
    printer_models: Mapped[str] = mapped_column(Text, default='["*"]')
    type_code: Mapped[str | None] = mapped_column(
        String(50), unique=True, nullable=True, index=True
    )  # Stable identifier
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)  # Pre-defined vs custom
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)  # Hidden/removed type
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # Relationships
    printer_maintenance: Mapped[list["PrinterMaintenance"]] = relationship(
        back_populates="maintenance_type", cascade="all, delete-orphan"
    )


class PrinterMaintenance(Base):
    """Tracks maintenance status for a specific printer."""

    __tablename__ = "printer_maintenance"
    # One row per printer and type: the rows are created on first read, and a second copy split the item's
    # state and history (m244 merges what exists and adds the same index to existing databases).
    __table_args__ = (Index("uq_printer_maintenance_printer_type", "printer_id", "maintenance_type_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"))
    maintenance_type_id: Mapped[int] = mapped_column(ForeignKey("maintenance_types.id", ondelete="CASCADE"))

    # Custom interval for this printer (overrides default if set)
    custom_interval_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Custom interval type for this printer (overrides default if set)
    custom_interval_type: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Tracking
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_performed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_performed_hours: Mapped[float] = mapped_column(Float, default=0.0)  # Hours at last reset
    # The printer's ``print_count`` and ``filament_grams_total`` at the last reset, or when a
    # custom task was assigned (m294, upstream #3086).
    last_performed_prints: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_performed_grams: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    printer: Mapped["Printer"] = relationship(back_populates="maintenance_items")
    maintenance_type: Mapped["MaintenanceType"] = relationship(back_populates="printer_maintenance")
    # The history outlives the item (N09): no ORM path deletes or nulls it; the doors that
    # remove an item detach its history first (services/content_delete_rows).
    history: Mapped[list["MaintenanceHistory"]] = relationship(
        back_populates="printer_maintenance", passive_deletes="all"
    )


class MaintenanceHistory(Base):
    """Log of maintenance actions performed.

    A row outlives its printer, its task and its performer (N09, upstream 8afcb3fbd): the
    links are ``SET NULL`` and the names are kept as they were at the reset, which is what
    every reader shows. m274 added the snapshot columns and filled them for older rows.
    """

    __tablename__ = "maintenance_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_maintenance_id: Mapped[int | None] = mapped_column(
        ForeignKey("printer_maintenance.id", ondelete="SET NULL"), nullable=True
    )
    # The printer the reset was for, and the names at that moment.
    printer_id: Mapped[int | None] = mapped_column(
        ForeignKey("printers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    printer_name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    maintenance_type_name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    # The user's name, else the Telegram chat's label; NULL when nobody is known.
    performed_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    performed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    hours_at_maintenance: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Who performed this action
    performed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    performed_by_chat_id: Mapped[int | None] = mapped_column(
        ForeignKey("telegram_chats.id", ondelete="SET NULL"), nullable=True
    )
    # The downtime record the reset was done in (m287, «Extended maintenance»); NULL — none.
    downtime_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("downtime_records.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Relationships
    printer_maintenance: Mapped["PrinterMaintenance | None"] = relationship(back_populates="history")
    performed_by_user: Mapped["User | None"] = relationship()
    performed_by_chat: Mapped["TelegramChat | None"] = relationship()


# Import at end to avoid circular imports
from backend.app.models.downtime import DowntimeRecord  # noqa: E402, F401 — the history's FK target
from backend.app.models.printer import Printer  # noqa: E402
from backend.app.models.telegram_chat import TelegramChat  # noqa: E402
from backend.app.models.user import User  # noqa: E402
