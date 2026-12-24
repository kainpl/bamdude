"""Camera streaming API endpoints for Bambu Lab printers."""

import asyncio
import logging
import time
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._printer_identity import check_loaded_printer
from backend.app.core import database
from backend.app.core.auth import (
    CameraAccess,
    RequestCredentials,
    RequirePermission,
    create_camera_stream_token,
    request_credentials,
    require_camera_token_or_headers,
    require_permission,
)
from backend.app.core.credential_config import lock_credential_config
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.services import camera_metrics, camera_viewers
from backend.app.services.camera import (
    is_chamber_image_model,
    test_camera_connection,
)
from backend.app.services.camera_fanout import (
    MjpegBroadcaster,
    get_or_create_broadcaster,
    get_subscriber_count,
    iter_subscriber,
    shutdown_broadcaster,
)
from backend.app.services.camera_runtime import CameraCaptureRequest
from backend.app.services.live_media import bind_printer, mjpeg_response

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/printers", tags=["camera"])

# Store last frame for each printer (for photo capture from active stream)
_last_frames: dict[int, bytes] = {}

# Track last frame timestamp for each printer (for stall detection)
_last_frame_times: dict[int, float] = {}
# When a printer's frame BYTES last arrived, monotonic (a repeat counts): what the age limit of a lent
# frame is measured from. ``_last_frame_times`` is wall-clock and steps with it.
_last_frame_arrivals: dict[int, float] = {}
# A lent frame whose bytes last arrived longer ago than this is not a frame. A stream that delivered
# before is redialled for its whole reconnect budget — minutes — with its relay still registered, and
# its buffer would go on answering with the picture from before the camera dropped. The standalone
# cameras' limit (``routes/cameras._LIVE_FRAME_MAX_AGE_SECONDS``).
LIVE_FRAME_MAX_AGE_SECONDS = 10.0
# Admission evidence is separate from wall-clock timestamps used by camera/status.
# Each frame belongs to one producer generation and its actual camera configuration.
# Its time is when this PICTURE first arrived: a source can keep delivering the bytes it froze
# on (upstream e0149ae4a), and a repeat of the frame before it is not evidence of anything new.
_live_frame_metadata: dict[int, tuple[float, str, CameraCaptureRequest]] = {}
# Printers whose current producer (the token) is showing what the WORKER judged a still scene: it
# ended the session, redialled, and the new connection showed the same picture — a live camera, a
# plate nothing moves on. Written with every relayed frame from the flag that frame carries, and only
# for a repeat; it falls with the first changed picture and means nothing for another producer.
_still_scene_streams: dict[int, str] = {}
# Wall-clock twin of that time. ``_last_frame_times`` keeps meaning "bytes arrived": a still
# scene that repeats a frame is a live stream, not a stalled one.
_last_change_times: dict[int, float] = {}

# Track stream start times for each printer
_stream_start_times: dict[int, float] = {}

# Store recent one-shot snapshots to avoid opening a fresh camera connection
# for every Cam Wall poll when no live stream is attached.
_snapshot_frames: dict[int, bytes] = {}
_snapshot_frame_times: dict[int, float] = {}
_SNAPSHOT_CACHE_TTL_SECONDS = 5.0

# Keep the worker-owned source type and a per-upstream token here so
# snapshots and background consumers still honour the single-camera-reader
# invariant while a worker relay is active.
_active_worker_streams: dict[int, tuple[str, str]] = {}


def get_buffered_frame(printer_id: int) -> bytes | None:
    """Get the last buffered frame for a printer from an active stream.

    Returns the JPEG frame data if available, or None if no active stream — or when the stream has
    delivered nothing for :data:`LIVE_FRAME_MAX_AGE_SECONDS`: every reader of the buffer comes through
    here, so none of them is handed the picture a dropped camera left behind. The state itself stays
    with the relay that owns it. A frame with no recorded arrival is not judged by age (only the relay
    writes the buffer, and it records both).
    """
    frame = _last_frames.get(printer_id)
    if frame is None:
        return None
    arrived = _last_frame_arrivals.get(printer_id)
    if arrived is not None and time.monotonic() - arrived > LIVE_FRAME_MAX_AGE_SECONDS:
        return None
    return frame


def is_stream_active(printer_id: int) -> bool:
    """Return True iff any MJPEG fan-out stream is currently registered for
    this printer (main camera or chamber camera).

    Used by callers that want to AVOID opening a competing upstream RTSP /
    HTTP socket while a viewer is attached — some firmwares (notably X2D
    01.01.00.00) enforce strict single-camera-connection and will drop the
    live fan-out stream the moment a second socket opens. Checking
    ``_active_worker_streams`` independently of buffer state lets us skip the
    competing-socket path even during the 1–3 s startup window before the
    first JPEG lands in ``_last_frames``. Upstream Bambuddy #1348 / commit
    ce5f4e5f.
    """
    return printer_id in _active_worker_streams


def live_stream_generation(printer_id: int) -> str | None:
    active = _active_worker_streams.get(printer_id)
    return active[0] if active else None


def live_frame_for_capture(
    printer_id: int,
    *,
    not_before: float | None = None,
    expected_source: CameraCaptureRequest | None = None,
    generation: str | None = None,
    accept_still_scene: bool = False,
) -> tuple[bool, bytes | None]:
    """Should a one-shot capture stand down for the live view, and to what frame?

    Returns ``(defer, frame)``. ``defer`` True means **do not open a capture of
    your own**: use ``frame`` when it is not None, and otherwise skip this
    attempt rather than competing.

    Both camera kinds allow exactly one reader — Bambu firmware permits one
    connection, a USB camera permits one V4L2 handle — so a capture that races
    the live view does not degrade, it fails outright. Upstream #2707 measured
    **0 of 87** and **0 of 105** layer-timelapse captures on prints that were
    watched throughout, and finish photos going out with no image at all.

    Skipping while the buffer is momentarily empty (stream starting, mid-
    reconnect) rather than falling through to a capture is the #1348 rule:
    opening a competing handle kicks the viewer off, which is a worse outcome
    than missing one frame.

    One helper rather than each caller pairing ``is_stream_active`` with
    ``get_buffered_frame`` itself — that pairing is the whole invariant, and
    every consumer that reimplemented it is a consumer that can get it subtly
    wrong (see ``40-invariants/inv-single-camera-socket``).
    """
    if generation is not None and live_stream_generation(printer_id) != generation:
        # A check waiting on a viewer must not switch producers or open a second reader.
        return True, None
    if not is_stream_active(printer_id):
        return False, None
    # Through the public accessor, not ``_last_frames`` directly: there is one
    # way to read the buffer and this is not a second one.
    if not_before is not None or expected_source is not None:
        metadata = _live_frame_metadata.get(printer_id)
        if metadata is None:
            return True, None
        arrived, producer, source_request = metadata
        if producer != live_stream_generation(printer_id) or (
            expected_source is not None and not source_request.same_source(expected_source)
        ):
            return True, None
        if not_before is not None and arrived <= not_before:
            # The PICTURE is from before the moment asked for. A repeat of it whose bytes arrived since
            # is evidence only for a caller that asked for "a frame of now" (``accept_still_scene``) and
            # only while the worker's still-scene verdict stands: without it the source may as well be
            # frozen, and nothing here can tell. A caller whose moment is a CHANGE it made to the scene
            # (the light it switched on) never asks: the picture it waits for is a different one.
            if not (
                accept_still_scene
                and still_scene_stands(printer_id)
                and _last_frame_arrivals.get(printer_id, arrived) > not_before
            ):
                return True, None
    return True, get_buffered_frame(printer_id)


