"""Shipping dimensions in mm, gross weight per place in grams. No float totals."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Dimension = Annotated[int, Field(strict=True, ge=1, le=10000)]


class Dimensions(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    length_mm: Dimension
    width_mm: Dimension
    height_mm: Dimension
    tare_g: int = Field(0, ge=0, le=100000, strict=True)


class CarrierSize(Dimensions):
    preset: Literal["np"] = "np"
    kg: int


class BoxSize(Dimensions):
    name: str = Field(min_length=1, max_length=80)


class BoxGroup(BoxSize):
    count: int = Field(ge=1, le=1000, strict=True)
    gross_g: int = Field(ge=1, le=10000000, strict=True)
    units: int | None = Field(None, ge=1, le=10000000, strict=True)
    remember: bool = Field(False, strict=True)

    @model_validator(mode="after")
    def check_weight(self):
        if self.gross_g <= self.tare_g:
            raise ValueError("Gross weight must exceed the empty box weight.")
        return self


class Packing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    groups: list[BoxGroup] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_places(self):
        if sum(g.count for g in self.groups) > 1000:
            raise ValueError("Too many places.")
        if len({g.units is None for g in self.groups}) != 1:
            raise ValueError("Enter units for every box group or none.")
        return self

    def matches(self, units: int) -> bool:
        return self.groups[0].units is None or sum(g.count * (g.units or 0) for g in self.groups) == units


# The dimensions printed for the waybill, with the carrier's folding heights.
# shop.novaposhta.ua product IDs 682, 540, 100, 184, 97 and 99.
STANDARD = [
    CarrierSize(kg=kg, length_mm=length, width_mm=width, height_mm=height)
    for kg, length, width, heights in [
        (1, 240, 170, [90]),
        (2, 340, 240, [90]),
        (5, 400, 240, [200, 130, 80]),
        (10, 400, 340, [285, 200, 140, 85]),
        (20, 470, 400, [420, 310, 210, 100]),
        (30, 700, 400, [420, 280, 140]),
    ]
    for height in heights
]
