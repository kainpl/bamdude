"""What a slice on the slicer installed on this computer says when it fails: no containers, and in both languages."""

import json
import re

import httpx
import pytest
from fastapi import HTTPException

from backend.app.i18n.api_errors import translate_detail, translate_sentence
from backend.app.services.slice_dispatch import http_exception_to_job_error
from backend.app.services.slice_output_check import missing_start_gcode_message
from backend.app.services.slicer_api import (
    SlicerApiServerError,
    SlicerApiUnavailableError,
    SlicerInputError,
    SlicerPresetUnresolvedError,
    SlicerTimeoutError,
    _Liveness,
)
from backend.app.services.slicer_cli_refusals import SLICER_CLI_REFUSAL_MESSAGES
from backend.app.services.slicer_routing import INSTALLED_REFUSALS, SlicerTarget, installed_refusal, refuse_unready

SIDECAR_WORDS = re.compile(r"sidecar|container|proxy|docker|сайдкар|контейнер|проксі", re.IGNORECASE)
CYRILLIC = re.compile(r"[а-яіїєґ]", re.IGNORECASE)


def _said_in_both(sentence: str) -> None:
    ukrainian = translate_sentence(sentence, "uk")
    assert ukrainian != sentence and CYRILLIC.search(ukrainian), sentence
    assert "{}" not in ukrainian
    for text in (sentence, ukrainian):
        assert not SIDECAR_WORDS.search(text), text


@pytest.mark.parametrize("state", sorted(INSTALLED_REFUSALS))
def test_every_state_is_said_in_both_languages(state):
    sentence = installed_refusal("orcaslicer", state)
    ukrainian = translate_sentence(sentence, "uk")
    assert CYRILLIC.search(ukrainian) and "OrcaSlicer" in ukrainian and "{}" not in ukrainian
    # Only where the sidecar is the way out is it named.
    if state not in ("not_found", "unsupported_here"):
        assert not SIDECAR_WORDS.search(sentence + ukrainian)

    with pytest.raises(HTTPException) as refused:
        refuse_unready(SlicerTarget("orcaslicer", "installed", state=state))
    assert translate_detail(refused.value.detail, "uk")["message"] == ukrainian
    assert translate_detail(refused.value.detail, "uk")["state"] == state
    # A job whose slicer went away keeps the sentence, so the job's own reader gets it translated.
    assert translate_sentence(http_exception_to_job_error(refused.value).detail, "uk") == ukrainian


def _service(answer):
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return SlicerTarget("orcaslicer", "installed", "http://127.0.0.1:1", client=client).service()


UNRESOLVED = {"error": "preset_unresolved", "missing_parent": "Parent", "category": "process"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "refusal"),
    [
        (413, {"message": "The model exceeds the 512 MB upload limit"}, SlicerInputError),
        (422, UNRESOLVED | {"preset": "Mine"}, SlicerPresetUnresolvedError),
        (422, UNRESOLVED | {"preset": "Parent"}, SlicerPresetUnresolvedError),
        (200, b"not a 3mf", SlicerApiServerError),
        (None, None, SlicerApiUnavailableError),
    ],
)
async def test_a_failed_slice_names_no_container(status, body, refusal):
    def answer(request: httpx.Request) -> httpx.Response:
        if status is None:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(status, content=body if isinstance(body, bytes) else json.dumps(body).encode())

    with pytest.raises(refusal) as failed:
        await _service(answer).slice_without_profiles(
            model_bytes=b"solid", model_filename="cube.stl", export_3mf=True, request_id=None
        )
    _said_in_both(str(failed.value))


def test_a_slice_that_took_too_long_names_no_container():
    silent, unheard = _Liveness(900.0), _Liveness(900.0)
    silent.saw_progress_endpoint()
    for liveness in (silent, unheard):
        _said_in_both(str(SlicerTimeoutError(liveness.timeout_message(installed=True))))


def test_a_file_without_start_gcode_names_no_container():
    _said_in_both(missing_start_gcode_message("Bambu Lab P1S 0.4 nozzle", installed=True))


def test_the_slicers_own_refusals_fit_both_ways_of_running_it():
    for sentence in SLICER_CLI_REFUSAL_MESSAGES.values():
        assert "slicer containers" not in sentence
