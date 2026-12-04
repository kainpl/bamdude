"""Free stock of a product's printed parts — a LEDGER, never a counter.

One row per movement (``+`` in, ``−`` out); the balance of a part is
``SUM(delta)`` over its rows. The spec (pass 8, Decision 1) chose this shape
over a ``stock`` column because a ledger is auditable and reversible and a
counter is neither: every accounting bug this project has had was a counter
that drifted, and the only way to find out what it should have been was to
replay the events it had already thrown away.

⚠️ **``services/part_stock.py`` is the only writer of this table.** Every
reason a movement can carry, the refusal of a negative balance and the clamp
that keeps a stale dialog from over-reserving live there, in one place — a
second writer would have to re-decide all three, and would get one of them
wrong. Read through :func:`~backend.app.services.part_stock.balances` too;
that reader is the one that knows which parts count.

``Product.parts[].stock_balance`` is NOT a column here or on ``ProductPart``:
it is a sum, and a sum kept in a column is the counter this table exists to
replace. The API computes it on read.

The FK cascades fire on PostgreSQL only — this codebase never sets
``PRAGMA foreign_keys = ON`` — so a SQLite path that deletes a part, an order
line or an archive must clean up after itself exactly as the other pass-1
tables require. For the part itself that cleanup lives in the writer
(``part_stock.delete_for_part`` / ``repoint``), because the writer is where
the rules about this table are kept.
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow

#: Why a movement happened. The set is closed: a reason outside it is a caller
#: bug, and :func:`~backend.app.services.part_stock.move` raises rather than
#: writing a row nothing downstream can read.
REASON_SURPLUS_BANKED = "surplus_banked"
REASON_UNFILED_PRINT = "unfiled_print"
REASON_RESERVED_FOR_ORDER = "reserved_for_order"
REASON_RESERVED_PARTS_FOR_ORDER = "reserved_parts_for_order"
REASON_RESERVATION_RELEASED = "reservation_released"
REASON_MANUAL = "manual"
REASON_ASSEMBLED = "assembled"


class ProductPartStockMovement(Base):
    __tablename__ = "product_part_stock_movements"
    # Three reads, three indexes. ``(product_part_id, created_at)`` is the
    # product page and every balance — it covers a lookup by ``product_part_id``
    # alone as its own prefix, so that column needs no index of its own.
    # ``archive_id`` is Decision 3's idempotency check, which runs on EVERY
    # order-less print completion; ``project_line_id`` is Decision 2's "how much
    # of this line's surplus is already banked" and Decision 4's release. Both
    # of those would otherwise scan a ledger that only ever grows.
    __table_args__ = (
        Index("ix_product_part_stock_movements_part_created", "product_part_id", "created_at"),
        Index("ix_product_part_stock_movements_archive_id", "archive_id"),
        Index("ix_product_part_stock_movements_project_line_id", "project_line_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_part_id: Mapped[int] = mapped_column(ForeignKey("product_parts.id", ondelete="CASCADE"))
    #: Signed: ``+`` banks or releases into stock, ``−`` takes out of it.
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    #: The order line a reservation belongs to (Decision 4) — also what
    #: "already banked for this line" is counted by (Decision 2).
    project_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("project_lines.id", ondelete="SET NULL"), nullable=True
    )
    #: The print this came from (Decision 3). Also the idempotency key for the
    #: order-less completion path: a second event for the same archive writes
    #: nothing because the ledger already names it.
    archive_id: Mapped[int | None] = mapped_column(ForeignKey("print_archives.id", ondelete="SET NULL"), nullable=True)
    #: The finished-goods position assembled parts went into (spec workshop-finished-goods, rule 5).
    stock_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_items.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The issue an ``issued_for_order`` movement belongs to (spec workshop-order-issue, rule 2).
    stock_issue_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_issues.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The act a write-off belongs to (spec workshop-write-offs-and-manual-issue).
    write_off_id: Mapped[int | None] = mapped_column(
        ForeignKey("stock_write_offs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: NULL for the completion handler, which writes with no user (Decision 7).
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Python UTC, like the finished-goods ledger (spec workshop-finished-goods, rule 13): the
    # server default is local time on a PostgreSQL whose zone is not UTC, and the one
    # stock journal merges both ledgers by this column.
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now())
