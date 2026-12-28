"""A declared interchangeable stock group, independent of any physical spool id."""

from pydantic import BaseModel, Field, field_validator, model_validator


class StockSpoolGroup(BaseModel):
    material: str = Field(min_length=1, max_length=50)
    rgba: str = Field(pattern=r"^[0-9A-Fa-f]{8}$")
    brand: str = Field(default="", max_length=100)
    subtype: str = Field(default="", max_length=50)
    filament_family_id: str = Field(default="", max_length=50)
    label_weight: int = Field(gt=0)

    @field_validator("rgba")
    @classmethod
    def normalize_color(cls, value: str) -> str:
        return value.upper()


class AutoStockSpoolPolicy(BaseModel):
    enabled: bool = False
    group: StockSpoolGroup | None = None

    @model_validator(mode="after")
    def needs_group(self):
        if self.enabled and self.group is None:
            raise ValueError("An enabled auto-stock policy needs an inventory group")
        return self


class AvailableStockSpoolGroup(StockSpoolGroup):
    available_count: int


class StockChoice(BaseModel):
    ams_id: int
    tray_id: int
    previous_spool_id: int | None
    group: StockSpoolGroup
    spool_id: int | None = None
    preview_token: str | None = None


class StockClaim(BaseModel):
    ams_id: int = Field(ge=0, le=255, strict=True)
    tray_id: int = Field(ge=0, le=255, strict=True)
    spool_id: int = Field(gt=0, strict=True)
    preview_token: str = Field(min_length=1, max_length=8192)


class StockClaimed(BaseModel):
    spool_id: int
    #: Whether the slot's settings went to the printer now. If not, BamDude sends them later.
    configured: bool
