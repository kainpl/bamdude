"""N01 stage C on H3C (N10) / P3C (N11): slot commands, drying, K-profiles, calibration, warnings — as Bambu Studio.

Every rule here is code parity with Bambu Studio v02.09.01.70 / v02.09.02.62
(no hardware), each test naming the Studio site it mirrors.
"""

from __future__ import annotations

import copy
import io
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.services import filament_dev_params
from backend.app.services.bambu_mqtt import BambuMQTTClient, KProfile
from backend.app.services.printer_feed_snapshot import snapshot_from_state
from backend.app.utils.direct_rack import (
    FilamentChange,
    RackHotend,
    RackState,
    TrayFacts,
    change_filament_fields,
    dryable_zone,
    drying_fields,
    lift_rack_drying,
    manual_step_prompt,
    rfid_read_target,
    slot_actions,
)
from backend.app.utils.tray_ids import AmsType, TrayLayout
from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME, P3C_FRAME

H3C = TrayLayout(units=((32, AmsType.ZMULTI_A), (0, AmsType.N3F)), direct_rack=True, rack_size=9)
P3C = TrayLayout(units=((33, AmsType.ZMULTI_B),), direct_rack=True, rack_size=7)


class _Recorder:
    def __init__(self):
        self.sent: list[dict] = []

    def publish(self, topic, payload, qos=0):
        self.sent.append(json.loads(payload))


def _client(frame, model, serial="H3CC0001") -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="192.0.2.30", serial_number=serial, access_code="x", model=model)
    client._process_message({"print": copy.deepcopy(frame)})
    client._client = _Recorder()
    client.state.connected = True
    return client


@pytest.fixture
def h3c():
    return _client(H3C_FRAME, "H3C")


@pytest.fixture
def p3c():
    return _client(P3C_FRAME, "P3C", serial="P3CC0001")


def _hotend(addr, **kw):
    return RackHotend(addr=addr, exists=True, diameter=0.4, flow="standard", **kw)


# --- the wire of ams_change_filament (AFH/PageFilament.cpp, ConnectedSlots) ---------------------


@pytest.mark.parametrize(
    ("tray", "load", "expected"),
    [
        (34, True, {"ams_id": 32, "target": 32, "slot_id": 6}),
        (34, False, {"ams_id": 32, "target": 255, "slot_id": 249}),
        (252, True, {"ams_id": 252, "target": 252, "slot_id": 0}),
        (252, False, {"ams_id": 252, "target": 255, "slot_id": 255}),
        # A bound sub-AMS tray (unit 0 slot 2): load as command_ams_change_filament, unload 255 - k.
        (2, True, {"ams_id": 0, "target": 2, "slot_id": 2}),
        (2, False, {"ams_id": 0, "target": 255, "slot_id": 253}),
    ],
)
def test_change_filament_fields(tray, load, expected):
    assert change_filament_fields(tray, H3C, load=load) == expected


def test_change_filament_fields_are_none_off_a_rack():
    assert change_filament_fields(2, TrayLayout(units=((0, AmsType.AMS),)), load=True) is None


def test_a_load_carries_the_slot_temperatures_and_extruder_0(h3c):
    h3c.state.feed_telemetry.units[32]["tray"][5].update({"nozzle_temp_min": 190, "nozzle_temp_max": 230})
    assert h3c.ams_load_filament(33) is True
    cmd = h3c._client.sent[-1]["print"]
    assert (cmd["extruder_id"], cmd["tar_temp"]) == (0, 210)
    assert "temper_check" not in cmd
    assert h3c.ams_load_filament(33, temper_check=False) is True
    assert h3c._client.sent[-1]["print"]["temper_check"] is False


def test_an_unload_without_a_tray_takes_the_toolhead_s(h3c):
    """Studio has no such door; upstream's: the tray ``tray_now`` names (H3C_FRAME: AMS 3H slot 6)."""
    assert h3c.direct_rack_source_now() == 34
    assert h3c.ams_unload_filament() is True
    assert h3c._client.sent[-1]["print"]["slot_id"] == 255 - 6


def test_ams_control_takes_abort(h3c):
    assert h3c.ams_control("abort") is True
    assert h3c._client.sent[-1]["print"]["param"] == "abort"


# --- the per-tray verdicts (ConnectedSlots/ViewModelState.cpp, AFH/PageHotend.cpp) ---------------


