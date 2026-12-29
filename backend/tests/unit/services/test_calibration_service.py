"""Tests CalibrationService — start/submit/save/cancel orchestration."""

from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import AsyncMock, MagicMock, patch

import defusedxml.ElementTree as ET
import pytest
from sqlalchemy import select

from backend.app.models.calibration_session import CalibrationSession
from backend.app.models.filament_calibration import FilamentCalibration
from backend.app.services.bambu_mqtt import ExtrusionCaliResult
from backend.app.services.calibration_constants import CaliMethod, CaliMode
from backend.app.services.calibration_service import (
    CalibFilamentInput,
    CalibrationService,
    apply_active_calibration_to_slot,
    derive_effective_filament_id,
    parse_nozzle_vol_type,
    resolve_active_calibration,
    resolve_asset,
    sync_printer_kprofiles_to_cache,
)
from backend.app.services.slicer_routing import SlicerTarget


@pytest.fixture
def service():
    return CalibrationService()


@pytest.fixture
def mock_client():
    c = MagicMock()
    c.state.connected = True
    c.state.is_support_pa_calibration = True
    c.state.is_support_auto_flow_calibration = True
    c.state.is_support_new_auto_cali = False
    c.state.nozzles = []
    c.state.kprofiles = []
    c.model = "X1C"
    c.state.extrusion_cali_status = "idle"
    c.state.extrusion_cali_results = []
    c.extrusion_cali_start = MagicMock(return_value=(True, "SEQ-CALI-1"))
    c.flow_rate_cali_start = MagicMock(return_value=(True, "SEQ-CALI-2"))
    c.extrusion_cali_set = MagicMock(return_value=True)
    c.extrusion_cali_sel = MagicMock(return_value=True)
    c.stop_print = MagicMock(return_value=True)
    return c


# ---------- Asset resolver ----------


def test_resolve_asset_pa_pattern():
    """PA Pattern uses BS pa_pattern.3mf as scaffold (then sliced under
    user's filament profile by the W2 slicer pipeline)."""
    asset = resolve_asset(CaliMode.PA_PATTERN)
    assert asset.path.name == "pa_pattern.3mf"
    assert asset.kind == "3mf"
    assert asset.path.exists()


def test_resolve_asset_flow_pass1_and_pass2():
    p1 = resolve_asset(CaliMode.FLOW_RATE, pass_n=1)
    p2 = resolve_asset(CaliMode.FLOW_RATE, pass_n=2)
    assert p1.path.name == "flowrate-test-pass1.3mf"
    assert p2.path.name == "flowrate-test-pass2.3mf"


def test_resolve_asset_auto_pa_single_vs_dual():
    single = resolve_asset(CaliMode.AUTO_PA_LINE, extruder_count=1)
    dual = resolve_asset(CaliMode.AUTO_PA_LINE, extruder_count=2)
    assert single.path.name == "auto_pa_line_single.3mf"
    assert dual.path.name == "auto_pa_line_dual.3mf"


def test_resolve_asset_stl_modes_exist():
    """STL/STEP scaffold geometry is mirrored verbatim from BS resources/calib/.

    PA_LINE switched to the shared pa_pattern.3mf cube scaffold when the
    Python port landed (custom_gcode injection model + corner-parked
    cube placeholder), so it's tested under the 3MF group below instead.
    """
    for mode in (
        CaliMode.PA_TOWER,
        CaliMode.TEMP_TOWER,
        CaliMode.VFA_TOWER,
        CaliMode.RETRACTION_TOWER,
        CaliMode.VOL_SPEED_TOWER,
    ):
        asset = resolve_asset(mode)
        assert asset.kind in ("stl", "step"), f"{mode}: expected STL/STEP"
        assert asset.path.exists(), f"{mode}: BS asset should be mirrored"


def test_resolve_asset_pa_line_shares_pattern_scaffold():
    """PA_LINE rides the PA Pattern cube scaffold (3MF, not the BS
    pressure_advance_test.stl). The cube is the placeholder our
    one-layer custom_gcode injects against."""
    asset = resolve_asset(CaliMode.PA_LINE)
    assert asset.kind == "3mf"
    assert asset.path.name == "pa_pattern.3mf"
    assert asset.path.exists()


# ---------- start_calibration ----------


@pytest.mark.asyncio
async def test_start_calibration_auto_pa(service, db_session, printer_factory, mock_client):
    from backend.app.services.calibration_mode_registry import ModeState

    printer = await printer_factory(model="X1C")
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch(
            "backend.app.services.calibration_service.get_mode_state",
            return_value=ModeState.PRODUCTION,
        ),
    ):
        pm.get_client.return_value = mock_client
        session = await service.start_calibration(
            db=db_session,
            printer_id=printer.id,
            cali_mode=CaliMode.AUTO_PA_LINE,
            method=CaliMethod.AUTO,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            extruder_id=0,
            filaments=[
                CalibFilamentInput(
                    ams_id=0,
                    slot_id=0,
                    tray_id=0,
                    filament_id="GFG00",
                    filament_setting_id="GFG00_60@BBL",
                    bed_temp=60,
                    nozzle_temp=220,
                    max_volumetric_speed=12.0,
                )
            ],
            user_id=None,
        )
    assert session.status == "running"
    assert session.method == "auto"
    assert session.cali_mode == "auto_pa_line"
    assert session.mqtt_sequence_id == "SEQ-CALI-1"
    mock_client.extrusion_cali_start.assert_called_once()
    call = mock_client.extrusion_cali_start.call_args.kwargs
    assert call["cali_mode"] == 0
    assert call["filaments"][0]["filament_id"] == "GFG00"
    assert call["filaments"][0]["nozzle_id"] == "HS00-0.4"


@pytest.mark.asyncio
async def test_start_calibration_blocks_on_offline(service, db_session, printer_factory):
    from backend.app.services.calibration_mode_registry import ModeState

    printer = await printer_factory(model="X1C")
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch(
            "backend.app.services.calibration_service.get_mode_state",
            return_value=ModeState.PRODUCTION,
        ),
    ):
        pm.get_client.return_value = None
        with pytest.raises(ValueError, match="not online"):
            await service.start_calibration(
                db=db_session,
                printer_id=printer.id,
                cali_mode=CaliMode.AUTO_PA_LINE,
                method=CaliMethod.AUTO,
                nozzle_diameter=0.4,
                nozzle_volume_type="standard",
                extruder_id=0,
                filaments=[],
                user_id=None,
            )


@pytest.mark.asyncio
async def test_start_calibration_concurrent_blocked(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    from backend.app.services.calibration_mode_registry import ModeState

    printer = await printer_factory(model="X1C")
    fil = CalibFilamentInput(0, 0, 0, "GFG00", "GFG00_60@BBL", 60, 220, 12.0)
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch(
            "backend.app.services.calibration_service.get_mode_state",
            return_value=ModeState.PRODUCTION,
        ),
    ):
        pm.get_client.return_value = mock_client
        await service.start_calibration(
            db=db_session,
            printer_id=printer.id,
            cali_mode=CaliMode.AUTO_PA_LINE,
            method=CaliMethod.AUTO,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            extruder_id=0,
            filaments=[fil],
            user_id=None,
        )
        with pytest.raises(ValueError, match="active_session_exists"):
            await service.start_calibration(
                db=db_session,
                printer_id=printer.id,
                cali_mode=CaliMode.AUTO_PA_LINE,
                method=CaliMethod.AUTO,
                nozzle_diameter=0.4,
                nozzle_volume_type="standard",
                extruder_id=0,
                filaments=[fil],
                user_id=None,
            )


@pytest.mark.asyncio
async def test_start_calibration_auto_flow_rate(service, db_session, printer_factory, mock_client):
    """Auto Flow Rate routes to flow_rate_cali_start with flow_rate populated."""
    from backend.app.services.calibration_mode_registry import ModeState

    printer = await printer_factory(model="X1C")
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch(
            "backend.app.services.calibration_service.get_mode_state",
            return_value=ModeState.PRODUCTION,
        ),
    ):
        pm.get_client.return_value = mock_client
        session = await service.start_calibration(
            db=db_session,
            printer_id=printer.id,
            cali_mode=CaliMode.FLOW_RATE,
            method=CaliMethod.AUTO,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            extruder_id=0,
            filaments=[
                CalibFilamentInput(
                    ams_id=0,
                    slot_id=0,
                    tray_id=0,
                    filament_id="GFG00",
                    filament_setting_id="GFG00_60@BBL",
                    bed_temp=60,
                    nozzle_temp=220,
                    max_volumetric_speed=12.0,
                    flow_rate=0.98,
                )
            ],
            user_id=None,
        )
    assert session.method == "auto"
    assert session.cali_mode == "flow_rate"
    mock_client.flow_rate_cali_start.assert_called_once()
    call = mock_client.flow_rate_cali_start.call_args.kwargs
    assert call["filaments"][0]["flow_rate"] == 0.98


