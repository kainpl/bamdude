"""The spare-parts stock of «Extended maintenance» (spec maintenance-downtime-and-spare-parts, stage Б).

Parts come in as priced batches; an installable part (a hotend) is one instance per unit, with
its own code and hours. Every change of the stock is an act with lines — received, installed,
returned, retired, written off, counted, reversed. An act is never edited or deleted: a mistake
is a reversal act. A line's ``amount`` is the signed change of the stock's value, so an
instance's price leaves the stock once, when it is installed new; a used one carries no value.

Written only by ``services/spare_parts_stock.py``; the item's counters (``stock_new``,
``stock_used``, ``low_notified`` on ``SparePartItem``) are recomputed there from these rows.
"""

from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow

#: What an act did. ``reversal`` mirrors another act's lines (``reverses_act_id``).
ACT_KINDS = (
    "receipt",
    "install",
    "return",
    "retire",
    "repair",
    "issue",
    "loss",
    "inventory",
    "before_tracking",
    "reversal",
)
#: Where an instance is: in stock new or used, on a printer, or gone.
INSTANCE_STATES = ("new", "installed", "used", "retired")
#: The removal reasons BamDude writes itself; shown in the reader's language. ``reversed`` — the
#: install act was reversed: the installation is closed with no hours, never deleted.
REMOVAL_CODES = ("replaced", "printer_deleted", "reversed")


class SparePartAct(Base):
    __tablename__ = "spare_part_acts"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    printer_id: Mapped[int | None] = mapped_column(
        ForeignKey("printers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The printer's name when the act was written — kept after the printer is deleted.
    printer_name: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    downtime_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("downtime_records.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: The act this one reverses; an act is reversed at most once.
    reverses_act_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_acts.id"), nullable=True, unique=True)
    supplier: Mapped[str | None] = mapped_column(String(200), nullable=True)
    recipient: Mapped[str | None] = mapped_column(String(200), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_name: Mapped[str | None] = mapped_column(String(150), nullable=True)


class SparePartBatch(Base):
    """What one receipt line brought in, at its price; FIFO takes the oldest (date, then id)."""

    __tablename__ = "spare_part_batches"
    __table_args__ = (Index("ix_spare_part_batches_fifo", "item_id", "received_at", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("spare_part_items.id"), nullable=False)
    act_id: Mapped[int] = mapped_column(ForeignKey("spare_part_acts.id"), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    quantity_received: Mapped[float] = mapped_column(Float, nullable=False)
    #: What is left of it; for an installable item, its NEW instances still in stock.
    quantity_remaining: Mapped[float] = mapped_column(Float, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)


class SparePartInstance(Base):
    """One unit of an installable item (``SI-0007``); no batch — installed before tracking."""

    __tablename__ = "spare_part_instances"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("spare_part_items.id"), nullable=False, index=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_batches.id"), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    #: The farm's own mark on the part (a sticker, a serial).
    label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    shelf_location: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Hours the part had before BamDude tracked it.
    prior_hours: Mapped[float] = mapped_column(Float, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class SparePartInstallation(Base):
    """An instance on a printer, from install to removal; at most one current per instance."""

    __tablename__ = "spare_part_installations"
    __table_args__ = (
        Index(
            "ix_spare_part_installations_one_current",
            "instance_id",
            unique=True,
            sqlite_where=text("removed_at IS NULL"),
            postgresql_where=text("removed_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instance_id: Mapped[int] = mapped_column(ForeignKey("spare_part_instances.id"), nullable=False)
    printer_id: Mapped[int | None] = mapped_column(
        ForeignKey("printers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    printer_name: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")
    #: Where on the printer (the farm's words: «left hotend», «AMS 2»).
    place: Mapped[str | None] = mapped_column(String(120), nullable=True)
    installed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    hours_at_install: Mapped[float | None] = mapped_column(Float, nullable=True)
    install_act_id: Mapped[int] = mapped_column(ForeignKey("spare_part_acts.id"), nullable=False)
    downtime_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("downtime_records.id", ondelete="SET NULL"), nullable=True
    )
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hours_at_removal: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: ``replaced`` / ``printer_deleted`` / ``reversed`` — BamDude's; a person's is ``removal_reason``.
    removal_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    removal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    removal_act_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_acts.id"), nullable=True)
    #: The installation this one took the place of — a reversal of this install puts it back.
    replaced_installation_id: Mapped[int | None] = mapped_column(
        ForeignKey("spare_part_installations.id"), nullable=True
    )


class SparePartActLine(Base):
    """What one act moved: a signed quantity of new or used stock and the signed value it moved."""

    __tablename__ = "spare_part_act_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    act_id: Mapped[int] = mapped_column(ForeignKey("spare_part_acts.id"), nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("spare_part_items.id"), nullable=False, index=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_batches.id"), nullable=True)
    instance_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_instances.id"), nullable=True)
    #: Which stock moved — ``new`` / ``used``; NULL for a line that only changed a state.
    condition: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: The signed change of the stock (0 for a state-only line).
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    #: The signed change of the stock's value; NULL when no value moved.
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
