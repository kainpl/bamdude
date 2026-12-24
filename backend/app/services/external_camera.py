"""External camera service.

Supports MJPEG streams, RTSP streams (via ffmpeg), HTTP snapshot URLs, and USB cameras.

Security Note: This service intentionally makes requests to user-configured camera URLs.
This is necessary functionality for external camera integration. URLs are validated
to ensure they are well-formed before use.
"""

import asyncio
import contextlib
import functools
import logging
import random
import re
import shutil
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from backend.app.core.logging_filters import redact_url_credentials
from backend.app.services import camera_metrics
from backend.app.services.camera_cleanup import CameraAttempt, CameraCleanupError
from backend.app.services.camera_http import _sanitize_camera_url, _validated_camera_get
from backend.app.services.camera_profiles import CameraProfile
from backend.app.services.camera_snapshot import (
    MAX_SNAPSHOT_BYTES,
    SnapshotByteBudget,
    SnapshotCapacityError,
    _decode_snapshot,
    decode_snapshot,
    read_snapshot_body,
)
from backend.app.services.ffmpeg_stderr import FfmpegStderrDrain
from backend.app.utils.ffmpeg_output import NO_FFMPEG_OUTPUT, summarize_ffmpeg_stderr

logger = logging.getLogger(__name__)

_RTSP_PROTOCOL_WHITELIST = "rtsp,rtp,udp,tcp,tls,crypto"
_SNAPSHOT_BYTE_BUDGET = SnapshotByteBudget(4 * MAX_SNAPSHOT_BYTES)
_snapshot_warnings: dict[str, tuple[float, int]] = {}


def _snapshot_warning(message: str, *, source_host: str | None = None) -> None:
    """Aggregate by category; show a sample host, never URL userinfo/path/query."""
    now = time.monotonic()
    last, suppressed = _snapshot_warnings.get(message, (float("-inf"), 0))
    if now - last >= 60:
        logger.warning(
            "%s (suppressed since prior report: %s; events=%s; sample_host=%s)",
            message,
            suppressed,
            suppressed + 1,
            source_host or "<unavailable>",
        )
        _snapshot_warnings[message] = (now, 0)
    else:
        _snapshot_warnings[message] = (last, suppressed + 1)


# In-flight one-shot captures, keyed by (url, camera_type, snapshot_url).
# ``snapshot_url`` belongs in the key rather than just url/camera_type: a
# snapshot override fetches a completely different endpoint, so two callers that
# disagree about it are not asking for the same thing and must not share a
# result. The timeout is deliberately NOT in the key — callers disagree about it
# and would then never coalesce, which is the collision this exists to stop.
_inflight_captures: dict[tuple[str, str, str | None], "asyncio.Task[camera_metrics.CameraCaptureResult]"] = {}


def capture_in_flight(url: str, camera_type: str, snapshot_url: str | None = None) -> bool:
    """True iff a one-shot capture for this key is running right now."""
    task = _inflight_captures.get((url, camera_type, snapshot_url))
    return task is not None and not task.done()


async def wait_for_running_capture(url: str, camera_type: str, timeout: float) -> None:
    """Wait, for at most ``timeout`` s, for one-shot captures reading this very stream (upstream #4063).

    A capture through the camera's own snapshot URL reads another endpoint and holds nothing. The capture is
    not cancelled: its own callers still want the frame.
    """
    running = {
        task
        for (its_url, its_type, snapshot_url), task in _inflight_captures.items()
        if (its_url, its_type) == (url, camera_type) and not snapshot_url and not task.done()
    }
    if running:
        logger.info("Camera live view waits for a one-shot capture to finish")
        await asyncio.wait(running, timeout=timeout)


def _discard_inflight_capture(key: tuple[str, str, str | None], task: "asyncio.Task") -> None:
    """Done-callback: drop the finished task, guarded on identity so a slow task
    cannot evict the successor that registered for the same key. Also retrieves
    the exception, which an abandoned leader would otherwise leave for asyncio to
    report later out of context."""
    if _inflight_captures.get(key) is task:
        del _inflight_captures[key]
    if not task.cancelled() and task.exception() is not None:
        logger.debug(
            "In-flight external-camera capture for %s ended in an exception", redact_url_credentials(key[0])[:50]
        )


def _safe_usb_device_path(device: str) -> Path | None:
    """Return a V4L2 device path only for the supported ``/dev/videoN`` form."""
    match = re.fullmatch(r"/dev/video(\d{1,2})", device)
    if not match:
        return None
    return Path(f"/dev/video{int(match.group(1))}")


def usb_device_nodes(dev_dir: Path = Path("/dev")) -> list[Path]:
    """Enumerate canonical V4L2 nodes without probing their capture support."""
    video_devices: list[Path] = []
    for entry in dev_dir.glob("video*"):
        device = _safe_usb_device_path(f"/dev/{entry.name}")
        if device and device.name == entry.name:
            video_devices.append(device)
    return video_devices


