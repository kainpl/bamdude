"""Wire shapes of the batch write-off, the multi-line manual issue and the write-off acts
(spec workshop-write-offs-and-manual-issue, items 15–18, 23)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.models.stock_issue import WAYBILL_MAX
from backend.app.schemas.archive import PaginationMeta
from backend.app.schemas.listing import DispatchNoteLine, DispatchNoteSupplier, StockIssueSummaryLine
from backend.app.schemas.project import MAX_QTY, LineConfigurationOut, RecipientIn

#: The most rows one request may carry (``services/stock_batches.MAX_LINES``).
MAX_LINES = 500


class BatchLineIn(BaseModel):
    """One row — a stock position or a part — and what the dialog saw (item 13)."""

    item_id: int | None = None
    part_id: int | None = None
    qty: int = Field(ge=1, le=MAX_QTY)
    #: Free units the dialog showed; for ``from_reserve`` — the position's reserve without an order.
    expected: int = Field(ge=0, le=MAX_QTY)
    from_reserve: bool = False


class WriteOffIn(BaseModel):
    """``POST /stock/write-offs`` — the reason, one for the act, and its rows."""

    note: str = Field(max_length=500)
    lines: list[BatchLineIn] = Field(max_length=MAX_LINES)


class WriteOffCreatedOut(BaseModel):
    id: int
    #: ``WO-0007``.
    code: str
    units: int


class ManualIssueIn(BaseModel):
    """``POST /stock-issues`` — one issue of several rows, to a customer (item 18)."""

    customer_id: int | None = None
    recipient: RecipientIn | None = None
    waybill: str | None = Field(default=None, max_length=WAYBILL_MAX)
    note: str | None = Field(default=None, max_length=500)
    lines: list[BatchLineIn] = Field(max_length=MAX_LINES)


class ManualIssueOut(BaseModel):
    issue_id: int
    #: ``DN-0042``.
    issue_code: str
    units: int


class WriteOffRow(BaseModel):
    """One act in a list — from its snapshot."""

    id: int
    code: str
    created_at: datetime
    note: str
    units: int = 0
    lines_count: int = 0
    summary: list[StockIssueSummaryLine] = []
    created_by_name: str | None = None
    #: An order's write-off (item 14); the code and name stay after the order is deleted.
    project_id: int | None = None
    order_code: str | None = None
    order_name: str | None = None
    #: The order's external ID as the act recorded it (m285).
    order_external_id: str | None = None


class WriteOffPage(BaseModel):
    items: list[WriteOffRow]
    meta: PaginationMeta


class WriteOffOut(WriteOffRow):
    """The act — drawn only from its snapshot."""

    supplier: DispatchNoteSupplier
    lines: list[DispatchNoteLine]


class PickableRow(BaseModel):
    """A position or a counted part the dialogs may pick (item 23)."""

    kind: Literal["item", "part"]
    id: int
    #: ``SK-0012`` for a position; the part's name for a part.
    label: str
    configuration: LineConfigurationOut | None = None
    #: A position's SKU by its configuration; a part's is the product's own (spec
    #: workshop-variant-skus, rule 12).
    sku: str | None = None
    free: int
    #: A position's reserve held without an order — offered «from reserve» in the issue dialog.
    manual_reserved: int = 0


class PickableProduct(BaseModel):
    product_id: int
    product_name: str
    sku: str | None = None
    rows: list[PickableRow]


class PickablePage(BaseModel):
    items: list[PickableProduct]
    meta: PaginationMeta
