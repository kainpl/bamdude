"""Lifespan-owned library file worker on the existing local NATS broker."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path

from backend.app.services.analysis_transport import AnalysisArtifact, get
from backend.app.services.library_file_preparation import PreparedLibraryFile
from backend.app.services.local_worker_broker import get_local_worker_broker
from backend.app.services.preview_artifacts import disk, owned
from backend.app.services.preview_process import PreviewProcess
from backend.app.services.preview_protocol import decode, encode
from backend.app.services.worker_staging import cleanup_owned

logger = logging.getLogger(__name__)
_REQUEST_SECONDS = 180
BUCKET_BYTES = 256 * 1024 * 1024


class UploadWritesClosed(RuntimeError):
    pass


#: What a refused library write says: a data restore closes them from its start until the process restarts
#: (only lifespan start reopens them).
UPLOADS_CLOSED = "Library uploads are unavailable from the start of a data restore until BamDude restarts"


class UploadWriteOwner:
    """Own raw upload writes until the actual syscall ends; restore closes admission before draining."""

    def __init__(self):
        self.closed = False
        self.tasks: set[asyncio.Task] = set()

    def reopen(self):
        if self.tasks:
            raise RuntimeError("library upload writes are still running")
        self.closed = False

    def _finished(self, task):
        self.tasks.discard(task)
        if not task.cancelled():
            task.exception()

    async def run(self, function, *args):
        if self.closed:
            raise UploadWritesClosed
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        self.tasks.add(task)  # No await between admission and registration.
        task.add_done_callback(self._finished)
        return await owned(task)

    async def quiesce(self, seconds=30.0) -> bool:
        self.closed = True
        if not self.tasks:
            return True
        _, remaining = await asyncio.wait(set(self.tasks), timeout=seconds)
        return not remaining  # A timeout neither cancels writers nor reopens admission.


upload_writes = UploadWriteOwner()

#: The one sentence of the refusal below (``str(exc)``); the API answers it as 503 ``library_file_service_unavailable``.
UNAVAILABLE = "library file service unavailable"


class LibraryFileServiceUnavailable(RuntimeError):
    """The library file service cannot take work now: not started, stopped, failed to start, its worker is being
    restarted, or its broker is gone. The app answers it 503 ``library_file_service_unavailable`` (``main.py``).

    A request the monitor interrupts because the worker died or outgrew its memory budget while the broker still
    serves is NOT this refusal: that is a plain ``RuntimeError``, the file's own failure, and "try again in a
    minute" would be false for it."""


