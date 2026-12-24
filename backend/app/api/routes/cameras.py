"""Cameras that belong to no printer — a room, a shelf, a dryer.

Vault 60-specs/standalone-cameras-spec. A printer's external camera is columns
on ``printers`` and REPLACES that printer's own camera: the finish photo, the
plate check, Obico and the layer timelapse all read through it. A row in
``cameras`` is the other thing — a view of a place, only ever displayed.

⚠️ **This module keeps its own registries.** Everything in ``routes/camera.py``
is keyed by ``printer_id: int``; a camera is not a printer and must never be
smuggled in there under a negative id, which would make every one of those
annotations a lie. What IS shared, deliberately, is ``_spawned_ffmpeg_pids``:
the orphan janitor scans for ffmpeg processes we started, and a camera's ffmpeg
holding ``/dev/video0`` open is exactly what it exists to reap.

One upstream per camera, like the printers' built-in cameras: the stream goes
through ``MjpegBroadcaster`` under ``camera-{id}``, so two viewers of the lobby
camera share one connection. A printer's EXTERNAL camera does not do this yet
(process per viewer) — that is its own change, not this one's.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.core.auth import (
    CameraAccess,
    RequireAnyPermission,
    RequirePermission,
    require_camera_token_or_headers,
)
from backend.app.core.credential_config import lock_credential_config
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.camera import Camera
from backend.app.models.printer_location import PrinterLocation
from backend.app.models.user import User
from backend.app.schemas.camera import (
    CameraCreate,
    CameraDraftTestRequest,
    CameraOut,
    CameraTestRequest,
    CameraUpdate,
    _validated_source,
)
from backend.app.services import camera_viewers
from backend.app.services.camera_credentials import resolve_standalone_camera_credentials
from backend.app.services.camera_fanout import (
    MjpegBroadcaster,
    get_or_create_broadcaster,
    get_subscriber_count,
    iter_subscriber,
)
from backend.app.services.live_media import bind_camera, mjpeg_response

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/cameras", tags=["cameras"])

#: Last raw frame seen on a camera's live stream, so a snapshot taken while
#: somebody is watching reuses it instead of opening a second reader. A USB
#: camera allows exactly one; an MJPEG one usually does too.
_last_frames: dict[int, bytes] = {}
_last_frame_times: dict[int, float] = {}
#: One-shot captures are cached briefly — a wall of tiles polling the same
#: camera should cost one capture, not one per tile.
_snapshot_frames: dict[int, bytes] = {}
_snapshot_frame_times: dict[int, float] = {}
_SNAPSHOT_CACHE_TTL_SECONDS = 5.0
#: A live frame older than this is stale: the stream died and nobody cleaned up.
_LIVE_FRAME_MAX_AGE_SECONDS = 10.0
#: When the camera's current upstream got its first viewer — a stream is given a
#: moment to deliver its first frame before silence counts as a stall.
_stream_started: dict[int, float] = {}
_STREAM_START_GRACE_SECONDS = 5.0


def _fanout_key(camera_id: int) -> str:
    return f"camera-{camera_id}"


def _publish_frame(camera_id: int, frame: bytes) -> None:
    _last_frames[camera_id] = frame
    _last_frame_times[camera_id] = time.monotonic()


def _live_frame(camera_id: int) -> bytes | None:
    frame = _last_frames.get(camera_id)
    if frame is None:
        return None
    if time.monotonic() - _last_frame_times.get(camera_id, 0.0) > _LIVE_FRAME_MAX_AGE_SECONDS:
        _last_frames.pop(camera_id, None)
        _last_frame_times.pop(camera_id, None)
        return None
    return frame


def live_frame_for_capture(camera_id: int) -> tuple[bool, bytes | None]:
    """``(defer, frame)`` for a one-shot capture of this camera — the printers' rule, for a standalone camera.

    ``defer`` is True while the camera's upstream exists: from the first viewer's subscription, through a
    view that has no frame yet, to the end of the grace window after the last viewer left — the upstream
    holds the camera's one socket for all of it. What ``camera_runtime.capture`` asks before the worker dials.
    """
    from backend.app.services.camera_fanout import active_broadcaster_keys

    if _fanout_key(camera_id) not in active_broadcaster_keys():
        return False, None
    return True, _live_frame(camera_id)


def _forget_frames(camera_id: int) -> None:
    for registry in (_last_frames, _last_frame_times, _snapshot_frames, _snapshot_frame_times, _stream_started):
        registry.pop(camera_id, None)


def _cached_snapshot(camera_id: int) -> bytes | None:
    frame = _snapshot_frames.get(camera_id)
    if frame is None:
        return None
    if time.monotonic() - _snapshot_frame_times.get(camera_id, 0.0) > _SNAPSHOT_CACHE_TTL_SECONDS:
        _snapshot_frames.pop(camera_id, None)
        _snapshot_frame_times.pop(camera_id, None)
        return None
    return frame


def _remember_snapshot(camera_id: int, frame: bytes) -> None:
    _snapshot_frames[camera_id] = frame
    _snapshot_frame_times[camera_id] = time.monotonic()


def _out(camera: Camera) -> CameraOut:
    return CameraOut(
        id=camera.id,
        name=camera.name,
        camera_type=camera.camera_type,
        url=camera.url,
        snapshot_url=camera.snapshot_url,
        rotation=camera.rotation,
        enabled=camera.enabled,
        location_id=camera.location_id,
        location_name=camera.location.name if camera.location else None,
        created_at=camera.created_at,
        updated_at=camera.updated_at,
    )


async def _get_camera_or_404(camera_id: int, db: AsyncSession) -> Camera:
    camera = (await db.execute(select(Camera).where(Camera.id == camera_id))).scalar_one_or_none()
    if camera is None:
        raise HTTPException(404, "No such camera.")
    return camera


async def _require_known_location(db: AsyncSession, location_id: int | None) -> None:
    if location_id is None:
        return
    exists = (
        await db.execute(select(PrinterLocation.id).where(PrinterLocation.id == location_id))
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(404, "No such location.")


async def _require_free_name(db: AsyncSession, name: str, exclude_id: int | None = None) -> None:
    query = select(Camera.id).where(Camera.name == name)
    if exclude_id is not None:
        query = query.where(Camera.id != exclude_id)
    if (await db.execute(query)).scalar_one_or_none() is not None:
        raise HTTPException(409, "A camera with this name already exists.")


def _drop_snapshot_url_that_is_the_stream(camera: Camera) -> bool:
    """A snapshot URL equal to the stream URL is no still of its own: every one-shot would fetch the stream's
    address beside the live view, and a single-client source drops the viewer for it. Saved as "none"."""
    from backend.app.services.camera_credentials import same_camera_address

    if not same_camera_address(camera.snapshot_url, camera.url):
        return False
    camera.snapshot_url = None
    return True


# ---------------------------------------------------------------- CRUD


@router.get("/", response_model=list[CameraOut])
async def list_cameras(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.SETTINGS_READ, Permission.CAMERA_VIEW),
):
    """Every camera, with source presence and a safe host instead of credentials.

    A camera viewer may list them (the answer carries no credential): the camera wall, the
    printers page and a location's cameras read this list.
    """
    rows = (await db.execute(select(Camera).order_by(Camera.name))).scalars().all()
    return [_out(camera) for camera in rows]


@router.post("/", response_model=CameraOut, status_code=201)
async def create_camera(
    payload: CameraCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    await lock_credential_config(db)
    data = payload.model_dump(exclude={"secret_actions"})
    data = resolve_standalone_camera_credentials({}, data, payload.secret_actions, creating=True)
    await _require_free_name(db, payload.name)
    await _require_known_location(db, payload.location_id)
    camera = Camera(**data)
    _drop_snapshot_url_that_is_the_stream(camera)
    db.add(camera)
    await db.commit()
    await db.refresh(camera)
    logger.info("Camera %s created (%s)", camera.id, camera.camera_type)
    return _out(camera)


@router.patch("/{camera_id}", response_model=CameraOut)
async def update_camera(
    camera_id: int,
    payload: CameraUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    await lock_credential_config(db)
    camera = await _get_camera_or_404(camera_id, db)
    data = payload.model_dump(exclude_unset=True, exclude={"secret_actions"})
    resolved = resolve_standalone_camera_credentials(
        {key: getattr(camera, key) for key in ("url", "snapshot_url", "camera_type", "enabled")},
        data,
        payload.secret_actions,
    )
    for key in ("url", "snapshot_url"):
        if key in data or key in (payload.secret_actions or {}):
            data[key] = resolved.get(key)

    if "name" in data:
        await _require_free_name(db, data["name"], exclude_id=camera_id)
    if "location_id" in data:
        await _require_known_location(db, data["location_id"])
    # The URL's validity depends on the type, and either may be the one that
    # changed — so the pair is checked against what the row will BE, not what
    # the payload happens to carry.
    if ("url" in data or "camera_type" in data) and resolved.get("url"):
        camera_type = data.get("camera_type", camera.camera_type)
        try:
            data["url"] = _validated_source(data.get("url", camera.url), camera_type)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    if data.get("snapshot_url"):
        from backend.app.services.external_camera import _sanitize_camera_url

        if _sanitize_camera_url(data["snapshot_url"].strip()) is None:
            raise HTTPException(422, "Snapshot URL must be a valid http(s) or rtsp(s) URL.")
        data["snapshot_url"] = data["snapshot_url"].strip()

    for key, value in data.items():
        setattr(camera, key, value)
    if _drop_snapshot_url_that_is_the_stream(camera):
        data["snapshot_url"] = None  # the source changed: the running stream and the caches go, below
    await db.commit()
    await db.refresh(camera)

    # A camera that just changed where it points, or was switched off, must not
    # keep serving the old source from a cache or a running stream.
    if {"url", "camera_type", "snapshot_url", "enabled"} & set(data):
        await _stop_stream(camera_id)
    return _out(camera)


@router.delete("/{camera_id}")
async def delete_camera(
    camera_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    await lock_credential_config(db)
    camera = await _get_camera_or_404(camera_id, db)
    await db.delete(camera)
    await db.commit()
    await _stop_stream(camera_id)
    logger.info("Camera %s deleted", camera_id)
    return {"deleted": camera_id}


# ---------------------------------------------------------------- test


@router.post("/test")
async def test_camera_source(
    payload: CameraTestRequest,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Open the source once, confirm a frame, disconnect. For a camera not yet saved."""
    return await _test_source(payload.url, payload.camera_type)