def has_own_still(printer) -> bool:
    """The printer's camera is an external one with its own snapshot URL (a stream URL plus a still URL)."""
    return bool(
        printer.external_camera_enabled and printer.external_camera_url and printer.external_camera_snapshot_url
    )


def live_frame_for_picture(printer_id: int, printer) -> tuple[bool, bytes | None]:
    """:func:`live_frame_for_capture` for a consumer that wants a PICTURE of ``printer``'s camera to keep.

    A camera with its own snapshot URL is not deferred to its live view: ``camera_runtime.capture`` fetches
    the still — an HTTP GET beside the stream, never a second reader — and falls back to the view's frame
    itself when the still cannot be had (owner, 2026-11-15; upstream 7cea7acf0 leg 6).
    """
    if has_own_still(printer):
        return False, None
    return live_frame_for_capture(printer_id)


def still_scene_stands(printer_id: int) -> bool:
    """The worker's verdict "a still scene, alive" stands for the producer now feeding this printer's view."""
    producer = _still_scene_streams.get(printer_id)
    return producer is not None and producer == live_stream_generation(printer_id)


def live_view_repeats_since(printer_id: int, moment: float) -> bool:
    """The view has delivered bytes since ``moment`` (monotonic) but no new picture.

    For a consumer that waited for a frame from after ``moment`` and got none: its buffer is not empty and
    the stream is not stalled — the camera keeps sending the picture it showed before.
    """
    metadata = _live_frame_metadata.get(printer_id)
    if metadata is None or metadata[1] != live_stream_generation(printer_id):
        return False
    last_bytes = _last_frame_arrivals.get(printer_id)
    return last_bytes is not None and metadata[0] <= moment < last_bytes


def live_view_frame(printer_id: int, kind: Literal["builtin", "external"]) -> tuple[bool, bytes | None]:
    """:func:`live_frame_for_capture` for a capture of ONE of the printer's two cameras.

    What ``camera_runtime.capture`` asks before it lets the worker dial. A view of the printer's external
    camera holds no socket of the built-in one (and the reverse), so a capture of the other device is not
    deferred — and is never handed the wrong camera's frame.
    """
    active = _active_worker_streams.get(printer_id)
    if active is not None and (active[1] == "external") != (kind == "external"):
        return False, None
    return live_frame_for_capture(printer_id)


def live_frame_observation(printer_id: int) -> tuple[bool, bytes | None, float | None, float | None]:
    """Freeze bytes and their relay arrival, not a camera exposure timestamp.

    No await between these fields: the event-loop relay cannot publish B while
    this accessor pairs A with its own wall/monotonic arrival. Old bytes-only
    consumers and their single-reader admission continue using the old helper.
    """
    defer, frame = live_frame_for_capture(printer_id)
    if frame is None or frame is not _last_frames.get(printer_id):
        return defer, frame, None, None
    metadata = _live_frame_metadata.get(printer_id)
    if metadata is None or metadata[1] != live_stream_generation(printer_id):
        return defer, frame, None, None
    return defer, frame, _last_change_times.get(printer_id, _last_frame_times.get(printer_id)), metadata[0]


def _new_fanout_stream_id(printer_id: int) -> str:
    """A registry key for one fan-out broadcaster (#2707).

    Keeps the ``{printer_id}-`` prefix used by the relay log and a unique suffix so two broadcasters for one
    printer cannot share an entry. The external path already mints ids this way
    (#2675); this is the same shape so the two read alike.

    A constant ``f"{printer_id}-fanout"`` meant a departing generator's ``finally``
    popped its **successor's** entry when a view was closed and reopened inside
    the teardown window.
    """
    return f"{printer_id}-fanout-{uuid.uuid4().hex[:8]}"


def _release_printer_frame_state(printer_id: int | None) -> None:
    """Clear the per-printer frame state, unless another stream still needs it.

    ``_last_frames`` / ``_last_frame_times`` / ``_stream_start_times`` are keyed
    by **printer**, while streams are keyed by stream id — so a departing
    generator's ``finally`` used to wipe state belonging to a *successor*
    (upstream #2707). Close a camera view and reopen it inside the teardown
    window and the new stream loses its buffer and its start time to the old
    one's cleanup.

    Every consequence is indirect and none of them looks like a camera bug:
    :func:`try_get_active_buffered_frame` returns nothing, so Obico polling and
    snapshots open a **second** upstream socket against the live view — exactly
    what ``inv-single-camera-socket`` exists to prevent on firmware that allows
    only one; and ``/camera/status`` reports a stream uptime that restarts.

    Called *after* the departing stream has removed itself from the registries,
    so :func:`is_stream_active` answers about the survivors only.
    """
    if printer_id is None:
        return
    if is_stream_active(printer_id):
        logger.debug("Keeping frame state for printer %s — another stream is still attached", printer_id)
        return
    _last_frames.pop(printer_id, None)
    _last_frame_times.pop(printer_id, None)
    _last_frame_arrivals.pop(printer_id, None)
    _live_frame_metadata.pop(printer_id, None)
    _still_scene_streams.pop(printer_id, None)
    _last_change_times.pop(printer_id, None)
    _stream_start_times.pop(printer_id, None)
    _snapshot_frames.pop(printer_id, None)
    _snapshot_frame_times.pop(printer_id, None)


def camera_source_of(printer) -> tuple:
    """What a live view of ``printer`` dials: the choice ``camera_stream`` makes, with everything it reads.

    Two answers that differ mean the running upstream is of a camera the printer no longer has — see
    :func:`retire_printer_stream`. Saved external fields of a printer whose external camera is off are not
    part of it, and neither is the printer's own address while an external camera is the source.
    """
    if printer.external_camera_enabled and printer.external_camera_url:
        return (
            "external",
            printer.external_camera_url,
            printer.external_camera_type,
            printer.external_camera_snapshot_url,
        )
    return ("builtin", printer.ip_address, printer.access_code, printer.model)


async def retire_printer_stream(printer_id: int) -> bool:
    """End the printer's running camera upstream because its camera changed, or the printer is gone.

    The broadcaster key and the worker identity carry no configuration on purpose (a rotated access token
    must not add a second producer), so a saved change does not reach a running upstream by itself: every
    viewer, reconnecting ones included, kept the OLD source until all of them had been gone for the grace
    window at once — on a kiosk wall, never — and background captures were lent the old camera's frame
    (upstream 31888777a). A deleted printer's upstream would likewise be joined by the printer that takes
    its id.

    Returns once the old upstream has let go: the relay's ``finally`` has released the worker lease (the
    worker confirms its producer ended) and dropped the frame state it owned. The stopped broadcaster stays
    in the registry, so a viewer that reconnects meanwhile is chained behind it and never dials beside it
    (``40-invariants/inv-single-camera-socket``). Current viewers' responses end; their pages reconnect and
    the relay they open reads the saved configuration.
    """
    stopped = await shutdown_broadcaster(f"printer-{printer_id}")
    # A snapshot cached from the old camera is not the new one's either, watched or not.
    _snapshot_frames.pop(printer_id, None)
    _snapshot_frame_times.pop(printer_id, None)
    if stopped:
        logger.info("Retired the camera upstream of printer %s: its camera source changed", printer_id)
    return stopped


