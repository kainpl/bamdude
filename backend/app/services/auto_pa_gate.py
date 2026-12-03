"""Bambu Studio's rules for an automatic Flow Dynamics (pressure advance) calibration.

Auto PA is decided by the printer — we have no lidar machine to accept it on, so
the port is parity with Bambu Studio's code.

The method (``auto_pa_method``): ``PressureAdvanceWizard::on_cali_action`` takes
``CALI_METHOD_NEW_AUTO`` when ``fun`` bit 40 is set and ``CALI_METHOD_AUTO``
otherwise, and ``on_cali_start`` runs the classic one only on the X1 series or an
i3 (bed-slinger) printer — anywhere else it does nothing. The button itself shows
on the printer's live ``is_support_pa_calibration`` alone.

The checks before it starts, in Studio's order:

1. ``CalibUtils::check_tpu_volume_type_before_cali`` — a TPU nozzle volume type
   (``nvtTPUHighFlow`` / ``nvtTPU285``) is refused.
2. ``CalibUtils::check_printable_status_before_cali`` (the ``X1CCalibInfos``
   overload ``calib_PA`` calls), per filament: TPU 90A / 85A
   (``not_support_auto_pa_cali_filaments``); an extruder the printer does not
   have; a Bowden extruder; a 0.2 mm nozzle; the selected diameter not the fitted
   one; a nozzle whose flow type was never set; the selected volume type not the
   fitted one (Hybrid passes).

``check_pa_history_room`` is Studio's 16-results question — asked in its MANUAL
pressure-advance branch (PA Line, PA Pattern), not the automatic one: outside the
X1 series a printer holds 16 results per nozzle diameter, and with 16 already
there Studio asks whether to go on — the calibration runs, but the printer keeps
no new history entry. Here that question is the ``pa_history_full`` refusal and
the caller's ``allow_full_pa_history`` the answer.

Each refusal is a code with an English sentence (translated at the API boundary)
and the extruder it is about, so a dual-extruder printer can say which.

⚠️ A direct-connected rack (H3C, P3C) is asked about its hotend by
``filament_routing.calibration_hotend_refusal`` before this runs; the fitted
diameter and flow checks here are skipped for it, because the hotend a tray leads
to is the rack's, not ``state.nozzles``.
"""

from __future__ import annotations

from backend.app.services.calibration_constants import NozzleVolumeType

#: BS ``not_support_auto_pa_cali_filaments`` — too soft for the automatic measurement.
NOT_SUPPORT_AUTO_PA_FILAMENTS = frozenset({"GFU03", "GFU04"})  # TPU 90A, TPU 85A

#: Results a printer outside the X1 series keeps per nozzle diameter (BS ``MAX_PA_HISTORY_RESULTS_NUMS``).
MAX_PA_HISTORY_RESULTS = 16

#: Studio's newer method sends its print under this task name (``get_calib_mode_name``,
#: ``Calib_Auto_PA_Line``): file ``auto_pa_line_calib_mode.gcode.3mf``, subtask
#: ``auto_pa_line_calib_mode`` — captured off the owner's X2D on 2026-12-03, and the name the
#: printer reports the run under (``utils/print_jobs.INTERNAL_JOB_NAMES``).
AUTO_PA_TASK_NAME = "auto_pa_line_calib_mode"
AUTO_PA_TASK_FILE = f"{AUTO_PA_TASK_NAME}.gcode.3mf"

#: Slots per AMS row in Studio's preset page: one model object per position (``MAX_SLOT_NUM``).
_SLOTS_PER_AMS = 4


def new_auto_model_index(*, extruder_count: int, extruder_id: int, slot_position: int) -> int:
    """The ``auto_pa_line_*`` model object a tray prints on — Studio's combobox position.

    ``CalibrationPresetPage::create_ams_items_sizer`` numbers the four slot rows of
    the shown AMS 0..3 and, on a two-extruder printer, the MAIN extruder's rows
    4..7 (``MAIN_EXTRUDER_ID`` is physical 0). The external spool sits in row 0.
    """
    base = _SLOTS_PER_AMS if extruder_count == 2 and extruder_id == 0 else 0
    return base + max(0, min(slot_position, _SLOTS_PER_AMS - 1))