async def _test_source(url: str, camera_type: str) -> dict:
    from backend.app.services.camera_runtime import test_external_connection

    try:
        result = await test_external_connection(url, camera_type)
    except Exception as exc:
        logger.warning("Standalone camera test failed (%s)", type(exc).__name__)
        return {"success": False, "error": "Camera connection test failed"}
    if result.get("success"):
        return {"success": True, "resolution": result.get("resolution")}
    return {"success": False, "error": "Camera connection test failed"}


@router.post("/{camera_id}/test")
async def test_saved_camera(
    camera_id: int,
    payload: CameraDraftTestRequest | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
    _editor: User | None = RequirePermission(Permission.SETTINGS_UPDATE),
):
    await lock_credential_config(db)
    camera = await _get_camera_or_404(camera_id, db)
    payload = payload or CameraDraftTestRequest()
    changes = payload.model_dump(exclude_unset=True, exclude={"secret_actions", "source"})
    resolved = resolve_standalone_camera_credentials(
        {key: getattr(camera, key) for key in ("url", "snapshot_url", "camera_type", "enabled")},
        changes,
        payload.secret_actions,
    )
    if payload.source == "snapshot":
        url, camera_type = resolved.get("snapshot_url"), "snapshot"
    else:
        url, camera_type = resolved.get("url"), resolved["camera_type"]
    if not url:
        raise HTTPException(400, "Camera source is not configured")
    try:
        url = _validated_source(url, camera_type)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    # The saved stream source, as the live view reads it — a draft address is another device.
    saved_stream = payload.source != "snapshot" and (url, camera_type) == (camera.url, camera.camera_type)
    await db.rollback()
    if saved_stream:
        from backend.app.services.camera_runtime import CameraCaptureRequest, test_on_live_view

        watched = await test_on_live_view(
            CameraCaptureRequest.external(url=url, camera_type=camera_type, camera_id=camera_id)
        )
        if watched is not None:
            return watched
    return await _test_source(url, camera_type)


