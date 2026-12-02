"""Tests for calibration_mode_registry — W2 per-mode lifecycle."""

from __future__ import annotations

from backend.app.services.calibration_constants import CaliMode
from backend.app.services.calibration_mode_registry import (
    MODE_STATE,
    ModeState,
    get_mode_state,
    mode_state_map,
)


def test_mode_state_values():
    """Enum values must be the exact strings the frontend + JSON contract reads."""
    assert ModeState.DISABLED.value == "disabled"
    assert ModeState.VERIFICATION.value == "verification"
    assert ModeState.PRODUCTION.value == "production"


def test_mode_state_covers_every_cali_mode():
    """Every CaliMode must have an explicit MODE_STATE entry — adding a new
    mode without registering its lifecycle state would silently fall through
    to DISABLED, which is correct but masks the omission. Make the test the
    source of "did you remember to register this mode" pressure."""
    expected = set(CaliMode)
    registered = set(MODE_STATE.keys())
    missing = expected - registered
    assert not missing, f"CaliMode(s) missing from MODE_STATE: {missing}"


# Phases advance this set as each phase commit flips its mode out of
# DISABLED. Update the right-hand value to the expected post-phase state.
# The test below pins what's allowed; modes drifting into the wrong
# state (or non-listed modes flipping silently) fail the run.
_EXPECTED_NON_DISABLED: dict[CaliMode, ModeState] = {
    # Phase 1 (PA Tower) — promoted to PRODUCTION 2026-05-14 after
    # verification sign-off (gcode-features parity vs Orca-desktop +
    # clean BS-GUI import + live K-factor change on physical print).
    CaliMode.PA_TOWER: ModeState.PRODUCTION,
    # Phase 2 (PA Pattern) — promoted to PRODUCTION 2026-05-14 after
    # verification sign-off (sliced CONFIG_BLOCK confirms wall_loops=3,
    # initial_layer_speed=30, line_width=nozzle*1.125 etc. land in the
    # final gcode via calib_preset_overrides.apply_pa_pattern_*; cube
    # repositioned to Orca's layout (51.63, 83.5, 0.4) so V walls have
    # clear bed).
    CaliMode.PA_PATTERN: ModeState.PRODUCTION,
    # Phase 9 (PA Line) — flipped to PRODUCTION 2026-05-15 after
    # OrcaSlicer-verified output (centring on real bed bbox via
    # printer-model fallback + cube anchored to glyph-tab corner).
    CaliMode.PA_LINE: ModeState.PRODUCTION,
    # Phase 6 (Vol Speed Tower) — promoted to PRODUCTION 2026-05-17.
    # Geometry + 4-level overrides bake into the 3MF; the per-layer
    # outer-wall speed ramp is applied post-slice by
    # calib_speed_ramp_patcher on both the dispatch and /slice-only paths.
    CaliMode.VOL_SPEED_TOWER: ModeState.PRODUCTION,
    # Phase 5 (VFA Tower) — promoted to PRODUCTION 2026-05-18. Geometry +
    # 4-level overrides bake into the 3MF; the per-layer outer-wall speed
    # ramp (banded per 5 mm) is applied post-slice by the *precise* patcher
    # calib_speed_ramp_patcher.patch_vfa_ramp on both the dispatch and
    # /slice-only paths. Verification signed off: re-sliced output matched
    # the Orca-desktop reference 0 feedrate mismatches on all 425 layers.
    CaliMode.VFA_TOWER: ModeState.PRODUCTION,
    # Phase 3 (Temp Tower) — promoted to PRODUCTION 2026-05-19. The builder
    # bakes the temperature tower (two-plane mesh cut to the operator's
    # [start, end] slab) + 4-level overrides; the per-layer M104 ramp is
    # inserted post-slice by calib_speed_ramp_patcher.patch_temp_tower on
    # both the dispatch and /slice-only paths. Verification signed off:
    # re-sliced output carried the M104 ramp bit-identical to the
    # reference at every band boundary across all 250 layers.
    CaliMode.TEMP_TOWER: ModeState.PRODUCTION,
    # Phase 4 (Retraction Tower) — promoted to PRODUCTION 2026-05-19. The
    # builder mesh-cuts the two-pillar tower + bakes overrides; the
    # per-layer retraction-length ramp is re-created post-slice by
    # calib_speed_ramp_patcher.patch_retraction_tower (scales every
    # retraction move) on both the dispatch and /slice-only paths.
    # Verification signed off: re-sliced output matched the Orca-desktop
    # engine reference with 0 mismatches on all 107 layers, both backends.
    CaliMode.RETRACTION_TOWER: ModeState.PRODUCTION,
    # Phase 7 (Flow Rate) — promoted to PRODUCTION 2026-05-20. Two-pass
    # (coarse 9 / fine 10) geometry-only test; per-object print_flow_ratio
    # overrides parsed from each block's flowrate_<mod> name (no patcher).
    # Wave-5 wires stage-2 dispatch end-to-end: parent session's
    # dispatch_args_json + coarse_ratio feed _start_flow_rate_stage2 →
    # _run_calibration_print(pass_n=2, baseline_flow_ratio=coarse_ratio).
    # Verification signed off against the Orca-desktop reference: every
    # flow-rate-relevant CONFIG_BLOCK key matched on both passes.
    CaliMode.FLOW_RATE: ModeState.PRODUCTION,
    # Phase 8 (classic automatic PA) — PRODUCTION 2026-12-02 by parity with
    # Bambu Studio (no lidar printer to accept it on): test_auto_pa_bs_parity.
    CaliMode.AUTO_PA_LINE: ModeState.PRODUCTION,
}


def test_mode_states_match_expected_phase_progression():
    """Each phase commit edits ``_EXPECTED_NON_DISABLED`` alongside the
    ``MODE_STATE`` change. Drift between code + test is the loud signal
    that "did you remember the per-phase test update too?" — without
    that pressure, a flip can land silently and lose the wave."""
    actual_non_disabled = {m: s for m, s in MODE_STATE.items() if s != ModeState.DISABLED}
    assert actual_non_disabled == _EXPECTED_NON_DISABLED, (
        "MODE_STATE non-DISABLED entries drifted from the expected progression. "
        f"actual={actual_non_disabled}, expected={_EXPECTED_NON_DISABLED}. "
        "If you're adding a phase, update _EXPECTED_NON_DISABLED in this test."
    )


def test_get_mode_state_accepts_enum_and_string():
    assert get_mode_state(CaliMode.PA_TOWER) == ModeState.PRODUCTION
    assert get_mode_state("pa_tower") == ModeState.PRODUCTION


def test_get_mode_state_unknown_returns_disabled():
    """Unknown mode strings fall back to DISABLED — defensive guard for
    API callers asking about a mode that's been removed from the enum."""
    assert get_mode_state("not_a_mode") == ModeState.DISABLED


def test_mode_state_map_string_keys():
    """Projection for the capabilities API: keys are CaliMode.value strings,
    values are ModeState.value strings. Used by frontend mode_state."""
    snapshot = mode_state_map()
    assert snapshot["pa_tower"] == "production"
    assert all(isinstance(k, str) for k in snapshot)
    assert all(v in ("disabled", "verification", "production") for v in snapshot.values())
    # Same coverage as the enum test — every CaliMode lands in the projected map
    assert set(snapshot.keys()) == {m.value for m in CaliMode}