def new_auto_asset(extruder_count: int) -> str:
    """``auto_pa_line_dual.3mf`` (8 objects) or ``auto_pa_line_single.3mf`` (4) — a printer
    without a nozzle rack. A direct rack's ``auto_pa_line_single_all.3mf`` is not offered yet."""
    return "auto_pa_line_dual.3mf" if extruder_count >= 2 else "auto_pa_line_single.3mf"


def new_auto_unsupported_layout(model: str | None, direct_rack: bool) -> bool:
    """Studio's newer method on a nozzle rack (H2C) or a direct rack (H3C, P3C) — model indices
    by ``assign_rack_model_indices`` and per-slot nozzle maps — is not ported yet."""
    from backend.app.utils.printer_models import is_nozzle_rack_model

    return direct_rack or is_nozzle_rack_model(model)


#: BS ``extruder_type`` per LOGICAL extruder, from the machine profiles in
#: ``resources/profiles/BBL/machine``. Every other Bambu machine inherits
#: ``Direct Drive`` from ``fdm_bbl_3dp_00*_common``; the X2D's deputy is a Bowden.
#: Keyed by the short model name (``printer_models.normalize_model_name``).
_EXTRUDER_TYPES: dict[str, tuple[str, ...]] = {
    "X2D": ("Direct Drive", "Bowden"),
}

_TPU_VOLUME_TYPES = frozenset({NozzleVolumeType.TPU_HIGH_FLOW.value, NozzleVolumeType.TPU285.value})

AUTO_PA_MESSAGES = {
    "auto_pa_tpu_nozzle": "Automatic Flow Dynamics calibration is not supported for a TPU nozzle.",
    "auto_pa_soft_tpu": "TPU 90A and TPU 85A are too soft for automatic Flow Dynamics calibration.",
    "auto_pa_extruder_mismatch": ("The extruder selected for calibration does not exist on this printer."),
    "auto_pa_bowden": "A Bowden extruder does not support automatic Flow Dynamics calibration.",
    "auto_pa_nozzle_0_2": "A 0.2 mm nozzle does not support automatic Flow Dynamics calibration.",
    "auto_pa_nozzle_diameter_mismatch": (
        "The selected nozzle diameter does not match the nozzle fitted on the printer. "
        "Check the nozzle settings and start the calibration again."
    ),
    "auto_pa_nozzle_not_set": (
        "The printer's nozzle information has not been set. Set it on the printer before calibrating."
    ),
    "auto_pa_nozzle_type_mismatch": (
        "The selected nozzle type does not match the nozzle fitted on the printer. "
        "Check the nozzle settings and start the calibration again."
    ),
    "auto_pa_not_supported": "This printer does not support automatic Flow Dynamics calibration.",
    "auto_pa_presets_required": (
        "Bambu Studio's newer automatic Flow Dynamics method slices a print: pick a printer, process "
        "and filament preset for each filament."
    ),
    "auto_pa_new_method": (
        "This printer runs automatic Flow Dynamics calibration with Bambu Studio's newer method, "
        "which BamDude does not support yet."
    ),
    "pa_history_full": (
        "This printer already holds 16 Flow Dynamics results for this nozzle. Delete old results first, "
        "or continue — the calibration runs, but the printer keeps no new history entry."
    ),
}


class AutoPaRefused(Exception):
    """A Bambu Studio pre-start check refusing the automatic PA calibration.

    A plain exception, not a frozen dataclass: raising writes ``__traceback__``.
    """

    def __init__(self, code: str, extruder_id: int | None = None) -> None:
        self.code = code
        self.extruder_id = extruder_id
        super().__init__(code)

    @property
    def message(self) -> str:
        return AUTO_PA_MESSAGES[self.code]

    def detail(self) -> dict:
        body: dict = {"error": self.code, "message": self.message}
        if self.extruder_id is not None:
            body["extruder_id"] = self.extruder_id
        return body


def auto_pa_method(state, model: str | None) -> str | None:
    """``"new_auto"``, ``"auto"`` (classic) or None — Bambu Studio's choice for this printer."""
    if not bool(getattr(state, "is_support_pa_calibration", False)):
        return None
    if bool(getattr(state, "is_support_new_auto_cali", False)):
        return "new_auto"
    from backend.app.utils.printer_configs import printer_arch, printer_series

    if printer_series(model) == "series_x1" or printer_arch(model) == "i3":
        return "auto"
    return None


