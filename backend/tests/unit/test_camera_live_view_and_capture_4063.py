"""A live view and a one-shot capture of the same camera never hold it together (upstream #4063).

Most firmware serves ONE camera connection: a view opened while a capture runs gets no frames, and a session
opened that way hangs without an error. ``camera_runtime.capture`` keeps a capture off a watched camera; these
tests hold the other direction (the worker's producer waits for a capture already running), the capture whose
light was settling while a view opened, and the short wait for a session's first frame.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.app import camera_worker
from backend.app.api.routes import camera as printer_views
from backend.app.services import camera_runtime, external_camera
from backend.app.services.camera_metrics import CameraCaptureResult
from backend.app.services.camera_profiles import DEFAULT_PROFILE
from backend.app.services.camera_runtime import CameraCaptureRequest, capture, override_camera_runtime
from backend.app.services.camera_worker_protocol import make_reply, make_request

HOST = "192.0.2.20"
STREAM = "rtsp://192.0.2.30/live"
PRINTER = 987_801


class _Worker:
    """The worker process's control loop over scripted requests; the physical work is recorded."""

    def __init__(self, monkeypatch, requests) -> None:
        self.events: list[str] = []
        self.capture_may_end = asyncio.Event()
        self.viewing = asyncio.Event()
        self.shutdown = asyncio.Event()
        self.bootstrap = SimpleNamespace(control_port=1, media_port=2, generation=str(uuid.uuid4()), secret=bytes(32))
        self._requests = [self._request(*item) for item in requests]
        self._hello: dict | None = None
        writer = SimpleNamespace(close=Mock(), wait_closed=AsyncMock(), write=Mock(), drain=AsyncMock())
        monkeypatch.setattr(camera_worker.asyncio, "open_connection", AsyncMock(return_value=(object(), writer)))
        monkeypatch.setattr(camera_worker, "read_control", self._read)
        monkeypatch.setattr(camera_worker, "write_control", self._write)

        async def produce(*_args, **_kwargs):
            self.events.append("view connected")
            self.viewing.set()
            await asyncio.Event().wait()

        async def stream(*_args, **_kwargs):
            await produce()
            yield b""

        async def serve_capture(*_args):
            self.events.append("capture started")
            await self.capture_may_end.wait()
            self.events.append("capture ended")

        monkeypatch.setattr(camera_worker, "_produce_chamber_frames", produce)
        monkeypatch.setattr(external_camera, "generate_mjpeg_stream", stream)
        monkeypatch.setattr(camera_worker, "_serve_capture", serve_capture)

    def _request(self, operation, payload):
        return make_request(
            generation=self.bootstrap.generation, request_id=str(uuid.uuid4()), operation=operation, payload=payload
        )

    async def _read(self, _reader):
        if self._hello is not None:
            hello, self._hello = self._hello, None
            return make_reply(generation=self.bootstrap.generation, request_id=hello["request_id"], ok=True)
        if self._requests:
            await asyncio.sleep(0)  # each request finds the one before it already at work
            return self._requests.pop(0)
        await self.shutdown.wait()
        return self._request("shutdown", {})

    async def _write(self, _writer, message):
        if message.get("operation") == "hello":
            self._hello = message


def _capture_payload():
    return "capture", {"kind": "builtin", "ip_address": HOST}


def _view_payload(host=HOST):
    return "subscribe_builtin", {
        "identity": str(uuid.uuid4()),
        "media_session_id": str(uuid.uuid4()),
        "fps": 5,
        "ip_address": host,
        "access_code": "12345678",
        "model": "P1S",
    }


@pytest.mark.asyncio
async def test_a_live_view_connects_only_after_the_running_capture(monkeypatch):
    worker = _Worker(monkeypatch, [_capture_payload(), _view_payload()])
    running = asyncio.create_task(camera_worker.run(worker.bootstrap))
    try:
        await asyncio.sleep(0.1)
        assert worker.events == ["capture started"], "the view dialled beside a running capture"

        worker.capture_may_end.set()
        await asyncio.wait_for(worker.viewing.wait(), 5)
        assert worker.events == ["capture started", "capture ended", "view connected"]
    finally:
        worker.capture_may_end.set()
        worker.shutdown.set()
        await asyncio.wait_for(running, 10)


@pytest.mark.asyncio
async def test_a_capture_that_never_ends_holds_the_view_for_a_bounded_time(monkeypatch):
    monkeypatch.setattr(camera_worker, "RUNNING_CAPTURE_WAIT", 0.05, raising=False)
    worker = _Worker(monkeypatch, [_capture_payload(), _view_payload()])
    running = asyncio.create_task(camera_worker.run(worker.bootstrap))
    try:
        await asyncio.wait_for(worker.viewing.wait(), 5)
        assert worker.events == ["capture started", "view connected"]
    finally:
        worker.capture_may_end.set()
        worker.shutdown.set()
        await asyncio.wait_for(running, 10)


