"""Pydantic schemas for Group CRUD operations."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns


class FilamentRuleSchema(BaseModel):
    """One rule of a group's filament access (N52): a material (``PETG``) or a slicer filament
    id (``GFG03``). An empty value, or one longer than 64 characters, is refused with 422."""

    match: Literal["material", "filament_id"]
    value: str = Field(max_length=64)

    @field_validator("value")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A filament rule needs a value")
        return value


class GroupBrief(BaseModel):
    """Brief group info for embedding in other responses."""

    id: int
    name: str

    class Config:
        from_attributes = True


class GroupCreate(BaseModel):
    """Schema for creating a new group."""

    name: str
    description: str | None = None
    permissions: list[str] = []
    # N62: limit the group's members to these printers and locations (with the ones below).
    restrict_printers: bool = False
    printer_ids: list[int] = []
    location_ids: list[int] = []
    # N52: limit the group's members to some filaments — an allow or a block list of rules.
    restrict_filaments: bool = False
    filament_rule_mode: Literal["allow", "block"] = "block"
    filament_rules: list[FilamentRuleSchema] = []


class GroupUpdate(IgnoresNullForRequiredColumns):
    """Schema for updating a group."""

    __orm_table__ = "groups"

    name: str | None = None
    description: str | None = None
    permissions: list[str] | None = None
    # N62. ``None`` — leave as it is; a list replaces the whole set.
    restrict_printers: bool | None = None
    printer_ids: list[int] | None = None
    location_ids: list[int] | None = None
    # N52. ``None`` — leave as it is; a list replaces the whole set of rules.
    restrict_filaments: bool | None = None
    filament_rule_mode: Literal["allow", "block"] | None = None
    filament_rules: list[FilamentRuleSchema] | None = None


class GroupResponse(BaseModel):
    """Schema for group response."""

    id: int
    name: str
    description: str | None
    permissions: list[str]
    is_system: bool
    user_count: int = 0
    # N62: the printers and locations the group limits its members to, when restricted.
    restrict_printers: bool = False
    printer_ids: list[int] = []
    location_ids: list[int] = []
    # N52: the filaments the group limits its members to, when restricted.
    restrict_filaments: bool = False
    filament_rule_mode: Literal["allow", "block"] = "block"
    filament_rules: list[FilamentRuleSchema] = []
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class GroupDetailResponse(GroupResponse):
    """Schema for detailed group response including users."""

    users: list["UserBrief"] = []


class UserBrief(BaseModel):
    """Brief user info for embedding in group response."""

    id: int
    username: str
    is_active: bool

    class Config:
        from_attributes = True


class PermissionInfo(BaseModel):
    """Schema for permission information."""

    value: str
    label: str


class PermissionCategory(BaseModel):
    """Schema for a category of permissions."""

    name: str
    permissions: list[PermissionInfo]


class PermissionsListResponse(BaseModel):
    """Schema for listing all permissions by category."""

    categories: list[PermissionCategory]
    all_permissions: list[str]


# Update forward references
GroupDetailResponse.model_rebuild()