@pytest.mark.asyncio
async def test_start_calibration_manual_enqueues_print(
    service,
    db_session,
    printer_factory,
    mock_client,
    tmp_path,
):
    """W2 manual path: bake the per-mode 3MF → slice through sidecar →
    persist sliced bytes as a LibraryFile → enqueue via
    ``background_dispatch.enqueue_calibration_print`` with the right
    library_file_id + back-reference to the calibration session.

    All external boundaries mocked: the sidecar (``SlicerApiService``),
    preset resolution (``resolve_preset_ref``), the slicer routing
    health check, and the dispatcher's enqueue. Anything inside our
    service boundary (mode registry, build_calibration_3mf, session row
    creation, atomic order of session + queue item creation) runs for
    real so the test fails loudly when that wiring drifts."""
    from backend.app.schemas.slicer import PresetRef
    from backend.app.services.calibration_mode_registry import ModeState
    from backend.app.services.calibration_service import CalibAsset
    from backend.app.services.slicer_api import SliceResult

    printer = await printer_factory(model="P1S")
    fake_asset_path = tmp_path / "pa_pattern.3mf"
    fake_asset_path.write_bytes(b"PK\x03\x04fake3mf")
    fake_asset = CalibAsset(path=fake_asset_path, kind="3mf")

    # Stand in for SlicerApiService's async context manager: ``async with
    # SlicerApiService(base_url=...) as svc`` → svc.slice_with_profiles
    # returns SliceResult.
    # The slicer's export, with its model_settings quotes unescaped (upstream #3898).
    broken_export = io.BytesIO()
    with zipfile.ZipFile(broken_export, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Metadata/plate_1.gcode", b"G28\n")
        zf.writestr(
            "Metadata/model_settings.config",
            b'<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="1">\n'
            b'    <metadata key="compatible_printers" value=""Bambu Lab P1S 0.4 nozzle""/>\n'
            b"  </object>\n</config>\n",
        )
    fake_slice_result = SliceResult(
        content=broken_export.getvalue(),
        print_time_seconds=600,
        filament_used_g=5.0,
        filament_used_mm=1500.0,
    )
    svc_mock = MagicMock()
    svc_mock.slice_with_profiles = AsyncMock(return_value=fake_slice_result)
    svc_ctx_mock = MagicMock()
    svc_ctx_mock.__aenter__ = AsyncMock(return_value=svc_mock)
    svc_ctx_mock.__aexit__ = AsyncMock(return_value=None)

    preset_ref = PresetRef(source="standard", id="dummy")

    # The enqueue writes a real pending row (the wizard's own), so the card's counter can be checked:
    # a calibration row is recounted like every other pending insert (G03 D7.2).
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer_queue import PrinterQueue

    queue = PrinterQueue(id=printer.id, printer_id=printer.id, pending_count=99)
    db_session.add(queue)
    await db_session.commit()

    async def enqueue(**kwargs):
        # As the real insert (G03 B, A7/F5): the job row, the session's link to it and the queue's counters in one
        # transaction -- the service only reads them back.
        from sqlalchemy import update

        from backend.app.models.calibration_session import CalibrationSession
        from backend.app.services.queue_counters import update_queue_counters

        db_session.add(PrintQueueItem(id=42, queue_id=queue.id, status="pending", position=1, is_calibration=True))
        await db_session.flush()
        await db_session.execute(
            update(CalibrationSession)
            .where(CalibrationSession.id == kwargs["calibration_session_id"])
            .values(print_queue_item_id=42)
        )
        await update_queue_counters(db_session, queue.id)
        await db_session.commit()
        return 42

    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch(
            "backend.app.services.calibration_service.resolve_asset",
            return_value=fake_asset,
        ),
        patch(
            "backend.app.services.calibration_service.get_mode_state",
            return_value=ModeState.PRODUCTION,
        ),
        # build_calibration_3mf is imported inside start_calibration —
        # patch at the source module, not the importing one.
        patch(
            "backend.app.services.calib_3mf_builder.build_calibration_3mf",
            return_value=b"baked 3mf bytes",
        ),
        patch(
            "backend.app.services.slicer_routing.any_sidecar_online",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "backend.app.services.slicer_routing.resolve_slicer",
            new=AsyncMock(return_value=SlicerTarget("orcaslicer", base_url="http://localhost:3001")),
        ),
        patch(
            "backend.app.services.preset_resolver.resolve_preset_ref",
            new=AsyncMock(return_value='{"name":"dummy","type":"printer"}'),
        ),
        patch("backend.app.services.slicer_api.SlicerApiService", return_value=svc_ctx_mock),
        patch(
            "backend.app.services.calibration_service._persist_calibration_slice_to_library",
            new=AsyncMock(return_value=99),
        ) as persist,
        patch(
            "backend.app.services.background_dispatch.enqueue_calibration_print",
            new=AsyncMock(side_effect=enqueue),
        ) as enq,
    ):
        pm.get_client.return_value = mock_client
        session = await service.start_calibration(
            db=db_session,
            printer_id=printer.id,
            cali_mode=CaliMode.PA_PATTERN,
            method=CaliMethod.MANUAL,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            extruder_id=0,
            filaments=[CalibFilamentInput(0, 0, 0, "GFG00", "GFG00_60@BBL", 60, 220, 12.0)],
            user_id=None,
            printer_preset=preset_ref,
            process_preset=preset_ref,
            filament_presets=[preset_ref],
        )
    assert session.method == "manual"
    assert session.print_queue_item_id == 42
    enq.assert_called_once()
    # Library file came from the persisted sliced bytes — the dispatcher
    # received that id, not the bake bytes directly.
    persist.assert_awaited_once()
    # ...stored with its model_settings repaired, as every file BamDude slices.
    with zipfile.ZipFile(io.BytesIO(persist.await_args.kwargs["content"])) as stored:
        root = ET.fromstring(stored.read("Metadata/model_settings.config"))
    assert [m.get("value") for m in root.iter("metadata")] == ['"Bambu Lab P1S 0.4 nozzle"']
    enqueue_kwargs = enq.call_args.kwargs
    assert enqueue_kwargs["library_file_id"] == 99
    assert enqueue_kwargs["calibration_session_id"] == session.id
    await db_session.refresh(queue)
    assert queue.pending_count == 1, "the calibration row is counted on the card like any other"


@pytest.mark.asyncio
async def test_start_calibration_manual_rejects_without_sidecar(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    """All manual modes need slicing → reject when sidecar is offline."""
    from backend.app.services.calibration_mode_registry import ModeState
    from backend.app.services.calibration_service import SlicerSidecarRequiredError

    printer = await printer_factory(model="P1S")
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch(
            "backend.app.services.calibration_service.get_mode_state",
            return_value=ModeState.PRODUCTION,
        ),
        patch("backend.app.services.slicer_routing.any_sidecar_online", new=AsyncMock(return_value=False)),
    ):
        pm.get_client.return_value = mock_client
        with pytest.raises(SlicerSidecarRequiredError):
            await service.start_calibration(
                db=db_session,
                printer_id=printer.id,
                cali_mode=CaliMode.PA_PATTERN,
                method=CaliMethod.MANUAL,
                nozzle_diameter=0.4,
                nozzle_volume_type="standard",
                extruder_id=0,
                filaments=[CalibFilamentInput(0, 0, 0, "GFG00", "GFG00_60@BBL", 60, 220, 12.0)],
                user_id=None,
            )


