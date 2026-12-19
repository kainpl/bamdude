"""A printer's depreciation: its valuations, what applies now, and the forms that write them."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

_NOTE = 500
_MONEY = 1_000_000_000
_HOURS = 10_000_000


class CommissionRequest(BaseModel):
    """Commissioning: the price new and the life of a new one; the hours already worked (empty =
    the printer's hours now) and the sum actually paid (empty = the residual in proportion)."""

    new_price: float = Field(gt=0, le=_MONEY)
    full_life_hours: float = Field(gt=0, le=_HOURS)
    worked_hours: float | None = Field(default=None, ge=0, le=_HOURS)
    paid_price: float | None = Field(default=None, ge=0, le=_MONEY)
    note: str | None = Field(default=None, max_length=_NOTE)


class RevaluationRequest(BaseModel):
    """A new valuation from now on: the residual value and the hours of life left."""

    residual_value: float = Field(ge=0, le=_MONEY)
    remaining_hours: float = Field(ge=0, le=_HOURS)
    note: str | None = Field(default=None, max_length=_NOTE)


class ValuationResponse(BaseModel):
    id: int
    #: An addition or a removal is a part's price (or a retired part's remainder) a stock act put
    #: on the printer's value or took off it again (m318).
    kind: Literal["commission", "revaluation", "addition", "removal"]
    recorded_at: datetime
    hours_at: float
    new_price: float | None
    full_life_hours: float | None
    paid_price: float | None
    residual_value: float
    remaining_hours: float
    #: An addition's or a removal's money.
    amount: float | None = None
    note: str | None
    created_by_name: str | None
    #: Only the latest commission or revaluation can be deleted.
    deletable: bool


class StandingResponse(BaseModel):
    """The latest valuation read at the printer's counter now."""

    valuation_id: int
    rate: float
    residual_now: float
    remaining_hours_now: float
    hours_since: float
    fully_depreciated: bool


class DepreciationResponse(BaseModel):
    #: The rate without depreciation (``wear_cost_per_hour``): before commissioning and once spent.
    flat_rate: float | None
    #: The printer's hours as the printer page shows them (counter + offset).
    printer_hours: float
    #: The hours BamDude counted itself: the commissioning's floor for the hours already worked.
    runtime_hours: float
    standing: StandingResponse | None
    #: Newest first.
    valuations: list[ValuationResponse]