def _actions(rack, trays, **kw):
    kw.setdefault("printer_busy", False)
    kw.setdefault("change", FilamentChange())
    kw.setdefault("rfid_tpu_supported", False)
    return slot_actions(rack, H3C, trays, **kw)


def test_a_rack_slot_loads_and_its_loaded_slot_unloads():
    rack = RackState(hotends=(_hotend(1), _hotend(2, inlet_loaded=True, slot_now=30)), known=True)
    out = _actions(rack, {29: TrayFacts(True, True), 30: TrayFacts(True, True)})
    assert out[29].can_load and out[29].unload_refusal == "not_in_hotend"
    assert out[30].load_refusal == "already_loaded" and out[30].can_unload
    assert (out[29].print_tool, out[30].print_tool) == (2, 3)


@pytest.mark.parametrize(
    ("hotend", "code"),
    [
        (RackHotend(addr=1, exists=False), "no_hotend"),
        (RackHotend(addr=1, exists=False, detached=True), "hotend_detached"),
        (_hotend(1, health=1), "hotend_error"),
        (_hotend(1, health=2), "hotend_unknown"),
        (RackHotend(addr=1, exists=True, is_hotend=False), "not_a_hotend"),
    ],
)
def test_the_hotend_decides_first(hotend, code):
    out = _actions(RackState(hotends=(hotend,), known=True), {29: TrayFacts(True, True)})
    assert out[29].load_refusal == code


def test_the_rack_reading_or_moving_the_hotend_blocks_it():
    reading = RackState(hotends=(_hotend(1),), known=True, reading_flag=0x11)
    assert _actions(reading, {29: TrayFacts(True, True)})[29].load_refusal == "hotend_busy"
    taking = RackState(hotends=(_hotend(1),), known=True, job=1, job_src=0x11)
    assert _actions(taking, {29: TrayFacts(True, True)})[29].load_refusal == "hotend_busy"


def test_busy_changing_unknown_and_empty():
    rack = RackState(hotends=(_hotend(1),), known=True)
    assert _actions(rack, {29: TrayFacts(True, True)}, printer_busy=True)[29].load_refusal == "printer_busy"
    changing = FilamentChange(active=True, slots=frozenset({30}))
    assert _actions(rack, {29: TrayFacts(True, True)}, change=changing)[29].load_refusal == "filament_change_running"
    assert _actions(rack, {29: TrayFacts(True, False)})[29].load_refusal == "unknown_filament"
    assert _actions(rack, {29: TrayFacts(False, False)})[29].load_refusal == "slot_empty"


def test_an_input_is_read_only_for_a_tpu285_hotend_with_its_rack_slot_empty():
    tpu = RackState(hotends=(RackHotend(addr=7, exists=True, flow="tpu285", diameter=0.4),), known=True)
    trays = {248: TrayFacts(True, False), 35: TrayFacts(False, False)}
    assert _actions(tpu, trays)[248].read_refusal == "rfid_external_not_tpu"  # no info bit 33
    out = _actions(tpu, trays, rfid_tpu_supported=True)
    assert out[248].can_read
    assert out[248].load_refusal == "awaiting_tpu_read"
    occupied = {248: TrayFacts(True, False), 35: TrayFacts(True, True)}
    assert _actions(tpu, occupied, rfid_tpu_supported=True)[248].read_refusal == "rfid_inlet_occupied"


def test_the_status_carries_the_verdicts(h3c):
    from backend.app.services import direct_rack_actions

    fields = direct_rack_actions.status_fields(h3c)
    by_tray = {a["tray"]: a for a in fields["rack_slot_actions"]}
    assert 34 in by_tray and by_tray[34]["print_tool"] == 7
    assert fields["filament_change"] is None


def test_rfid_read_target():
    rack = RackState(hotends=(RackHotend(addr=7, exists=True, flow="tpu285"),), known=True)
    assert rfid_read_target(rack, H3C, 32, 3) == (32, 3, 0)
    assert rfid_read_target(rack, H3C, 255, 3) == (32, 7, 1)  # input 248 → PrintTool 8's rack slot 7
    assert rfid_read_target(rack, TrayLayout(units=((0, AmsType.AMS),)), 0, 1) is None