@pytest.mark.asyncio
async def test_start_calibration_rejects_disabled_mode(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    """MODE_STATE DISABLED → CalibModeNotImplementedError before any other check.

    The mode state is mocked rather than picking a currently-disabled
    mode, so the test is stable as the W2 rollout flips modes on.
    """
    from backend.app.services.calibration_mode_registry import ModeState
    from backend.app.services.calibration_service import CalibModeNotImplementedError

    printer = await printer_factory(model="P1S")
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch("backend.app.services.calibration_service.get_mode_state", return_value=ModeState.DISABLED),
    ):
        pm.get_client.return_value = mock_client
        with pytest.raises(CalibModeNotImplementedError):
            await service.start_calibration(
                db=db_session,
                printer_id=printer.id,
                cali_mode=CaliMode.PA_TOWER,
                method=CaliMethod.MANUAL,
                nozzle_diameter=0.4,
                nozzle_volume_type="standard",
                extruder_id=0,
                filaments=[CalibFilamentInput(0, 0, 0, "GFG00", "GFG00_60@BBL", 60, 220, 12.0)],
                user_id=None,
            )


# ---------- submit_manual_result ----------


@pytest.mark.asyncio
async def test_submit_manual_pa_computes_k(service, db_session, printer_factory, mock_client):
    """PA Line: K = 0.0 + 24 * 0.002 = 0.048."""
    printer = await printer_factory(model="P1S")
    s = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="pa_line",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json=json.dumps(
            [
                {
                    "ams_id": 0,
                    "slot_id": 0,
                    "tray_id": 0,
                    "filament_id": "GFG00",
                    "setting_id": "GFG00_60@BBL",
                    "nozzle_id": "HS00-0.4",
                    "nozzle_diameter": "0.4",
                    "nozzle_temp": 220,
                }
            ]
        ),
        status="awaiting_user_input",
        stage=1,
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        out = await service.submit_manual_result(
            db=db_session,
            session_id=s.id,
            best_line_index=24,
        )
    assert len(out.saved_rows) == 1
    assert abs(out.saved_rows[0].pa_k_value - 0.048) < 1e-9
    assert out.saved_rows[0].is_active is True
    mock_client.extrusion_cali_set.assert_called_once()


@pytest.mark.asyncio
async def test_submit_manual_flow_coarse_creates_stage2(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    printer = await printer_factory(model="P1S")
    # Wave 5: coarse-save → _start_flow_rate_stage2 → _run_calibration_print
    # which slices pass 2 + dispatches the print. Parent session must carry
    # dispatch_args_json (populated by start_calibration). The actual slice
    # is mocked out — this test pins the orchestration, not the sidecar.
    s = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json='[{"ams_id":0,"slot_id":0,"tray_id":0,"filament_id":"GFG00","setting_id":""}]',
        status="awaiting_user_input",
        stage=1,
        dispatch_args_json='{"spec":{},"printer_preset":null,"process_preset":null,'
        '"filament_presets":[],"bundle":null,"slicer":null,"bed_type":null,'
        '"print_options":null,"swap_macros":null}',
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    async def _fake_run_calibration_print(**kwargs):
        # Mock the dispatch — create the stage-2 row the way the real
        # helper does, but skip sidecar / FTP / enqueue.
        stage2 = CalibrationSession(
            printer_id=kwargs["printer_id"],
            user_id=kwargs["user_id"],
            cali_mode=kwargs["cali_mode"].value,
            method=kwargs["method"].value,
            nozzle_diameter=kwargs["nozzle_diameter"],
            nozzle_volume_type=kwargs["nozzle_volume_type"],
            extruder_id=kwargs["extruder_id"],
            filaments_json=json.dumps(kwargs["filaments_payload"]),
            status="running",
            stage=kwargs["stage"],
            parent_session_id=kwargs["parent_session_id"],
            coarse_ratio=kwargs["coarse_ratio"],
        )
        db_session.add(stage2)
        await db_session.commit()
        await db_session.refresh(stage2)
        return stage2

    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch.object(service, "_run_calibration_print", side_effect=_fake_run_calibration_print),
    ):
        pm.get_client.return_value = mock_client
        out = await service.submit_manual_result(
            db=db_session,
            session_id=s.id,
            coarse_modifier=10,
            skip_fine=False,
        )
    assert out.next_session_id is not None
    assert out.saved_rows == []
    await db_session.refresh(s)
    assert s.coarse_ratio is not None
    assert abs(s.coarse_ratio - 1.10) < 1e-9


@pytest.mark.asyncio
async def test_submit_manual_flow_coarse_skip_fine_saves(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    printer = await printer_factory(model="P1S")
    s = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json='[{"ams_id":0,"slot_id":0,"tray_id":0,"filament_id":"GFG00","setting_id":""}]',
        status="awaiting_user_input",
        stage=1,
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        out = await service.submit_manual_result(
            db=db_session,
            session_id=s.id,
            coarse_modifier=5,
            skip_fine=True,
        )
    assert out.next_session_id is None
    assert len(out.saved_rows) == 1
    assert abs(out.saved_rows[0].flow_ratio - 1.05) < 1e-9


@pytest.mark.asyncio
async def test_submit_manual_flow_fine_saves_combined(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    printer = await printer_factory(model="P1S")
    parent = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json="[]",
        status="saved",
        stage=1,
        coarse_ratio=1.05,
    )
    db_session.add(parent)
    await db_session.commit()
    await db_session.refresh(parent)

    stage2 = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json='[{"ams_id":0,"slot_id":0,"tray_id":0,"filament_id":"GFG00","setting_id":""}]',
        status="awaiting_user_input",
        stage=2,
        parent_session_id=parent.id,
        coarse_ratio=1.05,
    )
    db_session.add(stage2)
    await db_session.commit()
    await db_session.refresh(stage2)

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        out = await service.submit_manual_result(
            db=db_session,
            session_id=stage2.id,
            fine_modifier=-2,
        )
    assert len(out.saved_rows) == 1
    # 1.05 * (100-2)/100 = 1.029
    assert abs(out.saved_rows[0].flow_ratio - 1.029) < 1e-9


# ---------- submit_manual_result — tower modes ----------


def _tower_session(printer_id: int, *, cali_mode: str = "vfa_tower", status: str = "saved") -> CalibrationSession:
    """A tower-mode calibration session ready for a manual result.

    Tower prints land the session at ``saved`` (the on-complete handler
    flips it straight there) — the operator records the measured result
    from the finish page afterwards.
    """
    return CalibrationSession(
        printer_id=printer_id,
        user_id=None,
        cali_mode=cali_mode,
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json=json.dumps(
            [{"ams_id": 0, "slot_id": 0, "tray_id": 0, "filament_id": "GFG00", "setting_id": ""}]
        ),
        status=status,
        stage=1,
    )


