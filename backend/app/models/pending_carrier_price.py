from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow


class PendingCarrierPrice(Base):
    """A part's price that left the stock onto a carrier with no life left to spread it over (m318).

    Tied to the act line it left the stock on. It is added to the carrier's value when the carrier
    is commissioned or revalued (``added``), goes with a reversal of that install (``reversed``), or
    is discarded by a person (``discarded``) -- then it stays only in the repair costs. Written only
    by the stock's writer and the valuation writer.
    """

    __tablename__ = "pending_carrier_prices"
    __table_args__ = (
        CheckConstraint(
            "state IN ('pending', 'added', 'discarded', 'reversed')", name="ck_pending_carrier_prices_state"
        ),
        CheckConstraint("amount > 0", name="ck_pending_carrier_prices_amount"),
        Index("ix_pending_carrier_prices_printer", "printer_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    act_line_id: Mapped[int] = mapped_column(ForeignKey("spare_part_act_lines.id"), nullable=False, unique=True)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), nullable=True)
    carrier_instance_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_instances.id"), nullable=True)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_by_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