def test_read_all_is_an_ams_3p_s(p3c, h3c):
    assert p3c.ams_read_all_rfid(33) is True
    assert p3c._client.sent[-1]["print"] == {
        "command": "ams_get_slots_rfid",
        "sequence_id": p3c._client.sent[-1]["print"]["sequence_id"],
        "ams_id": 33,
        "mode": 1,
    }
    assert h3c.ams_read_all_rfid(32) is False


# --- the hand-step prompts (BuilderFilamentChangeStatus.cpp:110-166) ------------------------------


def test_manual_step_prompts():
    rack_a = RackState(hotends=(_hotend(1),), known=True, rack_type=1)
    rack_b = RackState(hotends=(_hotend(1),), known=True, rack_type=2)
    assert manual_step_prompt(0x04, 29, H3C, rack_a) == ("pull_slot", 2)
    assert manual_step_prompt(0x05, 29, H3C, rack_a) is None  # the AMS 3H feeds by itself
    assert manual_step_prompt(0x05, 254, H3C, rack_a) == ("push_hotend", 2)
    assert manual_step_prompt(0x04, 254, H3C, rack_a) == ("pull_hotend", 2)
    assert manual_step_prompt(0x05, 38, P3C, rack_b) == ("push_slot", 2)


def test_the_filament_change_is_read_from_the_frame(h3c):
    h3c.state.enable_np = True
    h3c._process_message(
        {
            "print": {
                "device": {"extruder": {"state": 1 << 19, "info": [{"id": 0, "stat": 0x05}]}},
                "ams": {"csl": [(32 << 8) | 2], "stat": 1},
            }
        }
    )
    change = h3c.filament_change()
    assert change.active and change.slots == frozenset({30}) and change.abnormal and change.step == 0x05


# --- drying (AMSDryControl.cpp, DevFilaSystemCtrl.cpp, BS62 DevDryer.cpp) ------------------------


def test_the_dryable_zone_is_the_two_slot_one():
    unit = {"zone_info": [{"zone_id": 1, "zone_slots": [0, 1, 2]}, {"zone_id": 0, "zone_slots": [5, 7]}]}
    assert dryable_zone(unit)[:2] == (0, [5, 7])
    assert dryable_zone({"zone_info": [{"zone_id": 0, "zone_slots": [0, 1, 2]}]}) is None


def test_the_ht_module_is_lifted_onto_the_ams_3p():
    unit = {"id": 33}
    lift_rack_drying(unit, AmsType.ZMULTI_B, {"remain_time": 90, "state": 2 << 2, "forbid_reason": [6]})
    assert (unit["ht_dryer"], unit["dry_zone_slots"], unit["dry_time"], unit["dry_status"]) == (True, [1, 3], 90, 2)
    assert unit["dry_sf_reason"] == [6]
    assert drying_fields(AmsType.ZMULTI_B, unit, start=True) == {"zone_id": 0, "is_ht": 1}
    assert drying_fields(AmsType.ZMULTI_B, unit, start=False) == {"is_ht": 1}
    assert drying_fields(AmsType.ZMULTI_B, {"id": 33}, start=True) == {}


def test_drying_ceilings_and_dryers():
    from backend.app.services import drying_preflight

    assert drying_preflight.max_temp_for(None, 32) == 85
    assert drying_preflight.max_temp_for(None, 33) == 75
    assert drying_preflight.max_temp_for(None, 128) == 85
    assert drying_preflight.max_temp_for(None, 0) == 65
    zoned = {"id": 32, "info": "6", "zone_info": [{"zone_id": 0, "zone_slots": [5, 7]}]}
    assert drying_preflight.has_dryer(zoned)
    assert not drying_preflight.has_dryer({"id": 33, "info": "7"})
    assert drying_preflight.duration_in_range(72) and not drying_preflight.duration_in_range(73)


def test_the_drying_cooling_temp_is_the_preset_s_softening():
    unit = {"tray": [{"id": 5, "tray_type": "PETG", "tray_info_idx": "GFG02"}], "dry_zone_slots": [5, 7]}
    assert BambuMQTTClient._drying_cooling_temp(unit, AmsType.ZMULTI_A, "PETG") == 75
    # No tray preset: Bambu PLA Basic's (BS62 FALLBACK_FILAMENT_ID).
    assert BambuMQTTClient._drying_cooling_temp({}, AmsType.ZMULTI_A, "PLA") == 65


