from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class AssetValuation(Base):
    """A value record of a printer or a stock instance (m317, one table for both since m318).

    A commission, a revaluation, an addition to the value (a part's price, or a retired part's
    remainder, that went to what it stood on) or a removal from it (the reversal of such an act).
    Every row is a full state -- the residual value and the life left at that moment -- so the rate,
    the residual now and the life left are read from the newest row and the subject's usage counter
    (``services/asset_valuations.py``, the table's ONE writer). ``anchor`` is that counter at the
    record, in the row's ``basis``: a printer's ``runtime_seconds / 3600``, never its total hours (a
    person's edit of the hours offset moves no residual); an instance's counter in hours, prints or
    grams. Rows are never edited; only the newest commission or revaluation may be deleted, an
    addition or a removal never.
    """

    __tablename__ = "asset_valuations"
    __table_args__ = (
        CheckConstraint("(printer_id IS NULL) <> (instance_id IS NULL)", name="ck_asset_valuations_subject"),
        CheckConstraint(
            "kind IN ('commission', 'revaluation', 'addition', 'removal')", name="ck_asset_valuations_kind"
        ),
        CheckConstraint("basis IN ('hours', 'prints', 'grams')", name="ck_asset_valuations_basis"),
        CheckConstraint("residual_value >= 0", name="ck_asset_valuations_residual"),
        CheckConstraint("remaining_life >= 0", name="ck_asset_valuations_remaining"),
        Index("ix_asset_valuations_printer", "printer_id", "id"),
        Index("ix_asset_valuations_instance", "instance_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), nullable=True)
    instance_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_instances.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Naive UTC.
    recorded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    basis: Mapped[str] = mapped_column(String(8), nullable=False)
    #: The subject's usage counter, in ``basis``, when this was recorded.
    anchor: Mapped[float] = mapped_column(Float, nullable=False)
    #: A printer's total hours (runtime + offset) when this was recorded -- for display.
    hours_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: A commission's inputs; empty on the other kinds.
    new_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    full_life: Mapped[float | None] = mapped_column(Float, nullable=True)
    worked: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    residual_value: Mapped[float] = mapped_column(Float, nullable=False)
    remaining_life: Mapped[float] = mapped_column(Float, nullable=False)
    #: An addition's or a removal's money, and the stock act line it came from.
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    act_line_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_act_lines.id"), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
