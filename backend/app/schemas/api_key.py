from datetime import datetime

from pydantic import BaseModel

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns


class APIKeyCreate(BaseModel):
    """Schema for creating a new API key."""

    name: str
    can_queue: bool = True
    can_control_printer: bool = False
    can_read_status: bool = True
    can_access_cloud: bool = False
    can_access_mcp: bool = False
    can_read_mcp_logs: bool = False
    can_read_mcp_personal: bool = False
    can_read_mcp_camera: bool = False
    can_update_energy_cost: bool = False
    can_send_notifications: bool = False  # external app messages; deliberate, like energy cost
    can_manage_library: bool = True
    can_manage_inventory: bool = True
    can_manage_maintenance: bool = True  # Log/reset maintenance, edit intervals, manage type catalog (#1832 follow-up)
    can_manage_archives: bool = True  # Create/update/delete print archives — not purge (#1888)
    can_manage_projects: bool = True  # Create/update/delete projects + membership (add archives) (#1893)
    # ⚠️ Defaults False, unlike every scope above. Those split capabilities
    # keys already had; this one is new, so granting it must be deliberate.
    # It is what a desktop bridge authenticates with, and a bridge sits on
    # somebody's desk — it must reach nothing else.
    can_print_labels: bool = False
    printer_ids: list[int] | None = None  # null = all printers
    expires_at: datetime | None = None


class APIKeyUpdate(IgnoresNullForRequiredColumns):
    """Schema for updating an API key.

    Omitted printer_ids keeps the current scope. Explicit null deliberately
    permits all printers; [] permits none. Only a key manager may request it.
    """

    __orm_table__ = "api_keys"

    name: str | None = None
    can_queue: bool | None = None
    can_control_printer: bool | None = None
    can_read_status: bool | None = None
    can_access_cloud: bool | None = None
    can_access_mcp: bool | None = None
    can_read_mcp_logs: bool | None = None
    can_read_mcp_personal: bool | None = None
    can_read_mcp_camera: bool | None = None
    can_update_energy_cost: bool | None = None
    can_send_notifications: bool | None = None
    can_manage_library: bool | None = None
    can_manage_inventory: bool | None = None
    can_manage_maintenance: bool | None = None
    can_manage_archives: bool | None = None
    can_manage_projects: bool | None = None
    can_print_labels: bool | None = None
    printer_ids: list[int] | None = None
    enabled: bool | None = None
    expires_at: datetime | None = None


class APIKeyResponse(BaseModel):
    """Schema for API key response (without full key)."""

    id: int
    name: str
    key_prefix: str  # First 8 chars for identification
    user_id: int | None
    can_queue: bool
    can_control_printer: bool
    can_read_status: bool
    can_access_cloud: bool
    can_access_mcp: bool = False
    can_read_mcp_logs: bool = False
    can_read_mcp_personal: bool = False
    can_read_mcp_camera: bool = False
    can_update_energy_cost: bool = False
    can_send_notifications: bool = False
    can_manage_library: bool = True
    can_manage_inventory: bool = True
    can_manage_maintenance: bool = True
    can_manage_archives: bool = True
    can_manage_projects: bool = True
    can_print_labels: bool = False
    printer_ids: list[int] | None
    enabled: bool
    last_used: datetime | None
    created_at: datetime
    expires_at: datetime | None
    contract_version: int = 0
    retired_at: datetime | None = None
    retired_reason: str | None = None

    class Config:
        from_attributes = True


class APIKeyCreateResponse(APIKeyResponse):
    """Response when creating a key - includes full key (shown only once)."""

    key: str  # Full API key, only shown on creation
