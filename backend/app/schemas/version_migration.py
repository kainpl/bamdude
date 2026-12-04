"""Moving a library file's waiting work to a new version (spec library-file-new-version r3, §3–§4)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["keep", "move", "to_auto", "cancel"]


class MigrationPreviewRequest(BaseModel):
    #: Option II: move the work to another library file instead of this file's own current bytes.
    replacement_file_id: int | None = None
    #: ``"print_queue:12" → keep | move | to_auto | cancel`` — the lines are computed with these answers.
    decide: dict[str, Decision] = Field(default_factory=dict)


class MigrationApplyRequest(BaseModel):
    revision: str
    decide: dict[str, Decision] = Field(default_factory=dict)
    replacement_file_id: int | None = None


class JobMoveOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    table: Literal["print_queue", "auto_queue"]
    id: int
    action: Literal["move", "decide", "untouched", "remove"]
    reason: str | None
    old_plate: int
    new_plate: int | None
    recomputed: dict[str, Any]
    options: list[str]
    line_id: int | None
    printer_id: int | None
    queue_id: int | None
    position: int
    fits: bool
    checked: bool
    parts: list[dict[str, Any]]


class LineMoveOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    line_id: int
    need: int
    keep_ids: list[tuple[str, int]]
    add: list[dict[str, Any]]
    remove: list[tuple[str, int]]


class MigrationPreviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    revision: str
    file_id: int
    replacement_id: int | None
    plates: list[dict[str, Any]]
    jobs: list[JobMoveOut]
    lines: list[LineMoveOut]
    held_printers: list[int]
    #: Jobs on printers outside the caller's printer scope: counted, never listed (they stay where they are).
    hidden_jobs: int = 0


class MigrationResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    moved: int
    added: int
    removed: int
    kept: int
