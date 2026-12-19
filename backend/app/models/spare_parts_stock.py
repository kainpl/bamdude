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

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, text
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
    __table_args__ = (
        # An accessory's serial names one live instance; a retired one frees it (a warranty
        # repair may bring the same unit back) -- m318.
        Index(
            "ux_spare_part_instances_serial",
            "serial",
            unique=True,
            sqlite_where=text("serial IS NOT NULL AND state <> 'retired'"),
            postgresql_where=text("serial IS NOT NULL AND state <> 'retired'"),
        ),
    )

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
    # m318 (spec equipment-wear-depreciation). The serial of an accessory, normalised
    # (``utils/accessory_serial.normalise_serial``); whether a printer's module report ever named
    # it -- only then do reports install and remove it.
    serial: Mapped[str | None] = mapped_column(String(64), nullable=True)
    serial_reported: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    #: Its price went to a carrier's value: it never gets a money valuation of its own.
    price_to_carrier: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    #: Usage it had when its group got a basis (or a commission said it had more), in ``usage_basis``.
    usage_seed: Mapped[float | None] = mapped_column(Float, nullable=True)
    usage_basis: Mapped[str | None] = mapped_column(String(8), nullable=True)
    #: The end-of-life level last announced: ``soon`` / ``due``; NULL = none.
    life_notice: Mapped[str | None] = mapped_column(String(8), nullable=True)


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
        Index("ix_spare_part_installations_carrier", "carrier_instance_id"),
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
    #: ``replaced`` / ``printer_deleted`` / ``reversed`` / ``reported_elsewhere`` / ``not_reported`` (a printer's
    #: module report) — BamDude's; a person's is ``removal_reason``.
    removal_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    removal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    removal_act_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_acts.id"), nullable=True)
    #: The installation this one took the place of — a reversal of this install puts it back.
    replaced_installation_id: Mapped[int | None] = mapped_column(
        ForeignKey("spare_part_installations.id"), nullable=True
    )
    # m318. A part installed in an accessory names it here instead of a printer: it moves with
    # the accessory, and its printer is wherever the accessory stands.
    carrier_instance_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_instances.id"), nullable=True)
    #: An AMS's unit number on its printer, normalised as the version cache files it (the A2L's Lite,
    #: physical unit 16, is stored as 6 -- ``utils.tray_ids.normalize_am_unit_id``).
    ams_unit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The nozzle a part is on: ``extruder:<n>`` or ``rack:<n>``; NULL = the whole printer.
    nozzle: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: This printer's module report named the instance while it stood here.
    reported_here: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))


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
    # m318. Where this line's money went, written once with the line: a new instance's price on
    # its first install, a retired instance's remainder. ``value_state``: ``added`` (to the
    # receiver's value), ``pending`` (waits on a carrier without life), ``loss`` (signed: a
    # reversal's negative line lowers it), ``removed`` (a reversal took it off the receiver).
    value_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_state: Mapped[str | None] = mapped_column(String(10), nullable=True)
    value_printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), nullable=True)
    value_instance_id: Mapped[int | None] = mapped_column(ForeignKey("spare_part_instances.id"), nullable=True)
    #: A retirement's usage counter, in the group's basis (the item's learned life reads it).
    usage_at: Mapped[float | None] = mapped_column(Float, nullable=True)
