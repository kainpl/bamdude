from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class PrinterValuation(Base):
    """A printer's commissioning or revaluation (m317): what it was worth and how long it had left.

    The rate, the residual value now and the life left are worked out on read from the newest row
    and the printer's ``runtime_seconds`` (``services/printer_depreciation.py``, the table's ONE
    writer). ``runtime_anchor`` is that counter at the moment of the record, never the printer's
    total hours: a person's edit of the hours offset moves no residual. Rows are never edited; a
    mistake is a revaluation, and only the newest row may be deleted.
    """

    __tablename__ = "printer_valuations"
    __table_args__ = (
        CheckConstraint("kind IN ('commission', 'revaluation')", name="ck_printer_valuations_kind"),
        CheckConstraint("residual_value >= 0", name="ck_printer_valuations_residual"),
        CheckConstraint("remaining_hours >= 0", name="ck_printer_valuations_remaining"),
        Index("ix_printer_valuations_printer", "printer_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Naive UTC.
    recorded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    #: The printer's ``runtime_seconds`` when this was recorded.
    runtime_anchor: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The printer's total hours (runtime + offset) when this was recorded -- for display.
    hours_at: Mapped[float] = mapped_column(Float, nullable=False)
    #: A commission's inputs; empty on a revaluation.
    new_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    full_life_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    residual_value: Mapped[float] = mapped_column(Float, nullable=False)
    remaining_hours: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