# ---------------------------------------------------------------- stream


async def _stop_stream(camera_id: int) -> bool:
    """Tear the upstream down and forget the frames. Safe when nothing is running."""
    from backend.app.services.camera_fanout import shutdown_broadcaster

    stopped = await shutdown_broadcaster(_fanout_key(camera_id))
    _forget_frames(camera_id)
    return stopped


@router.get("/{camera_id}/stream")
async def camera_stream(
    camera_id: int,
    request: Request,
    fps: int = 10,
    viewer: str | None = None,
    access: CameraAccess = Depends(require_camera_token_or_headers()),
):
    """MJPEG multipart, one upstream shared by every viewer.

    Gated by ``?token=…`` like the printers' streams, because an ``<img>`` tag
    cannot send an Authorization header — or, for a server, by the ordinary headers, the
    printers' two doors (upstream #3707). An API key's stream runs on the printers' lease, and
    ``live_authority`` ends it when the key changes. ``viewer`` is the view's correlation id for this
    stream (not a secret, not authority): its status read asks whether THIS viewer is still attached.
    """
    # Short-lived session: a stream stays open for as long as the tab does, and
    # holding a pooled connection across it is #2572 all over again.
    async with database.async_session() as db:
        camera = await _get_camera_or_404(camera_id, db)
        if not camera.enabled:
            raise HTTPException(404, "This camera is switched off.")
        url, camera_type = camera.url, camera.camera_type
        bind_camera(request, camera, access)

    fps = min(max(fps, 1), 15)

    def _factory(disconnect_event: asyncio.Event):
        from backend.app.services.camera_runtime import get_camera_runtime

        runtime = get_camera_runtime()
        # Credential rotation must not create a second physical producer.
        return runtime.stream_external(
            identity=str(uuid.uuid5(uuid.NAMESPACE_URL, f"bamdude:camera:{camera_id}")),
            url=url,
            camera_type=camera_type,
            fps=fps,
            disconnect_event=disconnect_event,
            on_frame=lambda frame: _publish_frame(camera_id, frame),
        )

    key = _fanout_key(camera_id)
    viewer_id = viewer

    async def _prepare(viewer):
        broadcaster: MjpegBroadcaster = await get_or_create_broadcaster(key, _factory)
        try:
            queue = await broadcaster.subscribe()
        except RuntimeError:
            broadcaster = await get_or_create_broadcaster(key, _factory)
            queue = await broadcaster.subscribe()

        async def unsubscribe():
            remaining = await broadcaster.unsubscribe(queue)
            logger.info("Camera viewer detached from %s (subscribers=%d)", key, remaining)
            if remaining == 0:
                _forget_frames(camera_id)

        viewer.releases.append(unsubscribe)
        viewer.releases.append(camera_viewers.attach(key, viewer_id, viewer.handle.retire))
        _stream_started.setdefault(camera_id, time.monotonic())
        logger.info("Camera viewer attached to %s (subscribers=%d)", key, broadcaster.subscriber_count)

        async def stopped():
            return not viewer.handle.deliverable()

        return iter_subscriber(
            broadcaster, queue, is_disconnected=stopped, before_yield=stopped, request_cleanup=viewer.request_cleanup
        )

    from backend.app.api.routes import camera as printer_camera

    return mjpeg_response(
        request, _prepare, lease_seconds=printer_camera.API_KEY_STREAM_LEASE_SECONDS if access.api_key else None
    )


