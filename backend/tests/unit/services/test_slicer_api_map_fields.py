"""The sidecar's two nozzle fields and its version, read for the plan (G01·П1 §6)."""

from __future__ import annotations

import httpx
import pytest

from backend.app.services import slicer_api
from backend.app.services.slicer_api import SidecarVersion, SlicerApiService


def test_the_versions_the_plan_names():
    assert slicer_api.SIDECAR_MAP_FLOW_VERSION == (1, 3, 0)
    assert slicer_api.SIDECAR_ALL_FLOWS_VERSION == (1, 5, 0)
    assert slicer_api.REQUIRED_SIDECAR_VERSION == (1, 8, 0)
    assert slicer_api.SIDECAR_REMAP_VERSION == (1, 6, 0)
    assert slicer_api.SIDECAR_RACK_VERSION == (1, 8, 0)


def _service(handler) -> SlicerApiService:
    return SlicerApiService("http://sidecar", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"status": "ok", "apiVersion": "1.10.0", "sidecarVersion": 10}, (True, (1, 10, 0))),
        (200, {"status": "ok", "sidecarVersion": 5}, (True, (1, 5, 0))),
        (503, {"status": "unhealthy", "sidecarVersion": 5}, (True, (1, 5, 0))),
        (200, {"status": "ok"}, (True, None)),
        (500, ["not", "a", "dict"], (True, None)),
    ],
)
async def test_a_json_health_body_is_an_answer_whatever_its_status(status, body, expected):
    assert await _service(lambda request: httpx.Response(status, json=body)).health_version() == expected


async def test_a_body_that_is_not_json_is_no_answer():
    assert await _service(lambda request: httpx.Response(200, text="<html>proxy</html>")).health_version() == (
        False,
        None,
    )


async def test_health_timeout_is_no_answer():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    assert await _service(handler).health_version() == (False, None)


async def test_slow_health_503_is_an_answer():
    """The farm waits 10 s, longer than the sidecar's own 5 s ``--help``: a slow ``--help``
    comes back as a 503 that names the version."""
    seen = {}

    def handler(request):
        seen["timeout"] = request.extensions.get("timeout")
        return httpx.Response(503, json={"status": "unhealthy", "sidecarVersion": 5, "error": "timed out"})

    assert await _service(handler).health_version() == (True, SidecarVersion(1, 5))
    assert seen["timeout"]["read"] == 10.0


async def _sent_form(**kwargs) -> bytes:
    seen = {}

    def handler(request):
        seen["body"] = request.content
        return httpx.Response(200, content=b"; gcode", headers={"x-print-time-seconds": "1"})

    service = _service(handler)
    try:
        await service.slice_with_profiles(
            model_bytes=b"solid x",
            model_filename="x.stl",
            printer_profile_json="{}",
            process_profile_json="{}",
            filament_profile_jsons=["{}"],
            **kwargs,
        )
    except Exception:  # noqa: BLE001 - only the request body is asserted
        pass
    return seen["body"]


async def test_slice_with_profiles_sends_both_fields():
    body = await _sent_form(filament_map=[2, 2], nozzle_volume_type=["High Flow", "Standard"])
    assert b'name="filamentMap"\r\n\r\n2,2' in body
    assert b'name="nozzleVolumeType"\r\n\r\nHigh Flow,Standard' in body
    none = await _sent_form()
    assert b"filamentMap" not in none and b"nozzleVolumeType" not in none
