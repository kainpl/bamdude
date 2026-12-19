"""The spare-parts catalog of «Extended maintenance» (spec maintenance-downtime-and-spare-parts).

A group (nozzles, belts, hotends) names its characteristics; an item is the group, its
manufacturer and its values, and that triple is its identity (``identity_key``, computed in one
place: ``services/spare_parts_catalog.identity_key``). Written only by that service; a group or
an item in use is archived, never deleted.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base
from backend.app.models.finished_stock import utcnow


class SparePartGroup(Base):
    __tablename__ = "spare_part_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: The name folded for uniqueness — two groups never differ by case or spaces alone.
    name_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    #: What a quantity counts: ``pcs``, ``m``, ``g``.
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="pcs", server_default="pcs")
    #: A part that is installed in a printer and wears (a hotend), not only consumed (a screw).
    installable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    # m318 (spec equipment-wear-depreciation). ``part`` / ``accessory`` / ``ams`` -- an accessory
    # (an AMS is one that feeds filament) is one unit per instance, installable, and may carry parts; ``wear_basis`` -- what its life is
    # counted in (``hours`` / ``prints`` / ``grams``), NULL = no life.
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="part", server_default="part")
    wear_basis: Mapped[str | None] = mapped_column(String(8), nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class SparePartCharacteristic(Base):
    __tablename__ = "spare_part_characteristics"
    __table_args__ = (UniqueConstraint("group_id", "name_key", name="uq_spare_part_characteristics_group_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("spare_part_groups.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    name_key: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Values compare as numbers (``0.40`` is ``0.4``).
    numeric: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class SparePartItem(Base):
    __tablename__ = "spare_part_items"
    __table_args__ = (UniqueConstraint("group_id", "identity_key", name="uq_spare_part_items_group_identity"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("spare_part_groups.id"), nullable=False, index=True)
    manufacturer: Mapped[str] = mapped_column(String(120), nullable=False, default="", server_default="")
    identity_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    part_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    purchase_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    shelf_location: Mapped[str | None] = mapped_column(String(64), nullable=True)
    min_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    # The stock (stage Б), recomputed from its rows by ``services/spare_parts_stock.py`` only:
    #: a consumable's remaining, or the item's NEW instances in stock.
    stock_new: Mapped[float] = mapped_column(Float, nullable=False, default=0, server_default="0")
    #: used instances in stock.
    stock_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    #: below its minimum and announced — the next ``spare_parts_low`` waits for it to come back.
    low_notified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    # m318. The person's life of one unit, in the group's basis; whether a unit is depreciated on
    # its own (else its price goes to what it is first installed on).
    life_units: Mapped[float | None] = mapped_column(Float, nullable=True)
    depreciate_separately: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("FALSE")
    )


class SparePartItemValue(Base):
    __tablename__ = "spare_part_item_values"

    item_id: Mapped[int] = mapped_column(ForeignKey("spare_part_items.id", ondelete="CASCADE"), primary_key=True)
    characteristic_id: Mapped[int] = mapped_column(
        ForeignKey("spare_part_characteristics.id", ondelete="CASCADE"), primary_key=True
    )
    value: Mapped[str] = mapped_column(String(120), nullable=False)


class SparePartItemModel(Base):
    """A printer model the item fits; none — it fits any."""

    __tablename__ = "spare_part_item_models"

    item_id: Mapped[int] = mapped_column(ForeignKey("spare_part_items.id", ondelete="CASCADE"), primary_key=True)
    printer_model: Mapped[str] = mapped_column(String(64), primary_key=True)
