"""Request bodies of the spare-parts stock («Extended maintenance», stage Б)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns

_NOTE = 4000
_LINES = 200
_INSTANCES = 500


class ReceiptLineIn(BaseModel):
    item_id: int
    quantity: float = Field(gt=0, le=1_000_000)
    unit_price: float = Field(ge=0, le=1_000_000_000)
    #: An accessory's serials, one per unit (m318).
    serials: list[str] = Field(default_factory=list, max_length=_INSTANCES)


class ReceiptIn(BaseModel):
    """One receipt act; each line a batch at its unit price."""

    occurred_at: datetime | None = None
    supplier: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=_NOTE)
    lines: list[ReceiptLineIn] = Field(min_length=1, max_length=_LINES)


class OutLineIn(BaseModel):
    """A consumable by ``quantity`` (oldest batch first), an installable item by its instances."""

    item_id: int
    quantity: float | None = Field(default=None, gt=0, le=1_000_000)
    instance_ids: list[int] = Field(default_factory=list, max_length=_INSTANCES)


class WriteOffIn(BaseModel):
    kind: Literal["repair", "issue", "loss"]
    note: str | None = Field(default=None, max_length=_NOTE)
    recipient: str | None = Field(default=None, max_length=200)
    printer_id: int | None = None
    downtime_record_id: int | None = None
    lines: list[OutLineIn] = Field(min_length=1, max_length=_LINES)


class CountLineIn(BaseModel):
    """One item at an inventory; ``expected`` is what the dialog showed."""

    item_id: int
    expected: float | None = Field(default=None, ge=0)
    counted: float | None = Field(default=None, ge=0, le=1_000_000)
    missing_instance_ids: list[int] = Field(default_factory=list, max_length=_INSTANCES)
    surplus: float = Field(default=0, ge=0, le=10_000)
    unit_price: float | None = Field(default=None, ge=0, le=1_000_000_000)


class InventoryIn(BaseModel):
    note: str | None = Field(default=None, max_length=_NOTE)
    lines: list[CountLineIn] = Field(min_length=1, max_length=_INSTANCES)


class ReverseIn(BaseModel):
    note: str | None = Field(default=None, max_length=_NOTE)


class DestinationIn(BaseModel):
    """Where a removed part goes: back to stock as used, onto another printer, or retired."""

    kind: Literal["stock", "printer", "retired"]
    printer_id: int | None = None
    place: str | None = Field(default=None, max_length=120)
    reason: str | None = Field(default=None, max_length=500)
    shelf_location: str | None = Field(default=None, max_length=64)
    #: Retired: its remainder written off as a loss, reaching no print (m318).
    as_loss: bool = False


class ReplaceIn(BaseModel):
    installation_id: int
    destination: DestinationIn


class InstallIn(BaseModel):
    """A part onto a printer or into an accessory (``carrier_instance_id``): a new one oldest
    first (no ``instance_id``), a new accessory with a serial or a used part by id."""

    printer_id: int | None = None
    carrier_instance_id: int | None = None
    item_id: int
    instance_id: int | None = None
    place: str | None = Field(default=None, max_length=120)
    downtime_record_id: int | None = None
    replace: ReplaceIn | None = None
    #: An AMS's unit on the printer (m318).
    ams_unit: int | None = Field(default=None, ge=0, le=255)
    #: ``extruder:<n>`` or ``rack:<n>`` (m318).
    nozzle: str | None = Field(default=None, max_length=16)


class RemoveIn(BaseModel):
    destination: DestinationIn
    downtime_record_id: int | None = None


class BeforeTrackingIn(BaseModel):
    """A part that was on the printer before BamDude tracked it."""

    printer_id: int
    item_id: int
    #: None: today, at the server's now.
    installed_at: datetime | None = None
    hours_at_install: float | None = Field(default=None, ge=0)
    prior_hours: float = Field(default=0, ge=0, le=1_000_000)
    place: str | None = Field(default=None, max_length=120)
    label: str | None = Field(default=None, max_length=64)
    #: An accessory's serial (m318).
    serial: str | None = Field(default=None, max_length=64)


class SparePartInstanceUpdate(IgnoresNullForRequiredColumns):
    """The farm's own mark on a part, and an accessory's serial; null or empty clears either."""

    __orm_table__ = "spare_part_instances"

    label: str | None = Field(default=None, max_length=64)
    serial: str | None = Field(default=None, max_length=64)
