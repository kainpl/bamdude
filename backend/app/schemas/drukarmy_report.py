"""What a dispatch note is reported to DrukArmy with. Apart from ``schemas/drukarmy``: an order's shapes use it."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from backend.app.models.stock_issue import WAYBILL_MAX

PhotoId = Annotated[int, Field(ge=1, le=2**31 - 1)]


class SaveParcelSticker(BaseModel):
    waybill: str = Field(pattern=r"^[0-9]{14}$")


class ParcelDocumentOut(BaseModel):
    id: int
    kind: str
    place: int | None
    version: int
    created_at: datetime
    current: bool


class DrukArmyReportIn(BaseModel):
    """What a dispatch note tells DrukArmy beside its quantity and its waybill."""

    #: Nova Post, or any other way.
    method: Literal["np", "datn"]
    #: For the curator. Theirs may have 2000 letters; the rest is for a waybill that goes in words.
    comment: str | None = Field(default=None, max_length=1900)
    photos: list[PhotoId] = Field(min_length=1, max_length=10)


class DrukArmyNoteReport(DrukArmyReportIn):
    """A report for a note that has none."""

    issue_id: int = Field(ge=1, le=2**31 - 1)


class DrukArmyReportChange(DrukArmyReportIn):
    """A report that did not go, as it is to go now."""

    #: The note's; left out – it stays as it is.
    waybill: str | None = Field(default=None, max_length=WAYBILL_MAX)


class DrukArmyReportAnswer(BaseModel):
    """«Is the report made on the site this one?»"""

    site_report: int = Field(ge=1, le=2**63 - 1)
    same: bool


class DrukArmyNoteOfSite(BaseModel):
    """«The parcel reported on the site is this dispatch note.»"""

    issue_id: int = Field(ge=1, le=2**31 - 1)


class DrukArmyReportRef(BaseModel):
    report_id: int