class TestASessionWhoseJobIsGone:
    """G03 D4: a manual session whose queue row was deleted before it printed stayed ``running`` for ever,
    and ``start`` refused every new calibration on that printer."""

    async def _running(self, db_session, printer_id: int, item_id: int | None) -> CalibrationSession:
        session = _tower_session(printer_id, cali_mode=CaliMode.PA_PATTERN.value, status="running")
        session.print_queue_item_id = item_id
        db_session.add(session)
        await db_session.commit()
        return session

    async def _row(self, db_session, printer_id: int, **fields):
        from backend.app.models.print_queue import PrintQueueItem
        from backend.app.models.printer_queue import PrinterQueue

        if await db_session.get(PrinterQueue, printer_id) is None:
            db_session.add(PrinterQueue(id=printer_id, printer_id=printer_id))
            await db_session.flush()
        row = PrintQueueItem(queue_id=printer_id, position=1, **fields)
        db_session.add(row)
        await db_session.commit()
        return row

    @pytest.mark.asyncio
    async def test_a_deleted_row_with_no_print_ends_as_cancelled(self, db_session, printer_factory):
        from backend.app.services.calibration_service import reconcile_session_status

        printer = await printer_factory(model="P1S")
        session = await self._running(db_session, printer.id, 987654)

        assert await reconcile_session_status(db_session, session) is True
        assert session.status == "cancelled"

    @pytest.mark.asyncio
    async def test_the_moment_before_the_id_is_stored_is_not_gone(self, db_session, printer_factory):
        """The enqueue commits its row before the session stores the id: NULL means "not yet"."""
        from backend.app.services.calibration_service import reconcile_session_status

        printer = await printer_factory(model="P1S")
        session = await self._running(db_session, printer.id, None)

        assert await reconcile_session_status(db_session, session) is False
        assert session.status == "running"

    @pytest.mark.asyncio
    async def test_a_reused_id_naming_another_job_is_not_this_calibration(self, db_session, printer_factory):
        """SQLite hands a deleted row's id to the next row: an unrelated completed job is no print of it."""
        from backend.app.services.calibration_service import reconcile_session_status

        printer = await printer_factory(model="P1S")
        stranger = await self._row(db_session, printer.id, status="completed")
        session = await self._running(db_session, printer.id, stranger.id)

        assert await reconcile_session_status(db_session, session) is True
        assert session.status == "cancelled", "not awaiting_user_input for a calibration that never printed"

    @pytest.mark.asyncio
    async def test_its_own_row_still_decides(self, db_session, printer_factory):
        from backend.app.services.calibration_service import reconcile_session_status

        printer = await printer_factory(model="P1S")
        session = await self._running(db_session, printer.id, None)
        row = await self._row(
            db_session, printer.id, status="completed", is_calibration=True, calibration_session_id=session.id
        )
        session.print_queue_item_id = row.id
        await db_session.commit()

        assert await reconcile_session_status(db_session, session) is True
        assert session.status == "awaiting_user_input"

    @pytest.mark.asyncio
    async def test_a_pending_row_keeps_it_running(self, db_session, printer_factory):
        from backend.app.services.calibration_service import reconcile_session_status

        printer = await printer_factory(model="P1S")
        session = await self._running(db_session, printer.id, None)
        row = await self._row(
            db_session, printer.id, status="pending", is_calibration=True, calibration_session_id=session.id
        )
        session.print_queue_item_id = row.id
        await db_session.commit()

        assert await reconcile_session_status(db_session, session) is False
        assert session.status == "running"


@pytest.mark.asyncio
async def test_submit_manual_tower_saves_inert_row(service, db_session, printer_factory, mock_client):
    """A VFA tower result lands as an is_active=False filament_calibration
    row — tower_result set, pa_k_value / flow_ratio NULL, no MQTT push."""
    printer = await printer_factory(model="P1S")
    s = _tower_session(printer.id)
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        out = await service.submit_manual_result(db=db_session, session_id=s.id, tower_result=130.0)

    assert len(out.saved_rows) == 1
    row = out.saved_rows[0]
    assert row.tower_result == 130.0
    assert row.pa_k_value is None
    assert row.flow_ratio is None
    assert row.is_active is False
    assert row.cali_mode == "vfa_tower"
    assert row.source == "manual"
    # A tower row is an inert farm record — nothing is pushed to the printer.
    mock_client.extrusion_cali_set.assert_not_called()
    mock_client.extrusion_cali_sel.assert_not_called()


@pytest.mark.asyncio
async def test_submit_manual_tower_requires_tower_result(service, db_session, printer_factory):
    """Tower modes need a tower_result — without one, submit raises."""
    printer = await printer_factory(model="P1S")
    s = _tower_session(printer.id, cali_mode="vol_speed_tower")
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    with pytest.raises(ValueError, match="tower_result required"):
        await service.submit_manual_result(db=db_session, session_id=s.id)


@pytest.mark.asyncio
async def test_submit_manual_tower_keeps_pa_row_active(service, db_session, printer_factory, mock_client):
    """Saving a tower result must NOT deactivate the combo's active PA row.

    The tower row is inert (is_active=False) — it never touches the
    partial-unique active index, so the K-profile row stays in force.
    """
    printer = await printer_factory(model="P1S")
    pa_row = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG00",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        pa_k_value=0.025,
        cali_mode="pa_tower",
        source="manual",
        is_active=True,
        name="pa_tower K=0.0250",
    )
    db_session.add(pa_row)
    s = _tower_session(printer.id)
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(pa_row)
    await db_session.refresh(s)

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        await service.submit_manual_result(db=db_session, session_id=s.id, tower_result=14.5)

    await db_session.refresh(pa_row)
    assert pa_row.is_active is True


# ---------- submit_auto_result ----------


@pytest.mark.asyncio
async def test_submit_auto_result_saves_picked_rows(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    printer = await printer_factory(model="X1C")
    s = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="auto_pa_line",
        method="auto",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json='[{"ams_id":0,"slot_id":0,"tray_id":0,"filament_id":"GFG00","setting_id":"GFG00_60@BBL"}]',
        status="awaiting_user_input",
        stage=1,
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    mock_client.state.extrusion_cali_results = [
        ExtrusionCaliResult(
            tray_id=0,
            ams_id=0,
            slot_id=0,
            extruder_id=0,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            filament_id="GFG00",
            setting_id="GFG00_60@BBL",
            k_value=0.0432,
            n_coef=1.0,
            confidence=0,
        )
    ]

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        rows = await service.submit_auto_result(
            db=db_session,
            session_id=s.id,
            edits=[{"tray_id": 0, "k_value": 0.05, "name": "PLA – PA 0.05", "save": True}],
        )
    assert len(rows) == 1
    assert abs(rows[0].pa_k_value - 0.05) < 1e-9


@pytest.mark.asyncio
async def test_an_unapplied_auto_result_is_still_written_to_the_printer(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    """ "Apply to slot" unticked: the K goes to the printer's table (Studio saves every
    automatic result, ``set_PA_calib_result``) but is not selected on the slot, and the
    slot's active row stays. Unticking it used to drop the result altogether (X2D, 2026-12-03)."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    printer = await printer_factory(model="X2D")
    bound = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG99",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=1,
        pa_k_value=0.03,
        cali_mode="pa_line",
        source="manual",
        is_active=True,
        cali_idx=2,
        name="bound",
    )
    db_session.add(bound)
    s = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="auto_pa_line",
        method="auto",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=1,
        filaments_json='[{"ams_id":0,"slot_id":0,"tray_id":0,"filament_id":"GFG99","extruder_id":1}]',
        status="awaiting_user_input",
        stage=1,
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)
    mock_client.state.extrusion_cali_results = [
        ExtrusionCaliResult(
            tray_id=0,
            ams_id=0,
            slot_id=0,
            extruder_id=1,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            filament_id="GFG99",
            setting_id="",
            k_value=0.01943,
            n_coef=0.75,
            confidence=0,
            nozzle_pos_id=1,
            nozzle_sn="N/A",
        )
    ]
    mock_client.get_kprofiles = AsyncMock(
        return_value=[SimpleNamespace(slot_id=9, filament_id="GFG99", name="GFG99 PA 0.0194", k_value="0.019430")]
    )

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        rows = await service.submit_auto_result(
            db=db_session,
            session_id=s.id,
            edits=[{"tray_id": 0, "name": "GFG99 PA 0.0194", "save": True, "apply": False}],
        )

    assert len(rows) == 1 and rows[0].is_active is False
    mock_client.extrusion_cali_set.assert_called_once()
    mock_client.extrusion_cali_sel.assert_not_called()
    # Written back as Studio does: the printer's own setting id, unit, slot and hotend.
    sent = mock_client.extrusion_cali_set.call_args.kwargs
    assert sent["setting_id"] == "" and (sent["ams_id"], sent["slot_id"], sent["extruder_id"]) == (0, 0, 1)
    assert (sent["nozzle_pos"], sent["nozzle_sn"]) == (1, "N/A")
    await db_session.refresh(bound)
    assert bound.is_active is True


@pytest.mark.asyncio
async def test_submit_auto_result_saves_each_filament_under_its_own_tray(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    """Two filaments, two trays: each result is saved under ITS filament and selected on ITS slot.

    ``save_result`` used to read ``filaments_json[0]`` for every row, so the
    second tray's result was filed as the first filament and selected on the
    first slot (N01 stage C, §11.2 — every printer).
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    printer = await printer_factory(model="X1C")
    s = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="auto_pa_line",
        method="auto",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json=(
            '[{"ams_id":0,"slot_id":0,"tray_id":0,"filament_id":"GFG00","setting_id":"GFG00_60@BBL"},'
            '{"ams_id":1,"slot_id":1,"tray_id":5,"filament_id":"GFL99","setting_id":"GFSL99"}]'
        ),
        status="awaiting_user_input",
        stage=1,
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    def _result(tray_id, ams_id, slot_id, filament_id, setting_id, k):
        return ExtrusionCaliResult(
            tray_id=tray_id,
            ams_id=ams_id,
            slot_id=slot_id,
            extruder_id=0,
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            filament_id=filament_id,
            setting_id=setting_id,
            k_value=k,
            n_coef=1.0,
            confidence=0,
        )

    mock_client.state.extrusion_cali_results = [
        _result(0, 0, 0, "GFG00", "GFG00_60@BBL", 0.0432),
        _result(5, 1, 1, "GFL99", "GFSL99", 0.0211),
    ]
    # The printer's table after the two writes: each row gets its own index.
    mock_client.get_kprofiles = AsyncMock(
        return_value=[
            SimpleNamespace(slot_id=7, filament_id="GFG00", name="PETG", k_value="0.043200", nozzle_pos=-1),
            SimpleNamespace(slot_id=8, filament_id="GFL99", name="PLA", k_value="0.021100", nozzle_pos=-1),
        ]
    )

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        rows = await service.submit_auto_result(
            db=db_session,
            session_id=s.id,
            edits=[
                {"tray_id": 0, "name": "PETG", "save": True},
                {"tray_id": 5, "name": "PLA", "save": True},
            ],
        )

    assert [(r.filament_id, r.filament_setting_id) for r in rows] == [
        ("GFG00", "GFG00_60@BBL"),
        ("GFL99", "GFSL99"),
    ]
    written = [c.kwargs for c in mock_client.extrusion_cali_set.call_args_list]
    assert [(w["tray_id"], w["filament_id"]) for w in written] == [(0, "GFG00"), (5, "GFL99")]
    selected = [c.kwargs for c in mock_client.extrusion_cali_sel.call_args_list]
    assert [(c["ams_id"], c["tray_id"], c["cali_idx"], c["filament_id"]) for c in selected] == [
        (0, 0, 7, "GFG00"),
        (1, 1, 8, "GFL99"),
    ]


# ---------- cancel_session ----------


@pytest.mark.asyncio
async def test_cancel_session_running_auto_stops_print(
    service,
    db_session,
    printer_factory,
    mock_client,
):
    printer = await printer_factory(model="X1C")
    s = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="auto_pa_line",
        method="auto",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json="[]",
        status="running",
        stage=1,
        mqtt_sequence_id="SEQ-X",
    )
    db_session.add(s)
    await db_session.commit()
    await db_session.refresh(s)

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        await service.cancel_session(db=db_session, session_id=s.id)
    await db_session.refresh(s)
    assert s.status == "cancelled"
    mock_client.stop_print.assert_called_once()


# ---------- resolve_active_calibration ----------


@pytest.mark.asyncio
async def test_resolve_returns_active_row(db_session, printer_factory):
    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="P1S")
    db_session.add(
        FilamentCalibration(
            printer_id=printer.id,
            filament_id="GFG00",
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            extruder_id=0,
            pa_k_value=0.048,
            cali_mode="pa_line",
            source="manual",
            is_active=True,
            cali_idx=3,
            name="r1",
        )
    )
    await db_session.commit()

    row = await resolve_active_calibration(
        db=db_session,
        printer_id=printer.id,
        filament_id="GFG00",
        nozzle_dia=0.4,
        nozzle_vol_type="standard",
        extruder_id=0,
    )
    assert row is not None
    assert row.cali_idx == 3


