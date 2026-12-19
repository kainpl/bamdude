from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow


class PrintWearRow(Base):
    """What one print wore of one accessory or part (m318).

    Units in the subject's basis (the printer's counter hours of the print, one print, or the grams
    that went through it), the money charged at the rate of the valuation in effect when the row was
    written (NULL = no valuation, never 0) and that rate. Written once by ``services/wear_cost.py``,
    never recomputed; the subject is named by id and by a snapshot, so the row outlives a rename.
    A row a Git restore brings back is ``restored``: history for the print's breakdown and total,
    never part of a usage counter. Deleting the print's archive detaches its rows (``archive_id``
    NULL): the record goes, the wear it counted stays -- as a printer's counters keep a deleted print.
    """

    __tablename__ = "print_wear_rows"
    __table_args__ = (
        UniqueConstraint("archive_id", "instance_id", name="uq_print_wear_rows_archive_instance"),
        CheckConstraint("basis IN ('hours', 'prints', 'grams')", name="ck_print_wear_rows_basis"),
        CheckConstraint("units >= 0", name="ck_print_wear_rows_units"),
        CheckConstraint("amount IS NULL OR amount >= 0", name="ck_print_wear_rows_amount"),
        Index("ix_print_wear_rows_archive_id", "archive_id"),
        Index("ix_print_wear_rows_instance_basis", "instance_id", "basis"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    archive_id: Mapped[int | None] = mapped_column(ForeignKey("print_archives.id", ondelete="SET NULL"), nullable=True)
    instance_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_instances.id"), nullable=True)
    subject_code: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_name: Mapped[str] = mapped_column(String(255), nullable=False)
    subject_serial: Mapped[str | None] = mapped_column(String(64), nullable=True)
    basis: Mapped[str] = mapped_column(String(8), nullable=False)
    units: Mapped[float] = mapped_column(Float, nullable=False)
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    valuation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    restored: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
