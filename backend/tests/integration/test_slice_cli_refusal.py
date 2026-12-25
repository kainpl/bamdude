"""The slice route decides a coded slicer CLI refusal by its number (sidecar 7).

A refusal the sidecar answers with the CLI's number is always a refusal of the
content (#1851): the person gets 400 and our sentence, and the file's own
settings are never tried in its place. The arrange added for a class crossing
is retried without arrange only for ``CLI_OBJECT_ARRANGE_FAILED`` (#3945). The
plate is named when a person sliced all plates; a refusal of the embedded
retry or the renumbering is 400 too, never a gateway failure. A refusal
without a number (an older sidecar) keeps the text rules.

The fake sidecar answers through the client's own ``_handle_slice_response``,
so the plate and ``name_plate`` the route passes are what decide the sentence.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException
from httpx import AsyncClient

from backend.app.api.routes.library import _arrange_failed, _run_slicer_with_fallback
from backend.app.schemas.slicer import PresetRef, SliceRequest
from backend.app.services import slicer_api as slicer_api_module
from backend.app.services.slicer_api import (
    ResolvedProfile,
    SlicerApiServerError,
    SlicerCliRefusal,
    SliceResult,
    _handle_slice_response,
)
from backend.app.services.slicer_cli_refusals import SLICER_CLI_REFUSAL_MESSAGES, table_text
from backend.tests.integration.test_mixed_remap_slice import (
    RemapSidecar,
    _request as remap_request,
    _slice as remap_slice,
)
from backend.tests.integration.test_slice_api import (  # noqa: F401
    _install_mock_sidecar,
    _wait_for_job,
    slice_test_setup,
)
from backend.tests.unit.services.test_slice_forced_arrange_retry import _sliced_3mf, _source_3mf

pytestmark = pytest.mark.integration

OK = object()
WORDS = "Plate 1: Cool Plate does not support filament 1"
BED = SLICER_CLI_REFUSAL_MESSAGES["CLI_FILAMENT_NOT_MATCH_BED_TYPE"]
ARRANGE = SLICER_CLI_REFUSAL_MESSAGES["CLI_OBJECT_ARRANGE_FAILED"]
PLAIN_CRASH = "Slicer CLI failed (500): Failed to slice – bad config"


def _coded(code: int, plate_index: int = 1, *, slicer: str = "bambu", diagnostic: str | None = None) -> dict:
    text = table_text(slicer, code) or "x"
    return {
        "message": f"Slicing failed with error from slicer: {text}",
        "details": f"Slicer process failed (exit code {code & 0xFF})",
        "error": "cli_refused",
        "return_code": str(code),
        "plate_index": str(plate_index),
        "slicer": slicer,
        "error_string": text,
        "diagnostic": diagnostic,
    }


class _Sidecar:
    """Answers each slice in turn: ``OK``, a coded body (said as the client says it) or a plain crash text."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[int | None, bool, bool]] = []

    def _answer(self, with_profiles: bool, kwargs: dict) -> SliceResult:
        self.calls.append((kwargs.get("plate"), bool(kwargs.get("arrange")), with_profiles))
        answer = self.answers.pop(0) if self.answers else OK
        if answer is OK:
            return SliceResult(
                content=_sliced_3mf(), print_time_seconds=600, filament_used_g=12.0, filament_used_mm=1.0
            )
        if isinstance(answer, str):
            raise SlicerApiServerError(answer)
        response = httpx.Response(500, json=answer, request=httpx.Request("POST", "http://sidecar/slice"))
        return _handle_slice_response(
            response,
            export_3mf=True,
            plate=kwargs.get("plate"),
            name_plate=kwargs.get("name_plate", False),
        )

    async def with_profiles(self, **kwargs):
        return self._answer(True, kwargs)

    async def without_profiles(self, **kwargs):
        return self._answer(False, kwargs)


def _request(**fields) -> SliceRequest:
    fields.setdefault("export_3mf", True)
    return SliceRequest(
        printer_preset=PresetRef(source="local", id="h2d"),
        process_preset=PresetRef(source="local", id="process"),
        filament_presets=[PresetRef(source="local", id="pla")],
        **fields,
    )


