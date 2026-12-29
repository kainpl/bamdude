"""A calibration's 3MF files are built, rewritten and stored off the event loop.

The template, the direct-rack pin, the repair of the slicer's export, the ramp
patch and the picture each rewrite a whole zip; the stored file goes into
library storage through the owned upload write, which a restore drains or
refuses (the routes answer the refusal 503, as the library answers an upload:
``test_calibration_routes.py``).
"""

import threading
from unittest.mock import AsyncMock

import pytest

from backend.app.services.calibration_constants import CaliMethod, CaliMode
from backend.app.services.calibration_service import CalibrationService, _persist_calibration_slice_to_library


class _Stop(Exception):
    """Ends the run once the file is ready to be stored."""


@pytest.mark.asyncio
async def test_a_calibration_file_is_built_and_rewritten_off_the_event_loop(db_session, printer_factory, monkeypatch):
    from backend.app.services import (
        calib_3mf_builder,
        calib_3mf_writer,
        calib_speed_ramp_patcher,
        calib_thumbnail,
        calibration_service,
        preset_resolver,
        slicer_api,
        slicer_routing,
    )
    from backend.app.utils import threemf_tools

    threads: dict[str, int] = {}

    def step(name: str):
        def run(content: bytes = b"", *_args, **_kwargs) -> bytes:
            threads[name] = threading.get_ident()
            return content or b"baked"

        return run

    class Svc:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def slice_with_profiles(self, **_kwargs):
            return slicer_api.SliceResult(
                content=b"sliced", print_time_seconds=60, filament_used_g=1.0, filament_used_mm=10.0
            )

    monkeypatch.setattr(slicer_routing, "any_sidecar_online", AsyncMock(return_value=True))
    monkeypatch.setattr(
        slicer_routing,
        "resolve_slicer",
        AsyncMock(return_value=slicer_routing.SlicerTarget("bambu_studio", base_url="http://x")),
    )
    monkeypatch.setattr(preset_resolver, "resolve_preset_ref", AsyncMock(return_value="{}"))
    monkeypatch.setattr(slicer_api, "SlicerApiService", Svc)
    monkeypatch.setattr(slicer_api, "get_stall_timeout_seconds", AsyncMock(return_value=60))
    monkeypatch.setattr(calib_3mf_builder, "build_calibration_3mf", step("template"))
    monkeypatch.setattr(calib_3mf_writer, "pin_direct_rack_nozzle", step("pin"))
    monkeypatch.setattr(threemf_tools, "repair_3mf_model_settings", step("repair"))
    monkeypatch.setattr(calib_speed_ramp_patcher, "patch_temp_tower", step("ramp"))
    monkeypatch.setattr(calib_thumbnail, "apply_calibration_thumbnail", step("picture"))
    monkeypatch.setattr(calibration_service, "_persist_calibration_slice_to_library", AsyncMock(side_effect=_Stop))

    printer = await printer_factory(model="H3C")
    preset = {"source": "standard", "id": "x"}
    with pytest.raises(_Stop):
        await CalibrationService()._run_calibration_print(
            db=db_session,
            printer_id=printer.id,
            cali_mode=CaliMode.TEMP_TOWER,
            method=CaliMethod.MANUAL,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            extruder_id=0,
            # A direct rack's hotend: the template is pinned to it.
            filaments_payload=[{"nozzle_pos": 0x11, "ams_id": 0, "slot_id": 0, "tray_id": 0}],
            ams_id=0,
            slot_id=0,
            tray_id=0,
            user_id=None,
            user=None,
            dispatch_args={
                "spec": {"start": 230, "end": 190, "step": 5},
                "printer_preset": preset,
                "process_preset": preset,
                "filament_presets": [preset],
                "slicer": None,
                "bed_type": None,
            },
        )

    assert set(threads) == {"template", "pin", "repair", "ramp", "picture"}
    assert threading.get_ident() not in threads.values()


@pytest.mark.asyncio
async def test_the_stored_calibration_file_is_written_off_the_event_loop(monkeypatch):
    from backend.app.api.routes import library as library_routes

    written: list[int] = []

    def write(_path, _content):
        written.append(threading.get_ident())
        raise _Stop

    monkeypatch.setattr(library_routes, "_write_upload", write)
    with pytest.raises(_Stop):
        await _persist_calibration_slice_to_library(
            content=b"sliced",
            filename="calibration_temp_tower.gcode.3mf",
            user_id=None,
            print_time_seconds=None,
            filament_used_g=None,
            filament_used_mm=None,
        )

    assert written and threading.get_ident() not in written


@pytest.mark.asyncio
async def test_a_restore_refuses_the_calibration_file_and_writes_nothing(monkeypatch):
    from backend.app.api.routes.library import get_library_files_dir
    from backend.app.services import library_file_runtime

    monkeypatch.setattr(library_file_runtime.upload_writes, "closed", True)
    files = get_library_files_dir()

    with pytest.raises(library_file_runtime.UploadWritesClosed):
        await _persist_calibration_slice_to_library(
            content=b"sliced",
            filename="calibration_temp_tower.gcode.3mf",
            user_id=None,
            print_time_seconds=None,
            filament_used_g=None,
            filament_used_mm=None,
        )

    assert not list(files.iterdir())
