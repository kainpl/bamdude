"""A view's stop ends that view's own stream from the server (upstream #4002).

Safari keeps the connection of an MJPEG ``<img>`` open after the element is gone, so a closed view stayed a
subscriber: ``/camera/stop`` skipped its teardown for it and the camera ran until the tab closed. The stop now
names the streams the view opened; nobody else's is touched.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from backend.app.api.routes import camera as camera_routes
from backend.app.services import camera_viewers
from backend.app.services.camera_fanout import get_subscriber_count
from backend.app.services.external_camera import format_mjpeg_frame
from backend.tests.unit.live_media_harness import media_runtime, request as make_request, serve  # noqa: F401

_JPEG = b"\xff\xd8viewer-stop\xff\xd9"
_EVENTUALLY = 15
FIRST, SECOND, OTHER = "viewerFirst_0001", "viewerSecond_0002", "someoneElse_0003"


class _Runtime:
    def __init__(self, *, black=False) -> None:
        self.black = black

    async def stream_external(self, **kwargs):
        kwargs["on_frame"](_JPEG)
        yield format_mjpeg_frame(_JPEG)
        # A black upstream: a view waiting for the next frame must be ended all the same.
        await kwargs["disconnect_event"].wait()


async def _open(printer, viewer_id, *, blocked=False):
    """``blocked``: a client that takes the first frame and never reads on."""
    request = make_request()
    response = await camera_routes._worker_stream_response(
        printer=printer, printer_id=printer.id, request=request, fps=5, runtime=_Runtime(), viewer_id=viewer_id
    )
    if not blocked:
        task, chunks, _disconnect = serve(response, request)
        assert _JPEG in (await asyncio.wait_for(chunks.get(), _EVENTUALLY))["body"]
        return task
    stuck = asyncio.Event()

    async def send(message):
        if message["type"] == "http.response.body":
            stuck.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(response(request.scope, asyncio.Event().wait, send))
    await asyncio.wait_for(stuck.wait(), _EVENTUALLY)
    return task


@pytest.fixture
async def camera(printer_factory, media_runtime):  # noqa: F811
    row = await printer_factory()
    camera_viewers.forget_all()
    printer = SimpleNamespace(
        id=row.id,
        connector_identity=str(uuid.uuid4()),
        external_camera_url="rtsp://camera.example/live",
        external_camera_type="rtsp",
    )
    yield printer
    for handle in list(media_runtime.handles):
        handle.retire()
    await asyncio.gather(*list(media_runtime.cleanups), return_exceptions=True)
    await camera_routes.shutdown_broadcaster(f"printer-{row.id}")
    camera_routes._active_worker_streams.pop(row.id, None)
    camera_routes._release_printer_frame_state(row.id)
    camera_viewers.forget_all()


async def _stop(client, printer, *viewers, method="post"):
    answer = await getattr(client, method)(
        f"/api/v1/printers/{printer.id}/camera/stop", params=[("viewer", viewer) for viewer in viewers]
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("blocked", [False, True])
async def test_a_stop_ends_the_stream_its_browser_left_open(async_client, camera, blocked):
    task = await _open(camera, FIRST, blocked=blocked)

    assert await _stop(async_client, camera, FIRST) == {"stopped": 0, "viewer_streams": 1}

    await asyncio.wait_for(task, _EVENTUALLY)
    assert get_subscriber_count(f"printer-{camera.id}") == 0
    assert camera_viewers.attached(f"printer-{camera.id}", FIRST) is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_other_views_keep_watching(async_client, camera):
    mine = await _open(camera, FIRST)
    theirs = await _open(camera, OTHER)

    await _stop(async_client, camera, FIRST)

    await asyncio.wait_for(mine, _EVENTUALLY)
    assert not theirs.done()
    assert get_subscriber_count(f"printer-{camera.id}") == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_view_names_every_stream_it_opened(async_client, camera):
    """A re-opened stream has a new id, and Safari may still hold the ones before it."""
    tasks = [await _open(camera, FIRST), await _open(camera, SECOND)]

    assert (await _stop(async_client, camera, FIRST, SECOND))["viewer_streams"] == 2

    await asyncio.wait_for(asyncio.gather(*tasks), _EVENTUALLY)


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("viewers", [(), ("neverOpened_0000",), ("bad id;",)])
async def test_a_stop_that_names_no_open_stream_is_the_stop_it_was(async_client, camera, viewers):
    task = await _open(camera, OTHER)

    assert await _stop(async_client, camera, *viewers) == {"stopped": 0, "skipped": True}
    assert not task.done()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_an_id_on_another_camera_ends_nothing(async_client, camera, printer_factory):
    task = await _open(camera, FIRST)
    neighbour = await printer_factory()

    assert await _stop(async_client, neighbour, FIRST) == {"stopped": 0}
    assert not task.done()


@pytest.mark.asyncio
async def test_a_standalone_cameras_stop_ends_its_view_too(async_client):
    from backend.app.api.routes import cameras

    ended = []
    release = camera_viewers.attach(cameras._fanout_key(4711), FIRST, lambda: ended.append(FIRST))
    try:
        answer = await async_client.post("/api/v1/cameras/4711/stop", params={"viewer": FIRST})
        assert answer.json() == {"stopped": 0, "viewer_streams": 1}
        assert ended == [FIRST]
    finally:
        release()