# --- Studio's filament presets (DevUtilBackend.cpp, BS62 DevDryer.cpp, check_chamber_soft_temp) ---


def test_the_filament_table_lookup_is_studio_s():
    assert filament_dev_params.vitrification("GFA00") == 45
    assert filament_dev_params.vitrification("not-a-preset") == 43
    assert filament_dev_params.chamber_limit(None) == 38
    assert filament_dev_params.drying_defaults("not-a-preset", AmsType.ZMULTI_A) == filament_dev_params.drying_defaults(
        "GFA00", AmsType.ZMULTI_A
    )
    assert filament_dev_params.preset_type("GFG02") == "PETG"
    assert "PA" in filament_dev_params.high_temp_filament_types()


# --- K-profiles (DevCalib.cpp, DeviceManager.cpp:2113-2233) ----------------------------------------


def test_a_row_s_nozzle_pos_is_normalised_to_the_mounted_hotend(h3c):
    # H3C_FRAME mounts the hotend of dock 6 (nozzle entry id 0).
    assert h3c._entry_nozzle_pos({"nozzle_pos": 0}) == 0x16
    assert h3c._entry_nozzle_pos({"nozzle_pos": 0x13}) == 0x13
    assert h3c._entry_nozzle_pos({}) == -1


@pytest.mark.asyncio
async def test_a_rack_reads_its_table_whole_and_it_replaces_every_diameter(h3c):
    import asyncio

    h3c._kprofiles_by_nozzle = {"0.6": [KProfile(1, 0, "HS00-0.6", "0.6", "GFA00", "old", "0.02")]}
    task = asyncio.create_task(h3c.get_kprofiles("0.4", timeout=2.0, max_retries=1))
    await asyncio.sleep(0.05)
    request = h3c._client.sent[-1]["print"]
    assert request["command"] == "extrusion_cali_get" and "nozzle_diameter" not in request
    h3c._handle_kprofile_response(
        {
            "command": "extrusion_cali_get",
            "sequence_id": request["sequence_id"],
            "filaments": [
                {
                    "cali_idx": 3,
                    "nozzle_id": "HS00-0.4",
                    "nozzle_diameter": "0.4",
                    "filament_id": "GFA00",
                    "name": "a",
                    "k_value": "0.02",
                    "nozzle_pos": 0x12,
                    "nozzle_sn": "SN2",
                },
            ],
        }
    )
    rows = await task
    assert [(r.slot_id, r.nozzle_pos, r.nozzle_sn) for r in rows] == [(3, 0x12, "SN2")]
    assert set(h3c._kprofiles_by_nozzle) == {"0.4"}  # the 0.6 table the full read did not name is gone
    assert h3c.state.kprofiles_complete is True


def test_k_writes_carry_the_rack_hotend(h3c):
    assert h3c.set_kprofile("GFA00", "a", "0.02", nozzle_pos=0x12, nozzle_sn="SN2")
    entry = h3c._client.sent[-1]["print"]["filaments"][0]
    assert (entry["nozzle_pos"], entry["nozzle_sn"]) == (0x12, "SN2")
    assert h3c.delete_kprofile(3, "GFA00", "HS00-0.4", nozzle_pos=0x12, nozzle_sn="SN2")
    cmd = h3c._client.sent[-1]["print"]
    assert (cmd["nozzle_pos"], cmd["nozzle_sn"]) == (0x12, "SN2")
    assert h3c.set_kprofile("GFA00", "b", "0.02")
    assert "nozzle_pos" not in h3c._client.sent[-1]["print"]["filaments"][0]


def test_extrusion_cali_set_takes_studio_s_shape(h3c):
    assert h3c.extrusion_cali_set(
        35,
        0.02,
        nozzle_diameter="0.4",
        filament_id="GFU99",
        name="t",
        nozzle_id="HT00-0.4",
        n_coef="0.0",
        nozzle_pos=0x17,
        nozzle_sn="SN7",
    )
    entry = h3c._client.sent[-1]["print"]["filaments"][0]
    assert (entry["tray_id"], entry["ams_id"], entry["slot_id"], entry["nozzle_id"], entry["n_coef"]) == (
        35,
        32,
        7,
        "HT00-0.4",
        "0.0",
    )
    assert (entry["nozzle_pos"], entry["nozzle_sn"]) == (0x17, "SN7")


