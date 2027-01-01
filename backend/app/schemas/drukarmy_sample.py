"""A test print for DrukArmy's curator, as the order's page sends it."""

from typing import Literal

from pydantic import BaseModel, Field

from backend.app.schemas.drukarmy_report import PhotoId
from backend.app.schemas.project import PlanRowOut

#: As much as DrukArmy takes.
COMMENT_MAX = 2000


class DrukArmySampleIn(BaseModel):
    """What goes to the curator. Of a sample that is on its way the files that are there already may be named
    too: they stay."""

    #: Photos, and a video among them.
    photos: list[PhotoId] = Field(max_length=100)
    #: How long one kit prints.
    minutes: int | None = Field(default=None, ge=1, le=100_000)
    #: It takes the place of what is written there; nothing – empties it.
    comment: str = Field(default="", max_length=COMMENT_MAX)


class DrukArmySampleRef(BaseModel):
    sample_id: int


class DrukArmySampleWindow(BaseModel):
    """What the window of a test print opens with."""

    #: Why what is written on the site was not read just now: it will be replaced.
    not_read: Literal["held", "no_answer", "disconnected"] | None
    comment: str
    minutes: int | None
    passed: bool
    at_least: int
    #: The model the order was last printed on.
    printer: str | None


class DrukArmySampleKit(BaseModel):
    """One kit of what the take is of, as the order's plan would print it."""

    #: The take's line; None – it is gone.
    line_id: int | None
    #: The order's other lines of the same product.
    others: list[int]
    #: Nothing when a part of it has no sliced plate.
    rows: list[PlanRowOut]
    #: How long the kit prints, where its plates say.
    minutes: int | None
    #: Something of the line is queued or printing already.
    busy: bool
