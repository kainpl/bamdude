"""A forced cross-class arrange that finds no room slices the original layout (upstream #3945).

Re-slicing for a printer of the other nozzle class always adds ``--arrange``. On the X2D the second
extruder cannot reach the leftmost 20.5 mm, so a 240 mm part from an A1 has no room in the area both
extruders reach: Bambu Studio exits 235 "An error occurred when auto-arranging object(s)", while the
object's own position slices and prints. That slice is retried as laid out. An arrange the user ticked
is theirs, so its failure is reported; any other refusal is reported as before.
"""

import io
import json
import threading
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.app.api.routes.library import _is_arrange_failure, _run_slicer_with_fallback
from backend.app.schemas.slicer import PresetRef, SliceRequest

pytestmark = pytest.mark.unit

REAL_START = "M1002 gcode_claim_action : 1\nM620 M\nM620.10 A0 F74.8347 H0.4 C\n"

ARRANGE_FAILURE = (
    "Slicer CLI failed (500): Slicing failed with error from slicer: An error occurred when auto-arranging "
    "object(s). Slicer process failed (exit code 235)\nstdout: [error]   [BambuStudio.cpp:6801 run] arrange failed: "
    "ap.name Object_1 ap.bed_idx -1, plate index 1"
)
BOUNDARY_FAILURE = (
    "Slicer CLI failed (500): Slicing failed with error from slicer: Some objects are located over the boundary "
    "of the heated bed. Slicer process failed (exit code 204)"
)


def _sliced_3mf() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("3D/3dmodel.model", "<model/>")
        archive.writestr(
            "Metadata/project_settings.config",
            json.dumps({"machine_start_gcode": REAL_START, "filament_settings_id": ["Bambu PLA Basic"]}),
        )
    return buffer.getvalue()


