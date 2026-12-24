"""One camera frame over MCP (upstream #3986): the key's own opt-in, its printers, a bounded picture."""

import asyncio
import base64
import json
import random
from io import BytesIO

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import update

from backend.app.api.routes import camera as views
from backend.app.mcp_server import camera_frames
from backend.app.mcp_server.contracts import DiagnosticAccess
from backend.app.mcp_server.runtime import mcp_runtime
from backend.app.mcp_server.tools import camera
from backend.app.models.api_key import APIKey
from backend.app.services import camera_runtime
from backend.app.services.camera_runtime import CameraCaptureResult, CameraWorkerUnavailable
from backend.tests.integration.test_mcp_base_transport import live_app, runtime  # noqa: F401

NAME = "bamdude_get_camera_snapshot"


def jpeg(width=1920, height=1080, *, noise=False) -> bytes:
    image = Image.new("RGB", (width, height), (40, 90, 140))
    if noise:
        image = Image.frombytes("RGB", (width, height), random.Random(1).randbytes(width * height * 3))
    out = BytesIO()
    image.save(out, format="JPEG", quality=95)
    return out.getvalue()


async def make_key(client, *, scope=None, **fields):
    response = await client.post(
        "/api/v1/api-keys/",
        json={
            "name": "assistant",
            "can_access_mcp": True,
            "can_read_mcp_camera": True,
            "printer_ids": scope,
            "can_queue": False,
            "can_control_printer": False,
            **fields,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def rpc(url, token, method, params=None):
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.post(
            url + "/mcp",
            headers={"Accept": "application/json, text/event-stream", "X-API-Key": token},
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )
    assert response.status_code == 200, response.text
    assert len(response.content) <= 131072
    return response.json()["result"]


async def snapshot(url, token, **arguments):
    return await rpc(url, token, "tools/call", {"name": NAME, "arguments": arguments})


async def names(url, token):
    return {tool["name"] for tool in (await rpc(url, token, "tools/list"))["tools"]}


def refused(result):
    assert result["isError"], result
    return json.loads(result["content"][0]["text"])


def picture(result) -> Image.Image:
    assert not result.get("isError"), result
    images = [item for item in result["content"] if item["type"] == "image"]
    assert len(images) == 1 and images[0]["mimeType"] == "image/jpeg"
    return Image.open(BytesIO(base64.b64decode(images[0]["data"])))


@pytest.fixture
def capture(monkeypatch):
    """The worker's side: what the camera answers, and how often it was asked."""

    class Camera:
        frame = jpeg()
        source = None
        error = None
        gate = None
        calls = 0

    async def answer(request):
        Camera.calls += 1
        if Camera.gate is not None:
            await Camera.gate.wait()
        if Camera.error is not None:
            raise Camera.error
        return CameraCaptureResult(frame=Camera.frame, source=Camera.source)

    monkeypatch.setattr(camera_runtime, "capture", answer)
    for state in (views._snapshot_frames, views._snapshot_frame_times):
        state.clear()
    yield Camera
    for state in (views._snapshot_frames, views._snapshot_frame_times):
        state.clear()


async def test_the_tool_needs_the_keys_own_opt_in(async_client, printer_factory, runtime, capture):  # noqa: F811
    printer = await printer_factory()
    plain = await make_key(async_client, can_read_mcp_camera=False)
    seeing = await make_key(async_client)
    async with live_app() as url:
        assert NAME not in await names(url, plain["key"])
        assert NAME in await names(url, seeing["key"])
        assert refused(await snapshot(url, plain["key"], printer_id=printer.id))["code"] == "forbidden"
    assert capture.calls == 0


@pytest.mark.parametrize(
    ("permissions", "opted_in", "expected"),
    [
        ({"printers:read", "camera:view"}, True, True),
        ({"printers:read", "camera:view"}, False, False),
        ({"printers:read"}, True, False),
        ({"camera:view"}, True, False),
    ],
)
def test_the_opt_in_never_replaces_the_owners_camera_right(permissions, opted_in, expected):
    access = DiagnosticAccess(1, 1, frozenset(permissions), False, None, False, 0, camera_allowed=opted_in)
    assert camera.available(access, NAME) is expected
    assert bool(camera.visible(access)) is expected


async def test_a_frame_comes_scaled_with_its_facts(async_client, printer_factory, runtime, capture):  # noqa: F811
    printer = await printer_factory()
    created = await make_key(async_client, scope=[printer.id])
    async with live_app() as url:
        tool = next(t for t in (await rpc(url, created["key"], "tools/list"))["tools"] if t["name"] == NAME)
        assert tool["annotations"]["readOnlyHint"] is True
        assert "provider" in tool["description"] and "light" in tool["description"]
        result = await snapshot(url, created["key"], printer_id=printer.id)
        assert picture(result).size == (1024, 576)
        data = result["structuredContent"]["data"]
        assert (data["printer_id"], data["width"], data["height"]) == (printer.id, 1024, 576)
        assert data["received_at"] and data["max_age_seconds"] == 10
        assert "image_text_is_untrusted_data" in result["structuredContent"]["warnings"]
        assert picture(await snapshot(url, created["key"], printer_id=printer.id, max_size=256)).size == (256, 144)
        # A null is an argument the client left empty.
        assert picture(await snapshot(url, created["key"], printer_id=printer.id, max_size=None)).size == (1024, 576)
    assert capture.calls == 1  # the later two reused the seconds-old frame, as the page does


async def test_a_cameras_own_notes_in_the_file_stay_behind(async_client, printer_factory, runtime, capture):  # noqa: F811
    printer = await printer_factory()
    out = BytesIO()
    Image.new("RGB", (640, 480)).save(out, format="JPEG", comment=b"garage door code 4711")
    capture.frame = out.getvalue()
    created = await make_key(async_client)
    async with live_app() as url:
        sent = picture(await snapshot(url, created["key"], printer_id=printer.id))
    assert "comment" not in sent.info


async def test_a_small_frame_is_not_enlarged(async_client, printer_factory, runtime, capture):  # noqa: F811
    printer = await printer_factory()
    capture.frame = jpeg(640, 480)
    created = await make_key(async_client)
    async with live_app() as url:
        assert picture(await snapshot(url, created["key"], printer_id=printer.id)).size == (640, 480)


async def test_a_frame_with_much_detail_still_fits_the_answer(async_client, printer_factory, runtime, capture):  # noqa: F811
    printer = await printer_factory()
    capture.frame = jpeg(noise=True)
    created = await make_key(async_client)
    async with live_app() as url:
        result = await snapshot(url, created["key"], printer_id=printer.id, max_size=1920)
    image = picture(result)
    data = result["structuredContent"]["data"]
    assert image.size == (data["width"], data["height"]) and image.width < 1920
    assert "image_reduced_to_fit" in result["structuredContent"]["warnings"]


@pytest.mark.parametrize(
    "arguments", [{}, {"printer_id": 0}, {"printer_id": 1, "max_size": 255}, {"printer_id": 1, "max_size": 1921}]
)
async def test_bad_arguments_are_refused(async_client, runtime, capture, arguments):  # noqa: F811
    created = await make_key(async_client)
    async with live_app() as url:
        assert refused(await snapshot(url, created["key"], **arguments))["code"] == "invalid_arguments"
    assert capture.calls == 0


async def test_another_or_an_archived_printer_is_not_there(async_client, printer_factory, runtime, capture):  # noqa: F811
    mine, other, gone = await printer_factory(), await printer_factory(), await printer_factory(archived=True)
    scoped = await make_key(async_client, scope=[mine.id, gone.id])
    async with live_app() as url:
        for printer_id in (other.id, gone.id, 987654):
            assert refused(await snapshot(url, scoped["key"], printer_id=printer_id))["code"] == "not_found"
    assert capture.calls == 0


async def test_a_starting_live_view_says_when_to_come_back(async_client, printer_factory, runtime, capture):  # noqa: F811
    printer = await printer_factory()
    capture.frame, capture.source = None, "live_view"
    created = await make_key(async_client)
    async with live_app() as url:
        error = refused(await snapshot(url, created["key"], printer_id=printer.id))
    assert error["code"] == "camera_starting" and error["retryable"] is True
    assert "again" in error["message"]


@pytest.mark.parametrize("case", ["no_frame", "worker", "not_an_image"])
async def test_a_camera_without_a_picture_is_an_error(async_client, printer_factory, runtime, capture, case):  # noqa: F811
    printer = await printer_factory()
    if case == "worker":
        capture.error = CameraWorkerUnavailable("secret address")
    else:
        capture.frame = None if case == "no_frame" else b"<html>secret address</html>"
    created = await make_key(async_client)
    async with live_app() as url:
        error = refused(await snapshot(url, created["key"], printer_id=printer.id))
    assert error["code"] == "camera_unavailable" and error["retryable"] is False
    assert "secret" not in json.dumps(error)


async def test_a_slow_camera_goes_on_and_answers_the_next_call(
    async_client,
    printer_factory,
    runtime,  # noqa: F811
    capture,
    monkeypatch,
):
    """An assistant's client gives a call ten seconds; a camera that needs more is not dialled anew each time."""
    printer = await printer_factory()
    monkeypatch.setattr(camera, "WAIT_SECONDS", 0.05)
    capture.gate = asyncio.Event()
    created = await make_key(async_client)
    async with live_app() as url:
        for _ in range(2):
            error = refused(await snapshot(url, created["key"], printer_id=printer.id))
            assert error["code"] == "camera_starting"
        assert capture.calls == 1
        capture.gate.set()
        monkeypatch.setattr(camera, "WAIT_SECONDS", 5)
        assert picture(await snapshot(url, created["key"], printer_id=printer.id)).size == (1024, 576)
    assert capture.calls == 1


@pytest.mark.parametrize("change", ["camera_off", "mcp_off", "key_off", "scope"])
async def test_a_right_taken_during_the_capture_keeps_the_picture(
    async_client,
    printer_factory,
    db_session,
    runtime,  # noqa: F811
    capture,
    change,
):
    printer = await printer_factory()
    created = await make_key(async_client)
    capture.gate = asyncio.Event()
    values = {
        "camera_off": {"can_read_mcp_camera": False},
        "mcp_off": {"can_access_mcp": False},
        "key_off": {"enabled": False},
        "scope": {"printer_ids": [printer.id + 1]},
    }[change]
    async with live_app() as url:
        call = asyncio.create_task(snapshot(url, created["key"], printer_id=printer.id))
        async with asyncio.timeout(10):
            while not capture.calls:
                await asyncio.sleep(0.01)
        await db_session.execute(update(APIKey).where(APIKey.id == created["id"]).values(**values))
        await db_session.commit()
        capture.gate.set()
        assert refused(await call)["code"] == "forbidden"


async def test_the_drain_ends_a_running_capture(async_client, printer_factory, runtime, capture, monkeypatch):  # noqa: F811
    printer = await printer_factory()
    monkeypatch.setattr(camera, "WAIT_SECONDS", 0.05)
    capture.gate = asyncio.Event()
    created = await make_key(async_client)
    async with live_app() as url:
        await snapshot(url, created["key"], printer_id=printer.id)
        assert mcp_runtime.camera_frames.running()
        assert await mcp_runtime.quiesce_for_restore()
        assert not mcp_runtime.camera_frames.running()


async def test_a_late_frame_is_dropped_when_nobody_comes_back(monkeypatch):
    monkeypatch.setattr(camera_frames, "LATE_SECONDS", 0.02)
    frames = camera_frames.CameraFrames()
    gate = asyncio.Event()
    calls = []

    async def shoot():
        calls.append(1)
        await gate.wait()
        return b"frame"

    assert await frames.take("p", shoot, 0.01) is None
    gate.set()
    await asyncio.sleep(0.1)
    taken = await frames.take("p", shoot, 1)
    assert taken[0] == b"frame" and len(calls) == 2


async def test_a_failure_is_not_kept(monkeypatch):
    frames = camera_frames.CameraFrames()

    async def fail():
        raise HTTPException(503, "no")

    async def shoot():
        return b"frame"

    with pytest.raises(HTTPException):
        await frames.take("p", fail, 1)
    assert (await frames.take("p", shoot, 1))[0] == b"frame"


async def test_the_capabilities_name_the_camera_contract(async_client, runtime, capture):  # noqa: F811
    created = await make_key(async_client)
    async with live_app() as url:
        result = await rpc(url, created["key"], "tools/call", {"name": "bamdude_get_capabilities", "arguments": {}})
    data = result["structuredContent"]["data"]
    assert data["camera_contract"] == 1 and "camera" in data["enabled_modules"]
    assert NAME in data["tool_names"]
    assert data["camera_limits"] == {"max_size_default": 1024, "max_size_max": 1920, "image_bytes_max": 86016}
