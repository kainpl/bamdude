"""Bambu Studio's newer automatic Flow Dynamics method (``CALI_METHOD_NEW_AUTO``) — a print the printer measures.

Pinned to Bambu Studio v02.09.01.70 (``calib_generic_auto_pa_cali``,
``set_for_auto_pa_model_and_config``, ``process_and_store_3mf``, ``send_to_print``)
and to the owner's X2D capture of 2026-12-03 (research-artifacts/auto-pa-x2d-capture-2026-12-03):
the print goes as ``auto_pa_line_calib_mode.gcode.3mf``, the result comes back with ``tray_id -1``.
"""

from __future__ import annotations

import io
import json
import re
import threading
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.services import auto_pa_gate
from backend.app.services.calib_auto_pa_line import (
    AutoPaFilament,
    _model_bbox_xy,
    apply_auto_pa_process_overrides,
    build_auto_pa_line_3mf,
    filament_max_volumetric_speed,
    find_optimal_pa_speed,
    object_outer_wall_speeds,
    process_variant_index,
)
from backend.app.services.calibration_service import ASSET_ROOT

DUAL = ASSET_ROOT / "pressure_advance" / "auto_pa_line_dual.3mf"
SINGLE = ASSET_ROOT / "pressure_advance" / "auto_pa_line_single.3mf"


# ---------- which template object a tray prints on ----------


@pytest.mark.parametrize(
    ("count", "extruder", "slot", "index"),
    [
        (1, 0, 0, 0),
        (1, 0, 3, 3),
        (2, 1, 0, 0),  # deputy (left): rows 0..3 — the owner's X2D run
        (2, 1, 2, 2),
        (2, 0, 0, 4),  # MAIN extruder (physical 0): rows 4..7
        (2, 0, 3, 7),
    ],
)
def test_model_index_is_studios_combobox_position(count, extruder, slot, index):
    assert auto_pa_gate.new_auto_model_index(extruder_count=count, extruder_id=extruder, slot_position=slot) == index


def test_template_per_extruder_count_and_racks_not_yet():
    assert auto_pa_gate.new_auto_asset(1) == "auto_pa_line_single.3mf"
    assert auto_pa_gate.new_auto_asset(2) == "auto_pa_line_dual.3mf"
    assert auto_pa_gate.new_auto_unsupported_layout("H2C", False)
    assert auto_pa_gate.new_auto_unsupported_layout("X2D", True)
    assert not auto_pa_gate.new_auto_unsupported_layout("X2D", False)


# ---------- Studio's numbers ----------


def test_optimal_speed_is_find_optimal_pa_speed():
    # 0.4 nozzle: line 0.45, layer 0.2 -> 0.0814 mm3/mm; 12 mm3/s caps it at 147.
    assert find_optimal_pa_speed(200, 12, 0.45, 0.2) == 147
    # Never below Studio's suggested 100 unless the filament caps it lower.
    assert find_optimal_pa_speed(60, 40, 0.45, 0.2) == 100
    assert find_optimal_pa_speed(60, 4, 0.45, 0.2) == 49


def test_process_overrides_are_suggested_config_calib_pa_pattern():
    out = json.loads(apply_auto_pa_process_overrides(json.dumps({"brim_type": "auto_brim"}), nozzle_diameter=0.4))
    assert out["initial_layer_print_height"] == "0.25"
    assert out["layer_height"] == "0.2"
    assert out["initial_layer_speed"] == ["30"]
    assert out["line_width"] == "0.45"
    assert out["initial_layer_line_width"] == "0.56"
    assert (out["skirt_loops"], out["wall_loops"], out["brim_type"]) == ("0", "3", "no_brim")
    assert (out["wall_generator"], out["enable_prime_tower"], out["enable_wrapping_detection"]) == ("arachne", "0", "0")
    small = json.loads(apply_auto_pa_process_overrides("{}", nozzle_diameter=0.2))
    assert small["initial_layer_print_height"] == "0.2"