@pytest.mark.asyncio
async def test_resolve_no_match_returns_none(db_session, printer_factory):
    printer = await printer_factory(model="X1C")
    row = await resolve_active_calibration(
        db=db_session,
        printer_id=printer.id,
        filament_id="UNKNOWN",
        nozzle_dia=0.4,
        nozzle_vol_type="standard",
        extruder_id=0,
    )
    assert row is None


# ---------- parse_nozzle_vol_type ----------


def test_parse_nozzle_vol_type_known_prefixes():
    assert parse_nozzle_vol_type("HS00-0.4") == "standard"
    assert parse_nozzle_vol_type("HH00-0.4") == "high_flow"
    assert parse_nozzle_vol_type("HU00-0.2") == "tpu_high_flow"
    assert parse_nozzle_vol_type("HY00-0.8") == "hybrid"


def test_parse_nozzle_vol_type_fallbacks():
    assert parse_nozzle_vol_type(None) == "standard"
    assert parse_nozzle_vol_type("") == "standard"
    assert parse_nozzle_vol_type("XX99-0.4") == "standard"


# ---------- derive_effective_filament_id ----------


@pytest.mark.asyncio
async def test_derive_effective_filament_id_prefers_bambu_id(db_session):
    spool = MagicMock(filament_family_id=None, bambu_filament_id="GFG96", slicer_filament="GFSL05")
    assert await derive_effective_filament_id(spool=spool, slot_tray_info_idx="GFB99", db=db_session) == "GFG96"


@pytest.mark.asyncio
async def test_derive_effective_filament_id_falls_back_to_slicer(db_session):
    spool = MagicMock(filament_family_id=None, bambu_filament_id=None, slicer_filament="GFSL05_07")
    # the resolver strips the version suffix and maps setting_id -> family
    assert await derive_effective_filament_id(spool=spool, slot_tray_info_idx="GFB99", db=db_session) == "GFL05"


@pytest.mark.asyncio
async def test_derive_effective_filament_id_falls_back_to_slot(db_session):
    spool = MagicMock(filament_family_id=None, bambu_filament_id=None, slicer_filament=None)
    assert await derive_effective_filament_id(spool=spool, slot_tray_info_idx="GFB99", db=db_session) == "GFB99"


@pytest.mark.asyncio
async def test_derive_effective_filament_id_returns_none_when_nothing(db_session):
    assert await derive_effective_filament_id(spool=None, slot_tray_info_idx=None, db=db_session) is None


# ---------- apply_active_calibration_to_slot ----------


@pytest.mark.asyncio
async def test_apply_resolves_combo_and_matches_live_kprofile(db_session, printer_factory):
    """Live cali_idx differs from cached cali_idx — bind must use the LIVE one
    after stable-identity match against client.state.kprofiles."""
    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="X1C")
    fc = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG96",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        pa_k_value=0.025,
        cali_mode="pa_line",
        source="manual",
        is_active=True,
        cali_idx=3,
        name="PETG-HF K=0.025",
    )
    db_session.add(fc)
    await db_session.commit()

    live_kp = MagicMock(
        slot_id=5,
        k_value="0.025000",
        filament_id="GFG96",
        extruder_id=0,
        nozzle_diameter="0.4",
    )
    live_kp.name = "PETG-HF K=0.025"  # `name` is a MagicMock-reserved kwarg
    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [live_kp]
    client.extrusion_cali_sel = MagicMock(return_value=(True, "0"))

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.4,
        )

    assert fired is True
    assert row is not None and row.id == fc.id
    args = client.extrusion_cali_sel.call_args.kwargs
    assert args["cali_idx"] == 5  # live slot, NOT the stale cached cali_idx=3


@pytest.mark.asyncio
async def test_apply_reports_a_select_the_client_did_not_send(db_session, printer_factory):
    """A select the client refused (not connected, a slot the printer does not have) bound nothing.

    Answering "fired" made ``main.on_ams_change`` log "Re-applied K-profile
    (drift detected)" on every AMS change without end (N01 stage C, §11.7 —
    every printer).
    """
    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="X1C")
    fc = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG96",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        pa_k_value=0.025,
        cali_mode="pa_line",
        source="manual",
        is_active=True,
        cali_idx=5,
        name="PETG-HF K=0.025",
    )
    db_session.add(fc)
    await db_session.commit()

    live_kp = MagicMock(slot_id=5, k_value="0.025000", filament_id="GFG96", extruder_id=0, nozzle_diameter="0.4")
    live_kp.name = "PETG-HF K=0.025"
    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [live_kp]
    client.extrusion_cali_sel = MagicMock(return_value=False)

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.4,
        )

    assert client.extrusion_cali_sel.called
    assert fired is False
    assert row is not None and row.id == fc.id
    assert not client.note_assignment_cali_idx.called


@pytest.mark.asyncio
async def test_apply_returns_false_when_no_active_row(db_session, printer_factory):
    printer = await printer_factory(model="X1C")
    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = []

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.4,
        )
    assert fired is False
    assert row is None


