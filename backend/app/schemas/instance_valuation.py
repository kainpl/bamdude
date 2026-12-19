"""An accessory's or a part's valuation (spec equipment-wear §4): the forms that write it and what
applies now -- the printer's depreciation forms, in the instance's own basis (hours, prints or
grams)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

_NOTE = 500
_MONEY = 1_000_000_000
_UNITS = 100_000_000


class InstanceCommissionRequest(BaseModel):
    """Commissioning: the price new and the life of a new one, in the instance's basis; what it has
    already worked (empty = its counter now) and the sum paid (empty = the residual in proportion).
    ``discard_pending``: its price waiting on a carrier is let go in the same transaction."""

    new_price: float = Field(gt=0, le=_MONEY)
    full_life: float = Field(gt=0, le=_UNITS)
    worked: float | None = Field(default=None, ge=0, le=_UNITS)
    paid_price: float | None = Field(default=None, ge=0, le=_MONEY)
    note: str | None = Field(default=None, max_length=_NOTE)
    discard_pending: bool = False


class InstanceRevaluationRequest(BaseModel):
    """A new valuation from now on: the residual value and the life left, in the instance's basis."""

    residual_value: float = Field(ge=0, le=_MONEY)
    remaining_life: float = Field(ge=0, le=_UNITS)
    note: str | None = Field(default=None, max_length=_NOTE)


class InstanceValuationRow(BaseModel):
    id: int
    kind: Literal["commission", "revaluation", "addition", "removal"]
    recorded_at: datetime
    #: The instance's counter at the record, in ``basis``.
    anchor: float
    new_price: float | None
    full_life: float | None
    worked: float | None
    paid_price: float | None
    residual_value: float
    remaining_life: float
    amount: float | None = None
    note: str | None
    created_by_name: str | None
    #: Only the latest commission or revaluation can be deleted.
    deletable: bool


class InstanceStanding(BaseModel):
    """The latest valuation read at the instance's counter now."""

    valuation_id: int
    rate: float
    residual_now: float
    remaining_now: float
    used_since: float
    fully_depreciated: bool


class InstanceValuationResponse(BaseModel):
    instance_id: int
    code: str
    #: The group's basis; None when the group counts no life (it cannot be valued).
    basis: Literal["hours", "prints", "grams"] | None
    #: The instance's counter now, in ``basis``.
    usage: float
    #: Its price went to what it was installed on: it never gets a valuation of its own.
    price_to_carrier: bool
    #: Its own price waiting on a carrier (commissioning it takes ``discard_pending``).
    pending_amount: float | None
    standing: InstanceStanding | None
    #: Newest first.
    valuations: list[InstanceValuationRow]
