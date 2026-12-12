"""Maintenance tracking schemas."""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.schemas.printer_location import PrinterLocationOut

# "hours" = print hours, "days" = calendar days, "prints" = successful prints, "grams" = grams of
# filament printed (N47, upstream #3086).
INTERVAL_TYPE_PATTERN = "^(hours|days|prints|grams)$"


# Maintenance Type schemas
class MaintenanceTypeBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = None
    default_interval_hours: float = Field(default=100.0, ge=1.0)
    interval_type: str = Field(default="hours", pattern=INTERVAL_TYPE_PATTERN)
    icon: str | None = None
    wiki_url: str | None = None  # Documentation link for custom types
    printer_models: list[str] = Field(default=["*"])


class MaintenanceTypeCreate(MaintenanceTypeBase):
    pass


class MaintenanceTypeUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "maintenance_types"

    name: str | None = None
    description: str | None = None
    default_interval_hours: float | None = Field(default=None, ge=1.0)
    interval_type: str | None = Field(default=None, pattern=INTERVAL_TYPE_PATTERN)
    icon: str | None = None
    wiki_url: str | None = None
    printer_models: list[str] | None = None


class MaintenanceTypeResponse(MaintenanceTypeBase):
    id: int
    type_code: str | None = None
    is_system: bool
    created_at: datetime

    @field_validator("printer_models", mode="before")
    @classmethod
    def parse_printer_models(cls, v: str | list) -> list[str]:
        if isinstance(v, str):
            try:
                import json

                return json.loads(v)
            except (json.JSONDecodeError, TypeError):
                return [v] if v else ["*"]
        return v

    class Config:
        from_attributes = True


# Printer Maintenance schemas
class PrinterMaintenanceBase(BaseModel):
    printer_id: int
    maintenance_type_id: int
    custom_interval_hours: float | None = None
    enabled: bool = True


class PrinterMaintenanceUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "printer_maintenance"

    custom_interval_hours: float | None = None
    custom_interval_type: str | None = Field(default=None, pattern=INTERVAL_TYPE_PATTERN)
    enabled: bool | None = None


class PrinterMaintenanceResponse(BaseModel):
    id: int
    printer_id: int
    maintenance_type_id: int
    maintenance_type: MaintenanceTypeResponse
    custom_interval_hours: float | None
    enabled: bool
    last_performed_at: datetime | None
    last_performed_hours: float
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# Maintenance History schemas
class MaintenanceHistoryBase(BaseModel):
    notes: str | None = None


class MaintenanceHistoryResponse(MaintenanceHistoryBase):
    id: int
    # NULL once the item, or its printer, is gone: the entry stays (N09).
    printer_maintenance_id: int | None = None
    printer_id: int | None = None
    # The names as they were at the reset.
    printer_name: str = ""
    maintenance_type_name: str = ""
    performed_at: datetime
    hours_at_maintenance: float
    # Who performed: the user's name, else the Telegram chat's label, as kept at the reset.
    performed_by_user_id: int | None = None
    performed_by_chat_id: int | None = None
    performed_by_name: str | None = None
    # The «Extended maintenance» downtime record the reset was done in; NULL once it is deleted.
    downtime_record_id: int | None = None

    class Config:
        from_attributes = True


class PrinterReminderOut(BaseModel):
    """A maintenance reminder the printer reports now (its HMS code), and the tasks it concerns."""

    code: str
    text: str | None
    task_ids: list[int]


# Combined status response for frontend
class MaintenanceStatus(BaseModel):
    """Maintenance status for a printer with calculated values."""

    id: int
    printer_id: int
    printer_name: str
    printer_model: str | None  # For model-specific documentation links
    maintenance_type_id: int
    maintenance_type_name: str
    maintenance_type_code: str | None = None
    maintenance_type_icon: str | None
    maintenance_type_wiki_url: str | None  # Custom wiki URL for the type
    enabled: bool
    # Interval configuration
    interval_hours: float  # custom or default (hours for print-based, days for time-based)
    interval_type: str  # "hours", "days", "prints" or "grams"
    # For print-hour based maintenance
    current_hours: float  # total print hours for printer
    hours_since_maintenance: float  # current - last_performed
    hours_until_due: float  # interval - hours_since (for hours type)
    # For time-based maintenance
    days_since_maintenance: float | None  # days since last performed
    days_until_due: float | None  # for days type
    # For the counted types (N47): successful prints, or grams of filament, since the task was last
    # done, and what is left of the interval.
    count_since_maintenance: float | None = None
    count_until_due: float | None = None
    # Status flags
    is_due: bool  # hours_until_due <= 0 OR days_until_due <= 0
    is_warning: bool  # within 10% of interval
    last_performed_at: datetime | None
    # The printer's own reminders that concern this task, if it is enabled (Extended maintenance).
    printer_asks: list[PrinterReminderOut] = []


class PrinterMaintenanceOverview(BaseModel):
    """Overview of all maintenance items for a printer."""

    printer_id: int
    printer_name: str
    printer_model: str | None  # For model-specific documentation links
    # One shape for a place everywhere: {id, name} or null.
    printer_location: PrinterLocationOut | None = None
    total_print_hours: float
    maintenance_items: list[MaintenanceStatus]
    due_count: int
    warning_count: int
    # Every reminder the printer reports now, naming its enabled tasks it concerns (Extended maintenance).
    printer_reminders: list[PrinterReminderOut] = []


class PerformMaintenanceRequest(BaseModel):
    """Request to mark maintenance as performed."""

    # An optional comment (N09, upstream 8afcb3fbd): trimmed before the limit is checked, and a
    # blank one is no comment.
    notes: str | None = Field(default=None, max_length=10000)

    @field_validator("notes", mode="before")
    @classmethod
    def _trim_notes(cls, value):
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value
