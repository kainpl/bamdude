"""Small immutable contracts shared by the transport and diagnostic readers."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class DiagnosticAccess:
    key_id: int
    owner_id: int
    permissions: frozenset[str]
    is_admin: bool
    printer_ids: frozenset[int] | None
    logs_allowed: bool
    epoch: int
    key_identity: str | None = None
    owner_identity: str | None = None
    #: The key's personal-data opt-in (m283); the owner's screen right is still asked (spec mcp-reports).
    personal_allowed: bool = False
    #: The key's camera opt-in (m324); the camera right is still asked (``tools/camera.available``).
    camera_allowed: bool = False

    def permits(self, *permissions: str) -> bool:
        return self.is_admin or all(value in self.permissions for value in permissions)


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GuideInput(EmptyInput):
    #: ``reports`` is the reports data map; every other section is the diagnostic guide.
    section: Literal["connect", "diagnose", "limits", "reports"] | None = None


class Coverage(BaseModel):
    complete: bool = True
    missing: list[str] = Field(default_factory=list)
    truncated: bool = False


class DiagnosticResult(BaseModel):
    contract_version: int = 1
    request_id: str
    generated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    data: dict[str, Any]
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    coverage: Coverage = Field(default_factory=Coverage)
    next_cursor: str | None = None
    warnings: list[str] = Field(default_factory=list)