@pytest.mark.asyncio
async def test_apply_returns_false_when_cache_stale(db_session, printer_factory):
    """Cache has a row, but printer's live list has nothing matching → no bind,
    but the cache row is still returned so the caller knows."""
    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="X1C")
    fc = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG96",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        pa_k_value=0.025,
        cali_mode="pa_line",
        source="manual",
        is_active=True,
        name="PETG-HF K=0.025",
    )
    db_session.add(fc)
    await db_session.commit()

    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = []

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.4,
        )
    assert fired is False
    assert row is not None
    assert row.id == fc.id


@pytest.mark.asyncio
async def test_apply_returns_false_when_client_disconnected(db_session, printer_factory):
    printer = await printer_factory(model="X1C")
    client = MagicMock()
    client.state.connected = False

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.4,
        )
    assert fired is False
    assert row is None


# ---------- sync_printer_kprofiles_to_cache ----------


@pytest.mark.asyncio
async def test_sync_creates_new_cache_rows_inactive(db_session, printer_factory):
    """Printer reports a profile we don't have cached → create row, is_active=False."""
    from sqlalchemy import select

    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="X1C")
    live_kp = MagicMock(
        slot_id=2,
        k_value="0.025",
        filament_id="GFG96",
        extruder_id=0,
        nozzle_diameter="0.4",
        nozzle_id="HS00-0.4",
        setting_id="GFSG96",
    )
    live_kp.name = "PETG-HF K=0.025"
    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [live_kp]

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        touched = await sync_printer_kprofiles_to_cache(db=db_session, printer_id=printer.id)

    assert touched == 1
    rows = (
        (await db_session.execute(select(FilamentCalibration).where(FilamentCalibration.printer_id == printer.id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].is_active is False
    assert rows[0].source == "printer_sync"
    assert rows[0].cali_idx == 2
    assert rows[0].pa_k_value == 0.025


@pytest.mark.asyncio
async def test_sync_refreshes_stale_cali_idx_on_existing_row(db_session, printer_factory):
    """Existing cache row has stale cali_idx → sync updates it."""
    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="X1C")
    fc = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG96",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        pa_k_value=0.025,
        cali_mode="pa_line",
        source="manual",
        is_active=True,
        cali_idx=2,
        name="PETG-HF K=0.025",
    )
    db_session.add(fc)
    await db_session.commit()

    # Printer reordered — same identity, different slot
    live_kp = MagicMock(
        slot_id=7,
        k_value="0.025",
        filament_id="GFG96",
        extruder_id=0,
        nozzle_diameter="0.4",
        nozzle_id="HS00-0.4",
        setting_id="GFSG96",
    )
    live_kp.name = "PETG-HF K=0.025"
    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [live_kp]

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        touched = await sync_printer_kprofiles_to_cache(db=db_session, printer_id=printer.id)

    assert touched == 1
    await db_session.refresh(fc)
    assert fc.cali_idx == 7
    assert fc.is_active is True  # sync doesn't touch is_active on existing rows


@pytest.mark.asyncio
async def test_sync_idempotent_when_already_in_sync(db_session, printer_factory):
    """Cache + live agree → no touches."""
    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="X1C")
    fc = FilamentCalibration(
        printer_id=printer.id,
        filament_id="GFG96",
        filament_setting_id="GFSG96",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        pa_k_value=0.025,
        cali_mode="pa_line",
        source="manual",
        is_active=True,
        cali_idx=5,
        name="PETG-HF K=0.025",
        nozzle_id="HS00-0.4",
    )
    db_session.add(fc)
    await db_session.commit()

    live_kp = MagicMock(
        slot_id=5,
        k_value="0.025",
        filament_id="GFG96",
        extruder_id=0,
        nozzle_diameter="0.4",
        nozzle_id="HS00-0.4",
        setting_id="GFSG96",
    )
    live_kp.name = "PETG-HF K=0.025"
    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [live_kp]

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        touched = await sync_printer_kprofiles_to_cache(db=db_session, printer_id=printer.id)
    assert touched == 0


def _live_kprofile(slot_id: int, k: str, nozzle: str, *, name: str, extruder: int = 0, filament_id: str = "GFG96"):
    kp = MagicMock(
        slot_id=slot_id,
        k_value=k,
        filament_id=filament_id,
        extruder_id=extruder,
        nozzle_diameter=nozzle,
        nozzle_id=f"HS00-{nozzle}",
        setting_id="GFSG96",
    )
    kp.name = name  # `name` is a MagicMock-reserved kwarg
    return kp


async def _cached_calibration(
    db_session, printer_id: int, *, nozzle: float, name: str, k: float, extruder: int = 0, flow: str = "standard"
):
    from backend.app.models.filament_calibration import FilamentCalibration

    fc = FilamentCalibration(
        printer_id=printer_id,
        filament_id="GFG96",
        filament_setting_id="GFSG96",
        nozzle_diameter=nozzle,
        nozzle_volume_type=flow,
        extruder_id=extruder,
        pa_k_value=k,
        cali_mode="pa_line",
        source="manual",
        is_active=True,
        name=name,
        nozzle_id=f"{'HH' if flow == 'high_flow' else 'HS'}00-{nozzle}",
    )
    db_session.add(fc)
    await db_session.commit()
    return fc


@pytest.mark.asyncio
async def test_sync_leaves_a_nozzle_it_has_no_table_for_alone(db_session, printer_factory):
    """The 0.6 table arriving must not prune the 0.4 calibrations.

    The live list used to be whichever response came last, so a reply for one
    nozzle hard-deleted every other nozzle's calibrations together with the
    spool links and notes hanging off them.
    """
    from sqlalchemy import select

    from backend.app.models.filament_calibration import FilamentCalibration
    from backend.app.models.kprofile_note import KProfileNote
    from backend.app.models.spool import Spool
    from backend.app.models.spool_k_profile import SpoolKProfile

    printer = await printer_factory(model="X1C")
    fc_04 = await _cached_calibration(db_session, printer.id, nozzle=0.4, name="PETG 0.4", k=0.025)
    spool = Spool(material="PETG", filament_family_id="GFG96")
    db_session.add(spool)
    await db_session.commit()
    db_session.add(
        SpoolKProfile(spool_id=spool.id, printer_id=printer.id, extruder=0, filament_calibration_id=fc_04.id)
    )
    db_session.add(KProfileNote(filament_calibration_id=fc_04.id, note="dry box only"))
    await db_session.commit()

    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [_live_kprofile(1, "0.018", "0.6", name="PETG 0.6")]

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        await sync_printer_kprofiles_to_cache(db=db_session, printer_id=printer.id)

    rows = (
        (await db_session.execute(select(FilamentCalibration).where(FilamentCalibration.printer_id == printer.id)))
        .scalars()
        .all()
    )
    assert sorted(r.nozzle_diameter for r in rows) == [0.4, 0.6]
    links = (await db_session.execute(select(SpoolKProfile).where(SpoolKProfile.spool_id == spool.id))).scalars().all()
    assert [link.filament_calibration_id for link in links] == [fc_04.id]
    notes = (await db_session.execute(select(KProfileNote))).scalars().all()
    assert [n.filament_calibration_id for n in notes] == [fc_04.id]


@pytest.mark.asyncio
async def test_sync_still_prunes_what_a_nozzles_own_table_dropped(db_session, printer_factory):
    """Printer is the source of truth within the table it answered with."""
    from sqlalchemy import select

    from backend.app.models.filament_calibration import FilamentCalibration

    printer = await printer_factory(model="X1C")
    kept = await _cached_calibration(db_session, printer.id, nozzle=0.4, name="PETG 0.4", k=0.025)
    dropped = await _cached_calibration(db_session, printer.id, nozzle=0.4, name="PETG 0.4 right", k=0.03, extruder=1)

    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [_live_kprofile(1, "0.025", "0.4", name="PETG 0.4")]

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        await sync_printer_kprofiles_to_cache(db=db_session, printer_id=printer.id)

    ids = (
        (await db_session.execute(select(FilamentCalibration.id).where(FilamentCalibration.printer_id == printer.id)))
        .scalars()
        .all()
    )
    assert kept.id in ids
    assert dropped.id not in ids