def _snapshot_response(printer_id: int, image_data: bytes) -> Response:
    return Response(
        content=image_data,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Content-Disposition": f'inline; filename="snapshot_{printer_id}.jpg"',
        },
    )


def _get_cached_snapshot(printer_id: int) -> bytes | None:
    image_data = _snapshot_frames.get(printer_id)
    if image_data is None:
        return None

    captured_at = _snapshot_frame_times.get(printer_id, 0.0)
    if time.monotonic() - captured_at > _SNAPSHOT_CACHE_TTL_SECONDS:
        _snapshot_frames.pop(printer_id, None)
        _snapshot_frame_times.pop(printer_id, None)
        return None

    return image_data


def _remember_snapshot(printer_id: int, image_data: bytes) -> None:
    _snapshot_frames[printer_id] = image_data
    _snapshot_frame_times[printer_id] = time.monotonic()


def try_get_active_buffered_frame(printer_id: int) -> bytes | None:
    """Return the broadcaster's last buffered frame ONLY when a viewer is
    attached for this printer; ``None`` otherwise.

    Distinct from :func:`get_buffered_frame` — that one returns whatever sits
    in the buffer regardless of whether a viewer is currently watching, which
    can return stale frames from a previously-attached viewer. This helper
    is the right gate for the "avoid competing socket" decision: it's the
    *combination* of "viewer attached" and "fresh frame available". Callers
    that need to know "viewer attached" independently of buffer state should
    use :func:`is_stream_active` (e.g. Obico, which prefers to skip a poll
    cycle entirely rather than open a competing socket).

    Upstream Bambuddy #1271 / commit c097140e + #1348 / commit ce5f4e5f.
    """
    if not is_stream_active(printer_id):
        return None
    return get_buffered_frame(printer_id)


# Independent of the shared current-access freshness proof; never renewed.
API_KEY_STREAM_LEASE_SECONDS = 300


def _check_printer_identity(request: Request, printer: Printer) -> None:
    """A client that names the printer by its immutable identity is never served a printer that took its id."""
    check_loaded_printer(request, printer)


async def get_printer_or_404(printer_id: int, db: AsyncSession) -> Printer:
    """Get printer by ID or raise 404."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    return printer


async def _printer_for_capture(printer_id: int) -> Printer:
    """The printer row for a route that is about to wait on its camera, read in a session that is closed again.

    A capture takes seconds — the worker's whole timeout against a printer that does not answer. A
    ``Depends(get_db)`` session stays in the transaction its printer SELECT opened until the request ends, so
    every such request pinned a pooled connection for the wait (#2572; upstream cf0ba31f1 for the test,
    diagnose and plate routes). ``expire_on_commit=False`` keeps the loaded columns readable afterwards and
    the callers read scalar columns only. Via the module, so the maker is looked up at call time.
    """
    async with database.async_session() as db:
        return await get_printer_or_404(printer_id, db)


async def _worker_stream_response(
    *,
    printer: Printer,
    printer_id: int,
    request: Request,
    fps: int,
    runtime,
    builtin: bool = False,
    access_guard=None,
    viewer_id: str | None = None,
) -> Response:
    """Serve worker-owned live video through the existing HTTP fan-out.

    The worker owns the physical source; this process keeps the existing HTTP
    fan-out and browser-disconnect behaviour.  That preserves the public MJPEG
    endpoint and avoids multiplying worker leases when a camera wall opens the
    same printer in several places.
    """

    fanout_key = f"printer-{printer_id}"
    # Stable, secret-free source identity.  The URL intentionally is not the
    # key: an access-token rotation must not create a second physical producer.
    identity = str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"bamdude:printer:{printer_id}:{'builtin' if builtin else 'external-camera'}")
    )
    source = "chamber_image" if builtin and is_chamber_image_model(printer.model) else "rtsp" if builtin else "external"

    source_request = (
        CameraCaptureRequest.builtin(
            ip_address=printer.ip_address, access_code=printer.access_code, model=printer.model
        )
        if builtin
        else CameraCaptureRequest.external(
            url=printer.external_camera_url,
            camera_type=printer.external_camera_type,
            snapshot_url=getattr(printer, "external_camera_snapshot_url", None),
        )
    )

    def _factory(disconnect_event: asyncio.Event):
        # The factory runs once per actual upstream, not once per browser
        # subscriber.  Its token prevents an older grace-window teardown from
        # erasing a successor's worker state.
        worker_stream_token = uuid.uuid4().hex
        _active_worker_streams[printer_id] = (worker_stream_token, source)
        _stream_start_times.setdefault(printer_id, time.time())
        started = time.monotonic()
        frames = 0
        first_frame_ms: float | None = None
        still_scene = False

        def _note_still_scene(still: bool) -> None:
            # The worker's verdict on the frame that follows (camera_runtime hands it over first).
            nonlocal still_scene
            still_scene = still

        def _observe_worker_frame(frame: bytes) -> None:
            nonlocal frames, first_frame_ms
            frames += 1
            if first_frame_ms is None:
                first_frame_ms = round((time.monotonic() - started) * 1000, 1)
                logger.info(
                    "Camera worker relay first frame: printer=%s session=%s first_frame_ms=%s",
                    printer_id,
                    worker_stream_token,
                    first_frame_ms,
                )
            if _active_worker_streams.get(printer_id) != (worker_stream_token, source):
                return  # A departing producer cannot overwrite its successor's frame.
            evidence = _live_frame_metadata.get(printer_id)
            # Bytes compare length first and stop at the first difference; nothing is decoded.
            repeated = (
                evidence is not None and evidence[1] == worker_stream_token and frame == _last_frames.get(printer_id)
            )
            arrived = time.time()
            _last_frame_times[printer_id] = arrived
            _last_frame_arrivals[printer_id] = time.monotonic()
            if still_scene and repeated:
                _still_scene_streams[printer_id] = worker_stream_token
            else:
                # A changed picture is no still scene, whatever the frame was stamped with.
                _still_scene_streams.pop(printer_id, None)
            if not repeated:
                # A repeat of the previous frame keeps the time its picture first arrived, so a
                # check that waits for a frame from after its own start is never handed a
                # picture from before it.
                _last_frames[printer_id] = frame
                _last_change_times[printer_id] = arrived
                _live_frame_metadata[printer_id] = (time.monotonic(), worker_stream_token, source_request)
            _remember_snapshot(printer_id, frame)

        async def _stream():
            reason = "source_ended"
            logger.info(
                "Camera worker relay started: printer=%s session=%s identity=%s source=%s requested_fps=%s",
                printer_id,
                worker_stream_token,
                identity,
                source,
                fps,
            )
            try:
                stream = (
                    runtime.stream_builtin(
                        identity=identity,
                        ip_address=source_request.ip_address,
                        access_code=source_request.access_code,
                        model=source_request.model,
                        fps=fps,
                        disconnect_event=disconnect_event,
                        on_frame=_observe_worker_frame,
                        on_still_scene=_note_still_scene,
                    )
                    if builtin
                    else runtime.stream_external(
                        identity=identity,
                        url=source_request.url,
                        camera_type=source_request.camera_type,
                        fps=fps,
                        disconnect_event=disconnect_event,
                        on_frame=_observe_worker_frame,
                        on_still_scene=_note_still_scene,
                    )
                )
                async for chunk in stream:
                    yield chunk
            except asyncio.CancelledError:
                reason = "cancelled"
                raise
            except Exception:
                reason = "relay_failed"
                raise
            finally:
                if disconnect_event.is_set():
                    reason = "viewers_gone"
                logger.info(
                    "Camera worker relay ended: printer=%s session=%s reason=%s frames=%s first_frame_ms=%s duration_ms=%.1f",
                    printer_id,
                    worker_stream_token,
                    reason,
                    frames,
                    first_frame_ms,
                    (time.monotonic() - started) * 1000,
                )
                if _active_worker_streams.get(printer_id) == (worker_stream_token, source):
                    _active_worker_streams.pop(printer_id, None)
                _release_printer_frame_state(printer_id)

        return _stream()

    bind_printer(request, printer, access_guard)

    async def _prepare(viewer):
        # Register/admit the viewer before any subscription or light lease.
        broadcaster: MjpegBroadcaster = await get_or_create_broadcaster(fanout_key, _factory)
        try:
            queue = await broadcaster.subscribe()
        except RuntimeError:
            broadcaster = await get_or_create_broadcaster(fanout_key, _factory)
            queue = await broadcaster.subscribe()

        async def unsubscribe():
            remaining = await broadcaster.unsubscribe(queue)
            logger.info("Camera worker viewer detached from %s (subscribers=%d)", fanout_key, remaining)

        viewer.releases.append(unsubscribe)
        # THIS viewer, by the correlation id its view sent: removed with it, whatever ends it, so the
        # view's status read can tell its own ended stream from a healthy shared upstream.
        viewer.releases.append(camera_viewers.attach(fanout_key, viewer_id, viewer.handle.retire))
        logger.info("Camera worker viewer attached to %s (subscribers=%d)", fanout_key, broadcaster.subscriber_count)
        from backend.app.services import camera_light

        light = await camera_light.acquire(printer_id, "stream")
        viewer.releases.append(lambda: camera_light.release(light))
        return iter_subscriber(
            broadcaster,
            queue,
            is_disconnected=lambda: _stopped(viewer),
            before_yield=lambda: _stopped(viewer),
            request_cleanup=viewer.request_cleanup,
        )

    async def _stopped(viewer):
        return not viewer.handle.deliverable()

    return mjpeg_response(
        request, _prepare, lease_seconds=API_KEY_STREAM_LEASE_SECONDS if access_guard is not None else None
    )


@router.post("/camera/stream-token")
async def create_stream_token(
    request: Request,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Mint a short-lived camera-stream token for the caller.

    The token is appended as ``?token=...`` to stream/snapshot URLs that are
    loaded by ``<img>`` / ``<video>`` tags — those can't send Authorization
    headers. Tokens last 60 minutes and are reusable within that window.
    """
    from backend.app.core.auth import capture_request_authority

    authority = await capture_request_authority(request)
    return {"token": await create_camera_stream_token(authority=authority)}


