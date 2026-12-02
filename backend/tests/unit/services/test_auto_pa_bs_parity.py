"""Automatic Flow Dynamics (PA) calibration — parity with Bambu Studio v02.09.01.70.

No lidar printer to accept it on, so these pin what BS does: the command
(``MachineObject::command_start_pa_calibration``), the pre-start checks
(``CalibUtils::check_tpu_volume_type_before_cali`` / ``check_printable_status_before_cali``),
the 16-results question (``PressureAdvanceWizard::on_cali_start``) and the
method choice by ``fun`` bit 40 (``PressureAdvanceWizard::on_cali_action``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.services import auto_pa_gate
from backend.app.services.auto_pa_gate import AutoPaRefused, check_auto_pa_start, check_pa_history_room
from backend.app.services.bambu_mqtt import BambuMQTTClient, KProfile, NozzleInfo
from backend.app.services.calibration_constants import CaliMode
from backend.app.services.calibration_mode_registry import ModeState, get_mode_state
from backend.app.services.printer_capabilities import compute_calibration_supports

BS_FILAMENT_KEYS = [
    "tray_id",
    "extruder_id",
    "bed_temp",
    "filament_id",
    "setting_id",
    "nozzle_temp",
    "ams_id",
    "slot_id",
    "nozzle_id",
    "nozzle_diameter",
    "max_volumetric_speed",
]


@pytest.fixture
def client():
    c = BambuMQTTClient(ip_address="192.168.1.100", serial_number="TESTAUTOPA1", access_code="12345678")
    c._client = MagicMock()
    c.state.connected = True
    return c


def _sent(c) -> dict:
    args, _ = c._client.publish.call_args
    return json.loads(args[1])


def _state(*nozzles: tuple[str, str, str], kprofiles: list | None = None):
    return SimpleNamespace(
        nozzles=[NozzleInfo(nozzle_type=t, nozzle_flow=f, nozzle_diameter=d) for t, f, d in nozzles],
        kprofiles=kprofiles or [],
    )


def _check(state, *, model="X1C", count=1, diameter=0.4, volume="standard", filaments=None, rack=False):
    check_auto_pa_start(
        state=state,
        model=model,
        extruder_count=count,
        nozzle_diameter=diameter,
        nozzle_volume_type=volume,
        filaments=filaments or [{"filament_id": "GFA00", "extruder_id": 0}],
        direct_rack=rack,
    )


def _refused(code: str, **kwargs) -> AutoPaRefused:
    with pytest.raises(AutoPaRefused) as exc:
        _check(**kwargs)
    assert exc.value.code == code
    return exc.value


# ---------- the command ----------


def test_extrusion_cali_is_bs_command_key_for_key(client):
    ok, seq = client.extrusion_cali_start(
        nozzle_diameter=0.4,
        cali_mode=0,
        filaments=[
            {
                "tray_id": 2,
                "extruder_id": 0,
                "bed_temp": 55,
                "filament_id": "GFA00",
                "setting_id": None,
                "nozzle_temp": 220,
                "ams_id": 0,
                "slot_id": 2,
                "nozzle_id": "HS00-0.4",
                "nozzle_diameter": "0.4",
                "max_volumetric_speed": 21.0,
                # Ours, never the printer's: the save baseline and a rack hotend.
                "flow_rate": 0.98,
                "nozzle_pos": 16,
            }
        ],
    )
    assert ok and seq
    msg = _sent(client)["print"]
    assert msg["command"] == "extrusion_cali"
    assert msg["mode"] == 0
    assert msg["nozzle_diameter"] == "0.4"
    assert msg["sequence_id"] == seq
    entry = msg["filaments"][0]
    assert list(entry) == BS_FILAMENT_KEYS
    # std::to_string(float) — six decimals; setting_id is a string.
    assert entry["max_volumetric_speed"] == "21.000000"
    assert entry["setting_id"] == ""
    assert client.state.extrusion_cali_kind == "pa"


def test_top_level_diameter_uses_bs_stringifier(client):
    client.extrusion_cali_start(nozzle_diameter=0.6000001, cali_mode=0, filaments=[{"tray_id": 0}])
    assert _sent(client)["print"]["nozzle_diameter"] == "0.6"


# ---------- the method: fun bit 40 ----------


def test_fun_bit_40_is_parsed(client):
    client._process_message({"print": {"gcode_state": "IDLE", "fun": f"{(1 << 40) | (1 << 7):X}"}})
    assert client.state.is_support_new_auto_cali is True
    assert client.state.is_support_pa_calibration is True
    client._process_message({"print": {"gcode_state": "IDLE", "fun": f"{1 << 7:X}"}})
    assert client.state.is_support_new_auto_cali is False


def _cap_state(**kw):
    return SimpleNamespace(
        **{
            "is_support_pa_calibration": True,
            "is_support_auto_flow_calibration": True,
            "is_support_new_auto_cali": False,
            "nozzles": [NozzleInfo(), NozzleInfo()],
            "firmware_version": None,
            **kw,
        }
    )


@pytest.mark.parametrize(
    ("model", "pa", "bit40", "method"),
    [
        ("X1C", True, False, "auto"),  # classic: X1 series
        ("A1", True, False, "auto"),  # classic: an i3 printer
        ("X2D", True, True, "new_auto"),  # bit 40 picks Studio's newer method
        ("X1C", True, True, "new_auto"),
        ("H2D", True, False, None),  # neither X1 nor i3: Studio's classic branch does nothing
        ("X1C", False, False, None),  # the button shows on the live flag alone
    ],
)
def test_method_is_studios_rule(model, pa, bit40, method):
    state = _cap_state(is_support_pa_calibration=pa, is_support_new_auto_cali=bit40)
    assert auto_pa_gate.auto_pa_method(state, model) == method
    caps = compute_calibration_supports(state, model)
    assert caps["pa_auto"] is (method is not None)
    assert caps["pa_auto_method"] == method


def test_newer_method_not_offered_on_a_rack_yet():
    state = _cap_state(is_support_new_auto_cali=True)
    assert compute_calibration_supports(state, "H2C")["pa_auto"] is False  # nozzle rack
    assert compute_calibration_supports(state, "X2D", direct_rack=True)["pa_auto"] is False
    assert compute_calibration_supports(state, "X2D")["pa_auto_method"] == "new_auto"


def test_auto_pa_mode_is_in_production():
    assert get_mode_state(CaliMode.AUTO_PA_LINE) == ModeState.PRODUCTION


# ---------- Studio's checks, in its order ----------


def test_standard_x1_start_passes():
    _check(_state(("hardened_steel", "", "0.4")))


@pytest.mark.parametrize("volume", ["tpu_high_flow", "tpu285"])
def test_tpu_volume_type_refused_first(volume):
    _refused("auto_pa_tpu_nozzle", state=_state(("", "", "0.4")), volume=volume)


@pytest.mark.parametrize("filament_id", ["GFU03", "GFU04"])
def test_soft_tpu_filament_refused(filament_id):
    _refused(
        "auto_pa_soft_tpu",
        state=_state(("", "", "0.4")),
        filaments=[{"filament_id": filament_id, "extruder_id": 0}],
    )


def test_extruder_the_printer_lacks_refused():
    err = _refused(
        "auto_pa_extruder_mismatch",
        state=_state(("", "", "0.4"), ("", "", "0.4")),
        count=2,
        filaments=[{"filament_id": "GFA00", "extruder_id": 2}],
    )
    assert err.detail()["extruder_id"] == 2


def test_x2d_bowden_is_physical_extruder_0():
    # BS to_logical_extruder_id: on two extruders physical 0 is logical 1 — the
    # X2D machine profile's "Bowden".
    assert auto_pa_gate.to_logical_extruder_id(2, 0) == 1
    assert auto_pa_gate.to_logical_extruder_id(2, 1) == 0
    assert auto_pa_gate.extruder_type("X2D", 2, 0) == "Bowden"
    assert auto_pa_gate.extruder_type("X2D", 2, 1) == "Direct Drive"
    assert auto_pa_gate.extruder_type("H2D", 2, 0) == "Direct Drive"
    nozzles = _state(("", "", "0.4"), ("", "", "0.4"))
    _refused("auto_pa_bowden", state=nozzles, model="X2D", count=2)
    _check(nozzles, model="X2D", count=2, filaments=[{"filament_id": "GFA00", "extruder_id": 1}])


def test_0_2_nozzle_refused():
    _refused("auto_pa_nozzle_0_2", state=_state(("", "", "0.2")), diameter=0.2)


def test_selected_diameter_must_be_fitted():
    _refused("auto_pa_nozzle_diameter_mismatch", state=_state(("", "", "0.6")))
    # A diameter the printer never reported is not a proven mismatch.
    _check(_state(("", "", "")))


def test_unset_nozzle_refused():
    # BS turns the flow type to NONE only for "N/A" (our material "undefine").
    _refused("auto_pa_nozzle_not_set", state=_state(("undefine", "", "0.4")))


def test_volume_type_must_be_fitted_unless_hybrid():
    fitted_high_flow = _state(("hardened_steel", "high_flow", "0.4"))
    _refused("auto_pa_nozzle_type_mismatch", state=fitted_high_flow)
    _check(fitted_high_flow, volume="high_flow")
    _check(fitted_high_flow, volume="hybrid")


def test_direct_rack_skips_fitted_nozzle_checks():
    # The rack's hotend was asked by calibration_hotend_refusal already.
    _check(_state(("", "", "0.6")), rack=True)
    _refused("auto_pa_nozzle_0_2", state=_state(("", "", "0.6")), diameter=0.2, rack=True)


# ---------- the 16-results question ----------


def _kp(diameter: str) -> KProfile:
    return KProfile(
        slot_id=0,
        extruder_id=0,
        nozzle_id="HS00-0.4",
        nozzle_diameter=diameter,
        filament_id="GFA00",
        name="x",
        k_value="0.02",
    )


def test_history_full_outside_x1_asks():
    full = _state(kprofiles=[_kp("0.4")] * 16 + [_kp("0.6")])
    with pytest.raises(AutoPaRefused) as exc:
        check_pa_history_room(state=full, model="P1S", nozzle_diameter=0.4, allow_full=False)
    assert exc.value.code == "pa_history_full"
    # "Continue anyway", another diameter, room left, or the X1 series: no question.
    check_pa_history_room(state=full, model="P1S", nozzle_diameter=0.4, allow_full=True)
    check_pa_history_room(state=full, model="P1S", nozzle_diameter=0.6, allow_full=False)
    check_pa_history_room(state=_state(kprofiles=[_kp("0.4")] * 15), model="P1S", nozzle_diameter=0.4, allow_full=False)
    check_pa_history_room(state=full, model="X1C", nozzle_diameter=0.4, allow_full=False)


def test_every_refusal_has_a_sentence():
    for code in auto_pa_gate.AUTO_PA_MESSAGES:
        body = AutoPaRefused(code).detail()
        assert body == {"error": code, "message": auto_pa_gate.AUTO_PA_MESSAGES[code]}
