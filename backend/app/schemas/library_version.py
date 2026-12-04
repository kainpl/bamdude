"""The new-version API of a library file (spec library-file-new-version r3, §1–§2)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class NameCheckRequest(BaseModel):
    folder_id: int | None = None
    names: list[str] = Field(default_factory=list, max_length=500)


class NameMatch(BaseModel):
    id: int
    filename: str
    #: The row as it was read here; a version stage and its commit are refused if the row changed since.
    identity: str


class NameCheckResponse(BaseModel):
    #: Asked name → the rows of the target folder under that name the caller sees and may change.
    matches: dict[str, list[NameMatch]]


class PlateSummary(BaseModel):
    filaments: list[dict] = Field(default_factory=list)
    grams: float | None = None
    time_seconds: int | None = None
    model: str | None = None
    nozzle: str | None = None
    sliced: bool = False


class PartRow(BaseModel):
    key: str
    name: str
    old: int = 0
    new: int = 0
    kind: Literal["same", "count_changed", "added", "vanished"]


class RenameOffer(BaseModel):
    """«Зникла ↔ нова з тією самою кількістю — та сама деталь?» (§2)."""

    old_key: str
    new_key: str
    old_name: str
    new_name: str
    count: int


class PlateComparison(BaseModel):
    old: int | None = None
    new: int | None = None
    kind: Literal["paired", "ambiguous", "vanished", "added"]
    #: For an ambiguous old plate: the new plates that fit it equally well.
    candidates: list[int] = Field(default_factory=list)
    parts: list[PartRow] = Field(default_factory=list)
    renames: list[RenameOffer] = Field(default_factory=list)
    old_summary: PlateSummary | None = None
    new_summary: PlateSummary | None = None


class VersionComparison(BaseModel):
    stage_id: str
    identity: str
    same_bytes: bool
    #: A visible row that already holds these bytes: the version is refused, Option II offered with that row.
    duplicate_of: int | None = None
    plates: list[PlateComparison]
    renames: list[RenameOffer]


class VersionCommit(BaseModel):
    stage_id: str
    identity: str
    #: The operator's answers: old plate → new plate, or ``None`` for "this plate is gone". Unanswered plates
    #: pair automatically where unambiguous.
    plate_pairs: dict[int, int | None] = Field(default_factory=dict)
    #: ``[old name_key, new name_key]`` offers the operator accepted: the new name becomes the old part's alias.
    accepted_renames: list[tuple[str, str]] = Field(default_factory=list)


class PreviousVersion(BaseModel):
    file_hash: str
    origin: str
    created_at: datetime | None = None
    #: Whether its bytes are kept (a share file rewritten outside BamDude leaves only its description).
    has_bytes: bool


class VersionState(BaseModel):
    previous: PreviousVersion | None = None
    #: Filled by the version-lag marks (a later stage of the feature).
    lag: dict | None = None


class VersionWritten(BaseModel):
    id: int
    filename: str
    file_hash: str | None = None
    file_size: int | None = None
    outcome: Literal["written", "same_bytes"]