class LibraryFileRuntime:
    def __init__(self, base: Path, broker):
        self.base = base
        self.broker = broker
        self.generation = uuid.uuid4().hex
        self.epoch = uuid.uuid4().hex
        self.bucket = f"bamdude_library_{self.generation}"
        self.root = base / ".cache" / "library-file-service"
        self.slot = asyncio.Lock()
        self.active_task = self.interrupted_task = None
        self.worker = self.nc = self.store = self.monitor = None
        self.ready = self.closed = self.uncertain = False
        self.reason = "not_started"

    def health(self):
        return {"state": "ready" if self.ready and not self.closed else "unavailable", "reason": self.reason}

    async def start(self):
        import nats
        from nats.js.api import ObjectStoreConfig

        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.nc = await nats.connect(
                self.broker.url,
                token=self.broker.token,
                allow_reconnect=False,
                connect_timeout=5,
                closed_cb=self.disconnected,
            )
            js = self.nc.jetstream(timeout=5)
            # The broker's store outlives the process and each bucket reserves
            # max_bytes against max_file_store, so a previous generation's
            # bucket must go before this one is created.
            for stream in await js.streams_info():
                if stream.config.name.startswith("OBJ_bamdude_library_"):
                    await js.delete_stream(stream.config.name)
            self.store = await js.create_object_store(
                bucket=self.bucket,
                config=ObjectStoreConfig(bucket=self.bucket, max_bytes=BUCKET_BYTES, ttl=900, storage="file"),
            )
            await self.launch()
            self.monitor = asyncio.create_task(self.watch(), name="library-file-service-monitor")
        except Exception:
            # Closed BEFORE the connection is: its close callback must not take this cleanup for a lost broker
            # and write ``broker_disconnected`` over ``startup_failed``.
            self.closed = True
            self.reason = "startup_failed"
            try:
                await self.retire()
            finally:
                if self.nc:
                    await self.nc.close()
            raise

    async def launch(self):
        self.epoch = uuid.uuid4().hex
        self.worker = await disk(
            PreviewProcess,
            "backend.app.library_file_service",
            {
                "url": self.broker.url,
                "token": self.broker.token,
                "bucket": self.bucket,
                "generation": self.generation,
                "epoch": self.epoch,
                "staging": str(self.root / "staging" / self.generation),
            },
            self.root / "cache",
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.worker.process.poll() is not None:
                raise RuntimeError("library file worker exited")
            try:
                reply = await self.rpc({"generation": self.generation, "epoch": self.epoch, "operation": "ready"}, 2)
                if reply.get("outcome") == "ok" and reply.get("epoch") == self.epoch:
                    self.ready, self.reason = True, None
                    logger.info("Library file worker ready pid=%s", self.worker.process.pid)
                    return
            except Exception:
                pass
            await asyncio.sleep(0.1)
        raise RuntimeError("library file worker startup timeout")

    async def rpc(self, command: dict, timeout: float):
        message = await self.nc.request(
            f"bamdude.library.{self.generation}.{self.epoch}",
            encode(command),
            timeout=timeout,
        )
        return decode(message.data)

    async def disconnected(self):
        if self.closed:
            return  # our own close (stop, or the cleanup of a failed start): nothing was lost
        self.ready, self.reason = False, "broker_disconnected"
        logger.warning(
            "Library file service lost the local worker broker; library uploads will fail until BamDude restarts"
        )
        if self.active_task:
            self.interrupted_task = self.active_task
            self.active_task.cancel()

    async def retire(self):
        self.ready = False
        worker, self.worker = self.worker, None
        if worker:
            try:
                await disk(worker.stop)
            except Exception:
                self.uncertain, self.reason = True, "ownership_uncertain"
                raise
            result = await disk(cleanup_owned, self.root / "staging" / self.generation)
            if result.status == "retained_error":
                logger.warning("library worker staging retained: %s", result.path)

    async def watch(self):
        while not self.closed:
            await asyncio.sleep(0.5)
            worker = self.worker
            dead = worker is None or worker.process.poll() is not None
            over_budget = bool(worker and not dead and await disk(worker.rss) > 1024**3)
            if not dead and not over_budget:
                continue
            self.ready = False
            if self.active_task:
                if self.interrupted_task is self.active_task:
                    continue
                self.interrupted_task = self.active_task
                self.active_task.cancel()
                continue
            if self.slot.locked() or self.uncertain or not self.nc.is_connected:
                continue
            try:
                await self.retire()
                await self.launch()
            except Exception:
                if not self.uncertain:  # an unproven retire stays ownership_uncertain: no restart follows it
                    self.reason = "worker_restarting"
                logger.warning("library file worker restart failed", exc_info=True)
                await asyncio.sleep(2)

    def _interrupted(self) -> RuntimeError:
        """What a request this runtime interrupted raises. The broker is gone only when the connection already reads
        closed (nats-py marks it at the start of its close, before the callback runs): the service's refusal. A
        worker that died or outgrew its budget with the broker serving is this file's own failure."""
        if self.nc is None or not self.nc.is_connected:
            return LibraryFileServiceUnavailable(UNAVAILABLE)
        return RuntimeError(UNAVAILABLE)

    async def request(self, operation: str, source: dict) -> dict:
        if not self.ready or self.closed:
            raise LibraryFileServiceUnavailable(UNAVAILABLE)
        async with self.slot:
            if not self.ready or self.worker.process.poll() is not None:
                raise LibraryFileServiceUnavailable(UNAVAILABLE)
            attempt = uuid.uuid4().hex
            output = self.root / "results" / f"{attempt}.json"
            command = {
                "generation": self.generation,
                "epoch": self.epoch,
                "operation": operation,
                "attempt_id": attempt,
                "deadline_ns": time.monotonic_ns() + _REQUEST_SECONDS * 10**9,
                "source": source,
            }
            started = time.monotonic()
            file_name = source.get("filename") or Path(source.get("path", "")).name
            outcome = "failed"
            failure = None
            if operation == "prepare":
                logger.info("Library file worker parsing file=%r attempt=%s", file_name, attempt[:8])
            self.active_task = asyncio.current_task()
            try:
                reply = await self.rpc(command, _REQUEST_SECONDS)
                if reply.get("outcome") != "ok" or reply.get("attempt_id") != attempt:
                    raise RuntimeError(f"library file service {reply.get('reason', reply.get('outcome'))}")
                ref = AnalysisArtifact.parse(reply["artifact"], attempt, "library")
                await disk(output.parent.mkdir, parents=True, exist_ok=True)
                await get(self.store, ref, output, time.monotonic_ns() + 30 * 10**9)
                data = json.loads(await disk(output.read_text, encoding="utf-8"))
                outcome = "ok"
                return data
            except (TimeoutError, asyncio.CancelledError) as exc:
                outcome = "canceled" if isinstance(exc, asyncio.CancelledError) else "timeout"
                failure = type(exc).__name__
                # A blocked SMB syscall cannot be canceled in a thread. The
                # guarded process must be reaped before another operation.
                try:
                    await owned(self.retire())
                except asyncio.CancelledError:
                    if self.interrupted_task is asyncio.current_task():
                        raise self._interrupted() from exc
                    raise
                if self.interrupted_task is asyncio.current_task():
                    raise self._interrupted() from exc
                raise
            except Exception as exc:
                failure = str(exc) or type(exc).__name__
                raise
            finally:
                if operation == "prepare":
                    plates = data.get("metadata", {}).get("plates") if outcome == "ok" else None
                    log = logger.info if outcome == "ok" else logger.warning
                    log(
                        "Library file worker parse file=%r attempt=%s outcome=%s plates=%s elapsed_ms=%d%s",
                        file_name,
                        attempt[:8],
                        outcome,
                        len(plates) if isinstance(plates, list) else "-",
                        (time.monotonic() - started) * 1000,
                        f" reason={failure!r}" if failure else "",
                    )
                try:
                    await self.store.delete(f"{attempt}_library")
                except Exception:
                    pass
                await disk(output.unlink, missing_ok=True)
                self.active_task = None
                self.interrupted_task = None

    async def prepare(self, path: Path, *, root: Path, filename: str | None = None) -> PreparedLibraryFile:
        data = await self.request("prepare", {"path": str(path), "root": str(root), "filename": filename})
        return PreparedLibraryFile.from_wire(data)

    async def hash(self, path: Path, *, root: Path) -> dict:
        return await self.request("hash", {"path": str(path), "root": str(root)})

    async def walk_start(self, root: Path, show_hidden: bool, exclude: Path | None = None) -> str:
        source = {"root": str(root), "show_hidden": show_hidden, "exclude": str(exclude) if exclude else None}
        data = await self.request("walk_start", source)
        return data["token"]

    async def walk_next(self, root: Path, token: str) -> dict:
        return await self.request("walk_next", {"root": str(root), "token": token})

    async def walk_end(self, root: Path, token: str) -> None:
        await self.request("walk_end", {"root": str(root), "token": token})

    async def present(self, root: Path, paths: list[str]) -> list[bool]:
        return (await self.request("present", {"root": str(root), "paths": paths}))["present"]

    async def stop(self):
        self.closed = True
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
        if self.active_task and self.active_task is not asyncio.current_task():
            self.active_task.cancel()
            await asyncio.gather(self.active_task, return_exceptions=True)
        async with self.slot:
            await self.retire()
            if not self.uncertain:
                result = await disk(cleanup_owned, self.root / "results")
                if result.status == "retained_error":
                    logger.warning("library worker results retained: %s", result.path)
        if self.nc:
            await self.nc.close()


runtime: LibraryFileRuntime | None = None
#: Why the last start left no runtime (``broker_unavailable``); ``None`` before the first start. A start that
#: failed later keeps its runtime, whose own reason (``startup_failed``) the health reads.
_start_failure: str | None = None


def get_library_file_health():
    if runtime:
        return runtime.health()
    return {"state": "unavailable", "reason": _start_failure or "not_started"}


def ensure_library_file_service_ready() -> None:
    """Refuse before a door writes the first byte of a library file, so a refused upload leaves nothing on disk.

    A snapshot of the module runtime's own flags, nothing more: no ``health()``, no probe, and not through
    ``get_library_file_runtime()`` (tests replace that with fakes of their own)."""
    current = runtime
    if current is None or not current.ready or current.closed:
        raise LibraryFileServiceUnavailable(UNAVAILABLE)


async def start_library_file_runtime(base: Path):
    global runtime, _start_failure
    broker = get_local_worker_broker()
    if broker is None:
        _start_failure = "broker_unavailable"
        raise RuntimeError("local worker broker unavailable")
    _start_failure = None
    runtime = LibraryFileRuntime(base, broker)
    await runtime.start()
    upload_writes.reopen()  # Lifespan start only, never a worker restart after restore.


async def stop_library_file_runtime() -> bool:
    """Stop the worker; True when its end is proven (no uncertain child). Only a proven stop clears ``runtime``.
    Raw upload writes are not this stop's: they need no broker, and a worker restart leaves them open."""
    global runtime
    stopping = runtime
    if stopping is None:
        return True
    try:
        await stopping.stop()
    except Exception:
        logger.warning("Library file service stop failed; its ownership stays unproven", exc_info=True)
        return False
    if stopping.uncertain:
        return False
    if runtime is stopping:
        runtime = None
    return True


async def quiesce_upload_writes_at_shutdown(seconds: float = 30.0) -> bool:
    """Shutdown's own step: close raw upload writes and wait for them, bounded; a write that outlives the wait
    is logged and keeps running to its end."""
    if await upload_writes.quiesce(seconds):
        return True
    logger.warning("Library upload writes were still running at shutdown")
    return False


def get_library_file_runtime() -> LibraryFileRuntime:
    if runtime is None:
        raise LibraryFileServiceUnavailable(UNAVAILABLE)
    return runtime