# Declared once per method rather than as a single
# `api_route(methods=["GET", "POST"])`: FastAPI derives one operationId per
# ROUTE, so a two-method route publishes the same id for both operations —
# and an unstable one, because the method that names it comes from
# `list(route.methods)[0]`, a set whose order follows the process's hash seed.
@router.get("/{camera_id}/stop")
@router.post("/{camera_id}/stop")
async def stop_camera_stream(
    camera_id: int,
    viewer: Annotated[list[str] | None, Query()] = None,
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Take this camera's upstream down — unless somebody is still watching.

    A view sends this when it closes, and every view of a camera shares ONE upstream: with another
    viewer attached the stop is skipped, and the upstream goes by itself once the last one has left
    (the printers' route keeps the same rule, #451). ``viewer`` names the streams the closing view opened,
    and the server ends those itself, as on a printer's camera (upstream #4002).
    """
    ended = camera_viewers.end_streams(_fanout_key(camera_id), viewer or ())
    if ended:
        logger.info("Ended %d camera stream(s) of a closed view on camera %s", ended, camera_id)
        return {"stopped": 0, "viewer_streams": ended}
    remaining = get_subscriber_count(_fanout_key(camera_id))
    if remaining >= 1:
        logger.info("Skipping camera %s force-shutdown: %d subscriber(s) still attached", camera_id, remaining)
        return {"stopped": 0, "skipped": True}
    stopped = await _stop_stream(camera_id)
    return {"stopped": 1 if stopped else 0}


@router.get("/{camera_id}/status")
async def camera_stream_status(
    camera_id: int,
    viewer: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.CAMERA_VIEW),
):
    """Whether this camera's live stream is alive — what a view polls to notice a stall.

    The printers' status route answers for PRINTER ids only; a view of a standalone camera that asked
    it was told "not active" about a healthy stream and reconnected in a loop.
    """
    await _get_camera_or_404(camera_id, db)
    subscribers = get_subscriber_count(_fanout_key(camera_id))
    active = subscribers >= 1
    now = time.monotonic()
    last = _last_frame_times.get(camera_id)
    started = _stream_started.get(camera_id)
    since_frame = None if last is None else now - last
    uptime = None if started is None else now - started
    # Whether the stream of the view that asks (by its correlation id) is still attached: the flags
    # below answer for the upstream every viewer shares. Absent when it cannot be said.
    viewer_attached = camera_viewers.attached(_fanout_key(camera_id), viewer)
    return {
        **({} if viewer_attached is None else {"viewer_attached": viewer_attached}),
        "active": active,
        "has_frames": camera_id in _last_frames,
        "seconds_since_frame": since_frame,
        "stream_uptime": uptime,
        "subscribers": subscribers,
        "stalled": (
            active
            and uptime is not None
            and uptime > _STREAM_START_GRACE_SECONDS
            and (since_frame is None or since_frame > _LIVE_FRAME_MAX_AGE_SECONDS)
        ),
    }


# ---------------------------------------------------------------- snapshot


@router.get("/{camera_id}/snapshot")
async def camera_snapshot(
    camera_id: int,
    request: Request,
    access: CameraAccess = Depends(require_camera_token_or_headers()),
):
    """One JPEG: the live stream's last frame, a recent capture, or a fresh one.

    The stream's two doors: ``?token=…`` for an ``<img>``, the ordinary headers for a server.

    The live frame comes first for the same reason it does on a printer: many
    of these sources allow a single reader, and opening a competing one while
    somebody is watching would drop the viewer rather than degrade.
    """
    async with database.async_session() as db:
        camera = await _get_camera_or_404(camera_id, db)
        if not camera.enabled:
            raise HTTPException(404, "This camera is switched off.")
        url, camera_type, snapshot_url = camera.url, camera.camera_type, camera.snapshot_url
        bind_camera(request, camera, access)

    # A camera with its own snapshot URL answers with that still even while it is watched — ``capture`` fetches
    # it beside the stream and falls back to the view's frame itself (owner, 2026-11-15). The short cache
    # stays in front, so a wall of tiles costs the camera one request per window.
    frame = _cached_snapshot(camera_id) if snapshot_url else _live_frame(camera_id) or _cached_snapshot(camera_id)
    if frame is None:
        from backend.app.services.camera_runtime import CameraCaptureRequest, CameraWorkerUnavailable, capture

        try:
            result = await capture(
                CameraCaptureRequest.external(
                    url=url,
                    camera_type=camera_type,
                    snapshot_url=snapshot_url,
                    purpose="snapshot",
                    camera_id=camera_id,
                )
            )
        except CameraWorkerUnavailable as exc:
            raise HTTPException(503, "Camera worker is unavailable.") from exc
        frame = result.frame
        if result.source == "live_view":
            # The capture stood down for a view of this camera: its frame, or "come back" — never a second
            # reader beside a view that has no frame yet. Not cached: the view's next frame is newer.
            if not frame:
                raise HTTPException(
                    503,
                    "The camera's live view is still starting. Try again in a moment.",
                    headers={"Retry-After": "2"},
                )
        elif not frame:
            raise HTTPException(503, "Failed to capture a frame from this camera.")
        else:
            _remember_snapshot(camera_id, frame)

    return Response(
        content=frame,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Content-Disposition": f'inline; filename="camera_{camera_id}.jpg"',
        },
    )