def _source_3mf(printer_model: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("3D/3dmodel.model", "<model/>")
        archive.writestr(
            "Metadata/project_settings.config", json.dumps({"layer_height": "0.2", "printer_model": printer_model})
        )
        archive.writestr("Metadata/model_settings.config", "<config><object id='1'/></config>")
        archive.writestr(
            "Metadata/slice_info.config", "<config><plate><metadata key='index' value='1'/></plate></config>"
        )
    return buffer.getvalue()


def _request(**fields) -> SliceRequest:
    return SliceRequest(
        printer_preset=PresetRef(source="local", id="h2d"),
        process_preset=PresetRef(source="local", id="process"),
        filament_presets=[PresetRef(source="local", id="pla")],
        export_3mf=True,
        **fields,
    )


async def _run(
    request: SliceRequest, *, failure: str, source_model: str = "Bambu Lab X1 Carbon", plates: int = 1, merge=None
):
    """Slice ``request`` against a sidecar that answers ``failure`` to every arranged slice.

    Returns the result and one ``(plate, arrange, with_profiles)`` per sidecar call.
    """
    from backend.app.services import slice_per_plate, slicer_3mf_convert, slicer_api as slicer_api_module

    calls: list[tuple[int | None, bool, bool]] = []

    def _sidecar(with_profiles: bool):
        async def _slice(**kwargs):
            calls.append((kwargs.get("plate"), bool(kwargs.get("arrange")), with_profiles))
            if kwargs.get("arrange"):
                raise slicer_api_module.SlicerApiServerError(failure)
            return slicer_api_module.SliceResult(
                content=_sliced_3mf(), print_time_seconds=600, filament_used_g=12.0, filament_used_mm=4000.0
            )

        return _slice

    service = MagicMock()
    service.close = AsyncMock()
    service.slice_with_profiles = _sidecar(True)
    service.slice_without_profiles = _sidecar(False)
    service.resolve_profile = AsyncMock(return_value=slicer_api_module.ResolvedProfile(None, "sidecar_outdated"))

    async def _setting(_db, key):
        return {
            "preferred_slicer": "bambu_studio",
            "bambu_studio_api_url": "http://sidecar:3000",
            "orcaslicer_api_url": "http://sidecar:3000",
        }.get(key)

    async def _preset(*_args, **_kwargs):
        return json.dumps({"name": "Bambu Lab H2D 0.4 nozzle", "printer_model": "Bambu Lab H2D", "type": "machine"})

    with (
        patch("backend.app.api.routes.settings.get_setting", new=AsyncMock(side_effect=_setting)),
        patch("backend.app.services.preset_resolver.resolve_preset_ref", new=AsyncMock(side_effect=_preset)),
        patch.object(slicer_api_module, "SlicerApiService", return_value=service),
        patch.object(slicer_api_module, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        patch.object(slice_per_plate, "count_plates_in_3mf", return_value=plates),
        patch.object(slicer_3mf_convert, "merge_plate_3mfs", side_effect=merge or (lambda *_a, **_k: _sliced_3mf())),
    ):
        result = await _run_slicer_with_fallback(
            SimpleNamespace(get=AsyncMock(return_value=None)),
            model_bytes=_source_3mf(source_model),
            model_filename="board.3mf",
            request=request,
            current_user_id=None,
        )
    return result, calls


class TestTheForcedArrangeFallsBackToTheLayout:
    async def test_a_single_plate_slices_again_without_arrange(self):
        """The reporter's case: the same slice runs again without arrange, with the profiles still loaded."""
        (result, used_embedded), calls = await _run(_request(plate=1), failure=ARRANGE_FAILURE)

        assert used_embedded is False
        assert result.print_time_seconds == 600
        assert calls == [(1, True, True), (1, False, True)]

    async def test_slice_as_designed_takes_the_same_retry(self):
        (_result, used_embedded), calls = await _run(
            _request(plate=1, use_embedded_settings=True), failure=ARRANGE_FAILURE
        )

        assert used_embedded is True
        assert calls == [(1, True, False), (1, False, False)]

    async def test_slice_all_retries_each_plate_that_cannot_be_arranged(self):
        """Slicing all plates arranges each plate on its own; each one that finds no room is sliced as laid out."""
        (result, _), calls = await _run(_request(plate=0), failure=ARRANGE_FAILURE, plates=2)

        assert result.print_time_seconds == 1200
        assert calls == [(1, True, True), (1, False, True), (2, True, True), (2, False, True)]


class TestTheMerge:
    async def test_the_per_plate_merge_runs_off_the_event_loop(self):
        """The merge rewrites whole zips, the base's model_settings repair among them (upstream #3898)."""
        loop_thread, merge_threads = threading.get_ident(), []

        def merge(*_args, **_kwargs):
            merge_threads.append(threading.get_ident())
            return _sliced_3mf()

        (result, _), _calls = await _run(_request(plate=0), failure=ARRANGE_FAILURE, plates=2, merge=merge)

        assert result.print_time_seconds == 1200
        assert merge_threads and loop_thread not in merge_threads


class TestEverythingElseIsReportedAsBefore:
    async def test_an_arrange_the_user_asked_for_reports_its_failure(self):
        with pytest.raises(HTTPException) as exc:
            await _run(_request(plate=1, auto_arrange=True), failure=ARRANGE_FAILURE)

        assert exc.value.status_code == 400
        assert "auto-arranging" in exc.value.detail

    async def test_another_refusal_of_the_arranged_slice_is_not_retried_without_arrange(self):
        with pytest.raises(HTTPException) as exc:
            await _run(_request(plate=1), failure=BOUNDARY_FAILURE)

        assert exc.value.status_code == 400
        assert "boundary of the heated bed" in exc.value.detail

    async def test_a_same_class_slice_with_the_box_ticked_reports_its_failure(self):
        """No class crossing: the arrange is only the user's."""
        with pytest.raises(HTTPException):
            await _run(_request(plate=1, auto_arrange=True), failure=ARRANGE_FAILURE, source_model="Bambu Lab H2D")


class TestIsArrangeFailure:
    """Either half of Bambu Studio's arrange failure is enough on its own."""

    @pytest.mark.parametrize(
        "text",
        [
            "Slicer CLI failed (500): Slicing failed with error from slicer: An error occurred when "
            "auto-arranging object(s).",
            "Slicer process failed (exit code 235)\nstdout: [error] arrange failed: ap.name Object_1 ap.bed_idx -1",
        ],
    )
    def test_the_headline_or_the_log_line(self, text):
        assert _is_arrange_failure(text)

    def test_another_failure_is_not_one(self):
        assert not _is_arrange_failure(BOUNDARY_FAILURE)