@pytest.mark.asyncio
async def test_apply_binds_the_index_of_the_calibrations_own_nozzle(db_session, printer_factory):
    """The live table now holds every nozzle's entries at once, and ``cali_idx``
    is numbered per nozzle. A 0.6 calibration must bind the 0.6 table's index
    even when the 0.4 table carries an entry with the same name and K."""
    printer = await printer_factory(model="X1C")
    await _cached_calibration(db_session, printer.id, nozzle=0.6, name="PETG", k=0.025)

    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [
        _live_kprofile(3, "0.025000", "0.4", name="PETG"),
        _live_kprofile(5, "0.025000", "0.6", name="PETG"),
    ]
    client.extrusion_cali_sel = MagicMock(return_value=(True, "0"))

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, _row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.6,
        )

    assert fired is True
    assert client.extrusion_cali_sel.call_args.kwargs["cali_idx"] == 5


@pytest.mark.asyncio
async def test_apply_binds_the_index_of_the_calibrations_own_hotend(db_session, printer_factory):
    printer = await printer_factory(model="H2D")
    await _cached_calibration(db_session, printer.id, nozzle=0.4, name="PETG", k=0.025, extruder=1)

    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [
        _live_kprofile(3, "0.025000", "0.4", name="PETG", extruder=0),
        _live_kprofile(7, "0.025000", "0.4", name="PETG", extruder=1),
    ]
    client.extrusion_cali_sel = MagicMock(return_value=(True, "0"))

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, _row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.4,
            extruder_id=1,
        )

    assert fired is True
    assert client.extrusion_cali_sel.call_args.kwargs["cali_idx"] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize(("flow", "expected_idx"), [("high_flow", 4), ("standard", 3)])
async def test_a_spool_linked_for_both_flow_types_binds_the_requested_one(
    db_session, printer_factory, flow, expected_idx
):
    """A spool may hold a Standard AND a High Flow profile for the same nozzle
    (one per extruder / diameter / flow type, as BambuStudio keys them). The
    link used to be picked by diameter alone — the first one won."""
    from backend.app.models.spool import Spool
    from backend.app.models.spool_k_profile import SpoolKProfile

    printer = await printer_factory(model="X1C")
    standard = await _cached_calibration(db_session, printer.id, nozzle=0.4, name="PETG S", k=0.025)
    high_flow = await _cached_calibration(db_session, printer.id, nozzle=0.4, name="PETG HF", k=0.018, flow="high_flow")
    spool = Spool(material="PETG", filament_family_id="GFG96")
    db_session.add(spool)
    await db_session.commit()
    for fc in (standard, high_flow):  # the Standard link first: the order a bare "first match" would take
        db_session.add(
            SpoolKProfile(spool_id=spool.id, printer_id=printer.id, extruder=0, filament_calibration_id=fc.id)
        )
    await db_session.commit()

    client = MagicMock()
    client.state.connected = True
    client.state.kprofiles = [
        _live_kprofile(3, "0.025000", "0.4", name="PETG S"),
        _live_kprofile(4, "0.018000", "0.4", name="PETG HF"),
    ]
    client.extrusion_cali_sel = MagicMock(return_value=(True, "0"))

    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = client
        fired, _row = await apply_active_calibration_to_slot(
            db=db_session,
            printer_id=printer.id,
            ams_id=0,
            slot_id=0,
            filament_id="GFG96",
            nozzle_diameter=0.4,
            nozzle_volume_type=flow,
            spool_id=spool.id,
        )

    assert fired is True
    assert client.extrusion_cali_sel.call_args.kwargs["cali_idx"] == expected_idx


@pytest.mark.asyncio
async def test_start_flow_rate_stage2_dispatches_with_baseline_override(
    service,
    db_session,
    printer_factory,
):
    """Wave 5: stage-2 reads the parent's dispatch_args_json + coarse_ratio
    and calls _run_calibration_print(pass_n=2, baseline_flow_ratio=coarse_ratio).
    Pin the call shape so the production wizard's two-pass flow keeps
    re-running pass 2 against the picked coarse ratio + the original
    presets after the operator saves the coarse pick."""
    from unittest.mock import AsyncMock

    printer = await printer_factory(model="P1S")
    parent = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json='[{"ams_id":1,"slot_id":2,"tray_id":3,"filament_id":"GFG00"}]',
        status="awaiting_user_input",
        stage=1,
        coarse_ratio=1.05,
        dispatch_args_json=json.dumps(
            {
                "spec": {"nozzle_diameter": 0.4},
                "printer_preset": {"source": "cloud", "id": "PMU_X"},
                "process_preset": {"source": "cloud", "id": "PPU_X"},
                "filament_presets": [{"source": "cloud", "id": "PFU_X"}],
                "bundle": None,
                "slicer": None,
                "bed_type": "Textured PEI Plate",
                "print_options": None,
                "swap_macros": None,
            }
        ),
    )
    db_session.add(parent)
    await db_session.commit()
    await db_session.refresh(parent)

    fake_stage2 = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json=parent.filaments_json,
        status="running",
        stage=2,
        parent_session_id=parent.id,
        coarse_ratio=1.05,
    )
    db_session.add(fake_stage2)
    await db_session.commit()
    await db_session.refresh(fake_stage2)

    mock_run = AsyncMock(return_value=fake_stage2)
    with patch.object(service, "_run_calibration_print", mock_run):
        stage2 = await service._start_flow_rate_stage2(db=db_session, parent=parent)

    assert stage2.id == fake_stage2.id
    # The helper was invoked with pass_n=2, the baseline override, and the
    # filament's AMS/slot/tray picked up from the parent's filaments_json.
    kw = mock_run.call_args.kwargs
    assert kw["pass_n"] == 2
    assert kw["baseline_flow_ratio"] == 1.05
    assert kw["stage"] == 2
    assert kw["parent_session_id"] == parent.id
    assert kw["coarse_ratio"] == 1.05
    assert kw["ams_id"] == 1 and kw["slot_id"] == 2 and kw["tray_id"] == 3
    assert kw["dispatch_args"]["filament_presets"][0]["id"] == "PFU_X"


@pytest.mark.asyncio
async def test_start_flow_rate_stage2_rejects_missing_dispatch_args(
    service,
    db_session,
    printer_factory,
):
    """A parent session created before m070 has no dispatch_args_json —
    the stage-2 path raises rather than silently slicing without presets."""
    printer = await printer_factory(model="P1S")
    parent = CalibrationSession(
        printer_id=printer.id,
        user_id=None,
        cali_mode="flow_rate",
        method="manual",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=0,
        filaments_json="[]",
        status="awaiting_user_input",
        stage=1,
        coarse_ratio=1.05,
        dispatch_args_json=None,
    )
    db_session.add(parent)
    await db_session.commit()
    await db_session.refresh(parent)

    with pytest.raises(ValueError, match="dispatch_args_json"):
        await service._start_flow_rate_stage2(db=db_session, parent=parent)


