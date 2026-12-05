"""A write-off act — goods taken off the shelf for good: broken, scrapped, given away for parts
(spec workshop-write-offs-and-manual-issue, part A).

Written only by ``services/stock_write_offs.py``. What the act took off are the movements of
both ledgers that name it (``write_off_id``): finished-goods ``written_off`` and part-ledger
``written_off`` / ``written_off_for_order``. What it SHOWS is its snapshot below, written once
by ``stock_write_offs.seal`` — a product delete takes the movements with it, and names change.
The act's code ``WO-<id>`` is derived from the id, which is never reissued.
"""

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow


class StockWriteOff(Base):
    __tablename__ = "stock_write_offs"
    __table_args__ = (
        Index("ix_stock_write_offs_project_id", "project_id"),
        Index("ix_stock_write_offs_created_at", "created_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    #: Why — the operator's words, one for the whole act (owner decision 3).
    note: Mapped[str] = mapped_column(Text, nullable=False)
    #: An order's write-off (spec item 14); NULL — off the free stock.
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    order_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    order_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: The order's external ID as it was (m285), beside its code and name.
    order_external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    #: The organisation's details as they were — the same settings as a dispatch note's.
    supplier: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    units: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class StockWriteOffLine(Base):
    """One line of an act — what was written off, as it was named then. A position's row
    carries its configuration; a part's row its part name beside the product's."""

    __tablename__ = "stock_write_off_lines"
    __table_args__ = (
        Index("ix_stock_write_off_lines_act_position", "write_off_id", "position"),
        Index("ix_stock_write_off_lines_product_id", "product_id"),
        CheckConstraint("quantity > 0", name="ck_stock_write_off_lines_quantity"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    write_off_id: Mapped[int] = mapped_column(ForeignKey("stock_write_offs.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), nullable=True)
    product_name: Mapped[str] = mapped_column(String(255), nullable=False)
    sku: Mapped[str | None] = mapped_column(String(64), nullable=True)
    configuration: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    part_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
