"""A sidecar 7 answers a slicer CLI refusal by its number; the farm says it by our sentence.

The 500 keeps ``message`` and ``details`` and adds ``error: "cli_refused"``
with the number, the plate, the slicer and its words. ``_handle_slice_response``
raises :class:`SlicerCliRefusal` – a :class:`SlicerApiServerError`, so every
catcher still catches it – whose ``str()`` is our sentence and whose
``cli_output`` keeps the CLI's output for the decisions that read it. An answer
without a readable number is the plain ``Slicer CLI failed`` it always was.
"""

from __future__ import annotations

import json

import httpx
import pytest

from backend.app.services.slicer_api import (
    REQUIRED_SIDECAR_VERSION,
    SlicerApiServerError,
    SlicerApiService,
    SlicerCliRefusal,
    _handle_slice_response,
)
from backend.app.services.slicer_cli_refusals import SLICER_CLI_REFUSAL_MESSAGES, table_text

DETAILS = "Slicer process failed (exit code 195)\nstderr: Plate 1: Cool Plate does not support filament 1"
SENTENCE = SLICER_CLI_REFUSAL_MESSAGES["CLI_FILAMENT_NOT_MATCH_BED_TYPE"]
WORDS = "Plate 1: Cool Plate does not support filament 1"


def _body(**overrides) -> dict:
    body = {
        "message": "Slicing failed with error from slicer: " + table_text("bambu", -61),
        "details": DETAILS,
        "error": "cli_refused",
        "return_code": "-61",
        "plate_index": "1",
        "slicer": "bambu",
        "error_string": table_text("bambu", -61),
        "diagnostic": WORDS,
    }
    body.update(overrides)
    return {key: value for key, value in body.items() if value is not ...}


def _response(body: dict, status: int = 500) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", "http://sidecar/slice"))


def _refusal(body: dict, **kwargs) -> SlicerApiServerError:
    with pytest.raises(SlicerApiServerError) as caught:
        _handle_slice_response(_response(body), export_3mf=True, **kwargs)
    return caught.value


def test_a_coded_refusal_is_said_by_our_sentence():
    exc = _refusal(_body())
    assert isinstance(exc, SlicerCliRefusal)
    assert exc.code == -61
    assert exc.plate == 1
    assert exc.slicer == "bambu"
    assert exc.slicer_text == table_text("bambu", -61)
    assert exc.diagnostic == WORDS
    assert exc.cli_output == DETAILS
    assert str(exc) == f'{SENTENCE} The slicer says: "{WORDS}"'
    assert "exit code" not in str(exc)


def test_a_null_diagnostic_is_none():
    exc = _refusal(_body(diagnostic=None))
    assert exc.diagnostic is None
    assert str(exc) == SENTENCE


@pytest.mark.parametrize(
    "overrides",
    [
        {"return_code": "x"},
        {"return_code": "-61.0"},
        {"plate_index": "1.0"},
        {"plate_index": ...},
        {"error": ...},
        {"error": "something_else"},
    ],
)
def test_an_answer_without_a_readable_number_is_the_plain_failure(overrides):
    exc = _refusal(_body(**overrides))
    assert not isinstance(exc, SlicerCliRefusal)
    assert str(exc).startswith("Slicer CLI failed (500): ")


def test_a_coded_body_on_a_4xx_is_no_cli_refusal():
    with pytest.raises(Exception) as caught:
        _handle_slice_response(_response(_body(), status=400), export_3mf=True)
    assert not isinstance(caught.value, SlicerCliRefusal)


@pytest.mark.parametrize(
    ("plate_index", "plate", "name_plate", "prefix"),
    [
        ("2", None, False, ""),
        # a one-plate call can only be refused for the plate it sent
        ("2", 5, True, "Plate 5: "),
        ("0", 3, True, "Plate 3: "),
        ("0", None, True, ""),
        ("0", 0, True, ""),
        ("1", 0, True, "Plate 1: "),
    ],
)
def test_the_plate_is_named_only_when_asked_and_known(plate_index, plate, name_plate, prefix):
    exc = _refusal(_body(plate_index=plate_index, diagnostic=None), plate=plate, name_plate=name_plate)
    assert str(exc) == prefix + SENTENCE
    assert exc.plate == int(plate_index)


@pytest.mark.parametrize("slicer", ["bambu", "orca"])
@pytest.mark.parametrize(("plate", "prefix"), [(None, ""), (0, ""), (3, "Plate 3: ")])
def test_a_filament_map_refusal_names_no_plate_by_its_plate_index(slicer, plate, prefix):
    """-66 (``CLI_FILAMENT_CAN_NOT_MAP``) under a manual map records the FILAMENT's number as the plate (both pinned slicers shadow the plate's
    loop variable), so only the plate the call sent names it."""
    sentence = SLICER_CLI_REFUSAL_MESSAGES["CLI_FILAMENT_CAN_NOT_MAP"]
    body = _body(
        return_code="-66", slicer=slicer, plate_index="1", error_string=table_text(slicer, -66), diagnostic=None
    )
    exc = _refusal(body, plate=plate, name_plate=True)
    assert str(exc) == prefix + sentence


def test_a_cut_character_in_the_slicers_words_never_breaks_the_answer():
    """A sidecar that cut its words inside an astral character sends a lone surrogate (as the JSON escape
    ``\\udc00``, which Express writes); the sentence stays sendable."""
    body = _body(diagnostic="\udc00" + "x" * 20, error_string="\udc00 own text")
    response = httpx.Response(
        500,
        content=json.dumps(body).encode("ascii"),
        headers={"content-type": "application/json"},
        request=httpx.Request("POST", "http://sidecar/slice"),
    )
    with pytest.raises(SlicerCliRefusal) as caught:
        _handle_slice_response(response, export_3mf=True)
    exc = caught.value
    str(exc).encode("utf-8")
    exc.diagnostic.encode("utf-8")
    exc.slicer_text.encode("utf-8")
    assert str(exc).endswith("x" * 20 + '"')


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["slice_with_profiles", "slice_without_profiles"])
async def test_the_slice_methods_pass_the_plate_and_whether_to_name_it(method):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json=_body(plate_index="0", diagnostic=None))

    service = SlicerApiService("http://sidecar:3000", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    kwargs = {"model_bytes": b"solid Cube\n", "model_filename": "Cube.stl", "plate": 4, "name_plate": True}
    if method == "slice_with_profiles":
        kwargs |= {
            "printer_profile_json": '{"name": "p"}',
            "process_profile_json": '{"name": "pr"}',
            "filament_profile_jsons": ['{"name": "f"}'],
        }
    with pytest.raises(SlicerCliRefusal) as caught:
        await getattr(service, method)(**kwargs)
    assert str(caught.value) == f"Plate 4: {SENTENCE}"


def test_the_farm_asks_for_a_sidecar_that_answers_refusals_by_number():
    assert REQUIRED_SIDECAR_VERSION >= (1, 7, 0)