@pytest.mark.asyncio
async def test_another_cameras_capture_holds_nobody(monkeypatch):
    worker = _Worker(monkeypatch, [_capture_payload(), _view_payload("192.0.2.21")])
    running = asyncio.create_task(camera_worker.run(worker.bootstrap))
    try:
        await asyncio.wait_for(worker.viewing.wait(), 5)
        assert worker.events == ["capture started", "view connected"]
    finally:
        worker.capture_may_end.set()
        worker.shutdown.set()
        await asyncio.wait_for(running, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("running", "waits"),
    [
        ((STREAM, "rtsp", None), True),
        # The camera's own still is a plain GET beside the stream, no second reader of it.
        ((STREAM, "rtsp", "http://192.0.2.30/still.jpg"), False),
        (("rtsp://192.0.2.31/live", "rtsp", None), False),
    ],
)
async def test_an_external_view_waits_for_a_capture_of_its_own_stream(monkeypatch, running, waits):
    held = asyncio.Event()
    task = asyncio.create_task(held.wait())
    monkeypatch.setattr(external_camera, "_inflight_captures", {running: task})
    waiting = asyncio.create_task(external_camera.wait_for_running_capture(STREAM, "rtsp", 5))
    await asyncio.sleep(0.05)
    assert waiting.done() is not waits
    held.set()
    await asyncio.wait_for(waiting, 5)
    await task


@pytest.mark.asyncio
async def test_a_view_opened_while_the_light_settled_answers_the_capture(monkeypatch):
    """The light can take seconds: the question asked before it is asked again after it."""
    asked = AsyncMock(return_value=CameraCaptureResult(b"\xff\xd8WORKER", "fresh"))

    class _Lease:
        async def settle(self):
            printer_views._active_worker_streams[PRINTER] = ("token", "rtsp")
            printer_views._last_frames[PRINTER] = b"\xff\xd8LIVE"

    @asynccontextmanager
    async def light(*_args, **_kwargs):
        yield _Lease()

    monkeypatch.setattr("backend.app.services.camera_light.held", light)
    monkeypatch.setattr("backend.app.services.camera_capability.skip_builtin_capture", lambda *_a: False)
    try:
        with override_camera_runtime(SimpleNamespace(capture=asked)):
            result = await capture(
                CameraCaptureRequest.builtin(
                    ip_address=HOST, access_code="12345678", model="X1C", purpose="snapshot", printer_id=PRINTER
                )
            )
        assert (result.frame, result.source) == (b"\xff\xd8LIVE", "live_view")
        asked.assert_not_awaited()
    finally:
        printer_views._active_worker_streams.pop(PRINTER, None)
        printer_views._last_frames.pop(PRINTER, None)


def test_a_capture_gives_a_starting_view_time_to_show_its_first_frame():
    assert camera_runtime.LIVE_VIEW_FIRST_FRAME_WAIT == 10.0


@pytest.mark.asyncio
@pytest.mark.parametrize(("profile", "first"), [(DEFAULT_PROFILE, 12.0), (None, 30.0)])
async def test_a_session_without_a_first_frame_is_given_up_early(monkeypatch, profile, first):
    """Twelve seconds for the printer's own camera; a camera without a profile may be slow to start."""
    waits: list[float] = []
    chunks = [b"\xff\xd8frame\xff\xd9"]

    class _Stdout:
        async def read(self, _size):
            if chunks:
                return chunks.pop()
            raise TimeoutError

    process = SimpleNamespace(stdout=_Stdout(), returncode=None, pid=4242)

    @asynccontextmanager
    async def attempt(_name):
        yield SimpleNamespace(process=None, stderr=None, proxy=None, context="")

    real_wait_for = asyncio.wait_for

    async def wait_for(awaitable, timeout):
        waits.append(timeout)
        return await real_wait_for(awaitable, timeout)

    monkeypatch.setattr(external_camera, "CameraAttempt", attempt)
    monkeypatch.setattr(external_camera, "get_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(external_camera.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    drain = Mock()
    drain.return_value.start.return_value.text.return_value = ""
    monkeypatch.setattr(external_camera, "FfmpegStderrDrain", drain)
    monkeypatch.setattr(external_camera.asyncio, "wait_for", wait_for)

    frames = [frame async for frame in external_camera._stream_rtsp(STREAM, 5, profile=profile)]

    assert len(frames) == 1
    assert waits == [first, 30.0]
