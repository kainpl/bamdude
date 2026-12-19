"""The worker group: every worker on the shared local broker, started and stopped by one protocol.

A member is a registry entry with a start, a one-shot stop that answers whether the member's processes are
proven gone, and a health read. The lifespan, the broker's supervision, a data restore and shutdown start and
stop members only here, and read their health only through :meth:`WorkerGroup.member_health` (worker group spec,
vault ``60-specs/worker-group-supervision-spec``; invariant ``inv-worker-group-one-protocol``).

Member callbacks import their modules lazily and look functions up as module attributes when called, so the
modules stay importable on their own and a test's ``monkeypatch`` reaches them.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StartContext:
    base: Path
    app_dir: Path
    #: The process's own start (the lifespan); False for a restart of the group after the broker was lost.
    first: bool


@dataclass(frozen=True)
class Member:
    name: str
    #: The modules that belong to this member (the invariant's guard matches broker and NATS importers by them).
    modules: tuple[str, ...]
    #: The member's key in ``/system/info``.
    health_field: str
    start: Callable[[StartContext], Awaitable[None]]
    #: One stop of the current object; True when the member's processes are proven gone.
    stop: Callable[[str], Awaitable[bool]]
    #: The object one stop belongs to (``None`` when nothing of the member is running).
    current: Callable[[], object | None]
    health: Callable[..., Any] | None
    #: Why a member without a health field of its own shares another's.
    shared_field_reason: str | None = None


# --- the members ----------------------------------------------------------------------------------------------

#: The previous part render runtime's startup install of Node did not finish when it was stopped: the next start
#: of the member asks it again (worker group spec §1, ``first=False``).
_provision_owed = False


async def _start_broker(ctx: StartContext) -> None:
    from embedded_nats import RecoveryRequired

    from backend.app.services import local_worker_broker

    try:
        await local_worker_broker.start_local_worker_broker(ctx.base)
    except RecoveryRequired as exc:
        from backend.app.services.preview_runtime import RECOVERY_GUIDE

        # The reason is a closed diagnostic code of embedded-nats (lease_held, lease_identity_changed, ...),
        # never a credential: without it a refused start cannot be told apart from the next one.
        logger.warning(
            "Local worker broker recovery refused: reason=%s marker=%s; follow %s",
            exc.reason,
            exc.marker_path,
            RECOVERY_GUIDE,
        )
        raise


async def _stop_broker(cause: str) -> bool:
    from backend.app.services import local_worker_broker

    return await local_worker_broker.stop_local_worker_broker()


def _current_broker():
    from backend.app.services import local_worker_broker

    return local_worker_broker.get_local_worker_broker()


def _broker_health() -> dict:
    from backend.app.services import local_worker_broker

    return local_worker_broker.get_local_worker_broker_health()


async def _start_preview(ctx: StartContext) -> None:
    from backend.app.services import preview_runtime

    await preview_runtime.start_preview_runtime(ctx.base, ctx.app_dir)


async def _stop_preview(cause: str) -> bool:
    from backend.app.services import preview_runtime

    return await preview_runtime.stop_preview_runtime()


def _current_preview():
    from backend.app.services import preview_runtime

    return preview_runtime.runtime


def _preview_health():
    from backend.app.services import preview_runtime

    return preview_runtime.get_preview_health()


async def _start_preview_jobs(ctx: StartContext) -> None:
    from backend.app.services import library_preview_jobs

    library_preview_jobs.start_library_preview_jobs()  # volatile: nothing from an earlier start is replayed


async def _stop_preview_jobs(cause: str) -> bool:
    from backend.app.services import library_preview_jobs

    return await library_preview_jobs.stop_library_preview_jobs(cause)


def _current_preview_jobs():
    from backend.app.services import library_preview_jobs

    return library_preview_jobs.jobs


async def _start_analysis(ctx: StartContext) -> None:
    from backend.app.services import analysis_runtime

    await analysis_runtime.start_analysis_runtime(ctx.base)


async def _stop_analysis(cause: str) -> bool:
    from backend.app.services import analysis_runtime

    return await analysis_runtime.stop_analysis_runtime()


def _current_analysis():
    from backend.app.services import analysis_runtime

    return analysis_runtime.runtime


def _analysis_health() -> dict:
    from backend.app.services import analysis_runtime

    return analysis_runtime.get_analysis_health()


async def _start_assembly(ctx: StartContext) -> None:
    from backend.app.services.assembly import runtime as assembly_runtime

    try:
        await assembly_runtime.start_assembly_runtime(ctx.base)
    except Exception:
        logger.exception("Assembly service unavailable at startup")


async def _stop_assembly(cause: str) -> bool:
    from backend.app.services.assembly import runtime as assembly_runtime

    return await assembly_runtime.stop_assembly_runtime()


def _current_assembly():
    from backend.app.services.assembly import runtime as assembly_runtime

    return assembly_runtime.runtime


def _assembly_health() -> dict:
    from backend.app.services.assembly import runtime as assembly_runtime

    return assembly_runtime.get_assembly_health()


async def _start_library_file(ctx: StartContext) -> None:
    from backend.app.services import library_file_runtime, queue_sources

    try:
        await library_file_runtime.start_library_file_runtime(ctx.base)
        if ctx.first:
            # Lifespan start only: a data restore closed raw upload writes until the process restarts, and a
            # restart of the group never reopens them (worker group spec §1).
            library_file_runtime.upload_writes.reopen()
    except Exception:
        logger.exception("Library file service unavailable at startup")
        return
    queue_sources.wake_describer()  # its passes since the service went away stopped at the service's refusal


async def _stop_library_file(cause: str) -> bool:
    from backend.app.services import library_file_runtime

    return await library_file_runtime.stop_library_file_runtime()


def _current_library_file():
    from backend.app.services import library_file_runtime

    return library_file_runtime.runtime


def _library_file_health() -> dict:
    from backend.app.services import library_file_runtime

    return library_file_runtime.get_library_file_health()


async def _start_part_render(ctx: StartContext) -> None:
    global _provision_owed
    from backend.app.services import part_render_scheduler

    # A kept scheduler belongs to an earlier start; its stored answer must never read as this start's proof.
    part_render_scheduler.scheduler = None
    provision, _provision_owed = ctx.first or _provision_owed, False
    try:
        await part_render_scheduler.start_part_render(ctx.base, ctx.app_dir, provision=provision)
    except Exception:
        logger.exception("Part render service unavailable at startup")


async def _stop_part_render(cause: str) -> bool:
    global _provision_owed
    from backend.app.services import part_render_runtime, part_render_scheduler

    _provision_owed = _provision_owed or part_render_runtime.part_render_provisioning_unfinished()
    proven = await part_render_scheduler.stop_part_render_scheduler(cause)
    await part_render_runtime.stop_part_render_runtime()
    return proven


def _current_part_render():
    from backend.app.services import part_render_runtime, part_render_scheduler

    return part_render_scheduler.scheduler or part_render_runtime.runtime


def _part_render_health(**kwargs) -> dict:
    from backend.app.services import part_render_runtime

    return part_render_runtime.get_part_render_health(**kwargs)


_S = "backend.app.services."

MEMBERS: dict[str, Member] = {
    "broker": Member(
        "broker",
        (_S + "local_worker_broker",),
        "worker_broker",
        _start_broker,
        _stop_broker,
        _current_broker,
        _broker_health,
    ),
    "preview": Member(
        "preview",
        (_S + "preview_runtime",),
        "preview",
        _start_preview,
        _stop_preview,
        _current_preview,
        _preview_health,
    ),
    "library_preview_jobs": Member(
        "library_preview_jobs",
        (_S + "library_preview_jobs",),
        "preview",
        _start_preview_jobs,
        _stop_preview_jobs,
        _current_preview_jobs,
        None,
        shared_field_reason="its jobs run on the preview runtime, whose state is theirs",
    ),
    "analysis": Member(
        "analysis",
        (_S + "analysis_runtime",),
        "analysis_worker",
        _start_analysis,
        _stop_analysis,
        _current_analysis,
        _analysis_health,
    ),
    "assembly": Member(
        "assembly",
        (_S + "assembly.runtime",),
        "assembly_worker",
        _start_assembly,
        _stop_assembly,
        _current_assembly,
        _assembly_health,
    ),
    "library_file": Member(
        "library_file",
        (_S + "library_file_runtime",),
        "library_file_worker",
        _start_library_file,
        _stop_library_file,
        _current_library_file,
        _library_file_health,
    ),
    "part_render": Member(
        "part_render",
        (_S + "part_render_scheduler", _S + "part_render_runtime"),
        "part_render_worker",
        _start_part_render,
        _stop_part_render,
        _current_part_render,
        _part_render_health,
    ),
}

START_ORDER: tuple[str, ...] = (
    "broker",
    "preview",
    "library_preview_jobs",
    "analysis",
    "assembly",
    "library_file",
    "part_render",
)
#: Shutdown's order of today: part render first, the jobs before the runtime they run on, the broker last.
STOP_ORDER: tuple[str, ...] = (
    "part_render",
    "library_preview_jobs",
    "preview",
    "library_file",
    "assembly",
    "analysis",
    "broker",
)


#: How often the watch reads nats-server's exit status (a property: no wait for the package's lock, no thread).
_POLL_SECONDS = 0.5
#: Attempts in this window, at most this many, before a pause of the same length (owner 30.11 / 18.12).
_WINDOW_SECONDS = 600
_WINDOW_ATTEMPTS = 5
_PAUSE_SECONDS = 600
_DELAY_CAP_SECONDS = 60

# The cycle's clock and sleep, module attributes so a test can replace them.
_monotonic = time.monotonic
_sleep = asyncio.sleep


def _delay(consecutive: int) -> int:
    """The wait before the n-th attempt in a row: 1, 2, 4 … up to a minute."""
    return min(2 ** (consecutive - 1), _DELAY_CAP_SECONDS)


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def _utc_in(seconds: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _answer(task: asyncio.Task) -> bool:
    if task.cancelled() or task.exception() is not None:
        return False
    return bool(task.result())


class WorkerGroup:
    def __init__(self) -> None:
        #: Serialises the group's STARTS: the lifespan's first start and every restart cycle. Stops never take it.
        self.lock = asyncio.Lock()
        #: One per process: the inbox notices' episode key.
        self.run_id = uuid.uuid4().hex
        self.closed = False
        #: Members whose stop did not prove their processes gone: never started again in this process.
        self.blocked: set[str] = set()
        self._stops: dict[str, tuple[object | None, asyncio.Task]] = {}
        #: Members whose bounded stop ran out once: a later walk does not wait for them again.
        self._exhausted: set[str] = set()
        self._ctx: StartContext | None = None
        # --- supervision (spec §2); read by member_health -----------------------------------------------------
        self._watcher: asyncio.Task | None = None
        self._cycle: asyncio.Task | None = None
        self._pending = False
        self._attempts: list[float] = []  # every broker start attempt in the window, failed or not
        self._consecutive = 0
        self._notified: set[tuple[str, str]] = set()
        self._notice_tasks: set[asyncio.Task] = set()
        self.restarting = False
        self.attempt = 0
        self.next_attempt_at: datetime | None = None
        self.waiting_for: str | None = None
        self.paused_until: datetime | None = None
        self.broker_blocked = False
        self.recovery_required = False
        self.restarts = 0
        self.last_lost_at: datetime | None = None
        #: Members the running cycle has not started again yet: they show ``broker_restarting``.
        self._overlaid: set[str] = set()

    # --- starts -------------------------------------------------------------------------------------------------

    async def start(self, base: Path, app_dir: Path, *, first: bool) -> None:
        """Start every member in the start order, under the group's lock; a member that fails to start shows its
        own reason and the rest start."""
        ctx = StartContext(base=Path(base), app_dir=Path(app_dir), first=first)
        self._ctx = ctx
        async with self.lock:
            for name in START_ORDER:
                if self.closed:
                    return
                if name in self.blocked:
                    continue
                await self._start_member(name, ctx)

    async def _start_member(self, name: str, ctx: StartContext) -> BaseException | None:
        """Start one member; the exception it failed with, or None. A start cancelled midway (``close()``) is
        stopped here, by the member's own stop: the start itself is not relied on to clean up."""
        member = MEMBERS[name]
        self._exhausted.discard(name)
        try:
            await member.start(ctx)
        except asyncio.CancelledError:
            await self.stop_member(name, "cancelled")
            raise
        except Exception as exc:
            # The type only: a connection error's text may carry the broker's token.
            logger.warning("Worker group: %s did not start: %s", name, type(exc).__name__)
            if name == "broker":
                from embedded_nats import RecoveryRequired

                if isinstance(exc, RecoveryRequired):
                    # never retried: a person must check the store's ownership first (spec §2)
                    self.recovery_required = True
                    self._notify("worker_broker_recovery_required", "broker", "recovery_required")
            return exc
        if name == "broker":
            self.recovery_required = False
            self._watch_broker()
        return None

    # --- supervision (spec §2) ----------------------------------------------------------------------------------

    def _watch_broker(self) -> None:
        from backend.app.services import local_worker_broker

        local_worker_broker.set_loss_listener(self.broker_lost)

    def broker_lost(self, server) -> bool:
        """The broker's control connection closed, not by our stop. Watch its nats-server until it has exited, then
        restart the group. False when the group no longer restarts anything (closed, or blocked by the broker)."""
        if self.closed or self.broker_blocked:
            return False
        self.last_lost_at = datetime.now(timezone.utc)
        if self._watcher is None or self._watcher.done():
            self._watcher = asyncio.get_running_loop().create_task(self._watch(server), name="worker-group-watch")
        return True

    async def _watch(self, server) -> None:
        """Poll the exit status on the event loop. Ends when the process has exited (a cycle is asked for), when
        someone else stopped the broker (its status then stays unknown for good), or when the group closes."""
        while not self.closed:
            try:
                status = server.returncode
            except Exception:
                status = None
            if status is not None:
                self._request_cycle()
                return
            current = MEMBERS["broker"].current()
            if current is None or getattr(current, "server", None) is not server:
                return
            await asyncio.sleep(_POLL_SECONDS)

    def _request_cycle(self) -> None:
        self._pending = True
        if self._cycle is None or self._cycle.done():
            self._cycle = asyncio.get_running_loop().create_task(self._run_cycles(), name="worker-group-restart")

    async def _run_cycles(self) -> None:
        async with self.lock:  # after the first start, never beside another start of the group
            while self._pending and not self.closed and not self.broker_blocked:
                self._pending = False
                try:
                    await self._cycle_once()
                finally:
                    self.restarting = False
                    self.waiting_for = None
                    self.next_attempt_at = None
                    self.paused_until = None
                    self._overlaid.clear()

    async def _cycle_once(self) -> None:
        from embedded_nats import RecoveryRequired

        began = _monotonic()
        ctx = replace(self._ctx, first=False)
        self.restarting = True
        self._overlaid = {name for name in START_ORDER if name != "broker" and name not in self.blocked}
        # 1. every member stops, in shutdown's order, each waited for as long as it takes
        for name in STOP_ORDER:
            if self.closed:
                return
            if name in self.blocked:
                continue
            self.waiting_for = name
            proven = await self.stop_member(name, "broker_lost")
            self.waiting_for = None
            if proven:
                continue
            logger.error(
                "Worker group: %s blocked until BamDude restarts: its stop did not prove its processes ended", name
            )
            if name == "broker":
                # a new broker beside the old one whose end is not proven: never (spec §2)
                self.broker_blocked = True
                self._notify("worker_services_blocked", "broker", "restart_blocked")
                return
            self.blocked.add(name)
            self._overlaid.discard(name)
            self._notify("worker_services_blocked", name, "broker_restart_blocked")
        # 2. a new broker, after a pause; every attempt counts towards the window
        while True:
            if self.closed:
                return
            now = _monotonic()
            self._attempts = [moment for moment in self._attempts if now - moment < _WINDOW_SECONDS]
            if len(self._attempts) >= _WINDOW_ATTEMPTS:
                self.paused_until = _utc_in(_PAUSE_SECONDS)
                logger.warning(
                    "Worker group: %d restart attempts in 10 min; paused until %s",
                    len(self._attempts),
                    self.paused_until.isoformat(timespec="seconds"),
                )
                await _sleep(_PAUSE_SECONDS)
                self.paused_until = None
                continue
            self._consecutive += 1
            self.attempt = self._consecutive
            delay = _delay(self._consecutive)
            self.next_attempt_at = _utc_in(delay)
            logger.warning("Worker group: broker lost; restart attempt %d in %ds", self.attempt, delay)
            await _sleep(delay)
            self.next_attempt_at = None
            if self.closed:
                return
            self._attempts.append(_monotonic())
            failure = await self._start_member("broker", ctx)
            if failure is None:
                break
            if isinstance(failure, RecoveryRequired):
                await self._start_rest(ctx)  # they show their own reason, as at a start without a broker
                return
        broker = MEMBERS["broker"].current()
        logger.info("Worker group: broker started pid=%s", getattr(getattr(broker, "server", None), "pid", None))
        # 3. the rest, in the start order, as new objects on the new broker
        await self._start_rest(ctx)
        if self.closed:
            return
        self.restarts += 1
        logger.info("Worker group: restart attempt %d done in %.1fs", self.attempt, _monotonic() - began)
        self._consecutive = 0
        self.attempt = 0

    async def _start_rest(self, ctx: StartContext) -> None:
        for name in START_ORDER[1:]:
            if self.closed:
                return
            if name in self.blocked:
                continue
            failure = await self._start_member(name, ctx)
            self._overlaid.discard(name)
            state, reason = self._state_of(name)
            logger.info(
                "Worker group: %s started state=%s reason=%s%s",
                name,
                state,
                reason,
                "" if failure is None else " (start failed)",
            )

    def _state_of(self, name: str) -> tuple[Any, Any]:
        member = MEMBERS[name]
        if member.health is None:
            return None, None
        try:
            raw = member.health()
            raw = raw.model_dump() if hasattr(raw, "model_dump") else raw
            return raw.get("state"), raw.get("reason")
        except Exception:
            return None, None

    def _notify(self, event: str, member: str, reason_code: str) -> None:
        """An inbox notice for a state that waits for a person (spec §5): once per ``(event, member)`` in this
        process, delivered by its own task so a slow or failed inbox never holds the supervision; :meth:`close`
        cancels it."""
        key = (event, member)
        if key in self._notified or self.closed:
            return
        self._notified.add(key)
        task = asyncio.ensure_future(self._deliver_notice(event, member, reason_code))
        task.set_name(f"worker-group-notice-{event}-{member}")
        self._notice_tasks.add(task)
        task.add_done_callback(self._notice_tasks.discard)

    async def _deliver_notice(self, event: str, member: str, reason_code: str) -> None:
        from backend.app.services import worker_group_notices

        try:
            await worker_group_notices.deliver(event, member, reason_code, run_id=self.run_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # deliver never raises; a replaced one must not end the task with an error either
            logger.warning("Worker group notice %s for %s failed: %s", event, member, type(exc).__name__)

    # --- close (spec §3) ----------------------------------------------------------------------------------------

    async def close(self, cause: str, *, within: float) -> bool:
        """Close the group for good: nothing restarts any more. Sets the flag before its first await, cancels the
        watch, the cycle and the notices, and waits for the cycle's end at most ``within`` seconds, without the
        lock. A member start the cancel cut is stopped by the registry; a stop the cancel met goes on, owned."""
        self.closed = True
        logger.info("Worker group closed: %s", cause)
        for task in (self._watcher, self._cycle, *self._notice_tasks):
            if task is not None and not task.done():
                task.cancel()
        self._overlaid.clear()
        self.restarting = False
        cycle = self._cycle
        if cycle is None or cycle.done():
            return True
        done, _ = await asyncio.wait({cycle}, timeout=within)
        return cycle in done

    # --- health (spec §4) ---------------------------------------------------------------------------------------

    def member_health(self, name: str, **kwargs) -> Any:
        """The member's health as every reader shows it: its own answer, with the group's state over it.

        The broker's answer carries the supervision state (``restarts``, ``last_lost_at``, ``blocked`` always; the
        cycle's state over its ``state``/``reason``). Another member keeps its own shape -- a ``PreviewHealth`` or
        a dict -- and only ``state``/``reason`` change while the cycle holds it stopped (``broker_restarting``) or an
        unproven stop -- its own or the broker's -- blocked it (``broker_restart_blocked``). :meth:`close` takes the
        ``broker_restarting`` overlay away; a block stays until BamDude restarts."""
        member = MEMBERS[name]
        if member.health is None:
            raise ValueError(f"worker group member {name} has no health of its own ({member.shared_field_reason})")
        raw = member.health(**kwargs)
        if name == "broker":
            return self._broker_health(raw)
        # an unproven broker stop blocks the whole group (spec §2); close() takes only broker_restarting away (§3)
        if name in self.blocked or self.broker_blocked:
            reason = "broker_restart_blocked"
        elif name in self._overlaid and not self.closed:
            reason = "broker_restarting"
        else:
            return raw
        if hasattr(raw, "model_copy"):  # PreviewHealth: a closed Literal of reasons, copied, never rebuilt
            update = {"state": "unavailable", "reason": reason, "recovery_required": reason == "broker_restart_blocked"}
            return raw.model_copy(update=update)
        return {**raw, "state": "unavailable", "reason": reason}

    def _broker_health(self, raw: dict) -> dict:
        health = {
            **raw,
            "restarts": self.restarts,
            "last_lost_at": _iso(self.last_lost_at),
            "blocked": sorted(self.blocked),
        }
        if self.broker_blocked:
            health.update(state="unavailable", reason="restart_blocked", blocked_by="broker")
        elif self.paused_until is not None:
            health.update(state="unavailable", reason="restart_paused", until=_iso(self.paused_until))
        elif self.restarting:
            health.update(
                state="unavailable",
                reason="restarting",
                attempt=self.attempt,
                next_attempt_at=_iso(self.next_attempt_at),
                waiting_for=self.waiting_for,
            )
        elif self.recovery_required:
            health.update(state="unavailable", reason="recovery_required")
        return health

    # --- stops --------------------------------------------------------------------------------------------------

    async def stop_member(self, name: str, cause: str, *, within: float | None = None) -> bool:
        """The one stop of the member's current object; True when its processes are proven gone.

        A second caller for the same object waits for the same stop and hears its answer; with nothing running,
        the last stop's answer stands (True when there was none). ``within`` bounds the answer, never the stop:
        past it the caller hears False, the stop goes on, and :meth:`stop` does not wait for it again."""
        member = MEMBERS[name]
        current = member.current()
        entry = self._stops.get(name)
        if entry is not None and (current is None or entry[0] is current):
            task = entry[1]
        elif current is None:
            return True
        else:
            task = asyncio.ensure_future(self._run_stop(member, cause))
            task.set_name(f"worker-group-stop-{name}")
            self._stops[name] = (current, task)
        if within is not None:
            done, _ = await asyncio.wait({task}, timeout=within)
            if task not in done:
                self._exhausted.add(name)
                return False
            return _answer(task)
        try:
            return await asyncio.shield(task)  # a cancelled caller never cancels the stop it waits for
        except asyncio.CancelledError:
            if task.cancelled():
                return False
            raise

    async def _run_stop(self, member: Member, cause: str) -> bool:
        began = time.monotonic()
        try:
            proven = bool(await member.stop(cause))
        except Exception:
            logger.warning("Worker group: %s stop failed; its end is not proven", member.name, exc_info=True)
            proven = False
        logger.info(
            "Worker group: %s stopped proven=%s in %.1fs (cause=%s)",
            member.name,
            proven,
            time.monotonic() - began,
            cause,
        )
        return proven

    async def stop(self, cause: str) -> dict[str, bool]:
        """Stop every member in the stop order. Never halts on an unproven answer: the broker always stops. A
        member that answered already is not stopped again, one whose bounded stop ran out is not waited for."""
        results: dict[str, bool] = {}
        for name in STOP_ORDER:
            if name in self._exhausted:
                entry = self._stops.get(name)
                results[name] = entry is not None and entry[1].done() and _answer(entry[1])
                continue
            results[name] = await self.stop_member(name, cause)
        return results

    def reset_for_tests(self) -> None:
        self.__init__()


group = WorkerGroup()