def test_speed_lands_on_the_extruders_variant():
    process = {
        "outer_wall_speed": ["200", "210", "220", "230"],
        "print_extruder_variant": ["Direct Drive Standard", "Direct Drive High Flow"] * 2,
        "print_extruder_id": ["1", "1", "2", "2"],
    }
    assert (
        process_variant_index(process, logic_extruder_id=1, extruder_type="Direct Drive", volume_type="high_flow") == 3
    )
    speeds = object_outer_wall_speeds(
        process,
        logic_extruder_id=0,
        extruder_type="Direct Drive",
        volume_type="standard",
        max_volumetric_speed=12,
        line_width=0.45,
        layer_height=0.2,
    )
    assert speeds == ["147", "210", "220", "230"]


def test_filament_speed_from_the_preset_variant():
    filament = {
        "filament_max_volumetric_speed": ["18", "25"],
        "filament_extruder_variant": ["Direct Drive Standard", "Direct Drive High Flow"],
    }
    assert filament_max_volumetric_speed(filament, extruder_type="Direct Drive", volume_type="high_flow") == 25
    assert filament_max_volumetric_speed(filament, extruder_type="Direct Drive", volume_type="standard") == 18
    assert filament_max_volumetric_speed({}, extruder_type="Direct Drive", volume_type="standard") is None


# ---------- the template ----------


def _build(**kw):
    defaults = {
        "asset_path": DUAL,
        "filaments": [AutoPaFilament(0, 1, "#FF0000", "GFG99", 12.0)],
        "outer_wall_speeds": {0: ["147", "200"]},
        "extruder_count": 2,
        "physical_extruder_map": [1, 0],
        "nozzle_volume_type": "standard",
        "bed_bbox": (0.0, 0.0, 350.0, 320.0),
    }
    defaults.update(kw)
    return zipfile.ZipFile(io.BytesIO(build_auto_pa_line_3mf(**defaults)))


def test_only_the_calibrated_objects_print_and_the_model_is_centred():
    z = _build()
    items = re.findall(r'<item objectid="(\d+)"[^>]*printable="(\d)"', z.read("3D/3dmodel.model").decode())
    assert items[0] == ("3", "1")
    assert all(p == "0" for _, p in items[1:]) and len(items) == 8
    min_x, max_x, min_y, max_y = _model_bbox_xy(z)
    assert abs((min_x + max_x) / 2 - 175) < 1e-3
    assert abs((min_y + max_y) / 2 - 160) < 1e-3


def test_calibrated_object_gets_its_filament_and_speed():
    z = _build(
        filaments=[AutoPaFilament(5, 0, "#00FF00", "GFA00", 12.0), AutoPaFilament(1, 1, "#0000FF", "GFG99", 12.0)],
        outer_wall_speeds={1: ["147", "200"], 5: ["200", "147"]},
    )
    settings = z.read("Metadata/model_settings.config").decode()
    obj4 = re.search(r'<object id="4">(.*?)<part', settings, re.S).group(1)  # model index 1 -> filament 1
    obj8 = re.search(r'<object id="8">(.*?)<part', settings, re.S).group(1)  # model index 5 -> filament 2
    assert obj4.count('key="extruder"') == 1 and 'key="extruder" value="1"' in obj4
    assert 'key="extruder" value="2"' in obj8
    assert 'key="outer_wall_speed" value="147,200"' in obj4
    project = json.loads(z.read("Metadata/project_settings.config"))
    assert project["filament_map_mode"] == "Manual"
    assert project["filament_colour"] == ["#0000FF", "#00FF00"]  # numbered by model index
    assert project["filament_ids"] == ["GFG99", "GFA00"]
    assert project["filament_map"] == ["1", "2"]  # physical 1 -> index 0, physical 0 -> index 1
    # The CLI recomputes the flush matrix with Studio's own calculator when none is given.
    assert "flush_volumes_matrix" not in project
    # The CLI prefers the plate's own map in Manual mode; the template's 8-entry map is replaced.
    plate = re.search(r"<plate>(.*?)</plate>", settings, re.S).group(1)
    assert re.findall(r'key="filament_maps?" value="([^"]*)"', plate) == ["1 2"]
    assert plate.count('key="filament_map_mode" value="Manual"') == 1
    # Studio erases the parts' own extruder (the template's parts name 1 / 2).
    for part in re.findall(r"<part .*?</part>", settings, re.S):
        assert 'key="extruder"' not in part


