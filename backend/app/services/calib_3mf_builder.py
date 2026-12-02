"""Per-mode calibration 3MF builders (W2 Phase 0+).

Each calibration mode owns a builder function that takes the
mode's spec + the asset geometry and returns a ready-to-slice 3MF byte
string. The dispatch path calls into :func:`build_calibration_3mf` so the
per-mode logic stays in one place. A builder is registered in the same
commit that flips its ``MODE_STATE[<mode>]`` to ``PRODUCTION``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from backend.app.services.calib_flow_rate import build_flow_rate_3mf
from backend.app.services.calib_pa_line import build_pa_line_3mf
from backend.app.services.calib_pa_pattern import build_pa_pattern_3mf
from backend.app.services.calib_pa_tower import build_pa_tower_3mf
from backend.app.services.calib_retraction import build_retraction_3mf
from backend.app.services.calib_temp import build_temp_3mf
from backend.app.services.calib_vfa import build_vfa_3mf
from backend.app.services.calib_vol_speed import build_vol_speed_3mf
from backend.app.services.calibration_constants import CaliMode
from backend.app.services.calibration_service import CalibAsset, resolve_asset

logger = logging.getLogger(__name__)


# Each builder is (asset_path, spec_dict) -> 3mf_bytes. Spec is opaque
# JSON-shaped data; per-mode builders cast / validate against the
# Pydantic specs in ``backend/app/schemas/calibration_spec.py``.
ModeBuilder = Callable[[CalibAsset, dict], bytes]


def _not_implemented(_asset: CalibAsset, _spec: dict) -> bytes:
    raise NotImplementedError(
        "Calibration builder not registered for this mode yet — register it "
        "in calib_3mf_builder._BUILDERS in the commit that flips "
        "MODE_STATE[<mode>] to PRODUCTION."
    )


# Source of truth for which mode has a per-mode builder wired up. The
# DISABLED entries here mirror the DISABLED entries in
# ``calibration_mode_registry.MODE_STATE`` — flipping a mode to
# PRODUCTION without also registering its builder will short-circuit
# at runtime with NotImplementedError, which is the right loud failure.
_BUILDERS: dict[CaliMode, ModeBuilder] = {
    # Phase 1 — PRODUCTION (shipped 2026-05-14).
    CaliMode.PA_TOWER: build_pa_tower_3mf,
    # Phase 2 — PRODUCTION (shipped 2026-05-15).
    CaliMode.PA_PATTERN: build_pa_pattern_3mf,
    # Phase 9 — PRODUCTION. Python port of CalibPressureAdvanceLine::print_pa_lines.
    CaliMode.PA_LINE: build_pa_line_3mf,
    # Phase 3 — PRODUCTION: builder bakes the two-plane-cut tower slab +
    # overrides; the per-layer M104 ramp is inserted post-slice
    # (calib_speed_ramp_patcher.patch_temp_tower).
    CaliMode.TEMP_TOWER: build_temp_3mf,
    # Phase 4 — PRODUCTION: builder bakes the Z-trimmed tower + overrides;
    # the per-layer retraction-length ramp is applied post-slice
    # (calib_speed_ramp_patcher.patch_retraction_tower).
    CaliMode.RETRACTION_TOWER: build_retraction_3mf,
    # Phase 5 — PRODUCTION: builder bakes geometry + overrides; the
    # per-layer speed ramp is applied post-slice (calib_speed_ramp_patcher).
    CaliMode.VFA_TOWER: build_vfa_3mf,
    # Phase 6 — PRODUCTION: builder bakes geometry + overrides; the
    # per-layer speed ramp is applied post-slice (calib_speed_ramp_patcher).
    CaliMode.VOL_SPEED_TOWER: build_vol_speed_3mf,
    # Phase 7 — PRODUCTION: builder loads pass1/pass2 by `pass_n`-selected
    # asset, parses block names from 3D/3dmodel.model, bakes per-object
    # print_flow_ratio overrides + the BS Plater::calib_flowrate override
    # union. No post-slice patcher (BS has no Calib_Flow_Rate engine case).
    CaliMode.FLOW_RATE: build_flow_rate_3mf,
    # Auto modes don't slice — they fire MQTT. The dispatcher returning
    # NotImplementedError here is correct: there's nothing to bake.
    CaliMode.AUTO_PA_LINE: _not_implemented,
}


def build_calibration_3mf(
    *,
    cali_mode: CaliMode,
    spec: dict,
    extruder_count: int = 1,
    pass_n: int = 1,
) -> bytes:
    """Resolve the geometry asset and invoke the per-mode builder.

    Raises:
        NotImplementedError: builder not registered (Phase 0 default).
        ValueError: asset missing on disk.
    """
    asset = resolve_asset(cali_mode, extruder_count=extruder_count, pass_n=pass_n)
    if not asset.path.exists():
        raise ValueError(f"calibration asset not available: {asset.path.name}")

    builder = _BUILDERS.get(cali_mode, _not_implemented)
    return builder(asset, spec)
