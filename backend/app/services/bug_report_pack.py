"""The support pack's upload to the bug-report relay, after the report.

The report itself went out first and is not held up by this: the relay answered
it with a one-time key (``BugReport.pack_token``) and the URL it is good for.
One worker per process takes queued report ids in turn:

    pending → build (``support_pack.build_support_pack(purpose="upload")``)
            → uploading → PUT the ZIP → uploaded | failed (``pack_error``)

The pack directory is discarded whatever happens. A failure the key can still
mend (``network``, ``rate_limited``, ``storage_full``, ``interrupted``, …) can be
retried from "My reports" until the key expires; ``too_large`` and ``not_a_zip``
cannot, since the same pack would be refused the same way.

A process that stops mid-upload leaves ``pending`` / ``uploading`` rows: the next
start marks them ``failed`` / ``interrupted`` (:meth:`PackUploader.mark_interrupted`)
and removes their directories (``support_pack.sweep_stale``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from datetime import datetime, timezone

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import database
from backend.app.core.tasks import spawn_background_task
from backend.app.models.bug_report import BugReport
from backend.app.services.support_pack import PackBusy, PackTooLarge, SupportPack, build_support_pack, discard

logger = logging.getLogger(__name__)

#: Errors the same pack would meet again: no retry is offered for them.
FINAL_ERRORS = frozenset({"too_large", "not_a_zip"})
#: A manual bundle being built at the same moment holds the one build slot; wait for it, briefly.
_BUSY_WAIT_SECONDS = 5.0
_BUSY_ATTEMPTS = 60
_CHUNK = 1024 * 1024

_REFUSALS = {
    401: "token_expired",
    413: "too_large",
    415: "not_a_zip",
    429: "rate_limited",
    507: "storage_full",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def retry_available(report: BugReport, now: datetime | None = None) -> bool:
    """Whether "Send the pack again" can work: a failed upload, a key still valid, an error a retry can mend."""
    now = now or _utcnow()
    return (
        report.pack_status == "failed"
        and report.pack_error not in FINAL_ERRORS
        and bool(report.pack_token and report.pack_upload_url)
        and report.pack_token_expires_at is not None
        and report.pack_token_expires_at > now
    )


def _error_for(response: httpx.Response) -> str | None:
    """None when the relay holds the pack (200, or 409 ``pack_already_received``); else the error to record."""
    if response.status_code == 200:
        return None
    if response.status_code == 409:
        try:
            code = response.json().get("error")
        except ValueError:
            code = None
        # Received by an earlier attempt whose answer we lost: the relay has it.
        return None if code == "pack_already_received" else "network"
    return _REFUSALS.get(response.status_code, "network")


async def _file_chunks(pack: SupportPack) -> AsyncIterator[bytes]:
    with pack.path.open("rb") as stream:
        while chunk := await asyncio.to_thread(stream.read, _CHUNK):
            yield chunk


class PackUploader:
    """One worker per process; ``enqueue`` starts it on demand, ``stop`` ends it."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue | None = None
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _ensure_worker(self) -> asyncio.Queue:
        loop = asyncio.get_running_loop()
        if self._queue is None or self._loop is not loop or self._task is None or self._task.done():
            if self._loop is not loop or self._queue is None:
                self._queue = asyncio.Queue()
                self._loop = loop
            self._task = spawn_background_task(self._run(self._queue), name="bug-report-pack-upload")
        return self._queue

    def enqueue(self, report_id: int, *, print_state_allowed: bool, print_state_scope: frozenset | None) -> None:
        self._ensure_worker().put_nowait((report_id, print_state_allowed, print_state_scope))

    async def start(self) -> None:
        self._ensure_worker()

    async def join(self) -> None:
        """Wait until every queued upload has finished (tests, and a graceful stop)."""
        if self._queue is not None and self._loop is asyncio.get_running_loop():
            await self._queue.join()

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._queue = None
        self._loop = None

    async def mark_interrupted(self, db: AsyncSession) -> int:
        """At start-up: uploads a stopped process left half-way are failed, ``interrupted`` (retryable)."""
        result = await db.execute(
            update(BugReport)
            .where(BugReport.pack_status.in_(("pending", "uploading")))
            .values(pack_status="failed", pack_error="interrupted")
        )
        await db.commit()
        return result.rowcount or 0

    async def _run(self, queue: asyncio.Queue) -> None:
        while True:
            report_id, allowed, scope = await queue.get()
            try:
                await self._upload(report_id, allowed, scope)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Support pack upload for bug report %s failed unexpectedly", report_id)
                await self._finish(report_id, "failed", "network")
            finally:
                queue.task_done()

    async def _set(self, report_id: int, **values) -> None:
        async with database.async_session() as db:
            await db.execute(update(BugReport).where(BugReport.id == report_id).values(**values))
            await db.commit()

    async def _finish(self, report_id: int, status: str, error: str | None, size: int | None = None) -> None:
        values: dict = {"pack_status": status, "pack_error": error}
        if status == "uploaded":
            # The key has done its one job.
            values.update(pack_bytes=size, pack_token=None, pack_upload_url=None, pack_token_expires_at=None)
        await self._set(report_id, **values)
        logger.info("Bug report %s support pack: %s%s", report_id, status, f" ({error})" if error else "")

    async def _build(self, allowed: bool, scope: frozenset | None) -> SupportPack:
        for _ in range(_BUSY_ATTEMPTS):
            try:
                return await build_support_pack(purpose="upload", print_state_allowed=allowed, print_state_scope=scope)
            except PackBusy:
                await asyncio.sleep(_BUSY_WAIT_SECONDS)
        raise PackBusy("The support pack builder stayed busy")

    async def _upload(self, report_id: int, allowed: bool, scope: frozenset | None) -> None:
        async with database.async_session() as db:
            report = (await db.execute(select(BugReport).where(BugReport.id == report_id))).scalar_one_or_none()
            if report is None or report.pack_status != "pending":
                return
            url, token = report.pack_upload_url, report.pack_token
        if not url or not token:
            await self._finish(report_id, "failed", "token_expired")
            return

        try:
            pack = await self._build(allowed, scope)
        except PackTooLarge:
            await self._finish(report_id, "failed", "too_large")
            return
        except Exception:
            logger.warning("Support pack for bug report %s could not be built", report_id, exc_info=True)
            await self._finish(report_id, "failed", "build_failed")
            return

        try:
            await self._set(report_id, pack_status="uploading")
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/zip",
                "Content-Length": str(pack.size),
            }
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, write=300.0)) as client:
                    response = await client.put(url, content=_file_chunks(pack), headers=headers)
            except httpx.HTTPError as exc:
                logger.warning("Support pack upload for bug report %s did not reach the relay: %s", report_id, exc)
                await self._finish(report_id, "failed", "network")
                return
            error = _error_for(response)
            if error:
                await self._finish(report_id, "failed", error)
            else:
                await self._finish(report_id, "uploaded", None, pack.size)
        finally:
            discard(pack)


pack_uploader = PackUploader()
