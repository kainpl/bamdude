"""Delivering queued labels to network label printers (upstream #3612; spec G04 N29 F5).

A bridge comes for its jobs; a network printer has nobody to come, so the server takes
them there. One lane per device, first in first out, one job at a time: a lane claims
the oldest queued job with the same guarded UPDATE a bridge's poll uses
(``label_dispatch.claim_next_job``), commits, and only then opens the TCP connection —
no transaction is held across the network. The outcome is written with an UPDATE that
expects the job still ``claimed``: a job whose device was deleted meanwhile (the row
went with it) or that a person dealt with is never overwritten.

⚠️ **No blind retry.** A job the printer did not confirm in full may have printed some
labels; it fails with advice to look at the printer. A job left ``claimed`` by a
process that died fails at the next start for the same reason (``_fail_interrupted``),
and ``label_reclaim`` leaves network jobs alone.

Encoding runs on this module's own one-thread executor (``label_send``), not on the
loop's shared pool and not on ``label_gate``'s draw workers; the conversation is a
coroutine with a time limit on every step (``label_printers.brother_ql.deliver``).

Restore closes admission and waits for the lanes; a lane still sending when the wait
ends makes the restore refuse (``settings.restore``), and admission stays closed until
the process restarts.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import or_, select, update

from backend.app.i18n import current_language
from backend.app.i18n.api_errors import translate_sentence
from backend.app.models.label_device import LabelDevice, LabelJob
from backend.app.services import label_network
from backend.app.services.label_printers import brother_ql

logger = logging.getLogger(__name__)

#: The fallback pass. Enqueueing wakes the sender at once; this only picks up what a
#: wake missed (a device switched back on, the subsystem turned back on).
PASS_INTERVAL_S = 15.0
QUIESCE_TIMEOUT_S = 10.0


def _now() -> datetime:
    """⚠️ UTC, naive — every timestamp in this database is."""
    return datetime.now(UTC).replace(tzinfo=None)


def network_device_clause():
    """SQL: a row the server reaches itself (either mark, as ``label_network.is_network``)."""
    return or_(
        LabelDevice.transport == label_network.NETWORK_TRANSPORT,
        LabelDevice.installation_id.like(f"{label_network.NETWORK_ID_PREFIX}%"),
    )


async def _subsystem_enabled(db) -> bool:
    from backend.app.api.routes.settings import get_setting

    return (await get_setting(db, "device_labels_enabled") or "").lower() == "true"


# ── What a failed job says ───────────────────────────────────────────────────
# Stored on the job and read by everyone, so in the system's language. Each sentence is
# a literal here so the catalogue script finds it (``scripts/api_error_catalog.py``).


def _reason(text: str, lang: str) -> str:
    reasons = {
        "no tape loaded": translate_sentence("no tape loaded", lang),
        "end of tape": translate_sentence("end of tape", lang),
        "cutter jam": translate_sentence("cutter jam", lang),
        "printer in use": translate_sentence("printer in use", lang),
        "printer turned off": translate_sentence("printer turned off", lang),
        "fan motor error": translate_sentence("fan motor error", lang),
        "wrong tape loaded": translate_sentence("wrong tape loaded", lang),
        "printer buffer full": translate_sentence("printer buffer full", lang),
        "communication error": translate_sentence("communication error", lang),
        "cover open": translate_sentence("cover open", lang),
        "tape cannot be fed": translate_sentence("tape cannot be fed", lang),
        "system error": translate_sentence("system error", lang),
        "printer reported an error": translate_sentence("printer reported an error", lang),
    }
    return reasons.get(text, text)


def failure_text(exc: BaseException) -> str:
    """The sentence a failed job keeps. Never the address: the job is read by people who
    may not see it (``label_devices:manage`` only)."""
    lang = current_language()
    if isinstance(exc, brother_ql.WrongMedia):
        return translate_sentence(
            "The label printer has {loaded} loaded, but its settings say {expected} – load that tape "
            "or change the printer's media",
            lang,
        ).format(loaded=exc.loaded, expected=exc.expected)
    if isinstance(exc, brother_ql.PrinterReportedError):
        reasons = ", ".join(_reason(reason, lang) for reason in exc.reasons)
        return translate_sentence("The label printer reports: {reasons}", lang).format(reasons=reasons)
    if isinstance(exc, brother_ql.PrinterUnreachable):
        return translate_sentence(
            "The label printer could not be reached – check that it is on and on the network", lang
        )
    if isinstance(exc, brother_ql.PrinterBusy):
        return translate_sentence("The label printer took no data – it may be busy; print again", lang)
    if isinstance(exc, brother_ql.PrinterDidNotFinish):
        return translate_sentence(
            "The label printer did not confirm every label – check what it printed before printing again",
            lang,
        )
    if isinstance(exc, ValueError):
        return translate_sentence("The label was drawn for other media than the printer has now – print it again", lang)
    return translate_sentence("The label could not be sent to the printer", lang)


def bad_settings_text() -> str:
    return translate_sentence(
        "The label printer's address, model or media is not valid – correct it in Settings",
        current_language(),
    )


def interrupted_text() -> str:
    return translate_sentence(
        "Interrupted while sending to the label printer – check whether it printed before printing again",
        current_language(),
    )


# ── The sender ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Claim:
    job_id: int
    device_id: int
    image_png: bytes
    copies: int
    address: str
    model: str
    media: str


async def _getaddrinfo(host: str, port: int) -> list:
    return await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)


class LabelSender:
    def __init__(self) -> None:
        self.admitting = False
        self._run_task: asyncio.Task | None = None
        self._lanes: dict[int, asyncio.Task] = {}
        self._wake: asyncio.Event | None = None
        self._locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._executor: ThreadPoolExecutor | None = None

    # Lifecycle ----------------------------------------------------------------

    def start(self) -> None:
        if self._run_task is not None and not self._run_task.done():
            return
        self.admitting = True
        self._wake = asyncio.Event()
        self._run_task = asyncio.create_task(self._run(), name="label-sender")

    async def stop(self) -> None:
        self.admitting = False
        tasks = [task for task in (self._run_task, *self._lanes.values()) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=5)
        self._run_task = None
        self._lanes.clear()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def close_admission(self) -> None:
        """No new job is taken from here until the process restarts."""
        self.admitting = False

    async def quiesce_for_restore(self, timeout: float = QUIESCE_TIMEOUT_S) -> bool:
        """Close admission, stop the pass, and wait for the lanes. A send still going when
        the wait ends answers False: its job is the printer's, and the restore refuses."""
        self.close_admission()
        run = self._run_task
        if run is not None and not run.done():
            run.cancel()
            await asyncio.wait([run], timeout=timeout)
        lanes = [task for task in self._lanes.values() if not task.done()]
        if not lanes:
            return True
        _, pending = await asyncio.wait(lanes, timeout=timeout)
        return not pending

    def busy(self) -> bool:
        return any(not task.done() for task in self._lanes.values())

    # The pass -----------------------------------------------------------------

    async def _run(self) -> None:
        await self._fail_interrupted()
        assert self._wake is not None
        while True:
            self._wake.clear()
            try:
                await self._pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("label sender pass failed")
            try:
                await asyncio.wait_for(self._wake.wait(), PASS_INTERVAL_S)
            except TimeoutError:
                pass

    async def _fail_interrupted(self) -> None:
        """A network job left ``claimed`` by a process that stopped may have printed; it
        fails with that said, and is never queued again."""
        from backend.app.core.database import async_session

        try:
            async with async_session() as db:
                devices = select(LabelDevice.id).where(network_device_clause())
                result = await db.execute(
                    update(LabelJob)
                    .where(LabelJob.status == "claimed", LabelJob.device_id.in_(devices))
                    .values(status="failed", error=interrupted_text())
                )
                await db.commit()
            if result.rowcount:
                logger.warning("label sender: %d interrupted network label job(s) marked failed", result.rowcount)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("label sender: could not settle interrupted jobs")

    async def _pass(self) -> None:
        if not self.admitting:
            return
        from backend.app.core.database import async_session

        async with async_session() as db:
            if not await _subsystem_enabled(db):
                return
            rows = await db.execute(
                select(LabelJob.device_id)
                .join(LabelDevice, LabelDevice.id == LabelJob.device_id)
                .where(LabelJob.status == "queued", LabelDevice.enabled.is_(True), network_device_clause())
                .distinct()
            )
            device_ids = [row[0] for row in rows]
        for device_id in device_ids:
            self._admit_lane(device_id)

    def _admit_lane(self, device_id: int) -> None:
        if not self.admitting:
            return
        lane = self._lanes.get(device_id)
        if lane is not None and not lane.done():
            return
        task = asyncio.create_task(self._lane(device_id), name=f"label-lane-{device_id}")
        self._lanes[device_id] = task
        task.add_done_callback(functools.partial(self._lane_done, device_id))

    def _lane_done(self, device_id: int, task: asyncio.Task) -> None:
        if self._lanes.get(device_id) is task:
            del self._lanes[device_id]
        if not task.cancelled() and task.exception() is not None:
            logger.error("label lane %d failed", device_id, exc_info=task.exception())

    # A lane -------------------------------------------------------------------

    async def _lane(self, device_id: int) -> None:
        while self.admitting:
            claim = await self._claim(device_id)
            if claim is None:
                return
            await self._deliver(claim)

    async def _claim(self, device_id: int) -> _Claim | None:
        from backend.app.core.database import async_session
        from backend.app.services.label_dispatch import claim_next_job

        async with async_session() as db:
            if not await _subsystem_enabled(db):
                return None
            device = await db.get(LabelDevice, device_id)
            if device is None or not device.enabled or not label_network.is_network(device):
                return None
            address, model, media = device.address or "", device.model or "", device.media or ""
            job = await claim_next_job(db, device_id)
            if job is None:
                return None
            return _Claim(job.id, device_id, job.image_png, job.copies, address, model, media)

    def _lock(self, key: tuple[str, int]) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def _conversation_keys(self, host: str, port: int) -> list[tuple[str, int]]:
        """Every address ``host`` reaches now, sorted: the locks one conversation holds.

        Two rows may name one printer, by its IP and by its name, and a QL takes one
        conversation at a time. A name is held at each address it resolves to, so it
        shares a lock with a row naming any of them; sorted, so every lane takes its
        locks in one order. A name that does not resolve in time is held by its
        spelling, and its connection says why it failed.
        """
        try:
            infos = await asyncio.wait_for(_getaddrinfo(host, port), brother_ql.CONNECT_TIMEOUT_S)
        except (OSError, TimeoutError, UnicodeError):
            return [(host.lower(), port)]
        keys = sorted({(str(info[4][0]).lower(), port) for info in infos})
        return keys or [(host.lower(), port)]

    async def _deliver(self, claim: _Claim) -> None:
        started = time.monotonic()
        logger.info("label job %d: sending to network device %d", claim.job_id, claim.device_id)
        try:
            # Asked again here: a stored address may come from a restore or a hand edit.
            host, port = label_network.parse_address(claim.address)
            label_network.check_model(claim.model)
            label_network.check_media(claim.media)
        except ValueError:
            await self._finish(
                claim, ok=False, error=bad_settings_text(), started=started, summary="bad settings", reachable=None
            )
            return
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="label_send")
        try:
            async with AsyncExitStack() as held:
                for key in await self._conversation_keys(host, port):
                    await held.enter_async_context(self._lock(key))
                job = await asyncio.get_running_loop().run_in_executor(
                    self._executor,
                    functools.partial(
                        brother_ql.prepare_png, claim.image_png, claim.copies, tape=claim.media, model=claim.model
                    ),
                )
                await brother_ql.deliver(host, port, claim.media, job)
        except asyncio.CancelledError:
            # Shutdown: the job stays claimed and the next start fails it as interrupted.
            logger.info("label job %d: cancelled while sending", claim.job_id)
            raise
        except Exception as exc:
            if not isinstance(exc, brother_ql.LabelPrinterError | ValueError):
                logger.exception("label job %d: unexpected failure", claim.job_id)
            # The printer answered unless it could not be reached; a picture refused before
            # the connection says nothing about it.
            reachable = (
                False
                if isinstance(exc, brother_ql.PrinterUnreachable)
                else True
                if isinstance(exc, brother_ql.LabelPrinterError)
                else None
            )
            await self._finish(
                claim,
                ok=False,
                error=failure_text(exc),
                started=started,
                summary=type(exc).__name__,
                reachable=reachable,
            )
            return
        await self._finish(
            claim, ok=True, error=None, started=started, summary=f"{claim.copies} label(s)", reachable=True
        )

    async def _finish(
        self,
        claim: _Claim,
        *,
        ok: bool,
        error: str | None,
        started: float,
        summary: str,
        reachable: bool | None,
    ) -> None:
        from backend.app.core.database import async_session

        async with async_session() as db:
            result = await db.execute(
                update(LabelJob)
                .where(LabelJob.id == claim.job_id, LabelJob.status == "claimed")
                .values(status="printed" if ok else "failed", error=error)
            )
            # What the printer last did, for the settings list; a bridge row is never touched.
            if reachable is not None:
                values: dict[str, object] = {"printer_reachable": reachable}
                if reachable:
                    values["last_seen_at"] = _now()
                await db.execute(
                    update(LabelDevice)
                    .where(LabelDevice.id == claim.device_id, network_device_clause())
                    .values(**values)
                )
            await db.commit()
        elapsed = time.monotonic() - started
        if not result.rowcount:
            logger.info("label job %d: %s in %.1fs, but the job is gone", claim.job_id, summary, elapsed)
        elif ok:
            logger.info(
                "label job %d: printed on device %d in %.1fs (%s)", claim.job_id, claim.device_id, elapsed, summary
            )
        else:
            logger.warning(
                "label job %d: failed on device %d after %.1fs (%s)", claim.job_id, claim.device_id, elapsed, summary
            )


label_sender = LabelSender()

__all__ = [
    "LabelSender",
    "bad_settings_text",
    "failure_text",
    "interrupted_text",
    "label_sender",
    "network_device_clause",
]
