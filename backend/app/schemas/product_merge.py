"""Two products become one (spec workshop-product-merge): what a person answers, and what they are shown."""

from __future__ import annotations

from pydantic import BaseModel, Field


class MergeTo(BaseModel):
    """What something becomes: one the other product has, or – ``to`` left out – a new one called ``name``."""

    to: int | None = None
    name: str | None = Field(default=None, max_length=128)


class MergeAnswers(BaseModel):
    """The answers of a person. What is left out was not answered: BamDude's own suggestion stands.

    The numbers are of the products as they are; *the second* is the one that goes.
    """

    groups: dict[int, MergeTo] = {}  # the second's group → a group of the first
    options: dict[int, MergeTo] = {}  # the second's option → an option of that group
    standing: dict[int, MergeTo] = {}  # a group only the first has → which of its options all of the second is
    first_as: dict[int, MergeTo] = {}  # a group of the second that becomes new → which option all of the first is
    parts: dict[int, int | None] = {}  # the second's part → the first's; None – a new one
    first_only: dict[int, bool] = {}  # a part only the first has → does it enter the new options