@router.get("/{printer_id}/camera/stream")
async def camera_stream(
    printer_id: int,
    request: Request,
    fps: int = 10,
    viewer: str | None = None,
    access: CameraAccess = Depends(require_camera_token_or_headers()),
):
    """Stream live video from printer camera as MJPEG.

    This endpoint returns a multipart MJPEG stream that can be used directly
    in an <img> tag or video player.

    Gated by a ``?token=...`` query param from ``POST /printers/camera/stream-token``
    because ``<img>`` / ``<video>`` tags can't send Authorization headers.

    Uses external camera if configured, otherwise uses built-in camera:
    - External: MJPEG, RTSP, or HTTP snapshot
    - A1/P1: Chamber image protocol (port 6000)
    - X1/H2/P2: RTSP via ffmpeg (port 322)

    Args:
        printer_id: Printer ID
        fps: Target frames per second (default: 10, max: 30)
        viewer: The view's correlation id for this stream (not a secret, not authority); its
            status read asks whether THIS viewer is still attached. A malformed one is ignored.
    """

    # Fetch the printer in a short-lived session so the pooled DB connection is
    # released BEFORE we start streaming. A live MJPEG stream runs for as long as
    # the browser tab stays open (potentially hours); holding the Depends(get_db)
    # session across it pinned one pooled connection per open camera tab per
    # printer — a top contributor to pool exhaustion on large farms (#2572).
    # expire_on_commit=False keeps the printer's already-loaded columns readable
    # after the session closes, and everything below reads only scalar attributes
    # (model, ip_address, access_code, external_camera_*) — no lazy loads.
    # Reference async_session via the module so the maker is looked up at call
    # time (stays in sync with reinitialize_database() + test patches).
    async def _load_stream():
        async with database.async_session() as db:
            printer = await get_printer_or_404(printer_id, db)
            guard = None
            if access.api_key:
                from backend.app.services.camera_key_access import CameraKeyStreamGuard
                from backend.app.services.connector_submissions import read_server_identity

                # No OrcaBamDude connector switch here: a key names no client, so the switch would stop Home
                # Assistant's or any integration's view as well, and no other camera door asks it (upstream has
                # none). A key's own authority ends a stream: the guard reads the key, its owner and the scope again.
                guard = CameraKeyStreamGuard(access.key_identity, printer, await read_server_identity(db))
            return printer, guard

    if access.api_key:
        from backend.app.api.routes.connector import _owned

        # Initial config/namespace reads, too, must finish before storage can be replaced.
        printer, access_guard = await _owned(_load_stream, new_work=True)
    else:
        printer, access_guard = await _load_stream()
    _check_printer_identity(request, printer)

    # Check for external camera first
    if printer.external_camera_enabled and printer.external_camera_url:
        from backend.app.services.camera_runtime import get_camera_runtime

        # Limit external camera FPS to reduce browser load
        fps = min(max(fps, 1), 15)
        logger.info(
            "Using external camera (%s) for printer %s at %s fps", printer.external_camera_type, printer_id, fps
        )

        return await _worker_stream_response(
            printer=printer,
            printer_id=printer_id,
            request=request,
            fps=fps,
            runtime=get_camera_runtime(),
            access_guard=access_guard,
            viewer_id=viewer,
        )

    # Validate FPS - A1/P1 models max out at ~5 FPS
    if is_chamber_image_model(printer.model):
        fps = min(max(fps, 1), 5)
    else:
        fps = min(max(fps, 1), 30)

    from backend.app.services.camera_runtime import get_camera_runtime

    return await _worker_stream_response(
        printer=printer,
        printer_id=printer_id,
        request=request,
        fps=fps,
        runtime=get_camera_runtime(),
        builtin=True,
        access_guard=access_guard,
        viewer_id=viewer,
    )