def test_the_slot_nozzle_of_a_rack_names_its_hotend_s_flow(h3c):
    from backend.app.utils.slot_nozzle import slot_nozzle

    tpu = slot_nozzle(h3c.state, 32, 7)  # PrintTool 8: HT01 (TPU285)
    assert (tpu.flow, tpu.addr, tpu.nozzle_pos) == ("tpu285", 7, 0x17)
    wide = slot_nozzle(h3c.state, 32, 8)
    assert (wide.diameter, wide.flow) == ("0.6", "standard")


def test_the_card_s_k_is_the_slot_hotend_s(h3c):
    from backend.app.utils.kprofile_lookup import build_slot_k_resolver

    h3c.state.kprofiles = [
        KProfile(4, 0, "HS00-0.4", "0.4", "GFA00", "std", "0.020"),
        KProfile(4, 0, "HS00-0.6", "0.6", "GFA00", "wide", "0.030"),
    ]
    resolve = build_slot_k_resolver(h3c.state)
    assert resolve(4, 32, 0) == 0.020
    assert resolve(4, 32, 8) == 0.030  # PrintTool 9 holds a 0.6


# --- the send warnings (SelectMachine.cpp) ---------------------------------------------------------


def test_the_send_warnings():
    from backend.app.services.filament_routing import rack_send_notices
    from backend.app.services.printer_feed_snapshot import FeedSource

    rack = RackState(
        hotends=(
            _hotend(5, engagement=1),
            # On the toolhead: its suspect engagement is not warned (Studio reads the rack map),
            # and the unknown filament at its inlet may soften.
            _hotend(0, engagement=1, mounted=True, inlet_loaded=True, slot_now=30),
        ),
        known=True,
    )
    snapshot = SimpleNamespace(
        layout=H3C, rack=rack, model="H3C", door_open=True, chamber_temp=39.0, sources=(), direct_rack=True
    )
    plan = {
        1: FeedSource(id=33, kind="ams", material="TPU", rack_addr=5),
        2: FeedSource(id=28, kind="ams", material="PA", rack_addr=0),
    }
    requirements = SimpleNamespace(
        used_filaments=({"slot_id": 1, "type": "TPU"}, {"slot_id": 2, "type": "PA"}),
        chamber_temperatures=(0, 60),
        filament_count=2,
    )
    codes = {n["code"]: n for n in rack_send_notices(plan, snapshot, requirements)}
    assert codes["rack_feed_suspect"]["print_tools"] == "6"  # the mounted PrintTool 1 is skipped (Studio)
    assert codes["tpu_slip_on_tool_change"]["print_tool"] == 6
    assert codes["high_temp_door_open"]["filaments"] == "PA"
    assert codes["unknown_filament_may_soften"]["source"] == "AMS-3H 3"


# --- calibration (CalibrationWizard*.cpp, CalibUtils.cpp) ------------------------------------------


def test_the_calibration_3mf_is_pinned_to_the_rack_hotend():
    from backend.app.services.calib_3mf_writer import pin_direct_rack_nozzle

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "Metadata/project_settings.config", json.dumps({"nozzle_diameter": ["0.4"], "filament_colour": ["#FFF"]})
        )
        zf.writestr("3D/3dmodel.model", "<model/>")
    pinned = pin_direct_rack_nozzle(buf.getvalue(), addr=7, volume_type="tpu285")
    config = json.loads(zipfile.ZipFile(io.BytesIO(pinned)).read("Metadata/project_settings.config"))
    assert config["nozzle_volume_type"] == ["TPU285"]
    assert (config["filament_map"], config["filament_volume_map"]) == (["1"], ["4"])
    assert (config["filament_map_mode"], config["filament_nozzle_map"]) == ("Nozzle Manual", ["7"])
    assert zipfile.ZipFile(io.BytesIO(pinned)).read("3D/3dmodel.model") == b"<model/>"


def test_the_tpu285_nozzle_id():
    from backend.app.services.calibration_constants import NozzleVolumeType, generate_nozzle_id
    from backend.app.services.calibration_service import parse_nozzle_vol_type

    assert generate_nozzle_id(NozzleVolumeType.TPU285, 0.4) == "HT00-0.4"
    assert parse_nozzle_vol_type("HT00-0.4") == "tpu285"