def to_logical_extruder_id(total: int, physical: int) -> int:
    """BS ``DevExtder::to_logical_extruder_id``: on two extruders physical 1 is logical 0."""
    if total == 2:
        return 0 if physical == 1 else 1
    if total == 1:
        return 0
    return physical + 1


def extruder_type(model: str | None, total: int, physical: int) -> str:
    """BS ``CalibUtils::get_extruder_type`` — Direct Drive unless the machine profile says otherwise."""
    from backend.app.utils.printer_models import normalize_model_name

    short = (normalize_model_name(model) or model or "").strip().upper().replace(" ", "").replace("-", "")
    types = _EXTRUDER_TYPES.get(short)
    logical = to_logical_extruder_id(total, physical)
    if types and 0 <= logical < len(types):
        return types[logical]
    return "Direct Drive"


def fitted_volume_type(nozzle) -> str | None:
    """The fitted nozzle's volume type as BS reads it, or None for "not set".

    BS's ``DevNozzle::m_nozzle_flow`` starts as ``S_FLOW`` and only ``N/A`` (and a
    cutter) turn it into ``NONE_FLOWTYPE``; a long material name such as the X1's
    ``hardened_steel`` leaves it standard. ``_parse_nozzle_type`` reports ``N/A``
    as the material ``undefine``.
    """
    if getattr(nozzle, "nozzle_type", "") == "undefine":
        return None
    return getattr(nozzle, "nozzle_flow", "") or NozzleVolumeType.STANDARD.value


def check_auto_pa_start(
    *,
    state,
    model: str | None,
    extruder_count: int,
    nozzle_diameter: float,
    nozzle_volume_type: str,
    filaments: list[dict],
    direct_rack: bool,
) -> None:
    """Raise ``AutoPaRefused`` for the first of Studio's checks a start fails.

    ``filaments`` carry ``filament_id`` and ``extruder_id`` (physical).
    """
    if nozzle_volume_type in _TPU_VOLUME_TYPES:
        raise AutoPaRefused("auto_pa_tpu_nozzle")

    for f in filaments:
        if f.get("filament_id") in NOT_SUPPORT_AUTO_PA_FILAMENTS:
            raise AutoPaRefused("auto_pa_soft_tpu")

    for f in filaments:
        extruder_id = int(f.get("extruder_id") or 0)
        named = extruder_id if extruder_count > 1 else None
        if extruder_id >= extruder_count or extruder_id < 0:
            raise AutoPaRefused("auto_pa_extruder_mismatch", named)
        if extruder_type(model, extruder_count, extruder_id) == "Bowden":
            raise AutoPaRefused("auto_pa_bowden", named)
        if abs(nozzle_diameter - 0.2) < 1e-6:
            raise AutoPaRefused("auto_pa_nozzle_0_2", named)
        if direct_rack:
            continue
        nozzles = getattr(state, "nozzles", None) or []
        nozzle = nozzles[extruder_id] if extruder_id < len(nozzles) else None
        try:
            fitted = float(getattr(nozzle, "nozzle_diameter", "") or "nan")
        except ValueError:
            fitted = float("nan")
        # A diameter the printer never reported is not a mismatch we can prove.
        if fitted == fitted and abs(fitted - nozzle_diameter) > 1e-6:
            raise AutoPaRefused("auto_pa_nozzle_diameter_mismatch", named)
        volume = fitted_volume_type(nozzle)
        if volume is None:
            raise AutoPaRefused("auto_pa_nozzle_not_set", named)
        if volume != nozzle_volume_type and nozzle_volume_type != NozzleVolumeType.HYBRID.value:
            raise AutoPaRefused("auto_pa_nozzle_type_mismatch", named)


def check_pa_history_room(*, state, model: str | None, nozzle_diameter: float, allow_full: bool) -> None:
    """Studio's 16-results question, outside the X1 series (``printer_series`` from the mirrored config)."""
    if allow_full:
        return
    from backend.app.utils.printer_configs import printer_series

    if printer_series(model) == "series_x1":
        return
    held = 0
    for kp in getattr(state, "kprofiles", None) or []:
        try:
            if abs(float(kp.nozzle_diameter) - nozzle_diameter) < 1e-6:
                held += 1
        except (TypeError, ValueError):
            continue
    if held >= MAX_PA_HISTORY_RESULTS:
        raise AutoPaRefused("pa_history_full")
