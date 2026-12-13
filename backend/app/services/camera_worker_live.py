"""Worker-side ownership for one live producer and bounded frame fan-out."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from backend.app.services.camera_worker_protocol import CameraWorkerProtocolError

MAX_LIVE_SUBSCRIBERS = 64
# A relay carries a single latest JPEG by reference per producer/subscriber.
# 64 live sessions * 2 MiB bounds either worker or API process at 128 MiB.
MAX_LIVE_FRAME_BYTES = 2 * 1024 * 1024
# ``bytes`` queues use a zero-length value solely as the terminal marker.  A
# valid JPEG is always non-empty and is validated again at the media boundary.
LIVE_STREAM_ENDED = b""
logger = logging.getLogger(__name__)


class LiveAdmissionRejected(RuntimeError):
    """An expected refusal to acquire a live lease, without changing its owner."""

    def __init__(self, reason: Literal["busy", "subscriber_limit", "producer_limit"]) -> None:
        messages = {
            "busy": "camera worker raw lease is active",
            "subscriber_limit": "camera worker live subscriber limit reached",
            "producer_limit": "camera worker live producer limit reached",
        }
        super().__init__(messages[reason])
        self.reason = reason


@dataclass(frozen=True)
class LiveLease:
    identity: str
    lease_id: str


@dataclass(frozen=True)
class RawCameraLease:
    identity: str
    lease_id: str


# A camera bridge's accepted codes travel as ``[code, user id or null]`` pairs inside one
# control frame (64 KiB): 2000 of them stay well under it.
MAX_CAMERA_CODES = 2000
_MAX_CODE_LENGTH = 32  # the chamber image sign-in's code field
_MAX_PATH_LENGTH = 4096


def _valid_code(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= _MAX_CODE_LENGTH
        or any(not 0x21 <= ord(c) <= 0x7E for c in value)
    ):
        raise ValueError("camera code is invalid")
    return value


def _accepted_codes(value: object) -> tuple[tuple[str, int | None], ...]:
    if not isinstance(value, list) or len(value) > MAX_CAMERA_CODES:
        raise ValueError("camera codes are invalid")
    codes = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("camera code entry is invalid")
        code, user_id = item
        if user_id is not None and (not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1):
            raise ValueError("camera code owner is invalid")
        codes.append((_valid_code(code), user_id))
    return tuple(codes)


@dataclass(frozen=True, kw_only=True)
class CameraBridgeSpec:
    """What a Virtual Printer's camera bridge needs besides its listener (N37).

    ``codes`` are the codes the slicer may sign in with, each with its person (None for the
    virtual printer's and the printer's own); ``printer_code`` is what the printer is signed in
    with. Neither is ever in a repr or a log.
    """

    protocol: str
    cert_path: str
    key_path: str
    printer_code: str = field(repr=False)
    codes: tuple[tuple[str, int | None], ...] = field(repr=False)

    @classmethod
    def from_payload(cls, payload: object) -> CameraBridgeSpec:
        if not isinstance(payload, dict) or set(payload) != {
            "protocol",
            "cert_path",
            "key_path",
            "printer_code",
            "codes",
        }:
            raise CameraWorkerProtocolError("camera bridge has an invalid schema")
        try:
            return cls(
                protocol=payload["protocol"],
                cert_path=payload["cert_path"],
                key_path=payload["key_path"],
                printer_code=_valid_code(payload["printer_code"]),
                codes=_accepted_codes(payload["codes"]),
            )
        except (TypeError, ValueError) as exc:
            raise CameraWorkerProtocolError("camera bridge is invalid") from exc

    def __post_init__(self) -> None:
        if self.protocol not in ("rtsp", "chamber"):
            raise ValueError("camera bridge protocol is invalid")
        for value in (self.cert_path, self.key_path):
            if not isinstance(value, str) or not 0 < len(value) <= _MAX_PATH_LENGTH or "\x00" in value:
                raise ValueError("camera bridge path is invalid")


@dataclass(frozen=True, kw_only=True)
class CameraCodesUpdate:
    """New accepted codes for a running camera bridge, sent every 30 seconds while its lease lives (N37)."""

    lease_id: str
    printer_code: str = field(repr=False)
    codes: tuple[tuple[str, int | None], ...] = field(repr=False)

    @classmethod
    def from_payload(cls, payload: dict) -> CameraCodesUpdate:
        if set(payload) != {"lease_id", "printer_code", "codes"}:
            raise CameraWorkerProtocolError("camera codes have an invalid schema")
        try:
            uuid.UUID(payload["lease_id"])
            return cls(
                lease_id=payload["lease_id"],
                printer_code=_valid_code(payload["printer_code"]),
                codes=_accepted_codes(payload["codes"]),
            )
        except (TypeError, ValueError, AttributeError) as exc:
            raise CameraWorkerProtocolError("camera codes are invalid") from exc


@dataclass(frozen=True, kw_only=True)
class RawProxyCommand:
    """Validated worker lease for a Virtual Printer camera endpoint.

    Without ``bridge`` the listener passes bytes through (proxy mode: the printer checks the
    slicer's code itself); with it, the listener is a camera bridge that signs the slicer in
    with the printer's code (``virtual_printer.camera_bridge``).
    """

    identity: str
    bind_address: str
    listen_port: int
    target_host: str = field(repr=False)
    target_port: int
    bridge: CameraBridgeSpec | None = None

    @classmethod
    def from_payload(cls, payload: dict) -> RawProxyCommand:
        base = {"identity", "bind_address", "listen_port", "target_host", "target_port"}
        if set(payload) not in (base, base | {"bridge"}):
            raise CameraWorkerProtocolError("raw proxy has an invalid schema")
        bridge = CameraBridgeSpec.from_payload(payload["bridge"]) if "bridge" in payload else None
        try:
            return cls(**{key: payload[key] for key in base}, bridge=bridge)
        except (TypeError, ValueError) as exc:
            raise CameraWorkerProtocolError("raw proxy is invalid") from exc

    def __post_init__(self) -> None:
        try:
            uuid.UUID(self.identity)
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError("raw proxy identity is invalid") from exc
        for value, label in ((self.bind_address, "bind address"), (self.target_host, "target host")):
            if not isinstance(value, str) or not 0 < len(value) <= 255 or any(c in value for c in "\r\n"):
                raise ValueError(f"raw proxy {label} is invalid")
        for value in (self.listen_port, self.target_port):
            if not isinstance(value, int) or not 1 <= value <= 65535:
                raise ValueError("raw proxy port is invalid")


@dataclass(frozen=True, kw_only=True)
class LiveBuiltinSubscription:
    """Validated worker command for a physical Bambu live-camera source."""

    identity: str
    media_session_id: str
    ip_address: str = field(repr=False)
    access_code: str = field(repr=False)
    model: str | None
    fps: int

    @classmethod
    def from_payload(cls, payload: dict) -> LiveBuiltinSubscription:
        expected = {"identity", "media_session_id", "ip_address", "access_code", "model", "fps"}
        if set(payload) != expected:
            raise CameraWorkerProtocolError("built-in live subscription has an invalid schema")
        try:
            return cls(**payload)
        except (TypeError, ValueError) as exc:
            raise CameraWorkerProtocolError("built-in live subscription is invalid") from exc

    def __post_init__(self) -> None:
        for value in (self.identity, self.media_session_id):
            try:
                uuid.UUID(value)
            except (ValueError, AttributeError, TypeError) as exc:
                raise ValueError("built-in live subscription identity is invalid") from exc
        if not isinstance(self.ip_address, str) or not 0 < len(self.ip_address) <= 255:
            raise ValueError("built-in live subscription address is invalid")
        if not isinstance(self.access_code, str) or len(self.access_code) > 128:
            raise ValueError("built-in live subscription access code is invalid")
        if self.model is not None and (not isinstance(self.model, str) or len(self.model) > 128):
            raise ValueError("built-in live subscription model is invalid")
        if not isinstance(self.fps, int) or not 1 <= self.fps <= 30:
            raise ValueError("built-in live subscription FPS is invalid")


@dataclass(frozen=True, kw_only=True)
class LiveExternalSubscription:
    """Validated worker command for one external physical producer identity."""

    identity: str
    media_session_id: str
    url: str = field(repr=False)
    camera_type: str
    fps: int

    @classmethod
    def from_payload(cls, payload: dict) -> LiveExternalSubscription:
        if set(payload) != {"identity", "media_session_id", "url", "camera_type", "fps"}:
            raise CameraWorkerProtocolError("live subscription has an invalid schema")
        try:
            return cls(**payload)
        except (TypeError, ValueError) as exc:
            raise CameraWorkerProtocolError("live subscription is invalid") from exc

    def __post_init__(self) -> None:
        for value in (self.identity, self.media_session_id):
            try:
                uuid.UUID(value)
            except (ValueError, AttributeError, TypeError) as exc:
                raise ValueError("live subscription identity is invalid") from exc
        if not isinstance(self.url, str) or not 0 < len(self.url) <= 4096:
            raise ValueError("live subscription URL is invalid")
        if self.camera_type not in {"mjpeg", "rtsp", "snapshot", "usb"}:
            raise ValueError("live subscription camera type is invalid")
        if not isinstance(self.fps, int) or not 1 <= self.fps <= 30:
            raise ValueError("live subscription FPS is invalid")


class LiveProducerRegistry:
    """One producer per physical identity; each subscriber keeps only its latest frame."""

    def __init__(self) -> None:
        self._producers: dict[str, asyncio.Task[None]] = {}
        self._subscribers: dict[str, dict[str, asyncio.Queue[bytes]]] = {}
        self._latest: dict[str, bytes] = {}
        # Producers whose source the freeze watch has judged a still scene (a redial showed the
        # same picture). Stamped on every frame relayed to the main process; gone with the producer.
        self._still: set[str] = set()
        self._raw_leases: dict[str, RawCameraLease] = {}
        self._probe_leases: set[str] = set()
        self._lock = asyncio.Lock()

    async def subscribe(
        self, identity: str, start: Callable[[], Awaitable[None]]
    ) -> tuple[LiveLease, asyncio.Queue[bytes]]:
        async with self._lock:
            if identity in self._raw_leases or identity in self._probe_leases:
                raise LiveAdmissionRejected("busy")
            subscribers = self._subscribers.get(identity, {})
            if len(subscribers) >= MAX_LIVE_SUBSCRIBERS:
                raise LiveAdmissionRejected("subscriber_limit")
            if identity not in self._producers:
                if len(self._producers) >= MAX_LIVE_SUBSCRIBERS:
                    raise LiveAdmissionRejected("producer_limit")
                task = asyncio.create_task(start(), name=f"camera-worker-live-{uuid.uuid4().hex[:12]}")
                self._producers[identity] = task
                task.add_done_callback(lambda completed, key=identity: self._producer_finished(key, completed))
            self._subscribers[identity] = subscribers
            lease = LiveLease(identity, str(uuid.uuid4()))
            queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1)
            subscribers[lease.lease_id] = queue
            if frame := self._latest.get(identity):
                queue.put_nowait(frame)
            return lease, queue

    async def acquire_raw(self, identity: str) -> RawCameraLease:
        """Reserve an identity for transparent VP TCP, never JPEG relay."""

        async with self._lock:
            if (
                identity in self._raw_leases
                or identity in self._probe_leases
                or self._subscribers.get(identity)
                or identity in self._producers
            ):
                raise RuntimeError("camera worker identity is busy")
            lease = RawCameraLease(identity, str(uuid.uuid4()))
            self._raw_leases[identity] = lease
            return lease

    async def is_busy(self, identity: str) -> bool:
        async with self._lock:
            return identity in self._raw_leases or identity in self._producers or identity in self._probe_leases

    async def acquire_probe(self, identity: str) -> bool:
        """Reserve a brief active diagnosis; never race live/raw leases."""
        async with self._lock:
            if (
                identity in self._probe_leases
                or identity in self._raw_leases
                or identity in self._producers
                or self._subscribers.get(identity)
            ):
                return False
            self._probe_leases.add(identity)
            return True

    async def release_probe(self, identity: str) -> None:
        async with self._lock:
            self._probe_leases.discard(identity)

    async def release_raw(self, lease: RawCameraLease) -> None:
        async with self._lock:
            if self._raw_leases.get(lease.identity) == lease:
                self._raw_leases.pop(lease.identity, None)

    async def unsubscribe(self, lease: LiveLease) -> None:
        producer: asyncio.Task[None] | None = None
        async with self._lock:
            subscribers = self._subscribers.get(lease.identity)
            if not subscribers or subscribers.pop(lease.lease_id, None) is None:
                return
            if subscribers:
                return
            self._subscribers.pop(lease.identity, None)
            self._latest.pop(lease.identity, None)
            self._still.discard(lease.identity)
            producer = self._producers.pop(lease.identity, None)
            if producer is not None:
                producer.cancel()

        # A cancelled producer may own an ffmpeg process/socket in its
        # ``finally``.  Wait for that cleanup outside the registry lock so a
        # new, unrelated lease is never blocked behind it.
        if producer is not None:
            (result,) = await asyncio.gather(producer, return_exceptions=True)
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                raise RuntimeError("camera producer cleanup failed") from result

    def mark_still(self, identity: str, still: bool) -> None:
        """The producer's verdict on its own source: a still scene (True) or not known to be one."""
        if still:
            self._still.add(identity)
        else:
            self._still.discard(identity)

    def is_still(self, identity: str) -> bool:
        return identity in self._still

    def publish(self, identity: str, frame: bytes) -> None:
        if not 0 < len(frame) <= MAX_LIVE_FRAME_BYTES:
            logger.warning(
                "Dropping worker live frame: %d bytes exceeds %d-byte limit",
                len(frame),
                MAX_LIVE_FRAME_BYTES,
            )
            return
        self._latest[identity] = frame
        for queue in self._subscribers.get(identity, {}).values():
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(frame)

    def _producer_finished(self, identity: str, task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.error(
                    "Camera worker live producer failed: identity=%s",
                    identity,
                    exc_info=(type(error), error, error.__traceback__),
                )
            else:
                logger.info("Camera worker live producer ended: identity=%s", identity)
        if self._producers.get(identity) is task:
            self._producers.pop(identity, None)
            self._still.discard(identity)
            for queue in self._subscribers.get(identity, {}).values():
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait(LIVE_STREAM_ENDED)
