"""Request bodies of the spare-parts catalog («Extended maintenance»)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns

#: One characteristic's value; short enough that an item's identity fits its column.
Value = Annotated[str, StringConstraints(max_length=60)]
#: What a group is, and what its life is counted in (m318).
GroupKind = Literal["part", "accessory", "ams"]
WearBasis = Literal["hours", "prints", "grams"]


class SparePartCharacteristicIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    numeric: bool = False


class SparePartGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    unit: str = Field(default="pcs", max_length=16)
    installable: bool = False
    characteristics: list[SparePartCharacteristicIn] = Field(default_factory=list, max_length=10)
    #: An accessory is installable, one unit per instance.
    kind: GroupKind = "part"
    #: What the life of its parts is counted in; none = no life.
    wear_basis: WearBasis | None = None


class SparePartGroupUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "spare_part_groups"

    name: str | None = Field(default=None, min_length=1, max_length=120)
    unit: str | None = Field(default=None, max_length=16)
    installable: bool | None = None
    is_archived: bool | None = None
    kind: GroupKind | None = None
    #: Null takes the basis away (the group then has no life); refused 409 ``wear_basis_in_use``
    #: while its parts have valuations or counted use.
    wear_basis: WearBasis | None = None


class SparePartCharacteristicUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "spare_part_characteristics"

    name: str | None = Field(default=None, min_length=1, max_length=80)
    numeric: bool | None = None
    position: int | None = Field(default=None, ge=0, le=1000)


class SparePartItemCreate(BaseModel):
    """Find-or-create: the item these values name, made if the catalog has none."""

    group_id: int
    manufacturer: str = Field(default="", max_length=80)
    #: Characteristic id → value; an empty value is no value.
    values: dict[int, Value] = Field(default_factory=dict, max_length=10)
    models: list[str] | None = Field(default=None, max_length=50)


class SparePartItemUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "spare_part_items"

    manufacturer: str | None = Field(default=None, max_length=80)
    #: The values named here are replaced (an empty one removes it); the others stay.
    values: dict[int, Value] | None = Field(default=None, max_length=10)
    #: The models it fits; an empty list makes it universal.
    models: list[str] | None = Field(default=None, max_length=50)
    part_number: str | None = Field(default=None, max_length=120)
    purchase_url: str | None = Field(default=None, max_length=1000)
    shelf_location: str | None = Field(default=None, max_length=64)
    min_quantity: float | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=4000)
    is_archived: bool | None = None
    #: One unit's life in the group's basis; null = none (the learned one, when there is one).
    life_units: float | None = Field(default=None, gt=0, le=10_000_000)
    #: Depreciated on its own; else its price goes to what it is first installed on.
    depreciate_separately: bool | None = None