@pytest.mark.asyncio
async def test_a_flow_result_is_kept_and_never_written_as_a_k_value(db_session, printer_factory, monkeypatch):
    """Studio stores a flow ratio in the filament preset and sends nothing (``FlowRateWizard::on_cali_save``)."""
    from backend.app.models.calibration_session import CalibrationSession
    from backend.app.services import calibration_service
    from backend.app.services.calibration_service import CalibrationService, ResultPayload

    printer = await printer_factory(model="X1C")
    client = MagicMock()
    client.state.connected = True
    monkeypatch.setattr(calibration_service.printer_manager, "get_client", lambda _pid: client)
    session = CalibrationSession(
        printer_id=printer.id,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        status="awaiting_user_input",
        stage=1,
        filaments_json=json.dumps([{"tray_id": 6, "ams_id": 1, "slot_id": 2, "filament_id": "GFA00"}]),
    )
    db_session.add(session)
    await db_session.commit()
    row = await CalibrationService().save_result(db=db_session, session=session, payload=ResultPayload(flow_ratio=0.97))
    assert row.flow_ratio == 0.97
    assert not client.extrusion_cali_set.called and not client.extrusion_cali_sel.called


@pytest.mark.asyncio
async def test_a_saved_k_is_selected_on_its_slot_within_the_unit(db_session, printer_factory, monkeypatch):
    """``extrusion_cali_sel`` takes the slot within the unit: AMS 2 slot 3 is 2, not its global tray 6."""
    from backend.app.models.calibration_session import CalibrationSession
    from backend.app.services import calibration_service
    from backend.app.services.calibration_service import CalibrationService, ResultPayload

    printer = await printer_factory(model="X1C")
    client = MagicMock()
    client.state.connected = True
    client.extrusion_cali_sel.return_value = True
    monkeypatch.setattr(calibration_service.printer_manager, "get_client", lambda _pid: client)
    session = CalibrationSession(
        printer_id=printer.id,
        cali_mode="pa_line",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="high_flow",
        extruder_id=0,
        status="awaiting_user_input",
        stage=1,
        filaments_json=json.dumps([{"tray_id": 6, "ams_id": 1, "slot_id": 2, "filament_id": "GFA00"}]),
    )
    db_session.add(session)
    await db_session.commit()
    await CalibrationService().save_result(
        db=db_session, session=session, payload=ResultPayload(pa_k_value=0.03, cali_idx=5, name="k")
    )
    sent = client.extrusion_cali_set.call_args.kwargs
    assert (sent["nozzle_id"], sent["n_coef"]) == ("HH00-0.4", "0.0")
    assert client.extrusion_cali_sel.call_args.kwargs["tray_id"] == 2


# --- the migration (m277) ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m277_adds_the_provenance_columns_and_repeats_safely(tmp_path):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from backend.app.migrations import m277_kprofile_rack_hotend as m277

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'm277.db'}")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE filament_calibration (id INTEGER PRIMARY KEY, name VARCHAR(120))"))
        await m277.upgrade(conn)
        await m277.replay(conn)
        columns = {row[1] for row in (await conn.execute(text("PRAGMA table_info(filament_calibration)"))).all()}
    await engine.dispose()
    assert {"nozzle_pos", "nozzle_sn"} <= columns


def test_a_snapshot_keeps_the_door_and_the_chamber(h3c):
    h3c.state.door_open = True
    h3c.state.temperatures["chamber"] = 35.0
    snap = snapshot_from_state(1, "H3C", h3c.state)
    assert (snap.door_open, snap.chamber_temp) == (True, 35.0)


def test_the_k_profile_list_names_the_rack_s_print_tools(monkeypatch):
    """Studio's history tabs "All, 1..N" count the rack's PrintTools (``GetTotalRackNozzleCount``); 0 elsewhere."""
    from backend.app.api.routes import kprofiles
    from backend.app.services import printer_manager as pm_module
    from backend.app.utils.tray_ids import NO_LAYOUT

    layouts = {1: H3C, 2: P3C, 3: NO_LAYOUT}
    monkeypatch.setattr(pm_module.printer_manager, "tray_layout", lambda printer_id, *a: layouts[printer_id])
    assert [kprofiles._print_tool_count(i) for i in (1, 2, 3)] == [9, 7, 0]
