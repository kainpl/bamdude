"""One lifespan-owned loopback broker shared by disposable worker services."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from backend.app.services.preview_artifacts import disk
from backend.app.services.preview_protocol import CONTROL_SECONDS, STARTUP_SECONDS
from backend.app.services.worker_containment import WorkerContainment, WorkerContainmentError

logger = logging.getLogger(__name__)

#: How long the lost-broker line waits for nats-server's exit status: the control socket can close a few
#: milliseconds before the process has ended. Past it the line says the process is still running.
_EXIT_WAIT_SECONDS = 1.0


def _exit_status(server, seconds: float) -> int | None:
    """nats-server's exit status, waiting at most ``seconds`` for it (in a thread: it sleeps)."""
    deadline = time.monotonic() + seconds
    while True:
        status = server.returncode
        if status is not None or time.monotonic() >= deadline:
            return status
        time.sleep(0.02)


class LocalWorkerBroker:
    def __init__(self, root: Path):
        # Keep the original lease domain and store location. Moving it would
        # permit two owners to write the same JetStream store after upgrade.
        self.root = root
        self.token = secrets.token_urlsafe(32)
        self.server = None
        self.nc = None
        # Set before our own close of the control connection, so its close callback tells a stop from a loss.
        self.stopping = False
        # Ties nats-server to this process's lifetime (a kill-on-close Job Object on
        # Windows). A hard stop runs no shutdown code; an untied child outlives it,
        # keeps the broker's lifetime lease, and every later start refuses to recover.
        self.containment: WorkerContainment | None = None

    @property
    def url(self) -> str:
        return self.server.url

    async def start(self) -> None:
        import nats
        from embedded_nats import NatsServer

        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.server = NatsServer(
            self.root / "broker",
            auth_token=self.token,
            max_file_store="3072MB",
            max_memory_store="64MB",
            max_payload=1024**2,
            startup_timeout=15,
            shutdown_timeout=2,
            recover_stale=True,
        )
        try:
            async with asyncio.timeout(STARTUP_SECONDS):
                await disk(self.server.start)
                self._contain()
                self.nc = await nats.connect(
                    self.server.url,
                    token=self.token,
                    allow_reconnect=False,
                    connect_timeout=CONTROL_SECONDS,
                    closed_cb=self._closed,
                )
        except BaseException:
            try:
                await self.stop()
            except Exception:
                logger.warning("Local worker broker cleanup needs manual verification")
            raise
        if self.server.recovered_generation:
            logger.warning("Local worker broker recovered abandoned generation=%s", self.server.recovered_generation)

    def _contain(self) -> None:
        try:
            self.containment = WorkerContainment.attach(self.server.pid)
        except WorkerContainmentError as exc:
            # The broker still serves; only a hard stop could now orphan it.
            logger.warning("Local worker broker is not tied to BamDude's lifetime: %s", exc)

    async def _closed(self) -> None:
        """The control connection closed. Unless we closed it, the broker is gone: one line says which process and
        how it ended, waiting a bounded moment off the loop for the exit status. Never raises; never logs the token."""
        if self.stopping:
            return
        server = self.server  # captured before the wait: a stop running meanwhile clears the field
        if server is None:
            return
        try:
            pid = server.pid
        except Exception:
            pid = None
        try:
            status = await asyncio.to_thread(_exit_status, server, _EXIT_WAIT_SECONDS)
        except Exception:
            ended = "has an exit status that could not be read"
        else:
            if status is not None:
                ended = f"exited with code {status}"
            elif self.stopping:
                # Our stop took the process during the wait, and the manager no longer holds it: unknown, not alive.
                ended = "has an exit status that was not read before BamDude stopped it"
            else:
                ended = "is still running"
        listener = _loss_listener
        supervised = False
        if listener is not None and not self.stopping:
            try:
                supervised = bool(listener(server))
            except Exception:
                logger.exception("Local worker broker loss could not be handed to the worker group")
        if not supervised:
            then = "the worker services that lost their connection to it stay unavailable until BamDude restarts"
        elif status is not None:
            then = "BamDude stops the worker services and restarts them with a new broker"
        else:
            then = "BamDude restarts the worker services once it has exited"
        logger.warning(
            "Local worker broker lost: nats-server pid=%s %s; %s; nats-server log: %s",
            pid,
            ended,
            then,
            server.log_path,
        )

    async def stop(self) -> None:
        self.stopping = True
        if self.nc:
            await self.nc.close()
            self.nc = None
        if self.server:
            from embedded_nats import RecoveryRequired

            try:
                await disk(self.server.stop)
            except RecoveryRequired as exc:
                if exc.reason != "child_exited":
                    raise
                # The broker died before this stop. The package has released its lease and store lock already,
                # and the next start recovers the store; the rest of BamDude's shutdown must still run.
                logger.warning("Local worker broker had already exited at stop; the next start recovers its store")
            finally:
                self.server = None
                if self.containment is not None:
                    self.containment.close()
                    self.containment = None


_owner: LocalWorkerBroker | None = None
#: Told of a loss (``listener(server) -> supervised``) by the broker's close callback: the worker group's
#: supervision, set once a broker it started is up. Never called for our own stop.
_loss_listener: Callable[[object], bool] | None = None
#: Why the last start published no owner (``startup_failed`` / ``recovery_required``); ``None`` before the first
#: start and after one that succeeded.
_start_failure: str | None = None


def set_loss_listener(listener: Callable[[object], bool] | None) -> None:
    global _loss_listener
    _loss_listener = listener


def get_local_worker_broker() -> LocalWorkerBroker | None:
    return _owner


def get_local_worker_broker_health() -> dict:
    """The broker's row on the Information page: a snapshot of what this module holds, no disk, process or network.
    The control connection reads closed from the moment the broker is lost (nats-py marks it first)."""
    owner = _owner
    if owner is not None:
        if owner.nc is not None and owner.nc.is_connected:
            return {"state": "ready", "reason": None}
        return {"state": "unavailable", "reason": "disconnected"}
    return {"state": "unavailable", "reason": _start_failure or "not_started"}


async def start_local_worker_broker(base: Path) -> LocalWorkerBroker:
    global _owner, _start_failure
    if _owner is not None:
        raise RuntimeError("local worker broker already started")
    owner = LocalWorkerBroker(base / ".cache" / "preview-service")
    try:
        await owner.start()
    except Exception as exc:
        from embedded_nats import RecoveryRequired

        _start_failure = "recovery_required" if isinstance(exc, RecoveryRequired) else "startup_failed"
        raise
    _start_failure = None
    _owner = owner
    return owner


async def stop_local_worker_broker() -> bool:
    """Stop the broker; True when its stop did not fail (an exit before the stop is caught inside and is proven)."""
    global _owner
    owner, _owner = _owner, None
    if owner is None:
        return True
    try:
        await owner.stop()
    except Exception:
        logger.warning("Local worker broker stop failed; its end is not proven", exc_info=True)
        return False
    return True