async def _run(request: SliceRequest, sidecar: _Sidecar, *, source_model: str, plates: int = 1):
    """Slice ``request`` for an H2D against ``sidecar``; ``source_model`` is the 3MF's printer."""
    from backend.app.services import slice_per_plate, slicer_3mf_convert

    service = MagicMock()
    service.close = AsyncMock()
    service.slice_with_profiles = sidecar.with_profiles
    service.slice_without_profiles = sidecar.without_profiles
    service.resolve_profile = AsyncMock(return_value=ResolvedProfile(None, "sidecar_outdated"))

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
        patch.object(slicer_3mf_convert, "merge_plate_3mfs", side_effect=lambda *_a, **_k: _sliced_3mf()),
    ):
        return await _run_slicer_with_fallback(
            SimpleNamespace(get=AsyncMock(return_value=None)),
            model_bytes=_source_3mf(source_model),
            model_filename="board.3mf",
            request=request,
            current_user_id=None,
        )


async def _refused(request: SliceRequest, sidecar: _Sidecar, **kwargs) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        await _run(request, sidecar, **kwargs)
    return caught.value


SAME = "Bambu Lab H2D"
CROSSING = "Bambu Lab X1 Carbon"


class TestContentNeverFallsBackToEmbeddedSettings:
    async def test_a_plain_crash_of_this_file_is_retried_with_its_settings(self):
        """The control: the same file and printer take the embedded-settings retry for a crash."""
        sidecar = _Sidecar(PLAIN_CRASH, OK)
        (_result, used_embedded) = await _run(_request(plate=1), sidecar, source_model=SAME)
        assert used_embedded is True
        assert sidecar.calls == [(1, False, True), (1, False, False)]

    async def test_a_coded_refusal_is_a_400_with_our_sentence(self):
        sidecar = _Sidecar(_coded(-61, diagnostic=WORDS))
        refused = await _refused(_request(plate=1), sidecar, source_model=SAME)
        assert refused.status_code == 400
        assert refused.detail == f'{BED} The slicer says: "{WORDS}"'
        assert sidecar.calls == [(1, False, True)]

    async def test_a_refusal_of_the_embedded_retry_is_a_400(self):
        sidecar = _Sidecar(PLAIN_CRASH, _coded(-61))
        refused = await _refused(_request(plate=1), sidecar, source_model=SAME)
        assert refused.status_code == 400
        assert refused.detail == BED
        assert sidecar.calls == [(1, False, True), (1, False, False)]

    async def test_an_older_sidecars_refusal_keeps_the_text_rule(self):
        old = "Slicer CLI failed (500): Slicing failed with error from slicer: Some objects are over the bed edge."
        sidecar = _Sidecar(old)
        refused = await _refused(_request(plate=1), sidecar, source_model=SAME)
        assert refused.status_code == 400
        assert refused.detail == "Some objects are over the bed edge."
        assert sidecar.calls == [(1, False, True)]


class TestTheForcedArrangeIsRetriedByTheNumber:
    async def test_arrange_failed_slices_the_layout(self):
        sidecar = _Sidecar(_coded(-21, 1), OK)
        (result, _used) = await _run(_request(plate=1), sidecar, source_model=CROSSING)
        assert result.print_time_seconds == 600
        assert sidecar.calls == [(1, True, True), (1, False, True)]

    async def test_another_number_is_not_retried(self):
        sidecar = _Sidecar(_coded(-61, 1))
        refused = await _refused(_request(plate=1), sidecar, source_model=CROSSING)
        assert refused.status_code == 400 and refused.detail == BED
        assert sidecar.calls == [(1, True, True)]

    async def test_an_arrange_the_person_ticked_reports_its_failure(self):
        sidecar = _Sidecar(_coded(-21, 1))
        refused = await _refused(_request(plate=1, auto_arrange=True), sidecar, source_model=CROSSING)
        assert refused.status_code == 400 and refused.detail == ARRANGE
        assert sidecar.calls == [(1, True, True)]

    @pytest.mark.parametrize(
        ("refusal", "named"),
        [
            (_coded(-21), True),
            (
                SlicerCliRefusal(
                    "x",
                    code=-61,
                    plate=1,
                    slicer="bambu",
                    slicer_text="",
                    diagnostic=None,
                    cli_output="arrange failed: ap.name",
                ),
                False,
            ),
        ],
        ids=["coded-21", "coded-61-with-arrange-words-in-its-output"],
    )
    def test_arrange_failed_reads_the_number_never_the_text(self, refusal, named):
        if isinstance(refusal, dict):
            with pytest.raises(SlicerCliRefusal) as caught:
                _handle_slice_response(
                    httpx.Response(500, json=refusal, request=httpx.Request("POST", "http://s/slice")), export_3mf=True
                )
            refusal = caught.value
        assert _arrange_failed(refusal) is named

    def test_an_older_sidecars_arrange_failure_keeps_the_text_rule(self):
        assert _arrange_failed(SlicerApiServerError("An error occurred when auto-arranging object(s).")) is True
        assert _arrange_failed(SlicerApiServerError(PLAIN_CRASH)) is False


