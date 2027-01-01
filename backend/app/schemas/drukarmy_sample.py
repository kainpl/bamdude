"""A test print for DrukArmy's curator, as the order's page sends it."""

from pydantic import BaseModel, Field

from backend.app.schemas.drukarmy_report import PhotoId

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
