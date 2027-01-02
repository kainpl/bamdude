"""The sidecar's filament remap and its export without slicing, from the client (G01·Н §14, sidecar 6).

``FilamentRemap`` carries the fields of the sidecar's ``filamentRemap`` type (upstream a3c33cc) and
``remap_filaments`` asks for the renumbered project only: ``noSlice`` with ``exportType`` 3mf.
"""

from __future__ import annotations

import io
import json
import re
import zipfile

import httpx
import pytest

from backend.app.services import slicer_api
from backend.app.services.slicer_api import FilamentRemap, SlicerApiService, SlicerInputError


def _remap(**changes) -> FilamentRemap:
    """Slots 1, 2 physical and 3 a mix of both; one physical slot added before the mix."""
    fields = {
        "old_to_new": (1, 2, 4),
        "colours": ("#FF0000", "#00FF00", "#0000FF", "#808000"),
        "is_mixed": (False, False, False, True),
        "components": ("", "", "", "1,2"),
        "ratios": ("", "", "", "0.5000,0.5000"),
        "gradient": (False, False, False, False),
        "gradient_range": ("", "", "", ""),
        "gradient_curve": ("", "", "", ""),
    }
    fields.update(changes)
    return FilamentRemap(**fields)


def _project() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Metadata/project_settings.config", json.dumps({"filament_settings_id": ["a"] * 4}))
    return buffer.getvalue()


def _service(handler) -> SlicerApiService:
    return SlicerApiService("http://sidecar", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _form(body: bytes) -> dict[str, list[str]]:
    """The multipart form's plain fields (no filename), name → values."""
    fields: dict[str, list[str]] = {}
    for name, value in re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', body, re.S):
        fields.setdefault(name.decode(), []).append(value.decode())
    return fields


def test_the_version_that_renumbers():
    assert slicer_api.SIDECAR_REMAP_VERSION == (1, 6, 0)


def test_the_remap_is_the_sidecars_json():
    assert json.loads(_remap().to_json()) == {
        "oldToNew": [1, 2, 4],
        "colours": ["#FF0000", "#00FF00", "#0000FF", "#808000"],
        "isMixed": [False, False, False, True],
        "components": ["", "", "", "1,2"],
        "ratios": ["", "", "", "0.5000,0.5000"],
        "gradient": [False, False, False, False],
        "gradientRange": ["", "", "", ""],
        "gradientCurve": ["", "", "", ""],
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"is_mixed": (False, False, True)},
        {"gradient_curve": ("",)},
        {"old_to_new": (1, 2, 5)},
        {"old_to_new": (0, 2, 4)},
    ],
)
def test_a_remap_whose_lists_disagree_is_no_remap(changes):
    with pytest.raises(ValueError):
        _remap(**changes)


async def test_remap_filaments_sends_the_profiles_and_asks_for_the_project_only():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = request.content
        return httpx.Response(200, content=_project())

    remapped = await _service(handler).remap_filaments(
        b"PK-model",
        "mix.3mf",
        printer_json='{"name": "printer"}',
        process_json='{"name": "process"}',
        filament_jsons=['{"name": "f1"}', '{"name": "f2"}', '{"name": "f3"}'],
        remap=_remap(),
    )
    assert remapped == _project()
    assert seen["path"] == "/slice"
    form = _form(seen["body"])
    assert form["exportType"] == ["3mf"] and form["noSlice"] == ["true"]
    assert json.loads(form["filamentRemap"][0])["oldToNew"] == [1, 2, 4]
    assert "plate" not in form and "filamentMap" not in form
    body = seen["body"]
    assert body.count(b'name="filamentProfile"') == 3
    assert b'name="printerProfile"' in body and b'name="presetProfile"' in body


async def test_a_refused_remap_is_an_input_error():
    def handler(request):
        return httpx.Response(400, json={"message": "Invalid filamentRemap", "details": "colours must be #RRGGBB"})

    with pytest.raises(SlicerInputError, match="Invalid filamentRemap"):
        await _service(handler).remap_filaments(
            b"PK", "mix.3mf", printer_json="{}", process_json="{}", filament_jsons=["{}"], remap=_remap()
        )


async def test_a_body_that_is_no_project_is_a_server_error():
    def handler(request):
        return httpx.Response(200, content=b"not a zip")

    with pytest.raises(slicer_api.SlicerApiServerError):
        await _service(handler).remap_filaments(
            b"PK", "mix.3mf", printer_json="{}", process_json="{}", filament_jsons=["{}"], remap=_remap()
        )
