"""Request bodies of the downtime API («Extended maintenance»)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns

#: The fixed cause categories (spec §6.4); the journal groups and the picker sorts by them.
CauseCategory = Literal[
    "hotend", "extruder", "motion", "bed", "ams", "electrics", "firmware", "operator", "planned", "other"
]


class DowntimeRecordCreate(BaseModel):
    """A person's record: open (no end) or backdated (closed at creation)."""

    printer_id: int
    started_at: datetime
    ended_at: datetime | None = None
    cause_id: int | None = None
    description: str | None = Field(default=None, max_length=4000)
    # The printer's own maintenance reminder the record is opened from (its HMS code): the first event.
    reminder_code: str | None = Field(default=None, max_length=32)


class DowntimeRecordUpdate(IgnoresNullForRequiredColumns):
    """What a person changes in a record; a null start is "unchanged", a null cause clears it."""

    __orm_table__ = "downtime_records"

    started_at: datetime | None = None
    ended_at: datetime | None = None
    cause_id: int | None = None
    description: str | None = Field(default=None, max_length=4000)


class DowntimeClose(BaseModel):
    ended_at: datetime | None = None


class DowntimeNotDowntime(BaseModel):
    value: bool = True
    exclude_hms: bool = False


class DowntimeBulkCause(BaseModel):
    record_ids: list[int] = Field(min_length=1, max_length=500)
    cause_id: int
    description: str | None = Field(default=None, max_length=4000)


class DowntimeTasks(BaseModel):
    item_ids: list[int] = Field(min_length=1, max_length=200)


class DowntimePhotoUpdate(IgnoresNullForRequiredColumns):
    """A photo's caption; null or empty clears it."""

    __orm_table__ = "downtime_photos"

    caption: str | None = Field(default=None, max_length=500)


class DowntimeWaitUpdate(IgnoresNullForRequiredColumns):
    """A person's marks on a wait: a null «not counted» is "unchanged", a null or empty note clears it."""

    __orm_table__ = "downtime_waits"

    not_counted: bool | None = None
    note: str | None = Field(default=None, max_length=2000)


#: The printer models a cause may be offered for (``services.downtime_causes``): ``*`` or model names.
CauseModels = list[str]


def _known_models(models: list[str] | None) -> list[str] | None:
    from backend.app.services.downtime_causes import KNOWN_MODELS

    if models is None:
        return None
    unknown = [model for model in models if model not in KNOWN_MODELS]
    if unknown:
        raise ValueError(f"Unknown printer model: {', '.join(unknown)}")
    return models


class DowntimeCauseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    category: CauseCategory
    planned: bool = False
    sort_order: int = 0
    printer_models: CauseModels = Field(default_factory=lambda: ["*"], min_length=1, max_length=40)
    swap_mode_only: bool = False

    _models = field_validator("printer_models")(_known_models)


class DowntimeCauseUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "downtime_causes"

    name: str | None = Field(default=None, min_length=1, max_length=120)
    category: CauseCategory | None = None
    planned: bool | None = None
    sort_order: int | None = None
    is_archived: bool | None = None
    printer_models: CauseModels | None = Field(default=None, min_length=1, max_length=40)
    swap_mode_only: bool | None = None

    _models = field_validator("printer_models")(_known_models)


class DowntimeHmsExclusionCreate(BaseModel):
    pattern: str = Field(min_length=1, max_length=64)
    note: str | None = Field(default=None, max_length=255)
