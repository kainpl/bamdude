from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.services import np_quote


class Create(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: UUID
    route: np_quote.Route
    recipient: UUID | None = None
    contact: UUID | None = None
    private_recipient: bool = False
    expected_uah: Decimal = Field(ge=0, le=10000000, decimal_places=2)
    description: str = Field(min_length=2, max_length=100)

    @model_validator(mode="after")
    def recipient_choice(self):
        if self.private_recipient:
            if self.recipient is not None or self.contact is not None:
                raise ValueError("Select either a private recipient or a saved contact.")
        elif self.recipient is None or self.contact is None:
            raise ValueError("Select the recipient and contact.")
        return self


class Attach(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: UUID
    number: str = Field(pattern=r"^[0-9]{14}$")


class Status(BaseModel):
    issue_id: int
    operation: str
    waybill: str | None
    places: int
    needs_check: bool
    refused: bool = False
    can_retry: bool = False
    release_only: bool = Field(False, exclude_if=lambda value: not value)
