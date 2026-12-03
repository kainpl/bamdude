"""Portable process choices for one assembly; machine and material settings stay in their presets."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AssemblyProcessOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    layer_height: float | None = Field(None, ge=0.01, le=1)
    wall_loops: int | None = Field(None, ge=0, le=100)
    top_shell_layers: int | None = Field(None, ge=0, le=100)
    bottom_shell_layers: int | None = Field(None, ge=0, le=100)
    top_shell_thickness: float | None = Field(None, ge=0, le=100)
    bottom_shell_thickness: float | None = Field(None, ge=0, le=100)
    sparse_infill_density: float | None = Field(None, ge=0, le=100)
    sparse_infill_pattern: (
        Literal[
            "rectilinear",
            "alignedrectilinear",
            "zigzag",
            "crosszag",
            "lockedzag",
            "line",
            "grid",
            "triangles",
            "tri-hexagon",
            "cubic",
            "adaptivecubic",
            "quartercubic",
            "supportcubic",
            "lightning",
            "honeycomb",
            "3dhoneycomb",
            "lateral-honeycomb",
            "lateral-lattice",
            "crosshatch",
            "tpmsd",
            "tpmsfk",
            "gyroid",
            "concentric",
            "hilbertcurve",
            "archimedeanchords",
            "octagramspiral",
        ]
        | None
    ) = None
    brim_type: Literal["auto_brim", "brim_ears", "outer_only", "inner_only", "outer_and_inner", "no_brim"] | None = None
    brim_width: float | None = Field(None, ge=0, le=100)
    enable_support: bool | None = None
    support_type: Literal["normal(auto)", "tree(auto)"] | None = None
    support_on_build_plate_only: bool | None = None
    support_threshold_angle: int | None = Field(None, ge=0, le=90)
    top_surface_pattern: (
        Literal[
            "monotonic",
            "monotonicline",
            "rectilinear",
            "alignedrectilinear",
            "concentric",
            "hilbertcurve",
            "archimedeanchords",
            "octagramspiral",
        ]
        | None
    ) = None
    bottom_surface_pattern: (
        Literal[
            "monotonic",
            "monotonicline",
            "rectilinear",
            "alignedrectilinear",
            "concentric",
            "hilbertcurve",
            "archimedeanchords",
            "octagramspiral",
        ]
        | None
    ) = None
    seam_position: Literal["nearest", "aligned", "aligned_back", "back", "random"] | None = None