def list_usb_cameras(dev_dir: Path = Path("/dev")) -> list[dict]:
    """List available USB cameras. Async callers run the V4L2 probe off the event loop."""
    cameras = []
    v4l2_ctl = shutil.which("v4l2-ctl")
    for device in sorted(usb_device_nodes(dev_dir), key=lambda path: int(path.name.removeprefix("video"))):
        device_path = device.as_posix()
        info = {"device": device_path, "name": device.name, "capabilities": []}

        # Try to get device info via v4l2-ctl
        if v4l2_ctl:
            import subprocess

            try:
                result = subprocess.run(
                    [v4l2_ctl, "-d", device_path, "--info"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if result.returncode == 0:
                    # Parse device name from output
                    for line in result.stdout.splitlines():
                        if "Card type" in line:
                            info["name"] = line.split(":", 1)[1].strip()
                        elif "Driver name" in line:
                            info["driver"] = line.split(":", 1)[1].strip()

                    # Check if device supports video capture
                    result = subprocess.run(
                        [v4l2_ctl, "-d", device_path, "--list-formats"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if result.returncode == 0 and result.stdout.strip():
                        info["capabilities"].append("capture")
                        # Parse available formats
                        formats = re.findall(r"'(\w+)'", result.stdout)
                        info["formats"] = list(set(formats))

            except (subprocess.TimeoutExpired, Exception) as e:
                logger.debug("v4l2-ctl failed for %s: %s", device_path, e)

        # Only include devices that look like video capture devices
        # Skip metadata devices (typically odd numbered like video1, video3)
        device_num = int(device.name.removeprefix("video"))
        if info["capabilities"] or device_num % 2 == 0:
            cameras.append(info)

    return cameras


def get_ffmpeg_path() -> str | None:
    """Use the configured shared resolver used by built-in cameras too."""
    from backend.app.services.camera import get_ffmpeg_path as resolve_ffmpeg_path

    return resolve_ffmpeg_path()


async def capture_frame(
    url: str,
    camera_type: str,
    timeout: int = 15,
    snapshot_url: str | None = None,
) -> bytes | None:
    """Bytes-compatible wrapper around capture evidence."""
    return (await capture_frame_with_provenance(url, camera_type, timeout, snapshot_url)).frame


async def capture_frame_with_provenance(
    url: str,
    camera_type: str,
    timeout: int = 15,
    snapshot_url: str | None = None,
) -> camera_metrics.CameraCaptureResult:
    """Capture single frame from external camera.

    Args:
        url: Live-stream URL (MJPEG stream, RTSP URL, HTTP snapshot URL, or USB device path).
        camera_type: "mjpeg", "rtsp", "snapshot", or "usb".
        timeout: Connection timeout in seconds.
        snapshot_url: Optional override for single-frame capture. When set, fetched
            via plain HTTP GET regardless of ``camera_type``. Bypasses MJPEG warm-up
            handling on sources that expose a dedicated frame endpoint (e.g. go2rtc's
            ``/api/frame.jpeg`` reliably returns a clean image while the MJPEG
            stream's first frame is often the encoder's stale keyframe). Empty
            string is treated as unset (defence in depth — a stale config row that
            somehow has ``""`` rather than ``NULL`` still routes through the live
            stream rather than firing GET against an empty URL). Upstream Bambuddy
            #1177.

    Returns:
        Capture result with JPEG bytes (or None) and producer timing metadata.

    Concurrent callers for the same source **share one capture** (#2705 did this
    for the built-in path; a V4L2 USB device allows exactly one open handle just
    like Bambu's RTSP limit, so the external path needs it too). The first caller
    opens the connection, the rest await the same result. ``live_frame_for_capture``
    only stops a capturer competing with an attached VIEWER — Obico polling, the
    in-print frame bank, the finish-photo moment, plate detection and the
    notification snapshot could each still open their own handle on the same
    camera and collide with one another.
    """
    key = (url, camera_type, snapshot_url)
    caller_started = time.monotonic()

    # Same two-round follower rule as the built-in path — see
    # ``services/camera.capture_camera_frame_bytes`` for why it is bounded there.
    for _ in range(2):
        leader = _inflight_captures.get(key)
        if leader is None or leader.done():
            break
        try:
            result = await asyncio.wait_for(asyncio.shield(leader), timeout=timeout)
        except TimeoutError:
            logger.warning(
                "Gave up waiting %ss on the in-flight external-camera capture for %s",
                timeout,
                redact_url_credentials(key[0])[:50],
            )
            return camera_metrics.CameraCaptureResult(None, None).for_caller(caller_started)
        except asyncio.CancelledError:
            if not leader.cancelled():
                raise
            logger.info("In-flight external-camera capture was cancelled; capturing our own")
            continue
        if result.frame is not None:
            logger.info(
                "Reusing in-flight external-camera capture: %s bytes (no second handle opened)",
                len(result.frame),
            )
            return result.for_caller(caller_started, shared=True)
        logger.info("In-flight external-camera capture failed; capturing our own")
    else:
        return camera_metrics.CameraCaptureResult(None, None).for_caller(caller_started)

    task = asyncio.create_task(
        camera_metrics.capture_result(
            _capture_frame_uncoalesced(url, camera_type, timeout, snapshot_url), "external", repr(key)
        ),
        name=f"camera-capture-{uuid.uuid4().hex[:12]}",
    )
    _inflight_captures[key] = task
    task.add_done_callback(functools.partial(_discard_inflight_capture, key))
    return (await asyncio.shield(task)).for_caller(caller_started)


async def _capture_frame_uncoalesced(
    url: str,
    camera_type: str,
    timeout: int = 15,
    snapshot_url: str | None = None,
) -> bytes | None:
    """Open a handle and capture one frame. See :func:`capture_frame`.

    Callers want that wrapper, not this: this opens a handle unconditionally,
    which is the collision #2705 is about.
    """
    if snapshot_url:
        logger.debug("capture_frame using snapshot override url=%s...", redact_url_credentials(snapshot_url)[:50])
        return await _capture_snapshot(snapshot_url, timeout)
    logger.debug(
        "capture_frame called: type=%s, url=%s...", camera_type, redact_url_credentials(url)[:50] if url else "None"
    )
    if camera_type == "mjpeg":
        return await _capture_mjpeg_frame(url, timeout)
    elif camera_type == "rtsp":
        return await _capture_rtsp_frame(url, timeout)
    elif camera_type == "snapshot":
        return await _capture_snapshot(url, timeout)
    elif camera_type == "usb":
        return await _capture_usb_frame(url, timeout)
    else:
        logger.warning("Unknown camera type: %s", camera_type)
        return None


async def _capture_usb_frame(device: str, timeout: int) -> bytes | None:
    """Capture frame from USB camera using ffmpeg."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        logger.error("ffmpeg not found - required for USB camera capture")
        return None

    safe_device_path = _safe_usb_device_path(device)
    if safe_device_path is None:
        logger.error("Invalid USB device path format: %s", device)
        return None

    if not safe_device_path.exists():
        logger.error("USB device does not exist: %s", safe_device_path)
        return None

    device = str(safe_device_path)

    # Use ffmpeg to grab a single frame from USB camera
    cmd = [
        ffmpeg,
        "-f",
        "v4l2",
        "-i",
        device,
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-q:v",
        "2",
        "-",
    ]

    # Short-lived captures must be exempt from the orphan janitor's /proc sweep.
    # That sweep now matches `-f v4l2` as well as Bambu RTSP (#2675), and this
    # command carries `-f v4l2` — so without registering here, a cleanup tick
    # firing mid-capture would SIGKILL a finish photo or a timelapse layer frame
    # and store the truncated JPEG. Exactly the failure #979 documented for the
    # Bambu path; the same registry is what fixed it there. Upstream widened the
    # net without this, so their USB snapshots are exposed.
    from backend.app.services.camera import _active_capture_pids

    process = None
    try:
        logger.debug("Running USB capture: %s", " ".join(cmd))
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _active_capture_pids.add(process.pid)

        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)

        if process.returncode != 0:
            logger.error("ffmpeg USB capture failed: %s", summarize_ffmpeg_stderr(stderr) or NO_FFMPEG_OUTPUT)
            return None

        if not stdout or len(stdout) < 100:
            logger.error("ffmpeg returned empty or too small frame from USB camera")
            return None

        return camera_metrics.record_frame(stdout)

    except TimeoutError:
        logger.warning("USB frame capture timed out after %ss", timeout)
        if process:
            process.kill()
        return None
    except OSError as e:
        logger.error("USB frame capture failed: %s", e)
        return None
    finally:
        if process is not None:
            _active_capture_pids.discard(process.pid)


async def _capture_mjpeg_frame(url: str, timeout: int) -> bytes | None:
    """Extract a single representative frame from an MJPEG stream.

    Many MJPEG sources — go2rtc most notably (#1177), and several IP cameras —
    emit a "warm-up" frame on the byte that follows connection accept: usually
    the last keyframe held in the encoder, which is often black or stale until
    the encoder catches up to live content. To return a frame that's actually
    representative of the scene we read past the first frame and return the
    second; if the connection closes / times out / hits the buffer cap before
    a second frame ever arrives we fall back to the first so callers still
    get *something* (better than degrading slow / single-frame streams to None,
    which would regress every code path that consumed pre-fix behaviour:
    snapshot UX, plate-detect CV, finish photo, layer timelapse, Obico ML
    inference).

    Note: this function intentionally makes requests to user-configured URLs.
    External camera support requires connecting to user-specified camera
    endpoints. URL is sanitized and dangerous destinations are blocked.
    """
    safe_url = _sanitize_camera_url(url, ("http", "https"))
    if not safe_url:
        logger.error("Invalid MJPEG URL format: %s...", redact_url_credentials(url)[:50])
        return None

    jpeg_start = b"\xff\xd8"
    jpeg_end = b"\xff\xd9"
    first_frame: bytes | None = None  # warm-up frame; fallback if no second arrives
    buffer = b""

    try:
        async with (
            asyncio.timeout(timeout),
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
            _validated_camera_get(session, safe_url, timeout=timeout) as response,
        ):
            if response.status != 200:
                logger.error("MJPEG stream returned status %s", response.status)
                return None

            async for chunk in response.content.iter_chunked(8192):
                buffer += chunk

                # A single chunk can carry multiple frames (e.g. high-FPS sources)
                # or a partial frame. Drain every complete frame we already have
                # before pulling the next chunk.
                while True:
                    start_idx = buffer.find(jpeg_start)
                    if start_idx == -1:
                        # No frame start yet — drop trailing garbage, keep waiting.
                        break
                    end_idx = buffer.find(jpeg_end, start_idx + 2)
                    if end_idx == -1:
                        # Partial frame; trim already-discarded prefix so the
                        # buffer stays bounded across long-running streams.
                        if start_idx > 0:
                            buffer = buffer[start_idx:]
                        break
                    frame = buffer[start_idx : end_idx + 2]
                    buffer = buffer[end_idx + 2 :]
                    if first_frame is None:
                        camera_metrics.record_frame(frame, output=False)
                        first_frame = frame  # warm-up; keep but don't return yet
                        continue
                    return camera_metrics.record_frame(frame)  # representative second frame

                if len(buffer) > 5 * 1024 * 1024:  # 5MB limit
                    logger.warning("MJPEG buffer exceeded 5MB without finding frame")
                    break  # exit chunk loop, fall through to first_frame fallback

    except TimeoutError:
        logger.warning("MJPEG frame capture timed out after %ss", timeout)
    except (aiohttp.ClientError, OSError, ValueError) as e:
        logger.error("MJPEG frame capture failed: %s", e)

    # Stream ended / timed out / buffer cap before a second frame arrived.
    # Return whatever warm-up frame we managed to read; better an iffy frame
    # than None for callers that need *some* image (snapshot UX, plate-detect
    # CV, finish photo, Obico inference). None only if no frame ever arrived.
    return camera_metrics.record_frame(first_frame) if first_frame is not None else None


async def _capture_rtsp_frame(url: str, timeout: int) -> bytes | None:
    """Capture frame from RTSP using ffmpeg.

    For rtsps:// URLs, a local TLS proxy is used to avoid GnuTLS issues.
    """
    safe_url = _sanitize_camera_url(url, ("rtsp", "rtsps"))
    if not safe_url:
        logger.error("Invalid RTSP camera URL: %s...", redact_url_credentials(url)[:50])
        return None

    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        logger.error("ffmpeg not found - required for RTSP capture")
        return None

    try:
        async with CameraAttempt("external-rtsp") as attempt:
            # If rtsps://, use TLS proxy
            effective_url = safe_url
            if safe_url.lower().startswith("rtsps://"):
                try:
                    from backend.app.services.camera import create_tls_proxy

                    parsed = urlparse(safe_url)
                    target_port = parsed.port or 322
                    proxy_port, attempt.proxy = await create_tls_proxy(parsed.hostname, target_port)
                    attempt.context = f"external-rtsp target={parsed.hostname}:{target_port} proxy_port={proxy_port}"
                    logger.debug("External camera attempt [%s]", attempt.context)
                    userinfo, separator, _ = parsed.netloc.rpartition("@")
                    userinfo = f"{userinfo}@" if separator else ""
                    effective_url = f"rtsp://{userinfo}127.0.0.1:{proxy_port}{parsed.path}"
                    if parsed.query:
                        effective_url += f"?{parsed.query}"
                except Exception as e:
                    logger.warning(
                        "Failed to create TLS proxy for RTSP capture, falling back: %s", summarize_ffmpeg_stderr(str(e))
                    )
                    effective_url = safe_url

            cmd = [
                ffmpeg,
                "-rtsp_transport",
                "tcp",
                "-protocol_whitelist",
                _RTSP_PROTOCOL_WHITELIST,
                "-i",
                effective_url,
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "-q:v",
                "2",
                "-",
            ]

            logger.debug("Running ffmpeg RTSP capture...")
            process = attempt.process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stderr_drain = attempt.stderr = FfmpegStderrDrain(process, name=f"ext-rtsp-capture-{process.pid}").start()
            output = bytearray()
            async with asyncio.timeout(timeout):
                while chunk := await process.stdout.read(8192):
                    if len(output) + len(chunk) > MAX_SNAPSHOT_BYTES:
                        logger.warning("RTSP capture exceeded its frame byte limit")
                        return None
                    output.extend(chunk)
                await process.wait()
            stdout = bytes(output)
            stderr = stderr_drain.text()
            logger.debug(
                "ffmpeg returned: code=%s, stdout=%s bytes, stderr=%s bytes",
                process.returncode,
                len(stdout),
                len(stderr),
            )

            if process.returncode != 0:
                logger.error("ffmpeg RTSP capture failed: %s", summarize_ffmpeg_stderr(stderr) or NO_FFMPEG_OUTPUT)
                return None

            if len(stdout) < 100 or not stdout.startswith(b"\xff\xd8") or not stdout.endswith(b"\xff\xd9"):
                logger.error("ffmpeg returned empty or too small frame")
                return None

            return camera_metrics.record_frame(stdout)

    except TimeoutError:
        logger.warning("RTSP frame capture timed out after %ss", timeout)
        return None
    except (OSError, CameraCleanupError) as e:
        logger.error("RTSP frame capture failed: %s", summarize_ffmpeg_stderr(str(e)))
        return None


def _transcode_to_jpeg(data: bytes) -> bytes | None:
    """Compatibility helper; production uses the bounded async worker admission."""
    return _decode_snapshot(data)


async def _capture_snapshot(url: str, timeout: int) -> bytes | None:
    """Fetch snapshot from HTTP URL.

    Note: This function intentionally makes requests to user-configured URLs.
    External camera support requires connecting to user-specified camera endpoints.
    URL is sanitized and dangerous destinations are blocked.
    """
    # Sanitize URL - returns reconstructed URL from validated components
    safe_url = _sanitize_camera_url(url, ("http", "https"))
    if not safe_url:
        _snapshot_warning("Invalid snapshot URL format")
        return None

    return await _fetch_snapshot(safe_url, timeout)


async def _fetch_snapshot(safe_url: str, timeout: int) -> bytes | None:
    """Own a finite capture and charge only its received encoded payload."""

    deadline = asyncio.get_running_loop().time() + timeout
    parsed = urlparse(safe_url)
    host = parsed.hostname or "<unavailable>"
    host = f"[{host}]" if ":" in host else host
    source_host = f"{host}:{parsed.port}" if parsed.port is not None else host
    lease = _SNAPSHOT_BYTE_BUDGET.lease()
    data = None
    phase = "headers"
    try:
        async with asyncio.timeout_at(deadline):
            async with (
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=timeout),
                    auto_decompress=False,
                    headers={"Accept-Encoding": "identity"},
                    read_bufsize=64 * 1024,
                ) as session,
                _validated_camera_get(session, safe_url, timeout=timeout) as response,
            ):
                if response.status != 200:
                    _snapshot_warning("Snapshot URL returned status " + str(response.status), source_host=source_host)
                    return None
                phase = "body"
                data = await read_snapshot_body(response, lease=lease)
            if data is None:
                _snapshot_warning("Camera snapshot body was rejected", source_host=source_host)
                return None
            camera_metrics.record_frame(data, output=False)
            phase = "decode"
            frame = await decode_snapshot(data, deadline - asyncio.get_running_loop().time(), lease=lease)
            if frame is None:
                _snapshot_warning("Camera snapshot decode unavailable or rejected", source_host=source_host)
                return None
            return camera_metrics.captured_frame(frame)
    except TimeoutError:
        _snapshot_warning(f"Snapshot {phase} deadline exceeded", source_host=source_host)
        return None
    except SnapshotCapacityError:
        _snapshot_warning("Snapshot encoded-payload byte budget exhausted", source_host=source_host)
        return None
    except ValueError:
        _snapshot_warning("Snapshot camera URL or redirect was rejected", source_host=source_host)
        return None
    except (aiohttp.ClientError, OSError) as exc:
        _snapshot_warning("Snapshot transport failed (" + type(exc).__name__ + ")", source_host=source_host)
        return None
    finally:
        data = None
        lease.release()


async def test_connection(url: str, camera_type: str) -> dict:
    """Test camera connection.

    Returns:
        Dict with {success: bool, error?: str, resolution?: str}
    """
    logger.info("Testing camera connection: type=%s, url=%s...", camera_type, redact_url_credentials(url)[:50])
    try:
        frame = await capture_frame(url, camera_type, timeout=10)
        logger.info("Capture result: %s bytes", len(frame) if frame else 0)

        if frame:
            # Try to get resolution from JPEG header
            resolution = None
            try:
                # Simple JPEG dimension extraction
                # SOF0 marker is FF C0, followed by length, precision, height, width
                sof_markers = [b"\xff\xc0", b"\xff\xc1", b"\xff\xc2"]
                for marker in sof_markers:
                    idx = frame.find(marker)
                    if idx != -1 and idx + 9 <= len(frame):
                        height = (frame[idx + 5] << 8) | frame[idx + 6]
                        width = (frame[idx + 7] << 8) | frame[idx + 8]
                        resolution = f"{width}x{height}"
                        break
            except (IndexError, ValueError):
                pass  # Resolution detection is optional; fall back to default

            return {"success": True, "resolution": resolution}
        else:
            return {"success": False, "error": "Failed to capture frame from camera"}

    except Exception as e:
        # Sanitize error message - don't expose internal details
        error_type = type(e).__name__
        logger.error("Camera connection test failed: %s", e)
        return {"success": False, "error": f"Connection failed: {error_type}"}


@camera_metrics.observed_stream("external")
async def generate_mjpeg_stream(
    url: str,
    camera_type: str,
    fps: int = 10,
    *,
    on_process: Callable[[asyncio.subprocess.Process], None] | None = None,
    on_frame: Callable[[bytes], None] | None = None,
    stop_event: asyncio.Event | None = None,
    printer_id: int | None = None,
    stream_id: str | None = None,
    rtsp_profile: CameraProfile | None = None,
    on_still_scene: Callable[[bool], None] | None = None,
) -> AsyncGenerator[bytes, None]:
    """Generator yielding MJPEG frames for streaming.

    Args:
        url: Camera URL or USB device path
        camera_type: "mjpeg", "rtsp", "snapshot", or "usb"
        fps: Target frames per second
        on_process: Called with the spawned ffmpeg for the ``usb`` and ``rtsp``
            paths, so the route layer can register it into the shared stream
            registries. That registration is what lets ``/camera/stop`` and the
            orphan janitor find and kill an ffmpeg still holding ``/dev/videoN``
            open (#2675). Without it the process is reachable only from this
            generator's own ``finally``, which an abrupt client disconnect can
            skip — the same cancellation-timing class as #776.
        on_frame: Called with each RAW frame, before it is wrapped for the wire,
            so the route layer can publish it as the printer's buffered frame
            (#2707). It has to be a callback: what this generator yields is
            multipart-wrapped, so a consumer of the stream cannot recover the
            JPEG — and until now nothing populated the buffer for external
            cameras at all, leaving every one-shot consumer (layer timelapse,
            finish photo, Obico, plate check) with nothing to reuse and no
            option but to open a competing handle on a single-reader device.
            Exceptions are logged and swallowed: buffering is a side effect and
            must never be able to take the live stream down with it.
        stop_event: When set, the reconnect loops stop retrying. An explicit
            stop kills the current ffmpeg; without this the loop would spawn a
            replacement and take the device straight back.
        on_still_scene: Called (``rtsp`` only) whenever the freeze watch's
            verdict changes, BEFORE the frame it applies to is published: True
            once a redial has shown the same picture — a still scene, a live
            camera — and False with the first changed picture. A consumer that
            asks for a frame from after some moment may then take a repeat
            that arrived after it. Exceptions are logged and swallowed.

    Yields:
        MJPEG frame data with HTTP multipart boundaries
    """
    frame_interval = 1.0 / max(fps, 1)
    last_frame_time = 0.0

    def _publish(frame: bytes) -> bytes:
        """Hand the raw frame to ``on_frame``, then format it for the wire."""
        camera_metrics.record_frame(frame)
        if on_frame is not None:
            try:
                on_frame(frame)
            except Exception:
                logger.exception("on_frame callback raised")
        return format_mjpeg_frame(frame)

    if camera_type == "mjpeg":
        # Proxy MJPEG stream directly, with reconnect on timeout
        budget = _ReconnectBudget(_EXTERNAL_RECONNECT_MAX, _EXTERNAL_RECONNECT_STABLE_SECONDS)
        while True:
            camera_metrics.current.get().begin_attempt()
            first_frame_at: float | None = None
            last_frame_at: float | None = None
            async for frame in _stream_mjpeg(url):
                last_frame_at = time.monotonic()
                first_frame_at = first_frame_at or last_frame_at
                camera_metrics.record_frame(frame, output=False)
                current_time = asyncio.get_event_loop().time()
                if current_time - last_frame_time >= frame_interval:
                    last_frame_time = current_time
                    yield _publish(frame)
            metric = camera_metrics.current.get()
            budget.count_session(metric, first_frame_at, last_frame_at)
            if stop_event is not None and stop_event.is_set():
                break
            if not budget.allows_redial(metric, first_frame_at):
                break
            logger.warning(
                "External MJPEG stream ended, reconnecting (attempt %d/%d)...",
                budget.attempt,
                budget.max_retries,
            )
            if not await _wait_for_rtsp_retry(2.0, stop_event):
                break

    elif camera_type == "rtsp":
        # An external camera has three reconnects in a row.  A Bambu RTSPS
        # source can opt into its model profile so P2S gets its relaxed
        # probe settings and farm-safe reconnect backoff in the worker too.
        budget = (
            _ReconnectBudget(_EXTERNAL_RECONNECT_MAX, _EXTERNAL_RECONNECT_STABLE_SECONDS)
            if rtsp_profile is None
            else _ReconnectBudget(rtsp_profile.rtsp_reconnect_max, rtsp_profile.rtsp_reconnect_stable_seconds)
        )
        # One watch for the whole stream: what a redial shows is compared with
        # the picture the session before it froze on.  A camera without a
        # profile may legitimately repeat frames, so its limit adapts.
        watch = _FreezeWatch(adaptive=rtsp_profile is None)
        told_still = False
        try:
            while True:
                first_frame_at = last_frame_at = None
                watch.start_session()
                # Closed before the redial: a frozen session still holds the
                # camera's one connection.
                async with contextlib.aclosing(
                    _stream_rtsp(url, fps, on_process=on_process, profile=rtsp_profile)
                ) as session:
                    async for frame in session:
                        last_frame_at = now = time.monotonic()
                        first_frame_at = first_frame_at or now
                        if watch.observe(frame, now):
                            break
                        if on_still_scene is not None and watch.still_scene != told_still:
                            told_still = watch.still_scene
                            try:
                                on_still_scene(told_still)
                            except Exception:
                                logger.exception("on_still_scene callback raised")
                        yield _publish(frame)
                metric = camera_metrics.current.get()
                watch.count_session(metric)
                budget.count_session(metric, first_frame_at, last_frame_at, healthy_until=watch.healthy_until)
                if stop_event is not None and stop_event.is_set():
                    break
                unproven = bool(metric.end_reason)
                if not budget.allows_redial(metric, first_frame_at):
                    if watch.ended_session and not unproven:
                        metric.end_reason = "source_frozen"
                    break
                delay = 2.0 if rtsp_profile is None else _rtsp_reconnect_delay(budget.attempt, rtsp_profile)
                # A redial the watch asked for is reported by the watch, once it
                # knows what the new session shows.
                if not watch.ended_session:
                    logger.warning(
                        "External RTSP stream ended, reconnecting (attempt %d/%d, delay=%.3fs)...",
                        budget.attempt,
                        budget.max_retries,
                        delay,
                    )
                if not await _wait_for_rtsp_retry(delay, stop_event):
                    break
        finally:
            watch.close()

    elif camera_type == "usb":
        # Use ffmpeg to stream from USB camera; its CameraAttempt counts the attempt, as for RTSP.
        async for frame in _stream_usb(url, fps, on_process=on_process):
            yield _publish(frame)

    elif camera_type == "snapshot":
        # Poll snapshot URL at interval
        while True:
            try:
                camera_metrics.current.get().begin_attempt(reconnect=False)
                frame = await _capture_snapshot(url, timeout=10)
                if frame:
                    camera_metrics.current.get().consecutive_failures = 0
                    yield _publish(frame)
                else:
                    metric = camera_metrics.current.get()
                    metric.consecutive_failures = min(2**53 - 1, metric.consecutive_failures + 1)
                await asyncio.sleep(frame_interval)
            except asyncio.CancelledError:
                camera_metrics.current.get().end_reason = "client_disconnected"
                break
            except (aiohttp.ClientError, OSError) as e:
                logger.warning("Snapshot poll failed: %s", e)
                await asyncio.sleep(frame_interval)


def format_mjpeg_frame(frame: bytes) -> bytes:
    """Format frame for MJPEG HTTP response."""
    return (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        b"Content-Length: " + str(len(frame)).encode() + b"\r\n"
        b"\r\n" + frame + b"\r\n"
    )


# Kept as a compatibility alias for integrations that used the original helper
# before the worker runtime made multipart formatting a shared boundary.
_format_mjpeg_frame = format_mjpeg_frame


async def _stream_mjpeg(url: str) -> AsyncGenerator[bytes, None]:
    """Stream frames from MJPEG URL.

    Note: This function intentionally makes requests to user-configured URLs.
    External camera support requires connecting to user-specified camera endpoints.
    URL is sanitized and dangerous destinations are blocked.
    """
    # Sanitize URL - returns reconstructed URL from validated components
    safe_url = _sanitize_camera_url(url, ("http", "https"))
    if not safe_url:
        logger.error("Invalid MJPEG stream URL: %s...", redact_url_credentials(url)[:50])
        return

    try:
        timeout = aiohttp.ClientTimeout(total=None, sock_read=30)
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            _validated_camera_get(session, safe_url) as response,
        ):
            if response.status != 200:
                logger.error("MJPEG stream returned status %s", response.status)
                return

            buffer = b""
            jpeg_start = b"\xff\xd8"
            jpeg_end = b"\xff\xd9"

            async for chunk in response.content.iter_chunked(8192):
                buffer += chunk

                # Extract complete frames from buffer
                while True:
                    start_idx = buffer.find(jpeg_start)
                    if start_idx == -1:
                        buffer = buffer[-2:] if len(buffer) > 2 else buffer
                        break

                    if start_idx > 0:
                        buffer = buffer[start_idx:]

                    end_idx = buffer.find(jpeg_end, 2)
                    if end_idx == -1:
                        if len(buffer) > MAX_SNAPSHOT_BYTES:
                            logger.warning("MJPEG frame exceeded the camera frame limit")
                            return
                        break

                    if end_idx + 2 > MAX_SNAPSHOT_BYTES:
                        logger.warning("MJPEG frame exceeded the camera frame limit")
                        return

                    frame = buffer[: end_idx + 2]
                    buffer = buffer[end_idx + 2 :]
                    yield frame

    except asyncio.CancelledError:
        # Re-raised: swallowed, the reconnect loop saw an ordinary end of session,
        # waited and dialled the camera again for a producer already cancelled.
        logger.info("MJPEG stream cancelled")
        raise
    except (aiohttp.ClientError, OSError, ValueError) as e:
        logger.error("MJPEG stream error: %s", e)


# How long an RTSP session may be silent before it is ended; a known camera's first frame has less
# (``CameraProfile.rtsp_first_frame_timeout``).
_RTSP_READ_TIMEOUT = 30.0


async def _stream_rtsp(
    url: str,
    fps: int,
    *,
    on_process: Callable[[asyncio.subprocess.Process], None] | None = None,
    profile: CameraProfile | None = None,
) -> AsyncGenerator[bytes, None]:
    """Stream frames from RTSP URL via ffmpeg.

    For rtsps:// URLs, a local TLS proxy (Python OpenSSL) is used instead
    of relying on ffmpeg's GnuTLS backend, which has compatibility issues
    with some printer firmwares.
    """
    safe_url = _sanitize_camera_url(url, ("rtsp", "rtsps"))
    if not safe_url:
        logger.error("Invalid RTSP stream URL: %s...", redact_url_credentials(url)[:50])
        return

    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        logger.error("ffmpeg not found - required for RTSP streaming")
        return

    from backend.app.services.camera import rtsp_socket_timeout_flag

    try:
        async with CameraAttempt("external-rtsp") as attempt:
            # If the URL uses rtsps://, set up a TLS proxy so ffmpeg uses plain rtsp://
            effective_url = safe_url
            if safe_url.lower().startswith("rtsps://"):
                try:
                    from backend.app.services.camera import create_tls_proxy

                    parsed = urlparse(safe_url)
                    target_port = parsed.port or 322
                    proxy_port, attempt.proxy = await create_tls_proxy(parsed.hostname, target_port)
                    attempt.context = f"external-rtsp target={parsed.hostname}:{target_port} proxy_port={proxy_port}"
                    logger.debug("External camera attempt [%s]", attempt.context)
                    # Rewrite URL: rtsps://user:pass@host:port/path → rtsp://user:pass@127.0.0.1:proxy/path
                    userinfo, separator, _ = parsed.netloc.rpartition("@")
                    userinfo = f"{userinfo}@" if separator else ""
                    effective_url = f"rtsp://{userinfo}127.0.0.1:{proxy_port}{parsed.path}"
                    if parsed.query:
                        effective_url += f"?{parsed.query}"
                except Exception as e:
                    logger.warning(
                        "Failed to create TLS proxy for RTSP, falling back to direct: %s",
                        summarize_ffmpeg_stderr(str(e)),
                    )
                    effective_url = safe_url

            cmd = [
                ffmpeg,
                "-nostats",  # see routes/camera.py — no continuous writer on stderr
                "-rtsp_transport",
                "tcp",
                "-rtsp_flags",
                "prefer_tcp",
                "-protocol_whitelist",
                _RTSP_PROTOCOL_WHITELIST,
                # Socket I/O timeout name varies by ffmpeg version (#1504); see
                # `rtsp_socket_timeout_flag()` in services.camera.
                f"-{rtsp_socket_timeout_flag()}",
                "30000000",
                "-buffer_size",
                "1024000",
                "-max_delay",
                "500000",
                # Probe tuning only for a KNOWN camera: a Bambu RTSPS source
                # passes its model profile. A real external camera has no model
                # to tune against and runs on ffmpeg's defaults (a ceiling, not a
                # wait) — the 32-byte fast-start probe expired before a source
                # that sends SPS/PPS in-band had sent them, and the live view
                # stayed black while the test button, on defaults, passed
                # (upstream #3082).
                *(
                    (
                        "-probesize",
                        str(profile.probesize),
                        "-analyzeduration",
                        str(profile.analyzeduration),
                    )
                    if profile is not None
                    else ()
                ),
                "-fflags",
                "nobuffer",
                "-flags",
                "low_delay",
                *(profile.extra_ffmpeg_input_args if profile is not None else ()),
                "-i",
                effective_url,
                "-f",
                "mjpeg",
                "-q:v",
                "5",
                "-r",
                str(fps),
                "-an",
                "-",
            ]

            process = attempt.process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stderr_drain = attempt.stderr = FfmpegStderrDrain(process, name=f"ext-rtsp-{process.pid}").start()
            # Register BEFORE the startup probe below, not after: a process that
            # hangs on connect never reaches the probe, and that is precisely the
            # one worth being able to reap (#2675).
            if on_process is not None:
                on_process(process)

            # The drain also covers immediate startup failures.
            await asyncio.sleep(0.1)
            if process.returncode is not None:
                stderr = stderr_drain.text()
                logger.error(
                    "ffmpeg RTSP stream failed immediately: %s", summarize_ffmpeg_stderr(stderr) or NO_FFMPEG_OUTPUT
                )
                return

            buffer = b""
            jpeg_start = b"\xff\xd8"
            jpeg_end = b"\xff\xd9"
            # A session that hangs at its start is given up early instead of leaving the view blank.
            first_frame_timeout = _RTSP_READ_TIMEOUT if profile is None else profile.rtsp_first_frame_timeout
            delivered = False

            while True:
                try:
                    chunk = await asyncio.wait_for(
                        process.stdout.read(8192), timeout=_RTSP_READ_TIMEOUT if delivered else first_frame_timeout
                    )

                    if not chunk:
                        break

                    buffer += chunk

                    # Extract complete frames
                    while True:
                        start_idx = buffer.find(jpeg_start)
                        if start_idx == -1:
                            buffer = buffer[-2:] if len(buffer) > 2 else buffer
                            break

                        if start_idx > 0:
                            buffer = buffer[start_idx:]

                        end_idx = buffer.find(jpeg_end, 2)
                        if end_idx == -1:
                            if len(buffer) > MAX_SNAPSHOT_BYTES:
                                logger.warning("RTSP stream exceeded its frame byte limit")
                                return
                            break

                        if end_idx + 2 > MAX_SNAPSHOT_BYTES:
                            logger.warning("RTSP stream exceeded its frame byte limit")
                            return
                        frame = buffer[: end_idx + 2]
                        buffer = buffer[end_idx + 2 :]
                        delivered = True
                        yield frame

                except TimeoutError:
                    logger.warning("RTSP stream read timeout%s", "" if delivered else ", no first frame")
                    break

    except asyncio.CancelledError:
        logger.debug("RTSP stream cancelled")
        raise
    except (OSError, CameraCleanupError) as e:
        logger.error("RTSP stream error: %s", summarize_ffmpeg_stderr(str(e)))


# An external camera has no model profile: three reconnects in a row, given
# back by a session that held as long as the built-in cameras' stable window.
_EXTERNAL_RECONNECT_MAX = 3
_EXTERNAL_RECONNECT_STABLE_SECONDS = 30.0


class _ReconnectBudget:
    """Reconnects of one live stream, counted in a row (upstream 2315b8fb5).

    A session that delivered frames for the stable window gives the budget back,
    so a camera that drops now and then is redialled for as long as somebody
    watches; one that delivers and drops at once, or refuses, spends it.  A
    session without a frame is one more failure of a stream that has delivered
    before, and the end of one that never did: a first connect must not keep
    its viewers waiting through a whole budget.
    """

    def __init__(self, max_retries: int, stable_seconds: float) -> None:
        self.max_retries = max_retries
        self.stable_seconds = stable_seconds
        self.attempt = 0
        self.delivered = False

    def count_session(
        self,
        metric,
        first_frame_at: float | None,
        last_frame_at: float | None,
        *,
        healthy_until: float | None = None,
    ) -> None:
        """Record a finished session in the stream's telemetry and in the budget.

        The stable window is measured to the session's LAST FRAME, never to
        the moment it ended: a source that goes silent ends at its read
        timeout, and that silence is not health — a camera that sends one
        frame per connection would be forgiven every time.  ``healthy_until``
        is given for a session ended because its picture had stopped changing:
        the window is then measured to that moment, not to the end of the
        repeats that followed it.
        """
        if first_frame_at is None or last_frame_at is None:
            metric.consecutive_failures = min(2**53 - 1, metric.consecutive_failures + 1)
            return
        metric.consecutive_failures = 0
        self.delivered = True
        ended = last_frame_at if healthy_until is None else healthy_until
        if ended - first_frame_at >= self.stable_seconds:
            self.attempt = 0

    def allows_redial(self, metric, first_frame_at: float | None) -> bool:
        """Take one reconnect of the budget; False ends the stream with its reason."""
        frameless = first_frame_at is None
        # A session that already named its end (a cleanup that could not be
        # proven) is never followed by another process, whatever it delivered:
        # the one not proven dead still holds the camera's single connection.
        if metric.end_reason:
            return False
        if frameless and not self.delivered:
            metric.end_reason = "connect_failed"
            return False
        if self.attempt >= self.max_retries:
            metric.end_reason = metric.end_reason or ("connect_failed" if frameless else "retry_exhausted")
            return False
        self.attempt += 1
        return True


# How long an RTSP session may deliver byte-identical frames before it is ended
# and redialled, and the interval at which a picture that really does not change
# is checked again (upstream e0149ae4a / 4a1f602bf; their measurements on X1C
# and P2S).
_RTSP_FROZEN_SECONDS = 20.0
_RTSP_STILL_RECHECK_SECONDS = 300.0


class _FreezeWatch:
    """Notices an RTSP picture that has stopped changing, across the sessions of one stream.

    A session can stay up and keep delivering frames while no new picture
    arrives: the source's encoder runs on over a dead sensor, or the output rate
    repeats the last frame.  Nothing downstream can tell such a frame from a new
    one, so every consumer of the live frame took it for fresh.  A live camera
    rarely repeats a frame byte for byte (sensor noise), so identical frames for
    longer than the limit end the session and the stream's ordinary reconnect
    loop redials.

    What the redial shows decides the rest.  The same bytes again from a fresh
    connection: the camera is alive and its scene is still, and it is only
    checked again at the long interval until the picture changes.  A new
    picture: the source had stopped, or — for a camera without a profile, which
    may be slower than the output rate or hold a static scene in a smart codec —
    it is just slow to change, so the limit there is three times the longest gap
    it has shown between two pictures, never below the short limit and never
    above the long one.

    Frames are compared as bytes: equal length first, then a memory compare that
    stops at the first difference.  Nothing is decoded or hashed.
    """

    def __init__(self, *, adaptive: bool) -> None:
        self.adaptive = adaptive
        self.still_scene = False
        #: The session now running was ended by this watch.
        self.ended_session = False
        self._previous: bytes | None = None
        self._changed_at = 0.0
        self._picture_changed = False
        self._identical = 0
        self._longest_gap = 0.0
        self._frozen_on: bytes | None = None
        self._unchanged_for = 0.0
        # (identical frames, seconds, limit) of a freeze whose outcome is not known yet
        self._unreported: tuple[int, float, float] | None = None

    def limit(self) -> float:
        if self.still_scene:
            return _RTSP_STILL_RECHECK_SECONDS
        if not self.adaptive:
            return _RTSP_FROZEN_SECONDS
        return min(max(_RTSP_FROZEN_SECONDS, 3 * self._longest_gap), _RTSP_STILL_RECHECK_SECONDS)

    def start_session(self) -> None:
        self.ended_session = False
        self._previous = None
        self._picture_changed = False
        self._identical = 0

    def observe(self, frame: bytes, now: float) -> bool:
        """Take the session's next frame; True means end the session and redial."""
        previous = self._previous
        if previous is None:
            if self._frozen_on is not None:
                self.still_scene = frame == self._frozen_on
                if not self.still_scene:
                    self._frozen_on = None
                    if self.adaptive:
                        self._longest_gap = max(self._longest_gap, self._unchanged_for)
                self._report("the same picture" if self.still_scene else "a new picture")
            self._previous = frame
            self._changed_at = now
            return False
        if len(frame) == len(previous) and frame == previous:
            self._identical += 1
            self._unchanged_for = now - self._changed_at
            if self._unchanged_for <= self.limit():
                return False
            self.ended_session = True
            self._frozen_on = frame
            if not self.still_scene:
                self._unreported = (self._identical, self._unchanged_for, self.limit())
            return True
        if self.adaptive:
            self._longest_gap = max(self._longest_gap, now - self._changed_at)
        self._previous = frame
        self._changed_at = now
        self._picture_changed = True
        self._identical = 0
        self.still_scene = False
        self._frozen_on = None
        return False

    @property
    def healthy_until(self) -> float | None:
        """To when a session this watch ended counts for the reconnect budget's stable window.

        A confirmed still scene is a healthy camera for as long as it delivers;
        otherwise only the time the picture was seen changing counts, so a
        source that shows one picture per connection and then nothing new is
        not forgiven for the repeats it sent.
        """
        if not self.ended_session:
            return None
        if self.still_scene:
            return self._changed_at + self._unchanged_for
        return self._changed_at if self._picture_changed else float("-inf")

    def count_session(self, metric) -> None:
        if not self.ended_session:
            return
        if self.still_scene:
            metric.still_rechecks_total = min(2**53 - 1, metric.still_rechecks_total + 1)
        else:
            metric.frozen_restarts_total = min(2**53 - 1, metric.frozen_restarts_total + 1)

    def close(self) -> None:
        """The stream is over; a freeze whose redial never showed a picture is still reported."""
        self._report("no frame")

    def _report(self, shown: str) -> None:
        # One line per freeze, written when its outcome is known — never per
        # frame, and never per re-check of a scene already reported as still.
        if self._unreported is None:
            return
        identical, seconds, limit = self._unreported
        self._unreported = None
        if self.still_scene:
            logger.info(
                "Camera picture stopped changing: %d identical frames over %.0fs (limit %.0fs); the session was "
                "restarted and shows the same picture, so the scene is still and is checked again every %.0fs "
                "until it changes",
                identical,
                seconds,
                limit,
                _RTSP_STILL_RECHECK_SECONDS,
            )
            return
        logger.warning(
            "Camera picture stopped changing: %d identical frames over %.0fs (limit %.0fs); the session was "
            "restarted and delivered %s",
            identical,
            seconds,
            limit,
            shown,
        )


def _rtsp_reconnect_delay(reconnect_count: int, profile: CameraProfile) -> float:
    """Return the worker-safe equivalent of the built-in RTSP backoff."""

    if reconnect_count <= 1:
        return 0.0
    base_delay = profile.rtsp_reconnect_delay * (2 ** min(reconnect_count - 2, 10))
    capped_delay = min(base_delay, profile.rtsp_reconnect_cap)
    multiplier = 1 + profile.rtsp_reconnect_jitter * (2 * random.random() - 1)
    return min(capped_delay * multiplier, profile.rtsp_reconnect_cap)


async def _wait_for_rtsp_retry(delay: float, stop_event: asyncio.Event | None) -> bool:
    if stop_event is not None and stop_event.is_set():
        return False
    if delay <= 0:
        return True
    if stop_event is None:
        await asyncio.sleep(delay)
        return True
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
    except TimeoutError:
        return True
    return False


async def _stream_usb(
    device: str,
    fps: int,
    *,
    on_process: Callable[[asyncio.subprocess.Process], None] | None = None,
) -> AsyncGenerator[bytes, None]:
    """Stream frames from USB camera via ffmpeg."""
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        logger.error("ffmpeg not found - required for USB camera streaming")
        return

    safe_device_path = _safe_usb_device_path(device)
    if safe_device_path is None:
        logger.error("Invalid USB device path: %s", device)
        return

    device = str(safe_device_path)

    if not Path(device).exists():
        logger.error("USB device does not exist: %s", device)
        return

    # ffmpeg command to stream from USB camera (v4l2)
    cmd = [
        ffmpeg,
        "-nostats",  # see routes/camera.py — no continuous writer on stderr
        "-f",
        "v4l2",
        "-framerate",
        str(fps),
        "-i",
        device,
        "-f",
        "mjpeg",
        "-q:v",
        "5",
        "-r",
        str(fps),
        "-",
    ]

    # One attempt owns the process and both its pipes (upstream #2580): the exit is waited for with a bound,
    # after the kill too, and stdout is drained meanwhile so a full pipe cannot hold ffmpeg in its last write.
    # The hand-written teardown this replaces awaited ``process.wait()`` after the kill with no bound at all.
    try:
        async with CameraAttempt(f"external-usb device={device}") as attempt:
            logger.info("Starting USB camera stream from %s at %s fps", device, fps)
            process = attempt.process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            # Register BEFORE the startup probe below. A previous leak still holding
            # the device makes this ffmpeg block in open()/ioctl rather than exit
            # with "busy", so it never reaches the probe — and an unreapable process
            # fighting over /dev/videoN is exactly the symptom (#2675).
            if on_process is not None:
                on_process(process)

            # Give ffmpeg a moment to start and check for immediate failures
            await asyncio.sleep(0.5)
            if process.returncode is not None:
                stderr = await process.stderr.read()
                logger.error(
                    "ffmpeg USB stream failed immediately: %s", summarize_ffmpeg_stderr(stderr) or NO_FFMPEG_OUTPUT
                )
                return

            # Same as the RTSP path above — see services/ffmpeg_stderr.
            attempt.stderr = FfmpegStderrDrain(process, name=f"ext-usb-{process.pid}").start()

            buffer = b""
            jpeg_start = b"\xff\xd8"
            jpeg_end = b"\xff\xd9"

            while True:
                try:
                    chunk = await asyncio.wait_for(process.stdout.read(8192), timeout=30.0)

                    if not chunk:
                        break

                    buffer += chunk

                    # Extract complete frames
                    while True:
                        start_idx = buffer.find(jpeg_start)
                        if start_idx == -1:
                            buffer = buffer[-2:] if len(buffer) > 2 else buffer
                            break

                        if start_idx > 0:
                            buffer = buffer[start_idx:]

                        end_idx = buffer.find(jpeg_end, 2)
                        if end_idx == -1:
                            break

                        frame = buffer[: end_idx + 2]
                        buffer = buffer[end_idx + 2 :]
                        yield frame

                except TimeoutError:
                    logger.warning("USB stream read timeout")
                    break

    except asyncio.CancelledError:
        # Re-raised, as the MJPEG and RTSP readers do: swallowed, a cancelled producer read as an ordinary
        # end of stream.
        logger.info("USB stream cancelled")
        raise
    except (OSError, CameraCleanupError) as e:
        logger.error("USB stream error: %s", summarize_ffmpeg_stderr(str(e)))
