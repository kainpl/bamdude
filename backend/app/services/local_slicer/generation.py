"""One running slicing service: a process tree, its folder, and the client that alone knows its token.

A service is never changed: another version of the slicer, or another start, is another generation.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import shutil
import ssl
import time
from pathlib import Path

import httpx

from backend.app.services.local_slicer.bundle import Bundle
from backend.app.services.local_slicer.discovery import Installed
from backend.app.services.local_slicer.private_folder import private_folder
from backend.app.services.preview_process import PreviewProcess
from backend.app.services.slicer_api import INSTALLED_MODEL_LIMIT_MB, sidecar_facts, sidecar_version_of
from backend.app.services.slicer_routing import SlicerKind

logger = logging.getLogger(__name__)

HOST_MODULE = "backend.app.local_slicer_host"
READY_SECONDS = 30.0
#: How long a service that is not the current one stays after its last request: a slice is several requests.
GRACE_SECONDS = 120.0
_FLAVOR: dict[SlicerKind, str] = {"bambu_studio": "bambu", "orcaslicer": "orca"}


class StartFailed(Exception):
    pass


class LocalClient(httpx.AsyncClient):
    """Counts its requests, so that a service is stopped after its last one."""

    def __init__(self, token: str) -> None:
        # trust_env: a proxy set on the computer must see neither the requests nor the token.
        # verify: plain http on this computer; reading the certificate store for it held the event loop for half a second.
        no_certificates = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        super().__init__(headers={"X-Sidecar-Token": token}, trust_env=False, verify=no_certificates, timeout=30.0)
        self.active = 0
        self.last_used = time.monotonic()

    async def send(self, request: httpx.Request, **options) -> httpx.Response:
        if self.is_closed:
            raise httpx.ConnectError("the slicing service was stopped", request=request)
        self.active += 1
        try:
            return await super().send(request, **options)
        finally:
            self.active -= 1
            self.last_used = time.monotonic()


def clear_leftovers(root: Path) -> None:
    """Remove the folders of services that ended with an earlier BamDude: models being sliced lay in them."""
    if not os.path.lexists(root):
        return
    with contextlib.suppress(OSError):
        for entry in (private_folder(root) / "run").iterdir():
            shutil.rmtree(entry, ignore_errors=True)


class Generation:
    def __init__(
        self, root: Path, kind: SlicerKind, installed: Installed, *, node: Path, bundle: Bundle, presets: Path | None
    ) -> None:
        self.kind = kind
        self.installed = installed
        self.base_url: str | None = None
        self.bundle = bundle
        self.node_version: str | None = None
        # Short: the slicer's own temporary paths are limited to 260 characters on Windows.
        self._folder = root / "run" / secrets.token_hex(4)
        self._ready_file = self._folder / "ready.json"
        token = secrets.token_urlsafe(32)
        self.client = LocalClient(token)
        temporary = str(self._folder / "tmp")
        self._bootstrap = {
            "node": str(node),
            "script": str(bundle.path),
            "cwd": str(self._folder),
            "env": {
                "NODE_ENV": "production",
                "SIDECAR_TOKEN": token,
                "READY_FILE": str(self._ready_file),
                "DATA_PATH": str(self._folder / "data"),
                "MAX_MODEL_UPLOAD_MB": str(INSTALLED_MODEL_LIMIT_MB),
                "TEMP": temporary,
                "TMP": temporary,
                "TMPDIR": temporary,
                "ORCASLICER_PATH": str(installed.path),
                "SLICER_FLAVOR": _FLAVOR[kind],
                "SLICER_VERSION": installed.version,
                "BUNDLED_PROFILES_PATH": str((presets or installed.path.parent / "resources" / "profiles") / "BBL"),
            },
        }
        self._process: PreviewProcess | None = None
        self._stopping: asyncio.Task | None = None

    @property
    def alive(self) -> bool:
        return self._process is not None and self._stopping is None and self._process.process.poll() is None

    @property
    def tail(self) -> str:
        """The service's last words, for the log."""
        return bytes(self._process.tail).decode("utf-8", "replace").strip() if self._process else ""

    @property
    def idle(self) -> bool:
        return self.client.active == 0 and time.monotonic() - self.client.last_used >= GRACE_SECONDS

    def _spawn(self) -> None:
        for name in ("tmp", "data"):
            (self._folder / name).mkdir(parents=True, exist_ok=True)
        self._process = PreviewProcess(HOST_MODULE, self._bootstrap, self._folder / "cache")

    async def start(self) -> None:
        """Start the service and wait until it answers for this slicer; whatever fails, nothing of it stays."""
        spawning = asyncio.ensure_future(asyncio.to_thread(self._spawn))
        try:
            await asyncio.shield(spawning)
            async with asyncio.timeout(READY_SECONDS):
                await self._answer()
        except BaseException as exc:
            with contextlib.suppress(Exception):
                await spawning  # a thread cannot be cancelled: it may be starting the process right now
            await self.stop()
            if isinstance(exc, TimeoutError):
                raise StartFailed(f"it did not answer within {READY_SECONDS:.0f} s") from exc
            if isinstance(exc, (StartFailed, asyncio.CancelledError)) or not isinstance(exc, Exception):
                raise
            raise StartFailed(f"{type(exc).__name__}: {exc}") from exc

    async def _answer(self) -> None:
        while not self._ready_file.exists():
            if not self.alive:
                raise StartFailed(f"it ended with code {self.exit_code}")
            await asyncio.sleep(0.05)
        port = json.loads(self._ready_file.read_text(encoding="utf-8"))["port"]
        self.base_url = f"http://127.0.0.1:{int(port)}"
        response = await self.client.get(f"{self.base_url}/health")
        health = response.json()
        if response.status_code != 200 or sidecar_version_of(health) != self.bundle.sidecar_version:
            said = health.get("checks", {}).get("orcaslicer", {}).get("error")
            raise StartFailed(f"its health check answered {response.status_code}: {said or 'another service'}")
        self.node_version = sidecar_facts(health)["sidecar_node_version"]

    @property
    def exit_code(self) -> int | None:
        return self._process.process.poll() if self._process else None

    async def stop(self) -> None:
        """End the whole tree, the slicer included, and remove the folder. Safe to call again and to cancel."""
        if self._stopping is None:
            self._stopping = asyncio.ensure_future(self._stop())
        await asyncio.shield(self._stopping)

    async def _stop(self) -> None:
        if self._process is not None:
            try:
                await asyncio.to_thread(self._process.stop)
            except Exception as exc:
                logger.error(
                    "%s: the end of its slicing service (process %s) could not be proven: %s",
                    self.kind,
                    self._process.process.pid,
                    exc,
                )
        await self.client.aclose()
        await asyncio.to_thread(shutil.rmtree, self._folder, True)
