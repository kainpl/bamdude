"""«N jobs on the previous version» on the wire (spec library-file-new-version r3, §5; services/version_lag)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class VersionLagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    #: Waiting jobs whose own copy is not the file's current bytes.
    pending_on_previous: int = 0
    #: Waiting jobs without a copy of their own: they print the current file.
    prints_current_file: int = 0