class TestThePlate:
    async def test_slice_all_plate_by_plate_names_the_plate_that_refused(self):
        sidecar = _Sidecar(OK, OK, _coded(-61, 3))
        refused = await _refused(_request(plate=0), sidecar, source_model=CROSSING, plates=3)
        assert refused.status_code == 400
        assert refused.detail == f"Plate 3: {BED}"
        assert sidecar.calls == [(1, True, True), (2, True, True), (3, True, True)]

    async def test_plate_by_plate_names_the_sent_plate_when_the_cli_names_none(self):
        sidecar = _Sidecar(OK, _coded(-5, 0))
        refused = await _refused(_request(plate=0), sidecar, source_model=CROSSING, plates=2)
        assert refused.detail == f"Plate 2: {SLICER_CLI_REFUSAL_MESSAGES['CLI_CONFIG_FILE_ERROR']}"

    async def test_slice_all_in_one_call_names_the_clis_plate(self):
        sidecar = _Sidecar(_coded(-61, 2))
        refused = await _refused(_request(plate=0), sidecar, source_model=SAME)
        assert refused.detail == f"Plate 2: {BED}"
        assert sidecar.calls == [(0, False, True)]

    async def test_one_plate_is_not_named(self):
        sidecar = _Sidecar(_coded(-61, 2))
        refused = await _refused(_request(plate=2), sidecar, source_model=SAME)
        assert refused.detail == BED

    async def test_the_whole_project_is_not_a_plate(self):
        sidecar = _Sidecar(_coded(-5, 0))
        refused = await _refused(_request(plate=0), sidecar, source_model=SAME)
        assert refused.detail == SLICER_CLI_REFUSAL_MESSAGES["CLI_CONFIG_FILE_ERROR"]


class _RefusingRemap(RemapSidecar):
    async def remap_filaments(self, model_bytes, filename, **_kwargs):
        response = httpx.Response(500, json=_coded(-5, 0), request=httpx.Request("POST", "http://s/slice"))
        return _handle_slice_response(response, export_3mf=True).content


async def test_a_refusal_of_the_renumbering_is_a_400(db_session):
    sidecar = _RefusingRemap()
    with pytest.raises(HTTPException) as caught:
        await remap_slice(db_session, remap_request(), sidecar)
    assert caught.value.status_code == 400
    assert caught.value.detail == SLICER_CLI_REFUSAL_MESSAGES["CLI_CONFIG_FILE_ERROR"]
    assert sidecar.calls == []


async def test_a_slice_job_says_the_refusal_in_the_readers_language(async_client: AsyncClient, slice_test_setup):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/slice/progress/"):
            return httpx.Response(404)
        return httpx.Response(500, json=_coded(-61, 1, slicer="orca", diagnostic=WORDS))

    _install_mock_sidecar(handler)
    response = await async_client.post(
        f"/api/v1/library/files/{slice_test_setup['src_file_id']}/slice",
        json={
            "printer_preset_id": slice_test_setup["printer_id"],
            "process_preset_id": slice_test_setup["process_id"],
            "filament_preset_id": slice_test_setup["filament_id"],
        },
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    terminal = await _wait_for_job(async_client, job_id)
    assert terminal["status"] == "failed"
    assert terminal["error_status"] == 400
    assert terminal["error_detail"] == f'{BED} The slicer says: "{WORDS}"'

    uk = await async_client.get(f"/api/v1/slice-jobs/{job_id}", headers={"X-BamDude-Language": "uk"})
    detail = uk.json()["error_detail"]
    assert detail.startswith("Філамент цієї нарізки не можна друкувати на вибраному столі.")
    assert detail.endswith(f"Слайсер каже: «{WORDS}»")