# Declared once per method rather than as a single
# `api_route(methods=["GET", "POST"])`: FastAPI derives one operationId per
# ROUTE, so a two-method route publishes the same id for both operations —
# and an unstable one, because the method that names it comes from
# `list(route.methods)[0]`, a set whose order follows the process's hash seed.
@router.get("/{printer_id}/camera/stop")
@router.post("/{printer_id}/camera/stop")
async def stop_camera_stream(
    printer_id: int,
    viewer: Annotated[list[str] | None, Query()] = None,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Stop active camera streams for a printer.

    Called by the frontend on viewer unmount (cam-wall tile, embedded viewer,
    popup window). Accepts both GET and POST (POST for sendBeacon compatibility).

    ``viewer`` names the streams the leaving view opened: the server ends them itself, because Safari keeps
    an MJPEG ``<img>`` connection open after the element is gone and the view would stay counted for as long
    as the tab lives (upstream #4002). The upstream then goes by its ordinary grace, unless somebody else
    watches. Without open streams under those ids this is the stop it always was.

    Reference-count guard (#451): every viewer of a printer subscribes to the
    same fan-out broadcaster, so a force-shutdown triggered by ONE leaving
    viewer used to kill the others' streams (a cam-wall tile froze when a user
    opened then closed the embedded viewer). If any subscriber is still
    attached, skip the force-teardown — the broadcaster's natural grace-shutdown
    (5 s after subscribers drop to 0) handles cleanup when the leaving viewer's
    HTTP connection actually closes.
    """
    broadcaster_key = f"printer-{printer_id}"
    ended = camera_viewers.end_streams(broadcaster_key, viewer or ())
    if ended:
        logger.info("Ended %d camera stream(s) of a closed view on printer %s", ended, printer_id)
        return {"stopped": 0, "viewer_streams": ended}
    remaining_subscribers = get_subscriber_count(broadcaster_key)
    if remaining_subscribers >= 1:
        logger.info(
            "Skipping camera force-shutdown for printer %s: %d subscriber(s) still attached; "
            "natural cleanup will tear down when the last viewer disconnects",
            printer_id,
            remaining_subscribers,
        )
        return {"stopped": 0, "skipped": True}

    # The worker owns every physical camera socket. The broadcaster releases
    # its worker lease when the final viewer leaves; main never kills ffmpeg.
    stopped = int(await shutdown_broadcaster(broadcaster_key))
    if stopped:
        logger.info("Shut down camera fan-out broadcaster for printer %s", printer_id)

    logger.info("Stopped %s camera stream(s) for printer %s", stopped, printer_id)
    return {"stopped": stopped}


@router.get("/{printer_id}/camera/snapshot")
async def camera_snapshot(
    printer_id: int,
    request: Request,
    poll: int | None = None,
    _access: CameraAccess = Depends(require_camera_token_or_headers()),
):
    """Capture a single frame from the printer camera.

    Returns a JPEG image.

    Gated by a ``?token=...`` query param from ``POST /printers/camera/stream-token``
    because ``<img>`` / ``<video>`` tags can't send Authorization headers.

    ``?poll=<ms>`` is a poller declaring its cadence (the Camera Wall in
    snapshot mode, the embedded viewer): the chamber light, when the farm
    or the printer asks for it, is then held for that cadence plus the
    capture timeout instead of the one-shot grace, so a wall that is open
    keeps the light on rather than blinking it on every frame.
    """
    # Fetch the printer in a short-lived session and release the pooled DB
    # connection BEFORE the camera capture below (up to 15s, longer under a
    # saturated FTP/camera pool). Holding a Depends(get_db) session across the
    # grab pinned one connection per snapshot — and the Cam Wall polls this per
    # tile — so overlapping captures could pile up connections on a large farm
    # (#2572, sibling of the camera_stream fix). Everything below reads only
    # already-loaded scalar columns (expire_on_commit=False).
    async with database.async_session() as db:
        printer = await get_printer_or_404(printer_id, db)
    _check_printer_identity(request, printer)
    bind_printer(request, printer)

    return await take_snapshot(printer, poll)


async def take_snapshot(printer, poll: int | None = None) -> Response:
    """The snapshot of ``printer`` for a caller already let to its camera: this route's, and an assistant's
    over MCP (``mcp_server/tools/camera``). 503 without a picture, with ``Retry-After`` while a live view
    starts."""
    printer_id = printer.id
    # The light for the whole answer — buffered, cached or fresh — so a
    # poller keeps it on between two frames. The capture requests below do
    # NOT name the printer: this lease already waited for the light.
    from backend.app.services import camera_capability, camera_light

    external = printer.external_camera_enabled and printer.external_camera_url
    if not external and camera_capability.skip_builtin_capture(printer_id, printer.ip_address, printer.access_code):
        # The printer says it has no built-in camera (PR #95): only a frame already here may answer, chosen
        # BEFORE the light is waited for — a cache that ages out meanwhile must never become a fresh capture.
        reuse = _reusable_frame(printer_id)
        if reuse is None:  # no light, no worker, no temp file
            raise HTTPException(
                status_code=503,
                detail="Failed to capture camera frame. Ensure printer is on and camera is enabled.",
            )
        delivery, frame = reuse
        async with camera_light.held(printer_id, "snapshot", hold=camera_light.hold_for_poll(poll)) as lease:
            if lease is not None:
                await lease.settle()
            camera_metrics.remember_delivery(printer_id, delivery)
            return _snapshot_response(printer_id, frame)
    async with camera_light.held(printer_id, "snapshot", hold=camera_light.hold_for_poll(poll)) as lease:
        if lease is not None:
            await lease.settle()
        return await _snapshot_from(printer_id, printer)


def _reusable_frame(printer_id: int) -> tuple[str, bytes] | None:
    """A frame already here for a built-in camera — the live stream's buffer, else a recent snapshot — with how
    it is delivered; None when a fresh capture would be needed."""
    buffered = try_get_active_buffered_frame(printer_id)
    if buffered is not None:
        return "live_buffer", buffered
    cached = _get_cached_snapshot(printer_id)
    if cached is not None:
        return "snapshot_cache", cached
    return None


def _snapshot_of_live_view(printer_id: int, frame: bytes | None) -> Response:
    """The answer when ``camera_runtime.capture`` stood down for a live view: its frame, or "come back".

    A view that is still starting (or between two sessions) holds the camera's one connection and has no
    frame to lend; the snapshot is then a 503 with ``Retry-After`` — never a second reader (upstream #2707).
    """
    if frame is None:
        raise HTTPException(
            status_code=503,
            detail="The camera's live view is still starting. Try again in a moment.",
            headers={"Retry-After": "2"},
        )
    camera_metrics.remember_delivery(printer_id, "live_buffer")
    return _snapshot_response(printer_id, frame)


async def _snapshot_from(printer_id: int, printer):
    """One frame from ``printer``: external camera, live buffer, recent cache, or a fresh capture."""
    import tempfile
    from pathlib import Path

    # Check for external camera first
    if printer.external_camera_enabled and printer.external_camera_url:
        from backend.app.services.camera_runtime import CameraWorkerUnavailable, capture

        cached = _get_cached_snapshot(printer_id)
        if cached is not None:
            camera_metrics.remember_delivery(printer_id, "snapshot_cache")
            return _snapshot_response(printer_id, cached)

        try:
            result = await capture(
                CameraCaptureRequest.external(
                    url=printer.external_camera_url,
                    camera_type=printer.external_camera_type,
                    timeout=15,
                    snapshot_url=printer.external_camera_snapshot_url,
                    view_printer_id=printer_id,
                )
            )
        except CameraWorkerUnavailable as exc:
            raise HTTPException(status_code=503, detail="Camera worker is unavailable.") from exc
        if result.source == "live_view":
            return _snapshot_of_live_view(printer_id, result.frame)
        frame_data = result.frame
        camera_metrics.remember_delivery(
            printer_id,
            "shared_capture" if result.source == "coalesced" else "own_capture" if frame_data else None,
            result,
        )
        if not frame_data:
            raise HTTPException(
                status_code=503,
                detail="Failed to capture frame from external camera.",
            )
        _remember_snapshot(printer_id, frame_data)
        return _snapshot_response(printer_id, frame_data)

    # If a live fan-out stream is already running for this printer, reuse
    # the broadcaster's buffered frame instead of opening a competing RTSP
    # socket. Some firmwares (notably X2D 01.01.00.00) enforce strict
    # single-camera-connection — a fresh socket here would drop the live
    # viewer's stream. Falls through to fresh capture when no viewer is
    # attached (snapshot is user-initiated single-shot; that's fine).
    # Upstream Bambuddy #1271 / commit c097140e.
    reuse = _reusable_frame(printer_id)
    if reuse is not None:
        delivery, frame = reuse
        camera_metrics.remember_delivery(printer_id, delivery)
        return _snapshot_response(printer_id, frame)

    # Create temporary file for the snapshot
    import os

    fd, tmp_name = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    temp_path = Path(tmp_name)
    temp_path.chmod(0o600)

    try:
        from backend.app.services.camera_runtime import CameraWorkerUnavailable, capture

        try:
            result = await capture(
                CameraCaptureRequest.builtin(
                    ip_address=printer.ip_address,
                    access_code=printer.access_code,
                    model=printer.model,
                    timeout=15,
                    view_printer_id=printer_id,
                )
            )
        except CameraWorkerUnavailable as exc:
            raise HTTPException(status_code=503, detail="Camera worker is unavailable.") from exc
        if result.source == "live_view":
            return _snapshot_of_live_view(printer_id, result.frame)
        camera_metrics.remember_delivery(
            printer_id,
            "shared_capture" if result.source == "coalesced" else "own_capture" if result.frame else None,
            result,
        )
        if not result.frame:
            raise HTTPException(
                status_code=503,
                detail="Failed to capture camera frame. Ensure printer is on and camera is enabled.",
            )

        temp_path.write_bytes(result.frame)
        image_data = result.frame

        _remember_snapshot(printer_id, image_data)
        return _snapshot_response(printer_id, image_data)
    finally:
        # Clean up temp file
        if temp_path.exists():
            temp_path.unlink()


@router.get("/{printer_id}/camera/test")
async def test_camera(
    printer_id: int,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Test camera connection for a printer.

    Returns success status and any error message.
    """
    printer = await _printer_for_capture(printer_id)

    result = await test_camera_connection(
        ip_address=printer.ip_address,
        access_code=printer.access_code,
        model=printer.model,
        printer_id=printer_id,
    )

    return result


@router.post("/{printer_id}/camera/diagnose")
async def diagnose_camera_route(
    printer_id: int,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Run staged diagnostics for a printer's camera path.

    Returns a structured result the frontend renders inline so users
    can self-diagnose "connection lost" before opening a ticket. See
    ``services/camera_diagnose.py`` for stage details and the live-
    stream shortcut. Upstream Bambuddy #1395 follow-up / commit
    ``134847a3``.
    """
    import time

    from backend.app.services.camera_diagnose import diagnose_camera

    printer = await _printer_for_capture(printer_id)

    # Look up live-stream evidence so the diagnostic can short-circuit
    # instead of fighting a viewer for the printer's single camera slot.
    has_live = is_stream_active(printer_id)
    last_ts = _last_frame_times.get(printer_id) if has_live else None
    live_age = (time.time() - last_ts) if (has_live and last_ts) else None

    result = await diagnose_camera(
        ip_address=printer.ip_address,
        access_code=printer.access_code,
        model=printer.model,
        printer_id=printer_id,
        has_live_stream=has_live,
        live_frame_age_seconds=live_age,
    )
    return result.to_dict()


def stream_liveness(printer_id: int, viewer: str | None = None) -> dict[str, bool]:
    """Whether this printer's live stream is registered, and whether it has stopped delivering.

    The ONE rule behind ``/camera/status`` and the ``camera`` field of the token-authenticated overlay
    feed (``/printers/{id}/overlay-status``): a view re-opens its stream on this answer, so the two
    must not drift apart. Stalled = registered for more than the 5 s start-up grace and no frame for
    more than 10 s.

    ``active`` / ``stalled`` answer for the SHARED upstream. Given the view's correlation id, the
    answer also carries ``viewer_attached`` — whether that one viewer is still on the fan-out — because
    a viewer the server ended while another keeps watching sees a healthy upstream and a frozen frame.
    The field is absent when it cannot be said (no id, a malformed one).
    """
    import time

    active = printer_id in _active_worker_streams
    now = time.time()
    last_frame_time = _last_frame_times.get(printer_id)
    stream_start_time = _stream_start_times.get(printer_id)
    since_frame = None if last_frame_time is None else now - last_frame_time
    uptime = None if stream_start_time is None else now - stream_start_time
    stalled = active and uptime is not None and uptime > 5 and (since_frame is None or since_frame > 10)
    liveness = {"active": active, "stalled": stalled}
    viewer_attached = camera_viewers.attached(f"printer-{printer_id}", viewer)
    if viewer_attached is not None:
        liveness["viewer_attached"] = viewer_attached
    return liveness


@router.get("/{printer_id}/camera/status")
async def camera_status(
    printer_id: int,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
    viewer: str | None = None,
):
    """Get the status of an active camera stream.

    Returns whether a stream is active and when the last frame was received.
    Used by the frontend to detect stalled streams and auto-reconnect.
    """
    import time

    # Check if there's an active stream for this printer
    has_active_stream = False
    source: str | None = None

    # The worker owns the physical socket; status still reports its source.
    worker_stream = _active_worker_streams.get(printer_id)
    if worker_stream is not None:
        has_active_stream = True
        source = worker_stream[1]

    # Get timing information
    current_time = time.time()
    last_frame_time = _last_frame_times.get(printer_id)
    stream_start_time = _stream_start_times.get(printer_id)

    # Calculate seconds since last frame
    seconds_since_frame = None
    if last_frame_time is not None:
        seconds_since_frame = current_time - last_frame_time

    # A picture that stopped changing while frames keep arriving: reported, never called a stall
    # here. The worker ends and redials a frozen RTSP session by its own limit, and a still scene
    # is a healthy stream — a browser reconnect would fix neither.
    last_change_time = _last_change_times.get(printer_id)
    seconds_since_change = None
    if last_change_time is not None:
        seconds_since_change = current_time - last_change_time

    # Calculate stream uptime
    stream_uptime = None
    if stream_start_time is not None:
        stream_uptime = current_time - stream_start_time

    liveness = stream_liveness(printer_id, viewer)
    return {
        # Whether the stream of the view that asks (by its correlation id) is still attached.
        **({"viewer_attached": liveness["viewer_attached"]} if "viewer_attached" in liveness else {}),
        "active": has_active_stream,
        "has_frames": printer_id in _last_frames,
        "seconds_since_frame": seconds_since_frame,
        "seconds_since_change": seconds_since_change,
        "stream_uptime": stream_uptime,
        # A support bundle can distinguish a built-in protocol from an
        # operator-configured external camera without inspecting credentials.
        "source": source,
        "telemetry": camera_metrics.for_printer(printer_id),
        "last_snapshot": camera_metrics.delivery_for_printer(printer_id),
        # Viewers of the printer's one fan-out, whichever camera feeds it: the
        # built-in and the external camera share the ``printer-{id}`` broadcaster.
        "subscribers": get_subscriber_count(f"printer-{printer_id}"),
        # Consider stalled if no frame for more than 10 seconds after stream started
        "stalled": liveness["stalled"],
    }


class ExternalCameraTestRequest(BaseModel):
    url: str | None = None
    camera_type: Literal["mjpeg", "rtsp", "snapshot", "usb"] | None = None
    source: Literal["stream", "snapshot"] = "stream"
    secret_actions: dict[str, Literal["keep", "clear", "replace"]] | None = None


@router.post("/{printer_id}/camera/external/test")
async def test_external_camera(
    printer_id: int,
    payload: ExternalCameraTestRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Probe a frozen draft through the worker, never persist its credentials."""
    from backend.app.services.camera_credentials import CAMERA_SECRET_FIELDS, resolve_camera_credentials
    from backend.app.services.camera_runtime import test_external_connection, test_on_live_view

    field = "external_camera_snapshot_url" if payload.source == "snapshot" else "external_camera_url"
    supplied = "url" in payload.model_fields_set
    if not supplied:
        await creds.check(require_permission(Permission.PRINTERS_UPDATE))
        await lock_credential_config(db)
    printer = await get_printer_or_404(printer_id, db)
    changes = {field: payload.url} if supplied else {}
    stored = {key: getattr(printer, key) for key in CAMERA_SECRET_FIELDS} if not supplied else {}
    config = resolve_camera_credentials(stored, changes, payload.secret_actions)
    url = config.get(field)
    camera_type = "snapshot" if payload.source == "snapshot" else payload.camera_type or printer.external_camera_type
    if not url or camera_type not in {"mjpeg", "rtsp", "snapshot", "usb"}:
        raise HTTPException(422, "A camera URL and supported camera type are required")
    # The saved stream source, as the live view reads it — a draft address is another device.
    saved_stream = (
        payload.source == "stream"
        and bool(printer.external_camera_enabled)
        and (url, camera_type) == (printer.external_camera_url, printer.external_camera_type)
    )
    await db.rollback()
    if saved_stream:
        # Somebody is watching this very camera: its live view is the proof, a second dial would fail on a
        # single-reader source (or drop the viewer). The answer carries no URL, as below.
        watched = await test_on_live_view(
            CameraCaptureRequest.external(url=url, camera_type=camera_type, view_printer_id=printer_id)
        )
        if watched is not None:
            return watched
    result = await test_external_connection(url, camera_type)
    if not result.get("success"):
        # The worker owns transport diagnostics. An untrusted peer's error can
        # echo all or part of an opaque URL; the draft response never does.
        return {"success": False, "error": "External camera connection failed"}
    return {"success": True, "resolution": result.get("resolution")}


@router.get("/{printer_id}/camera/check-plate")
async def check_plate_empty(
    printer_id: int,
    plate_type: str | None = None,
    use_external: bool | None = None,
    include_debug_image: bool = False,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Check if the build plate is empty using camera vision.

    Uses calibration-based difference detection - compares current frame
    to a reference image of the empty plate.

    IMPORTANT: Chamber light must be ON for reliable detection.

    Args:
        printer_id: Printer ID
        plate_type: Type of build plate (e.g., "High Temp Plate") for calibration lookup
        use_external: If True, prefer external camera over built-in. When
            omitted (None), defaults to the printer's
            ``external_camera_enabled`` setting — mirroring the runtime
            auto-check at print start (``main.py``). Without this default
            the UI's manual check would always use the built-in camera,
            mismatching the reference saved during calibration (upstream
            Bambuddy #1359 / commit 29379e3b).
        include_debug_image: If True, return URL to annotated debug image

    Returns:
        Dict with detection results:
        - is_empty: bool - Whether plate appears empty
        - confidence: float - Confidence level (0.0 to 1.0)
        - difference_percent: float - How different from calibration reference
        - message: str - Human-readable result message
        - needs_calibration: bool - True if calibration is required
        - light_warning: bool - True if the chamber was still dark after the check
    """
    from backend.app.services.plate_detection import (
        check_plate_empty as do_check,
        is_plate_detection_available,
    )
    from backend.app.services.printer_manager import printer_manager

    # Check printer exists first (before OpenCV check)
    printer = await _printer_for_capture(printer_id)

    # #1359: when the caller doesn't pin a value, default to the printer's
    # external-camera config so the UI's manual check captures from the
    # same source the runtime auto-check uses at print start. Without this
    # the manual check would always use the built-in camera and never
    # match the reference saved during calibration.
    if use_external is None:
        use_external = bool(
            printer.external_camera_enabled and printer.external_camera_url and printer.external_camera_type
        )

    if not is_plate_detection_available():
        raise HTTPException(
            status_code=503,
            detail="Plate detection not available. Install opencv-python-headless to enable.",
        )

    from backend.app.services.plate_detection import PlateDetector

    # Build ROI tuple from printer settings if available
    roi = None
    if all(
        [
            printer.plate_detection_roi_x is not None,
            printer.plate_detection_roi_y is not None,
            printer.plate_detection_roi_w is not None,
            printer.plate_detection_roi_h is not None,
        ]
    ):
        roi = (
            printer.plate_detection_roi_x,
            printer.plate_detection_roi_y,
            printer.plate_detection_roi_w,
            printer.plate_detection_roi_h,
        )

    result = await do_check(
        printer_id=printer.id,
        ip_address=printer.ip_address,
        access_code=printer.access_code,
        model=printer.model,
        plate_type=plate_type,
        include_debug_image=include_debug_image,
        external_camera_url=printer.external_camera_url if printer.external_camera_enabled else None,
        external_camera_type=printer.external_camera_type if printer.external_camera_enabled else None,
        use_external=use_external,
        roi=roi,
        polygon=printer.plate_detection_polygon,
        external_camera_snapshot_url=printer.external_camera_snapshot_url if printer.external_camera_enabled else None,
    )

    # The check lights a dark chamber itself (the ``plate_check`` light lease), so a light that was off
    # BEFORE it says nothing about the frame that was judged. Warn only when the chamber is still dark
    # after it: no controllable light, a refused command, or a printer that never reported the switch.
    state = printer_manager.get_status(printer_id)
    light_warning = bool(state and not state.chamber_light)

    # Get reference count for the response
    detector = PlateDetector()
    ref_count = detector.get_calibration_count(printer.id)

    response = result.to_dict()
    response["polygon"] = printer.plate_detection_polygon
    response["light_warning"] = light_warning
    response["reference_count"] = ref_count
    response["max_references"] = detector.MAX_REFERENCES
    # Include current ROI in response
    if roi:
        response["roi"] = {"x": roi[0], "y": roi[1], "w": roi[2], "h": roi[3]}
    else:
        # Return default ROI
        response["roi"] = {"x": 0.15, "y": 0.35, "w": 0.70, "h": 0.55}

    # If debug image requested and available, encode as base64 data URL
    if include_debug_image and result.debug_image:
        import base64

        b64_image = base64.b64encode(result.debug_image).decode("utf-8")
        response["debug_image_url"] = f"data:image/jpeg;base64,{b64_image}"
    if include_debug_image and result.source_image:
        import base64

        response["source_image_url"] = "data:image/jpeg;base64," + base64.b64encode(result.source_image).decode("ascii")

    return response


@router.post("/{printer_id}/camera/plate-detection/calibrate")
async def calibrate_plate_detection(
    printer_id: int,
    label: str | None = None,
    use_external: bool | None = None,
    _: User | None = RequirePermission(Permission.PRINTERS_UPDATE),
):
    """Calibrate plate detection by capturing a reference image of the empty plate.

    The plate MUST be empty when calling this endpoint. The captured image
    will be used as the reference for future detection comparisons.

    Supports up to 5 reference images per printer. When adding a 6th, the oldest
    is automatically removed.

    IMPORTANT: Chamber light should be ON for calibration.

    Args:
        printer_id: Printer ID
        label: Optional label for this reference (e.g., "High Temp Plate", "Wham Bam")
        use_external: If True, prefer external camera over built-in. When
            omitted (None), defaults to the printer's
            ``external_camera_enabled`` setting so calibration captures
            from the same source the runtime auto-check uses at print
            start (upstream Bambuddy #1359 / commit 29379e3b).

    Returns:
        Dict with:
        - success: bool - Whether calibration succeeded
        - message: str - Status message
        - index: int - The reference slot used (0-4)
    """
    from backend.app.services.plate_detection import (
        calibrate_plate,
        is_plate_detection_available,
    )
    from backend.app.services.printer_manager import printer_manager

    # Check printer exists first (before OpenCV check)
    printer = await _printer_for_capture(printer_id)

    # #1359: default to the printer's external-camera config when the
    # caller doesn't pin a value, so the reference saved here uses the
    # same camera the runtime auto-check captures from at print start.
    if use_external is None:
        use_external = bool(
            printer.external_camera_enabled and printer.external_camera_url and printer.external_camera_type
        )

    if not is_plate_detection_available():
        raise HTTPException(
            status_code=503,
            detail="Plate detection not available. Install opencv-python-headless to enable.",
        )

    success, message, index = await calibrate_plate(
        printer_id=printer.id,
        ip_address=printer.ip_address,
        access_code=printer.access_code,
        model=printer.model,
        label=label,
        external_camera_url=printer.external_camera_url if printer.external_camera_enabled else None,
        external_camera_type=printer.external_camera_type if printer.external_camera_enabled else None,
        use_external=use_external,
        external_camera_snapshot_url=printer.external_camera_snapshot_url if printer.external_camera_enabled else None,
    )

    # Read AFTER the capture: it lights a dark chamber itself, so only a chamber still dark then is worth a
    # warning on the reference that was just saved.
    state = printer_manager.get_status(printer_id)
    if success and state and not state.chamber_light:
        message += " (Warning: Chamber light was off)"

    return {"success": success, "message": message, "index": index}


@router.delete("/{printer_id}/camera/plate-detection/calibrate")
async def delete_plate_calibration(
    printer_id: int,
    plate_type: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.PRINTERS_UPDATE),
):
    """Delete the plate detection calibration for a printer and plate type.

    Args:
        printer_id: Printer ID
        plate_type: Type of build plate (if None, deletes legacy non-plate-specific calibration)

    Returns:
        Dict with:
        - success: bool - Whether deletion succeeded
        - message: str - Status message
    """
    from backend.app.services.plate_detection import (
        delete_calibration,
        is_plate_detection_available,
    )

    # Verify printer exists first (before OpenCV check)
    await get_printer_or_404(printer_id, db)

    if not is_plate_detection_available():
        raise HTTPException(
            status_code=503,
            detail="Plate detection not available. Install opencv-python-headless to enable.",
        )

    deleted = delete_calibration(printer_id, plate_type)
    plate_msg = f" for '{plate_type}'" if plate_type else ""

    return {
        "success": deleted,
        "message": f"Calibration deleted{plate_msg}" if deleted else f"No calibration found{plate_msg}",
    }


@router.get("/{printer_id}/camera/plate-detection/status")
async def get_plate_detection_status(
    printer_id: int,
    plate_type: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Check plate detection status for a printer and plate type.

    Returns:
        Dict with:
        - available: bool - Whether OpenCV is installed
        - calibrated: bool - Whether printer has calibration for this plate type
        - plate_type: str - The plate type queried
        - chamber_light: bool - Whether chamber light is on
        - message: str - Status message
    """
    from backend.app.services.plate_detection import (
        get_calibration_status,
        is_plate_detection_available,
    )
    from backend.app.services.printer_manager import printer_manager

    # Verify printer exists first (before OpenCV check)
    await get_printer_or_404(printer_id, db)

    if not is_plate_detection_available():
        return {
            "available": False,
            "calibrated": False,
            "plate_type": plate_type,
            "chamber_light": False,
            "message": "OpenCV not installed",
        }

    # Get chamber light status
    state = printer_manager.get_status(printer_id)
    chamber_light = state.chamber_light if state else False

    status = get_calibration_status(printer_id, plate_type)
    status["chamber_light"] = chamber_light

    return status


@router.get("/{printer_id}/camera/plate-detection/references")
async def get_plate_references(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Get all calibration references for a printer with metadata.

    Returns list of references with index, label, timestamp, and thumbnail URL.
    """
    from backend.app.services.plate_detection import PlateDetector, is_plate_detection_available

    # Verify printer exists first (before OpenCV check)
    await get_printer_or_404(printer_id, db)

    if not is_plate_detection_available():
        raise HTTPException(503, "Plate detection not available")

    detector = PlateDetector()
    references = detector.get_references(printer_id)

    # Add thumbnail URLs
    for ref in references:
        ref["thumbnail_url"] = (
            f"/api/v1/printers/{printer_id}/camera/plate-detection/references/{ref['index']}/thumbnail"
        )

    return {
        "references": references,
        "max_references": detector.MAX_REFERENCES,
    }


@router.get("/{printer_id}/camera/plate-detection/references/{index}/thumbnail")
async def get_reference_thumbnail(
    printer_id: int,
    index: int,
    db: AsyncSession = Depends(get_db),
    _access: CameraAccess = Depends(require_camera_token_or_headers()),
):
    """Get thumbnail image for a calibration reference.

    Gated by ``?token=...`` query param (short-lived camera-stream token)
    since ``<img src>`` cannot send Authorization headers — or, for a server, by
    the ordinary headers (upstream #3707), as the stream and the snapshot are.
    """
    from fastapi.responses import Response

    from backend.app.services.plate_detection import PlateDetector, is_plate_detection_available

    # Verify printer exists first (before OpenCV check)
    await get_printer_or_404(printer_id, db)

    if not is_plate_detection_available():
        raise HTTPException(503, "Plate detection not available")

    detector = PlateDetector()
    thumbnail = detector.get_reference_thumbnail(printer_id, index)

    if thumbnail is None:
        raise HTTPException(404, "Reference not found")

    return Response(content=thumbnail, media_type="image/jpeg")


@router.put("/{printer_id}/camera/plate-detection/references/{index}")
async def update_reference_label(
    printer_id: int,
    index: int,
    label: str,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.PRINTERS_UPDATE),
):
    """Update the label for a calibration reference."""
    from backend.app.services.plate_detection import PlateDetector, is_plate_detection_available

    # Verify printer exists first (before OpenCV check)
    await get_printer_or_404(printer_id, db)

    if not is_plate_detection_available():
        raise HTTPException(503, "Plate detection not available")

    detector = PlateDetector()
    success = detector.update_reference_label(printer_id, index, label)

    if not success:
        raise HTTPException(404, "Reference not found")

    return {"success": True, "index": index, "label": label}


@router.delete("/{printer_id}/camera/plate-detection/references/{index}")
async def delete_reference(
    printer_id: int,
    index: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.PRINTERS_UPDATE),
):
    """Delete a specific calibration reference."""
    from backend.app.services.plate_detection import PlateDetector, is_plate_detection_available

    # Verify printer exists first (before OpenCV check)
    await get_printer_or_404(printer_id, db)

    if not is_plate_detection_available():
        raise HTTPException(503, "Plate detection not available")

    detector = PlateDetector()
    success = detector.delete_reference(printer_id, index)

    if not success:
        raise HTTPException(404, "Reference not found")

    return {"success": True, "message": "Reference deleted"}
