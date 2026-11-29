"""Calibration mode metadata + math helpers + nozzle_id encoder.

Constants frozen from BS resources/calib/ — PA Line range, Flow Rate
9-block modifiers. Math helpers map UI input (best line index, best
block modifier) to K values / flow ratios. nozzle_id encoder mirrors
BS DeviceManager.cpp:338-350.
"""

from __future__ import annotations

from enum import Enum

# BS pa_line.3mf range: 0.0 → 0.1 step 0.002 = 50 lines (index 0..49)
PA_LINE_RANGE: tuple[float, float, float, int] = (0.0, 0.1, 0.002, 50)

# BS flowrate-test-pass1.3mf: 9 blocks
FLOW_RATE_COARSE_MODIFIERS: tuple[int, ...] = (-20, -15, -10, -5, 0, 5, 10, 15, 20)
# BS flowrate-test-pass2.3mf: 10 blocks, all DOWNWARD from the coarse pick.
# Verified against the shipped pass2.3mf object names (flowrate_m9..m1, _0)
# and BS's CalibrationWizardSavePage.cpp:1847-1851 (`for i in 0..9: -9 + i`).
FLOW_RATE_FINE_MODIFIERS: tuple[int, ...] = (-9, -8, -7, -6, -5, -4, -3, -2, -1, 0)


class CaliMode(str, Enum):
    PA_LINE = "pa_line"
    PA_PATTERN = "pa_pattern"
    PA_TOWER = "pa_tower"
    AUTO_PA_LINE = "auto_pa_line"
    FLOW_RATE = "flow_rate"
    TEMP_TOWER = "temp_tower"
    VOL_SPEED_TOWER = "vol_speed_tower"
    VFA_TOWER = "vfa_tower"
    RETRACTION_TOWER = "retraction_tower"


class CaliMethod(str, Enum):
    AUTO = "auto"
    MANUAL = "manual"


class NozzleVolumeType(str, Enum):
    STANDARD = "standard"
    HIGH_FLOW = "high_flow"
    TPU_HIGH_FLOW = "tpu_high_flow"
    HYBRID = "hybrid"
    # BS ``nvtE3DHighFlow``. ⚠️ Its enum value is 5, not 4 — the numbering skips
    # one — so nothing here may assume the set is contiguous.
    E3D_HIGH_FLOW = "e3d_high_flow"
    # BS ``nvtTPU285`` — a direct rack's (H3C / P3C) TPU hotend, nozzle id ``HT00-<d>``.
    TPU285 = "tpu285"


# The flow letters BambuStudio's ``_generate_nozzle_id`` switch spells out.
#
# ⚠️ "B", not "E": BS spells E3D High Flow with a B and uses E for plain High
# Flow (``_str2_nozzle_flow_type``).
#
# ⚠️ HYBRID is deliberately absent. BS has no letter for ``nvtHybrid`` — it
# falls through to the switch's ``default:``, which emits "H". The "Y" that used
# to sit here exists in no Bambu dialect: neither BS's ``convert_to_nozzle_type``
# nor our own ``_NOZZLE_FLOW_LETTER_MAP`` can read it back, so a hybrid nozzle
# round-tripped as a flow class nobody recognised.
_VOL_TYPE_CHARS = {
    NozzleVolumeType.STANDARD: "S",
    NozzleVolumeType.HIGH_FLOW: "H",
    NozzleVolumeType.TPU_HIGH_FLOW: "U",
    NozzleVolumeType.E3D_HIGH_FLOW: "B",
    NozzleVolumeType.TPU285: "T",
}

# Characters 2-3 are the nozzle MATERIAL, and BS hardcodes stainless into every
# id it generates. The field is there to be read back off the printer, not to be
# filled in by the sender.
_NOZZLE_MATERIAL_STAINLESS = "00"

# The only diameters BS is willing to name — ``to_string_nozzle_diameter``.
_NOZZLE_DIAMETERS = (0.2, 0.4, 0.6, 0.8)


def to_string_nozzle_diameter(diameter: float) -> str:
    """BS's own stringifier, tolerance and fallback included.

    ⚠️ Answers "0" for a diameter BS cannot name, rather than raising. The id is
    not the only place the diameter travels — every payload that carries
    ``nozzle_id`` carries a ``nozzle_diameter`` field beside it — so an exotic
    nozzle degrades the label and still sends the right command.
    """
    for known in _NOZZLE_DIAMETERS:
        if abs(diameter - known) < 1e-3:
            return f"{known}"
    return "0"


def generate_nozzle_id(vol_type: NozzleVolumeType, diameter: float) -> str:
    """Encode a nozzle id the way BS's ``_generate_nozzle_id`` does: ``H`` + flow
    letter + material + ``-`` + diameter, e.g. ``HS00-0.4``.

    ⚠️ **The two characters after the flow letter are the material, not the
    diameter.** We used to pack a diameter code into them and stop there, which
    produced a four-character ``HS20``. BS's reverse parser opens with
    ``if (str.size() < 8) return nvtStandard;`` — so a short id does not merely
    look wrong, it reads back as Standard, quietly degrading a High Flow profile
    the printer had right. Everything the printer sends us is already in the long
    form; only this encoder disagreed.
    """
    letter = _VOL_TYPE_CHARS.get(vol_type, "H")
    return f"H{letter}{_NOZZLE_MATERIAL_STAINLESS}-{to_string_nozzle_diameter(diameter)}"


def compute_pa_k(line_index: int) -> float:
    """PA K = start + index * step. Index 0..49 for BS pa_line.3mf."""
    start, _end, step, count = PA_LINE_RANGE
    if line_index < 0 or line_index >= count:
        raise ValueError(f"line_index out of range: {line_index}")
    return start + line_index * step


def compute_flow_ratio_coarse(modifier_pct: int, *, baseline: float = 1.0) -> float:
    """Flow ratio after coarse stage = ``baseline * (100 + mod) / 100``.

    ``baseline`` is the operator's current ``filament_flow_ratio`` — the
    multiplier the per-block ``print_flow_ratio`` overrides ride on top
    of (per BS ``Plater::calib_flowrate``). BS's save page uses exactly
    this formula (``CalibrationWizardSavePage.cpp:1668`` —
    ``m_coarse_flow_ratio = m_curr_flow_ratio * (100 + stof(mod)) / 100``).
    Default ``1.0`` is back-compat for callers that genuinely want the
    raw modifier-as-ratio; production save paths must pass the real
    filament baseline so the recorded result matches what physically
    printed.
    """
    if modifier_pct not in FLOW_RATE_COARSE_MODIFIERS:
        raise ValueError(f"Invalid coarse modifier: {modifier_pct}")
    return baseline * (100 + modifier_pct) / 100.0


def compute_flow_ratio_fine(coarse_ratio: float, modifier_pct: int) -> float:
    """Fine = coarse * (100 + mod) / 100."""
    if modifier_pct not in FLOW_RATE_FINE_MODIFIERS:
        raise ValueError(f"Invalid fine modifier: {modifier_pct}")
    return coarse_ratio * (100 + modifier_pct) / 100.0
