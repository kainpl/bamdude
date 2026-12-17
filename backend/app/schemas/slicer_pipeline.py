"""Pydantic schemas for the Slicer Pipeline API (#1425, ported to BamDude).

A pipeline bundles printer / process / filament(s) / bed-type picks under a
reusable name plus a dispatch target (specific printer or printer-model class)
and a fanout strategy. The response/request shapes mirror upstream Bambuddy so
the frontend contract is unchanged.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.schemas.slicer import MAX_FILAMENT_SLOTS, BedType, PresetRef


class SlicerPipelineBase(BaseModel):
    """Fields editable on create + update."""

    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)

    printer_preset: PresetRef
    process_preset: PresetRef
    filament_presets: list[PresetRef] = Field(
        ...,
        min_length=1,
        description="One PresetRef per AMS slot. Order matches the source plate's filament-slot order.",
    )
    # The slice request's own list: a set is saved to be sliced with, so a
    # plate no slice would take is refused here rather than stored and then
    # silently skipped when the set is applied.
    bed_type: BedType | None = None
    # A side per filament, by position (G01·П1 §10): 0 BamDude decides, 1 left, 2 right -- the slice
    # request's own values. None: BamDude decides every filament.
    filament_map: list[Literal[0, 1, 2]] | None = None


def _checked_map(filament_map: list[int] | None, filaments: list | None) -> list[int] | None:
    """A map of zeros is no map (upstream); one of another length than ``filaments`` is refused."""
    if filament_map is not None and filaments is not None and len(filament_map) != len(filaments):
        from backend.app.services.slice_nozzle_plan import MAP_LENGTH_REFUSAL

        raise ValueError(MAP_LENGTH_REFUSAL)
    return filament_map if filament_map and any(filament_map) else None


class SlicerPipelineCreate(SlicerPipelineBase):
    """Payload for POST /slicer-pipelines."""

    # Capped here and on update, not on the base (upstream #3826): a run slices through
    # SliceRequest, which takes at most this many, while a stored row must still read back.
    filament_presets: list[PresetRef] = Field(
        ...,
        min_length=1,
        max_length=MAX_FILAMENT_SLOTS,
        description="One PresetRef per AMS slot. Order matches the source plate's filament-slot order.",
    )

    @model_validator(mode="after")
    def _filament_map_fits(self) -> "SlicerPipelineCreate":
        self.filament_map = _checked_map(self.filament_map, self.filament_presets)
        return self


class SlicerPipelineUpdate(IgnoresNullForRequiredColumns):
    """Payload for PUT /slicer-pipelines/{id}. All fields optional; only those
    present are written. Preset and filament list are replaced wholesale when
    set (we don't support partial filament-slot edits)."""

    __orm_table__ = "slicer_pipelines"

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    printer_preset: PresetRef | None = None
    process_preset: PresetRef | None = None
    filament_presets: list[PresetRef] | None = Field(default=None, min_length=1, max_length=MAX_FILAMENT_SLOTS)
    bed_type: BedType | None = None
    # Sent: written as sent (null or zeros clear it); not sent: left alone (``model_fields_set``).
    filament_map: list[Literal[0, 1, 2]] | None = None

    @model_validator(mode="after")
    def _filament_map_fits(self) -> "SlicerPipelineUpdate":
        if "filament_map" in self.model_fields_set:
            self.filament_map = _checked_map(self.filament_map, self.filament_presets)
        return self


class SlicerPipelineResponse(SlicerPipelineBase):
    """A single pipeline as returned by the API."""

    # A free string on the way OUT: a row saved before the check may name a
    # plate the list does not have, and one such row must not take the whole
    # listing down. The dialog says the plate was not applied.
    bed_type: str | None = None

    id: int
    created_by: int | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SlicerPipelineListResponse(BaseModel):
    """Wraps the list so the response stays additive when run/job counts get
    surfaced later (e.g. a ``meta`` field for last-run timestamps)."""

    pipelines: list[SlicerPipelineResponse] = []