def test_one_filament_extruder_by_plate_map():
    # The right extruder (physical 0 -> index 1) of the dual template: the plate map is "2".
    z = _build(filaments=[AutoPaFilament(4, 0, "#FF0000", "GFG99", 12.0)], outer_wall_speeds={4: ["147", "200"]})
    settings = z.read("Metadata/model_settings.config").decode()
    plate = re.search(r"<plate>(.*?)</plate>", settings, re.S).group(1)
    assert re.findall(r'key="filament_maps" value="([^"]*)"', plate) == ["2"]
    project = json.loads(z.read("Metadata/project_settings.config"))
    assert project["filament_map"] == ["2"]
    assert len(project["filament_colour"]) == 1
    assert "flush_volumes_matrix" not in project


def test_single_template_and_object_range():
    z = _build(
        asset_path=SINGLE,
        filaments=[AutoPaFilament(2, 0, "#FFFFFF", "GFA00", 12.0)],
        outer_wall_speeds={2: ["147"]},
        extruder_count=1,
        physical_extruder_map=[0],
    )
    items = re.findall(r'<item objectid="(\d+)"[^>]*printable="(\d)"', z.read("3D/3dmodel.model").decode())
    assert [p for _, p in items] == ["0", "0", "1", "0"]
    with pytest.raises(ValueError, match="outside the template"):
        _build(asset_path=SINGLE, filaments=[AutoPaFilament(4, 0, "#FFFFFF", "GFA00", 12.0)], extruder_count=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("machine_resolves", [True, False])
async def test_bake_maps_the_left_extruder_from_a_stub_printer_preset(machine_resolves, monkeypatch):
    """A Standard printer pick is an ``inherits`` stub: the physical map comes from the
    sidecar's resolve (category ``machine``), else Studio's two-nozzle [1, 0] — never the
    identity map, which put the X2D's left extruder on its Bowden (seen on the owner's X2D).
    The template, a whole zip, is built off the event loop."""
    from backend.app.services import calib_auto_pa_line
    from backend.app.services.calibration_service import _bake_auto_pa_line

    built = calib_auto_pa_line.build_auto_pa_line_3mf
    threads: list[int] = []

    def build(**kwargs):
        threads.append(threading.get_ident())
        return built(**kwargs)

    monkeypatch.setattr(calib_auto_pa_line, "build_auto_pa_line_3mf", build)

    values = {
        "process": {
            "outer_wall_speed": ["200", "50"],
            "print_extruder_variant": ["Direct Drive Standard", "Bowden Standard"],
        },
        "filament": {"filament_max_volumetric_speed": ["21"], "filament_extruder_variant": ["Direct Drive Standard"]},
        "machine": {"physical_extruder_map": ["1", "0"], "printable_area": ["0x0", "256x0", "256x256", "0x256 "]},
    }

    class Svc:
        async def resolve_profile(self, _json, category):
            if category == "machine" and not machine_resolves:
                raise RuntimeError("sidecar down")
            return SimpleNamespace(values=values[category])

    db = MagicMock()

    async def get(_model, _pk):
        return SimpleNamespace(model="X2D")

    db.get = get
    stub = json.dumps({"name": "Bambu Lab X2D 0.4 nozzle", "inherits": "Bambu Lab X2D 0.4 nozzle"})
    bake, _ = await _bake_auto_pa_line(
        db=db,
        svc=Svc(),
        printer_id=1,
        printer_json=stub,
        process_json=json.dumps({"inherits": "0.20mm Standard @BBL X2D"}),
        filament_jsons=[json.dumps({"inherits": "Bambu PETG HF @BBL X2D"})],
        filaments_payload=[{"model_index": 0, "extruder_id": 1, "color": "#FF8800", "filament_id": "GFG02"}],
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        bed_type=None,
    )
    z = zipfile.ZipFile(io.BytesIO(bake))
    assert json.loads(z.read("Metadata/project_settings.config"))["filament_map"] == ["1"]
    plate = re.search(r"<plate>(.*?)</plate>", z.read("Metadata/model_settings.config").decode(), re.S).group(1)
    assert re.findall(r'key="filament_maps" value="([^"]*)"', plate) == ["1"]
    min_x, max_x, _, _ = _model_bbox_xy(z)
    assert abs((min_x + max_x) / 2 - 128) < 1e-3  # the X2D's 256 mm bed
    assert threads and threading.get_ident() not in threads


# ---------- the name the printer measures by, and our tracking ----------


def _client():
    from backend.app.services.bambu_mqtt import BambuMQTTClient

    client = BambuMQTTClient(ip_address="192.168.1.100", serial_number="TEST123", access_code="12345678")
    client._client = MagicMock()
    client.state.connected = True
    return client


def test_the_command_is_studios_calibration_task():
    """X2D capture (2026-12-03): with the file stem as the task name and cfg "0" the print
    ran and ``extrusion_cali_get_result`` answered "Don't exist"; Studio sends the mode's
    name, cfg "10" and auto_bed_leveling 0."""
    client = _client()
    client.start_print(auto_pa_gate.AUTO_PA_TASK_FILE, calibration=True)
    command = json.loads(client._client.publish.call_args.args[1])["print"]
    assert command["subtask_name"] == "auto_pa_line_calib_mode"
    assert command["cfg"] == "10"
    assert command["auto_bed_leveling"] == 0
    assert command["file"] == "auto_pa_line_calib_mode.gcode.3mf"
    assert client.state.dispatched_subtask == "auto_pa_line_calib_mode"


def test_the_k_write_is_studios_command_set_pa_calibration():
    """Studio's save of the X2D's automatic result (capture 2026-12-03): the printer's own
    unit, slot, hotend and setting id; ``slot_id`` always, ``cali_idx`` only for a row."""
    client = _client()
    client.extrusion_cali_set(
        tray_id=0,
        k_value=0.02,
        filament_id="GFG99",
        setting_id="",
        name="Main Nozzle_Std_Brand PETG",
        cali_idx=-1,
        nozzle_id="HS00-0.4",
        extruder_id=1,
        n_coef=0.75,
        nozzle_pos=1,
        nozzle_sn="N/A",
    )
    entry = json.loads(client._client.publish.call_args.args[1])["print"]["filaments"][0]
    assert entry == {
        "ams_id": 0,
        "extruder_id": 1,
        "filament_id": "GFG99",
        "k_value": "0.020000",
        "n_coef": "0.750000",
        "name": "Main Nozzle_Std_Brand PETG",
        "nozzle_diameter": "0.4",
        "nozzle_id": "HS00-0.4",
        "nozzle_pos": 1,
        "nozzle_sn": "N/A",
        "setting_id": "",
        "slot_id": 0,
        "tray_id": 0,
    }
    client.extrusion_cali_set(tray_id=6, k_value=0.02, cali_idx=3, ams_id=1, slot_id=2)
    entry = json.loads(client._client.publish.call_args.args[1])["print"]["filaments"][0]
    assert (entry["cali_idx"], entry["ams_id"], entry["slot_id"]) == (3, 1, 2)


def test_other_prints_keep_their_own_task_fields():
    client = _client()
    client.start_print(auto_pa_gate.AUTO_PA_TASK_FILE)  # not a calibration dispatch
    assert json.loads(client._client.publish.call_args.args[1])["print"]["subtask_name"] == (
        "auto_pa_line_calib_mode.gcode"
    )
    client.start_print("pa_line.3mf", calibration=True)
    command = json.loads(client._client.publish.call_args.args[1])["print"]
    assert command["subtask_name"] == "pa_line" and command["cfg"] == "0"


def test_the_expected_print_answers_to_the_task_name():
    from backend.app import main

    try:
        main.register_expected_print(77, auto_pa_gate.AUTO_PA_TASK_FILE, 501)
        assert main.expected_print_archive(77, "auto_pa_line_calib_mode") == 501
        assert main._printers_own_job(77, "/data/Metadata/plate_1.gcode", "auto_pa_line_calib_mode") is False
    finally:
        main.withdraw_expected_print(77, auto_pa_gate.AUTO_PA_TASK_FILE)
    assert main.expected_print_archive(77, "auto_pa_line_calib_mode") is None


@pytest.mark.asyncio
async def test_dispatch_names_the_print_as_studio_does():
    from backend.app.services.background_dispatch import _calibration_task_file

    db = MagicMock()

    async def get(model, pk):
        return {
            1: SimpleNamespace(cali_mode="auto_pa_line", method="auto"),
            2: SimpleNamespace(cali_mode="pa_line", method="manual"),
        }.get(pk)

    db.get = get
    job = lambda **o: SimpleNamespace(options=o)  # noqa: E731
    assert await _calibration_task_file(db, job(is_calibration=True, calibration_session_id=1)) == (
        "auto_pa_line_calib_mode.gcode.3mf"
    )
    assert await _calibration_task_file(db, job(is_calibration=True, calibration_session_id=2)) is None
    assert await _calibration_task_file(db, job(is_calibration=False)) is None


def test_our_print_under_studios_name_is_not_the_printers_own_job(monkeypatch):
    from backend.app import main

    monkeypatch.setattr(main, "_expected_prints", {})
    monkeypatch.setattr("backend.app.services.print_run_binding.current_print_run", lambda manager, pid: None)
    # Started from Bambu Studio: the printer's own calibration, as before.
    assert main._printers_own_job(7, "/data/Metadata/plate_1.gcode", "auto_pa_line_calib_mode") is True
    # Our dispatch registered it: ours.
    main._expected_prints[(7, "auto_pa_line_calib_mode")] = 42
    assert main._printers_own_job(7, "/data/Metadata/plate_1.gcode", "auto_pa_line_calib_mode") is False
    # Another printer's registration says nothing about this one.
    assert main._printers_own_job(8, "/data/Metadata/plate_1.gcode", "auto_pa_line_calib_mode") is True
    # A user print is never the printer's own job.
    assert main._printers_own_job(8, "benchy.gcode.3mf", "benchy") is False


def test_our_running_dispatch_is_ours(monkeypatch):
    from backend.app import main

    monkeypatch.setattr(main, "_expected_prints", {})
    monkeypatch.setattr(
        "backend.app.services.print_run_binding.current_print_run",
        lambda manager, pid: SimpleNamespace(origin="dispatch"),
    )
    assert main._printers_own_job(7, "", "auto_pa_line_calib_mode") is False


# ---------- the result ----------


def test_result_tray_is_re_derived_from_ams_and_slot():
    from backend.app.services.bambu_mqtt import BambuMQTTClient

    client = BambuMQTTClient(ip_address="192.168.1.100", serial_number="TESTNEWAUTO", access_code="12345678")
    client.state.is_support_new_auto_cali = True
    row = {
        "ams_id": 1,
        "slot_id": 2,
        "tray_id": -1,
        "extruder_id": 1,
        "filament_id": "GFG99",
        "k_value": "0.020142",
        "n_coef": "0.750000",
        "nozzle_diameter": "0.4",
        "confidence": 0,
    }
    client._handle_extrusion_cali_get_result({"filaments": [row], "nozzle_diameter": "0.4"})
    assert client.state.extrusion_cali_results[0].tray_id == 6
    assert client.state.extrusion_cali_status == "completed"