@pytest.mark.asyncio
async def test_flow_pass_reslice_uses_the_effective_plate(service, db_session, printer_factory, monkeypatch):
    """Spec slicing-setup r5 §8.2: the fine pass re-slices with the stored
    arguments, and builder and CLI get the same effective plate — the nested
    spec value when set, else the top-level one — checked against the slicer."""
    from fastapi import HTTPException

    from backend.app.services import calib_3mf_builder, preset_resolver, slicer_api, slicer_routing

    seen: dict = {"builder": [], "cli": []}

    async def online(db):
        return True

    async def resolve(db, *, slicer_override=None):
        return slicer_routing.SlicerTarget(slicer_override or "bambu_studio", base_url="http://sidecar.invalid")

    def build(*, cali_mode, spec, extruder_count, pass_n):
        seen["builder"].append((pass_n, spec.get("bed_type")))
        return b"not-a-zip"

    async def preset(db, user, ref, slot):
        return "{}"

    async def stall(db):
        return 60

    class Svc:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def slice_with_profiles(self, **kw):
            seen["cli"].append(kw.get("bed_type"))
            raise slicer_api.SlicerApiError("stopped by the test")

    monkeypatch.setattr(slicer_routing, "any_sidecar_online", online)
    monkeypatch.setattr(slicer_routing, "resolve_slicer", resolve)
    monkeypatch.setattr(calib_3mf_builder, "build_calibration_3mf", build)
    monkeypatch.setattr(preset_resolver, "resolve_preset_ref", preset)
    monkeypatch.setattr(slicer_api, "SlicerApiService", Svc)
    monkeypatch.setattr(slicer_api, "get_stall_timeout_seconds", stall)

    printer = await printer_factory(model="P1S")

    def parent(dispatch_args: dict) -> CalibrationSession:
        return CalibrationSession(
            printer_id=printer.id,
            user_id=None,
            cali_mode="flow_rate",
            method="manual",
            nozzle_diameter=0.4,
            nozzle_volume_type="standard",
            extruder_id=0,
            filaments_json='[{"ams_id":0,"slot_id":0,"tray_id":0,"filament_id":"GFG00"}]',
            status="awaiting_user_input",
            stage=1,
            coarse_ratio=1.05,
            dispatch_args_json=json.dumps(
                {
                    "printer_preset": {"source": "standard", "id": "P"},
                    "process_preset": {"source": "standard", "id": "Q"},
                    "filament_presets": [{"source": "standard", "id": "F"}],
                    "print_options": None,
                    "swap_macros": None,
                    **dispatch_args,
                }
            ),
        )

    conflict = parent({"spec": {"bed_type": "Engineering Plate"}, "bed_type": "Cool Plate", "slicer": None})
    with pytest.raises(ValueError, match="The slicer failed on the calibration slice"):
        await service._start_flow_rate_stage2(db=db_session, parent=conflict)
    assert seen["builder"] == [(2, "Engineering Plate")]
    assert seen["cli"] == ["Engineering Plate"]

    orca_only = parent({"spec": {"bed_type": ""}, "bed_type": "Textured Cool Plate", "slicer": None})
    with pytest.raises(HTTPException) as refused:
        await service._start_flow_rate_stage2(db=db_session, parent=orca_only)
    assert refused.value.status_code == 422
    assert seen["builder"] == [(2, "Engineering Plate")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "mode", "method", "asks"),
    [
        # Bambu Studio asks its 16-results question in the MANUAL PA branch, outside the X1 series...
        ("P1S", CaliMode.PA_LINE, CaliMethod.MANUAL, True),
        ("P1S", CaliMode.PA_PATTERN, CaliMethod.MANUAL, True),
        ("X1C", CaliMode.PA_LINE, CaliMethod.MANUAL, False),
        # ...and never before the automatic one.
        ("X1C", CaliMode.AUTO_PA_LINE, CaliMethod.AUTO, False),
    ],
)
async def test_pa_history_question_is_studios_manual_branch(
    service, db_session, printer_factory, mock_client, model, mode, method, asks
):
    from backend.app.services.auto_pa_gate import AutoPaRefused
    from backend.app.services.bambu_mqtt import KProfile
    from backend.app.services.calibration_mode_registry import ModeState

    printer = await printer_factory(model=model)
    mock_client.model = model
    mock_client.state.kprofiles = [
        KProfile(
            slot_id=0,
            extruder_id=0,
            nozzle_id="HS00-0.4",
            nozzle_diameter="0.4",
            filament_id="GFA00",
            name=f"k{i}",
            k_value="0.02",
        )
        for i in range(16)
    ]
    reached = AsyncMock(side_effect=RuntimeError("reached the print"))
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch("backend.app.services.calibration_service.get_mode_state", return_value=ModeState.PRODUCTION),
        patch.object(service, "_run_calibration_print", reached),
    ):
        pm.get_client.return_value = mock_client
        kwargs = {
            "db": db_session,
            "printer_id": printer.id,
            "cali_mode": mode,
            "method": method,
            "nozzle_diameter": 0.4,
            "nozzle_volume_type": "standard",
            "extruder_id": 0,
            "filaments": [
                CalibFilamentInput(
                    ams_id=0,
                    slot_id=0,
                    tray_id=0,
                    filament_id="GFG00",
                    filament_setting_id="GFG00_60@BBL",
                    bed_temp=60,
                    nozzle_temp=220,
                    max_volumetric_speed=12.0,
                )
            ],
            "user_id": None,
        }
        if asks:
            with pytest.raises(AutoPaRefused) as exc:
                await service.start_calibration(**kwargs)
            assert exc.value.code == "pa_history_full"
            reached.assert_not_called()
            # "Continue anyway" goes on to the print.
            with pytest.raises(RuntimeError, match="reached the print"):
                await service.start_calibration(**kwargs, allow_full_pa_history=True)
        elif method == CaliMethod.MANUAL:
            with pytest.raises(RuntimeError, match="reached the print"):
                await service.start_calibration(**kwargs)
        else:
            session = await service.start_calibration(**kwargs)
            assert session.status == "running"


@pytest.mark.asyncio
async def test_newer_auto_pa_prints_with_studios_object_and_tray_colour(
    service, db_session, printer_factory, mock_client
):
    """``fun`` bit 40 (an X2D): the run is a print — the presets are kept, each filament gets its
    template object (Studio's combobox position) and its tray colour; no classic command goes out."""
    from backend.app.schemas.filament_calibration import PresetRef
    from backend.app.services.calibration_mode_registry import ModeState

    printer = await printer_factory(model="X2D")
    mock_client.model = "X2D"
    mock_client.state.is_support_new_auto_cali = True
    mock_client.state.raw_data = {"ams": {"ams": [{"id": "0", "tray": [{"id": "2", "tray_color": "FF8800FF"}]}]}}
    reached = AsyncMock(side_effect=RuntimeError("reached the print"))
    ref = PresetRef(source="standard", id="x")
    with (
        patch("backend.app.services.calibration_service.printer_manager") as pm,
        patch("backend.app.services.calibration_service.get_mode_state", return_value=ModeState.PRODUCTION),
        patch.object(service, "_run_calibration_print", reached),
    ):
        pm.get_client.return_value = mock_client
        with pytest.raises(RuntimeError, match="reached the print"):
            await service.start_calibration(
                db=db_session,
                printer_id=printer.id,
                cali_mode=CaliMode.AUTO_PA_LINE,
                method=CaliMethod.AUTO,
                nozzle_diameter=0.4,
                nozzle_volume_type="standard",
                extruder_id=1,
                filaments=[CalibFilamentInput(0, 2, 2, "GFG99", "", 70, 250, 12.0)],
                user_id=None,
                printer_preset=ref,
                process_preset=ref,
                filament_presets=[ref],
            )
    mock_client.extrusion_cali_start.assert_not_called()
    payload = reached.call_args.kwargs["filaments_payload"][0]
    assert payload["model_index"] == 2  # deputy extruder, slot 2
    assert payload["color"] == "#FF8800"
    assert reached.call_args.kwargs["method"] == CaliMethod.AUTO


@pytest.mark.asyncio
async def test_finished_newer_auto_pa_asks_for_its_result_until_it_arrives(db_session, printer_factory, mock_client):
    """Studio's calibration page asks ``extrusion_cali_get_result`` on every update after FINISH; the
    session waits in ``running`` until the measurement is in."""
    from backend.app.models.archive import PrintArchive
    from backend.app.models.calibration_session import CalibrationSession
    from backend.app.services.calibration_service import reconcile_session_status

    printer = await printer_factory(model="X2D")
    session = CalibrationSession(
        printer_id=printer.id,
        cali_mode="auto_pa_line",
        method="auto",
        nozzle_diameter=0.4,
        nozzle_volume_type="standard",
        extruder_id=1,
        filaments_json="[]",
        status="running",
        dispatch_args_json="{}",
    )
    db_session.add(session)
    await db_session.commit()
    db_session.add(
        PrintArchive(
            filename="auto_pa_line_calib_mode.gcode.3mf",
            file_path="",
            file_size=0,
            status="completed",
            calibration_session_id=session.id,
            printer_id=printer.id,
        )
    )
    await db_session.commit()
    mock_client.state.extrusion_cali_status = "printing"
    mock_client.extrusion_cali_query_result = MagicMock(return_value=(True, "SEQ"))
    with patch("backend.app.services.calibration_service.printer_manager") as pm:
        pm.get_client.return_value = mock_client
        assert await reconcile_session_status(db_session, session) is False
        assert session.status == "running"
        mock_client.extrusion_cali_query_result.assert_called_once_with(nozzle_diameter="0.4")
        mock_client.state.extrusion_cali_status = "completed"
        assert await reconcile_session_status(db_session, session) is True
    assert session.status == "awaiting_user_input"
