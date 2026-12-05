"""Bug report request/response bodies, and the environment survey an operator keeps with the install."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DatabaseMode = Literal["sqlite", "embedded_child", "embedded_service", "external_postgres"]


class EnvironmentSurvey(BaseModel):
    """What the support info cannot see from inside: how the install was set up and what sits around it.

    Every answer is optional; ``*_other`` carries the operator's own words when they picked ``other``.
    Saved with the install (``services/bug_report.SURVEY_SETTING_KEY``) so the next report starts filled in.
    """

    model_config = ConfigDict(extra="forbid")

    install_method: (
        Literal["compose", "docker_run", "panel", "windows_installer", "install_script", "git_clone", "other"] | None
    ) = None
    install_method_other: str | None = Field(default=None, max_length=200)
    host: Literal["linux", "nas", "unraid", "proxmox", "arm_sbc", "windows", "macos", "other"] | None = None
    host_other: str | None = Field(default=None, max_length=200)
    front: Literal["none", "reverse_proxy", "tunnel", "vpn", "other"] | None = None
    front_other: str | None = Field(default=None, max_length=200)
    database_location: Literal["same_host", "lan_server", "managed_cloud", "other"] | None = None
    database_location_other: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=1000)


class ContainerFacts(BaseModel):
    in_container: bool
    runtime: str | None = None


class OsFacts(BaseModel):
    platform: str
    release: str
    architecture: str


class BugReportEnvironment(BaseModel):
    """What the install detects about itself, beside the survey its operator answered last time."""

    database_mode: DatabaseMode
    container: ContainerFacts
    os: OsFacts
    survey: EnvironmentSurvey | None = None


class BugReportRequest(BaseModel):
    description: str
    email: str | None = None
    screenshot_base64: str | None = None
    include_support_info: bool = True
    debug_logs: str | None = None


class BugReportResponse(BaseModel):
    success: bool
    message: str
    issue_url: str | None = None
    issue_number: int | None = None


class BugReportListItem(BaseModel):
    id: int
    description: str
    status: str
    github_issue_number: int | None = None
    github_issue_url: str | None = None
    created_at: datetime


class BugReportListResponse(BaseModel):
    # False = the relay could not be consulted; the list is still current
    # locally, only the GitHub-side statuses may be stale.
    synced: bool
    reports: list[BugReportListItem]


class StartLoggingResponse(BaseModel):
    started: bool
    was_debug: bool


class StopLoggingResponse(BaseModel):
    logs: str
