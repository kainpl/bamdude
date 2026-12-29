"""A slicer refusal reaches the person in their language through the frames around it.

A calibration's coded CLI refusal goes out as our sentence alone: a frame
around it would nest two levels and the boundary translates one. Every other
sidecar failure of a calibration keeps its frame, which has its Ukrainian. A
slice job's unexpected failure is framed by a catalog sentence the scanner
sees, said in the reader's language when the job is read.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from httpx import AsyncClient

from backend.app.i18n.api_errors import translate_sentence
from backend.app.models.calibration_session import CalibrationSession
from backend.app.services.calibration_service import CalibrationService
from backend.app.services.slice_dispatch import SLICE_JOB_MESSAGES, slice_dispatch
from backend.app.services.slicer_api import SlicerApiServerError, SlicerCliRefusal
from backend.app.services.slicer_cli_refusals import SLICER_CLI_REFUSAL_MESSAGES

ROOT = Path(__file__).resolve().parents[4]
UK = json.loads((ROOT / "backend" / "app" / "data" / "api_errors_uk.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(ROOT / "scripts"))

import api_error_catalog as catalog_tool  # noqa: E402

BED = SLICER_CLI_REFUSAL_MESSAGES["CLI_FILAMENT_NOT_MATCH_BED_TYPE"]
WORDS = "Plate 1: Cool Plate does not support filament 1"


async def _calibration_refused(monkeypatch, printer_factory, db_session, failure: Exception) -> ValueError:
    """Start a flow-rate fine pass whose slice fails with ``failure``; the ValueError it raises."""
    from backend.app.services import calib_3mf_builder, preset_resolver, slicer_api, slicer_routing

    async def online(_db):
        return True

    async def resolve(_db, *, slicer_override=None):
        return slicer_routing.SlicerTarget(slicer_override or "bambu_studio", base_url="http://sidecar.invalid")

    async def preset(_db, _user, _ref, _slot):
        return "{}"

    async def stall(_db):
        return 60

    class Svc:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def slice_with_profiles(self, **_kw):
            raise failure

    monkeypatch.setattr(slicer_routing, "any_sidecar_online", online)
    monkeypatch.setattr(slicer_routing, "resolve_slicer", resolve)
    monkeypatch.setattr(calib_3mf_builder, "build_calibration_3mf", lambda **_kw: b"not-a-zip")
    monkeypatch.setattr(preset_resolver, "resolve_preset_ref", preset)
    monkeypatch.setattr(slicer_api, "SlicerApiService", Svc)
    monkeypatch.setattr(slicer_api, "get_stall_timeout_seconds", stall)

    printer = await printer_factory(model="P1S")
    parent = CalibrationSession(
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
                "spec": {"bed_type": "Engineering Plate"},
                "bed_type": "Engineering Plate",
                "slicer": None,
            }
        ),
    )
    with pytest.raises(ValueError) as caught:
        await CalibrationService()._start_flow_rate_stage2(db=db_session, parent=parent)
    return caught.value


async def test_a_calibrations_coded_refusal_is_our_sentence_alone(monkeypatch, printer_factory, db_session):
    refusal = SlicerCliRefusal(
        f'{BED} The slicer says: "{WORDS}"',
        code=-61,
        plate=1,
        slicer="bambu",
        slicer_text="",
        diagnostic=WORDS,
        cli_output="Slicer process failed (exit code 195)",
    )
    error = await _calibration_refused(monkeypatch, printer_factory, db_session, refusal)
    assert str(error) == f'{BED} The slicer says: "{WORDS}"'
    assert translate_sentence(str(error), "uk") == f"{UK[BED]} Слайсер каже: «{WORDS}»"


async def test_another_sidecar_failure_keeps_its_frame_in_ukrainian(monkeypatch, printer_factory, db_session):
    failure = SlicerApiServerError("Slicer sidecar unreachable")
    error = await _calibration_refused(monkeypatch, printer_factory, db_session, failure)
    assert str(error) == "Slicer sidecar failed for calibration slice: Slicer sidecar unreachable"
    assert (
        translate_sentence(str(error), "uk") == "Сайдкар слайсера не нарізав калібрування: Сайдкар слайсера недоступний"
    )


async def test_a_slice_jobs_unexpected_failure_reads_in_the_readers_language(async_client: AsyncClient):
    async def run(_job_id: int) -> dict:
        raise RuntimeError("the disk went away")

    job = await slice_dispatch.enqueue(kind="library_file", source_id=1, source_name="m.3mf", run=run)
    task = slice_dispatch._tasks.get(job.id)
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), 10)
    assert job.error_detail == SLICE_JOB_MESSAGES["unexpected"].format("the disk went away")
    assert job.error_detail == "Unexpected error: the disk went away"

    uk = await async_client.get(f"/api/v1/slice-jobs/{job.id}", headers={"X-BamDude-Language": "uk"})
    assert uk.json()["error_detail"] == "Непередбачена помилка: the disk went away"


def test_the_catalog_scanner_finds_both_frames():
    found = catalog_tool.scan()
    assert "Unexpected error: {}" in found
    assert "Slicer sidecar failed for calibration slice: {}" in found
    assert UK["Unexpected error: {}"] == "Непередбачена помилка: {}"
    assert UK["Slicer sidecar failed for calibration slice: {}"] == "Сайдкар слайсера не нарізав калібрування: {}"
