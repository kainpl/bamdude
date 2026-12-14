"""Request shapes for order labels (G04 · N30, upstream #3655)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

#: As many labels as the spool label PDF takes in one request.
MAX_ORDER_LABELS = 500
#: As many as a label printer takes in one request (``LabelJobCreate``).
MAX_ORDER_DEVICE_LABELS = 100


class OrderLabelEntry(BaseModel):
    """One order to label, and what this bag holds – typed when printing, never stored."""

    project_id: int
    quantity: int | None = Field(None, ge=0, le=1_000_000)
    note: str | None = Field(None, max_length=200)


class OrderLabelRequest(BaseModel):
    """Order labels as a PDF: one label a page, or laid onto a sheet."""

    orders: list[OrderLabelEntry] = Field(..., min_length=1, max_length=MAX_ORDER_LABELS)
    #: An order design by id; omitted, the seeded order design.
    template_id: int | None = None
    #: Paper to lay the design out on.
    sheet_id: int | None = None
    #: The first free cell of a half-used sheet, 1-based, row by row.
    starting_position: int = Field(1, ge=1)
    #: Labels per order: each order's label is repeated, side by side.
    copies: int = Field(1, ge=1, le=20)
    #: Drop a colour swatch for a black-and-white printer.
    monochrome: bool = False


class OrderLabelPictureRequest(OrderLabelRequest):
    """The same labels saved as pictures."""

    dpi: Literal[203, 300, 600] = 300


class OrderLabelJobCreate(BaseModel):
    """Order labels queued for a label printer."""

    device_id: int
    orders: list[OrderLabelEntry] = Field(..., min_length=1, max_length=MAX_ORDER_DEVICE_LABELS)
    #: An order design by id; omitted, the order design that fits the printer's stock.
    template_id: int | None = None
    copies: int = Field(1, ge=1, le=20)


class OrderLabelJobPreview(BaseModel):
    """The picture a label printer would get for one order, without queueing it."""

    device_id: int
    order: OrderLabelEntry
    template_id: int | None = None


__all__ = [
    "MAX_ORDER_DEVICE_LABELS",
    "MAX_ORDER_LABELS",
    "OrderLabelEntry",
    "OrderLabelJobCreate",
    "OrderLabelJobPreview",
    "OrderLabelPictureRequest",
    "OrderLabelRequest",
]
