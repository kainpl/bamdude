"""The worker group: one registry starts and stops every worker on the shared broker (worker group spec §1).

Most tests replace ``MEMBERS`` with fakes that write into one journal; the member callbacks of the real registry
are tested against monkeypatched module functions."""

import asyncio
import inspect
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.app.services import worker_group
from backend.app.services.worker_group import START_ORDER, STOP_ORDER, Member, StartContext, WorkerGroup


class FakeServer:
    """nats-server as the supervision sees it: a pid and an exit status the test sets."""

    def __init__(self):
        self.pid = 4242
        self.returncode = None
        self.log_path = "nats-server.log"


class Fakes:
    """Fake members: each start creates the member's object, each stop answers what the test set."""

    def __init__(self, group: WorkerGroup):
        self.group = group
        self.journal: list[tuple[str, str]] = []
        self.objects: dict[str, object | None] = dict.fromkeys(START_ORDER)
        self.answers: dict[str, bool] = dict.fromkeys(START_ORDER, True)
        self.start_errors: dict[str, BaseException] = {}
        self.stop_gates: dict[str, asyncio.Event] = {}
        self.start_gates: dict[str, asyncio.Event] = {}
        self.stop_calls: dict[str, int] = dict.fromkeys(START_ORDER, 0)
        self.locked_at_start: list[bool] = []

    def members(self) -> dict[str, Member]:
        return {name: self._member(name) for name in START_ORDER}

    def _member(self, name: str) -> Member:
        async def start(ctx: StartContext) -> None:
            self.locked_at_start.append(self.group.lock.locked())
            self.journal.append(("start", name))
            if name in self.start_errors:
                raise self.start_errors[name]
            # the object first, as a real member publishes its runtime before it awaits anything
            self.objects[name] = SimpleNamespace(server=FakeServer()) if name == "broker" else object()
            if name in self.start_gates:
                await self.start_gates[name].wait()

        async def stop(cause: str) -> bool:
            self.stop_calls[name] += 1
            self.journal.append(("stop", name))
            if name in self.stop_gates:
                await self.stop_gates[name].wait()
            proven = self.answers[name]
            if proven:
                self.objects[name] = None
            return proven

        return Member(
            name=name,
            modules=(),
            health_field=name,
            start=start,
            stop=stop,
            current=lambda: self.objects[name],
            health=lambda: {"state": "ready", "reason": None},
        )

    def started(self) -> list[str]:
        return [name for kind, name in self.journal if kind == "start"]

    def stopped(self) -> list[str]:
        return [name for kind, name in self.journal if kind == "stop"]


@pytest.fixture
def group():
    return WorkerGroup()


@pytest.fixture
def fakes(group, monkeypatch):
    fakes = Fakes(group)
    monkeypatch.setattr(worker_group, "MEMBERS", fakes.members())
    return fakes


async def _start(group, tmp_path, first=True):
    await group.start(tmp_path, tmp_path, first=first)


def test_orders_are_the_specs():
    assert START_ORDER == (
        "broker",
        "preview",
        "library_preview_jobs",
        "analysis",
        "assembly",
        "library_file",
        "part_render",
    )
    assert STOP_ORDER == (
        "part_render",
        "library_preview_jobs",
        "preview",
        "library_file",
        "assembly",
        "analysis",
        "broker",
    )
    assert set(worker_group.MEMBERS) == set(START_ORDER) == set(STOP_ORDER)


async def test_start_runs_members_in_start_order_under_the_lock(group, fakes, tmp_path):
    await _start(group, tmp_path)
    assert fakes.started() == list(START_ORDER)
    assert all(fakes.locked_at_start)
    assert not group.lock.locked()


async def test_stop_walks_stop_order_and_never_halts(group, fakes, tmp_path):
    await _start(group, tmp_path)
    fakes.answers["assembly"] = False
    results = await group.stop("shutdown")
    assert fakes.stopped() == list(STOP_ORDER)
    assert results["assembly"] is False
    assert all(results[name] for name in STOP_ORDER if name != "assembly")


async def test_stops_never_take_the_lock(group, fakes, tmp_path):
    await _start(group, tmp_path)
    async with group.lock:
        assert await asyncio.wait_for(group.stop_member("analysis", "restore"), 1) is True
        await asyncio.wait_for(group.stop("shutdown"), 1)


async def test_one_stop_task_per_object(group, fakes, tmp_path):
    await _start(group, tmp_path)
    fakes.stop_gates["analysis"] = gate = asyncio.Event()
    first = asyncio.create_task(group.stop_member("analysis", "restore"))
    second = asyncio.create_task(group.stop_member("analysis", "shutdown"))
    await asyncio.sleep(0.05)
    gate.set()
    assert await first is True and await second is True
    assert fakes.stop_calls["analysis"] == 1


async def test_an_unproven_stop_answers_again_without_a_second_stop(group, fakes, tmp_path):
    await _start(group, tmp_path)
    fakes.answers["assembly"] = False
    assert await group.stop_member("assembly", "broker_lost") is False
    assert await group.stop_member("assembly", "restore") is False
    assert fakes.stop_calls["assembly"] == 1


async def test_a_cancelled_caller_does_not_cancel_the_stop(group, fakes, tmp_path):
    await _start(group, tmp_path)
    fakes.stop_gates["preview"] = gate = asyncio.Event()
    caller = asyncio.create_task(group.stop_member("preview", "shutdown"))
    await asyncio.sleep(0.05)
    caller.cancel()
    await asyncio.gather(caller, return_exceptions=True)
    gate.set()
    assert await group.stop_member("preview", "shutdown") is True
    assert fakes.stop_calls["preview"] == 1


async def test_within_answers_false_and_late_stop_does_not_wait_again(group, fakes, tmp_path):
    await _start(group, tmp_path)
    fakes.stop_gates["preview"] = gate = asyncio.Event()
    assert await group.stop_member("preview", "shutdown", within=0.05) is False
    results = await asyncio.wait_for(group.stop("shutdown"), 1)
    assert results["preview"] is False
    assert fakes.stop_calls["preview"] == 1
    gate.set()
    await asyncio.sleep(0)


async def test_a_member_that_already_answered_is_not_waited_for_again(group, fakes, tmp_path):
    await _start(group, tmp_path)
    assert await group.stop_member("part_render", "shutdown") is True
    await group.stop("shutdown")
    assert fakes.stop_calls["part_render"] == 1


async def test_failed_member_start_does_not_fail_the_group(group, fakes, tmp_path):
    fakes.start_errors["assembly"] = RuntimeError("no packing child")
    await _start(group, tmp_path)
    assert fakes.started() == list(START_ORDER)


async def test_a_blocked_member_is_never_started(group, fakes, tmp_path):
    group.blocked.add("assembly")
    await _start(group, tmp_path)
    assert "assembly" not in fakes.started()


async def test_a_closed_group_starts_nothing(group, fakes, tmp_path):
    group.closed = True
    await _start(group, tmp_path)
    assert fakes.started() == []


# --- the real registry's member callbacks ---------------------------------------------------------------------


def _ctx(tmp_path, first):
    return StartContext(base=tmp_path, app_dir=tmp_path, first=first)


@pytest.mark.parametrize("first", [True, False])
async def test_library_file_reopens_uploads_only_on_first_start(monkeypatch, tmp_path, first):
    from backend.app.services import library_file_runtime, queue_sources

    owner = SimpleNamespace(reopen=Mock())
    monkeypatch.setattr(library_file_runtime, "upload_writes", owner)
    monkeypatch.setattr(library_file_runtime, "start_library_file_runtime", AsyncMock())
    monkeypatch.setattr(queue_sources, "wake_describer", Mock())
    await worker_group.MEMBERS["library_file"].start(_ctx(tmp_path, first))
    assert owner.reopen.call_count == int(first)


@pytest.mark.parametrize("first", [True, False])
async def test_wake_describer_after_each_library_file_start(monkeypatch, tmp_path, first):
    from backend.app.services import library_file_runtime, queue_sources

    monkeypatch.setattr(library_file_runtime, "upload_writes", SimpleNamespace(reopen=Mock()))
    monkeypatch.setattr(library_file_runtime, "start_library_file_runtime", AsyncMock())
    wake = Mock()
    monkeypatch.setattr(queue_sources, "wake_describer", wake)
    await worker_group.MEMBERS["library_file"].start(_ctx(tmp_path, first))
    wake.assert_called_once_with()


async def test_a_library_file_start_that_failed_wakes_nobody(monkeypatch, tmp_path):
    from backend.app.services import library_file_runtime, queue_sources

    monkeypatch.setattr(library_file_runtime, "start_library_file_runtime", AsyncMock(side_effect=RuntimeError()))
    wake = Mock()
    monkeypatch.setattr(queue_sources, "wake_describer", wake)
    await worker_group.MEMBERS["library_file"].start(_ctx(tmp_path, True))
    wake.assert_not_called()


@pytest.mark.parametrize(
    "first, unfinished, provision",
    [(True, False, True), (False, True, True), (False, False, False)],
)
async def test_part_render_provisions_on_first_and_when_unfinished(monkeypatch, tmp_path, first, unfinished, provision):
    from backend.app.services import part_render_runtime as prr, part_render_scheduler as prs

    monkeypatch.setattr(prr, "part_render_provisioning_unfinished", lambda: unfinished)
    monkeypatch.setattr(prs, "stop_part_render_scheduler", AsyncMock(return_value=True))
    monkeypatch.setattr(prr, "stop_part_render_runtime", AsyncMock())
    start = AsyncMock()
    monkeypatch.setattr(prs, "start_part_render", start)
    monkeypatch.setattr(worker_group, "_provision_owed", False)
    if not first:
        assert await worker_group.MEMBERS["part_render"].stop("broker_lost") is True
    await worker_group.MEMBERS["part_render"].start(_ctx(tmp_path, first))
    assert start.await_args.kwargs["provision"] is provision


async def test_part_render_start_resets_the_scheduler_first(monkeypatch, tmp_path):
    from backend.app.services import part_render_scheduler as prs

    seen = []

    async def start(base, app_dir, *, provision):
        seen.append(prs.scheduler)

    monkeypatch.setattr(prs, "scheduler", SimpleNamespace(stop=AsyncMock(return_value=True)))
    monkeypatch.setattr(prs, "start_part_render", start)
    await worker_group.MEMBERS["part_render"].start(_ctx(tmp_path, True))
    assert seen == [None]


async def test_broker_lost_stop_leaves_upload_writes_open(monkeypatch):
    from backend.app.services import library_file_runtime

    owner = library_file_runtime.UploadWriteOwner()
    monkeypatch.setattr(library_file_runtime, "upload_writes", owner)
    monkeypatch.setattr(library_file_runtime, "runtime", SimpleNamespace(stop=AsyncMock(), uncertain=False))
    assert await WorkerGroup().stop_member("library_file", "broker_lost") is True
    assert owner.closed is False


def test_expect_start_is_not_a_member():
    assert "expect_start" not in inspect.getsource(worker_group)


def test_every_member_names_its_modules_and_field():
    for name, member in worker_group.MEMBERS.items():
        assert member.name == name
        assert member.modules and all(module.startswith("backend.app.services.") for module in member.modules)
        assert member.health_field
    shared = [m for m in worker_group.MEMBERS.values() if m.health is None]
    assert [m.name for m in shared] == ["library_preview_jobs"]
    assert shared[0].health_field == "preview" and shared[0].shared_field_reason


async def test_a_refused_broker_start_logs_the_runbook_and_preview_reports_it(tmp_path, monkeypatch, caplog):
    """The shared broker's refusal names its closed reason code, its marker and the guide, never the token; the
    preview started after it says recovery_required."""
    from embedded_nats import RecoveryRequired

    from backend.app.services import local_worker_broker, preview_runtime

    marker = tmp_path / "managed-runtime.json"
    refusal = RecoveryRequired("secret-token-must-not-be-exposed", reason="lease_identity_changed", marker_path=marker)
    monkeypatch.setattr(local_worker_broker.LocalWorkerBroker, "start", AsyncMock(side_effect=refusal))
    monkeypatch.setattr(local_worker_broker, "_owner", None)
    monkeypatch.setattr(local_worker_broker, "_start_failure", None)
    monkeypatch.setattr(preview_runtime, "runtime", None)
    monkeypatch.setattr(preview_runtime, "_stopping", None)
    with pytest.raises(RecoveryRequired):
        await worker_group.MEMBERS["broker"].start(_ctx(tmp_path, True))
    await preview_runtime.start_preview_runtime(tmp_path)
    health = preview_runtime.get_preview_health()
    assert health.reason == "recovery_required" and health.recovery_required
    assert "reason=lease_identity_changed" in caplog.text
    assert str(marker) in caplog.text
    assert preview_runtime.RECOVERY_GUIDE in caplog.text
    assert "secret-token" not in caplog.text


async def test_preview_start_without_a_broker_is_startup_failed(tmp_path, monkeypatch):
    from backend.app.services import local_worker_broker, preview_runtime

    monkeypatch.setattr(local_worker_broker, "_owner", None)
    monkeypatch.setattr(local_worker_broker, "_start_failure", "startup_failed")
    monkeypatch.setattr(preview_runtime, "runtime", None)
    monkeypatch.setattr(preview_runtime, "_stopping", None)
    await preview_runtime.start_preview_runtime(tmp_path)
    assert preview_runtime.get_preview_health().reason == "startup_failed"


def test_preview_never_starts_a_broker_of_its_own():
    from backend.app.services import preview_runtime

    assert "start_local_worker_broker" not in inspect.getsource(preview_runtime)


# --- supervision: the watch, the restart cycle, close() (worker group spec §2, §3) --------------------------------


@pytest.fixture(autouse=True)
def _isolated_listener(monkeypatch):
    from backend.app.services import local_worker_broker

    monkeypatch.setattr(local_worker_broker, "_loss_listener", None)
    monkeypatch.setattr(worker_group, "_POLL_SECONDS", 0.01)


@pytest.fixture
def clock(monkeypatch):
    """A fake clock and sleep for the cycle: every sleep is recorded and advances the clock at once."""
    state = SimpleNamespace(now=1000.0, sleeps=[], during=[], hook=None)

    async def sleep(seconds):
        state.sleeps.append(seconds)
        state.during.append(SimpleNamespace(paused_until=None))
        if state.hook is not None:
            await state.hook(seconds)
        state.now += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(worker_group, "_monotonic", lambda: state.now)
    monkeypatch.setattr(worker_group, "_sleep", sleep)
    return state


async def _until(predicate, seconds=3.0):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


def _lose(group, fakes, code=1):
    server = fakes.objects["broker"].server
    assert group.broker_lost(server) is True
    server.returncode = code
    return server


async def test_process_death_restarts_in_order(group, fakes, clock, tmp_path):
    await _start(group, tmp_path)
    fakes.journal.clear()
    _lose(group, fakes)
    await _until(lambda: group.restarts == 1)
    assert fakes.stopped() == list(STOP_ORDER)
    assert fakes.started() == list(START_ORDER)
    assert clock.sleeps == [1]
    assert group.last_lost_at is not None and not group.restarting


async def test_still_running_does_nothing_until_it_exits(group, fakes, clock, tmp_path):
    await _start(group, tmp_path)
    fakes.journal.clear()
    server = fakes.objects["broker"].server
    assert group.broker_lost(server) is True
    await asyncio.sleep(0.1)  # ten polls
    assert fakes.journal == [] and group.restarts == 0
    server.returncode = 9
    await _until(lambda: group.restarts == 1)


async def test_foreign_stop_ends_the_watch(group, fakes, clock, tmp_path):
    await _start(group, tmp_path)
    group.broker_lost(fakes.objects["broker"].server)
    assert await group.stop_member("broker", "shutdown") is True
    await _until(lambda: group._watcher.done())
    assert group._cycle is None and group.restarts == 0


async def test_close_during_watch_ends_it_and_leaves_no_thread(group, fakes, clock, tmp_path):
    await _start(group, tmp_path)
    threads = threading.active_count()
    group.broker_lost(fakes.objects["broker"].server)
    assert await group.close("shutdown", within=1) is True
    await _until(lambda: group._watcher.done())
    assert threading.active_count() == threads
    assert group.broker_lost(fakes.objects["broker"].server) is False


async def test_late_proven_stop_is_success(group, fakes, clock, tmp_path):
    await _start(group, tmp_path)
    fakes.stop_gates["analysis"] = gate = asyncio.Event()
    _lose(group, fakes)
    await _until(lambda: group.waiting_for == "analysis")
    assert group.restarting
    gate.set()
    await _until(lambda: group.restarts == 1)
    assert group.blocked == set() and group.waiting_for is None


async def test_unproven_member_stop_blocks_only_that_member(group, fakes, clock, tmp_path, monkeypatch):
    notify = Mock()
    monkeypatch.setattr(group, "_notify", notify)
    await _start(group, tmp_path)
    fakes.answers["assembly"] = False
    fakes.journal.clear()
    _lose(group, fakes)
    await _until(lambda: group.restarts == 1)
    assert group.blocked == {"assembly"}
    assert "assembly" not in fakes.started()
    assert fakes.started() == [n for n in START_ORDER if n != "assembly"]
    fakes.journal.clear()
    _lose(group, fakes)
    await _until(lambda: group.restarts == 2)
    assert "assembly" not in fakes.started() and "assembly" not in fakes.stopped()
    notify.assert_called_once_with("worker_services_blocked", "assembly", "broker_restart_blocked")


async def test_unproven_broker_stop_blocks_the_group(group, fakes, clock, tmp_path, monkeypatch):
    notify = Mock()
    monkeypatch.setattr(group, "_notify", notify)
    await _start(group, tmp_path)
    fakes.answers["broker"] = False
    fakes.journal.clear()
    server = _lose(group, fakes)
    await _until(lambda: group.broker_blocked)
    await _until(lambda: group._cycle is not None and group._cycle.done())
    assert "broker" not in fakes.started() and group.restarts == 0
    assert group.broker_lost(server) is False
    notify.assert_called_once_with("worker_services_blocked", "broker", "restart_blocked")


async def test_recovery_required_is_not_retried(group, fakes, clock, tmp_path, monkeypatch):
    from embedded_nats import RecoveryRequired

    notify = Mock()
    monkeypatch.setattr(group, "_notify", notify)
    await _start(group, tmp_path)
    fakes.start_errors["broker"] = RecoveryRequired("held", reason="lease_held", marker_path=tmp_path / "m.json")
    fakes.journal.clear()
    _lose(group, fakes)
    await _until(lambda: group._cycle is not None and group._cycle.done())
    assert fakes.started() == list(START_ORDER)  # one broker attempt, the rest started without a broker
    assert group.recovery_required and clock.sleeps == [1]
    notify.assert_called_once_with("worker_broker_recovery_required", "broker", "recovery_required")


def test_backoff_is_1_2_4_up_to_60():
    assert [worker_group._delay(n) for n in range(1, 9)] == [1, 2, 4, 8, 16, 32, 60, 60]


async def test_five_attempts_in_ten_minutes_pause(group, fakes, clock, tmp_path, monkeypatch):
    notify = Mock()
    monkeypatch.setattr(group, "_notify", notify)
    paused = []

    async def hook(seconds):
        paused.append((seconds, group.paused_until is not None))

    clock.hook = hook
    await _start(group, tmp_path)
    fakes.start_errors["broker"] = RuntimeError("no store")
    _lose(group, fakes)
    await _until(lambda: len(clock.sleeps) >= 7)
    await group.close("shutdown", within=1)
    assert clock.sleeps[:7] == [1, 2, 4, 8, 16, 600, 32]
    assert (600, True) in paused and all(flag is False for s, flag in paused if s != 600)
    notify.assert_not_called()


async def test_failed_first_broker_start_is_not_retried(group, fakes, clock, tmp_path):
    from backend.app.services import local_worker_broker

    fakes.start_errors["broker"] = RuntimeError("no store")
    await _start(group, tmp_path)
    assert fakes.started() == list(START_ORDER)
    assert group._watcher is None and group._cycle is None
    assert local_worker_broker._loss_listener is None


async def test_a_started_broker_is_watched(group, fakes, clock, tmp_path):
    from backend.app.services import local_worker_broker

    await _start(group, tmp_path)
    assert local_worker_broker._loss_listener == group.broker_lost


async def test_loss_during_cycle_runs_one_more_cycle(group, fakes, clock, tmp_path):
    await _start(group, tmp_path)
    fakes.journal.clear()
    _lose(group, fakes)
    fakes.start_gates["analysis"] = gate = asyncio.Event()
    await _until(lambda: ("start", "analysis") in fakes.journal)
    _lose(group, fakes)  # the new broker dies while the cycle still starts the members
    del fakes.start_gates["analysis"]
    gate.set()
    await _until(lambda: group.restarts == 2)
    for name in START_ORDER:
        assert fakes.started().count(name) == 2  # once per cycle, never beside a live one


async def test_loss_during_first_start_waits_for_the_lock(group, fakes, clock, tmp_path):
    fakes.start_gates["part_render"] = gate = asyncio.Event()
    first = asyncio.create_task(_start(group, tmp_path))
    await _until(lambda: ("start", "part_render") in fakes.journal)
    _lose(group, fakes)
    await asyncio.sleep(0.05)
    assert fakes.stopped() == []  # the cycle waits for the first start to let go of the lock
    del fakes.start_gates["part_render"]
    gate.set()
    await first
    await _until(lambda: group.restarts == 1)
    assert fakes.stopped() == list(STOP_ORDER)


async def test_close_during_pause_ends_at_once(group, fakes, tmp_path, monkeypatch):
    monkeypatch.setattr(worker_group, "_sleep", asyncio.sleep)  # a real 600 s pause
    await _start(group, tmp_path)
    group._attempts = [worker_group._monotonic()] * 5
    _lose(group, fakes)
    await _until(lambda: group.paused_until is not None)
    began = time.monotonic()
    assert await group.close("shutdown", within=1) is True
    assert time.monotonic() - began < 1


async def test_close_cancels_a_member_start_and_stops_it(group, fakes, clock, tmp_path):
    await _start(group, tmp_path)
    fakes.start_gates["analysis"] = asyncio.Event()  # never set: the start hangs like a stuck worker spawn
    fakes.journal.clear()
    _lose(group, fakes)
    await _until(lambda: ("start", "analysis") in fakes.journal)
    assert await group.close("restore", within=1) is True
    assert fakes.stopped()[-1] == "analysis"  # the cancelled start was stopped by the registry
    assert fakes.stop_calls["analysis"] == 2
    assert {"assembly", "library_file"}.isdisjoint(fakes.started()[fakes.started().index("analysis") :])
    assert group._overlaid == set() and not group.restarting


# --- the health signal: broker supervision state and the members' overlay (worker group spec §4) ---------------


async def test_broker_health_during_cycle(group, fakes, tmp_path):
    from datetime import datetime, timezone

    worker_group.MEMBERS["broker"] = replace_health(worker_group.MEMBERS["broker"], {"state": "ready", "reason": None})
    at = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
    group.restarts, group.last_lost_at, group.blocked = 2, at, {"part_render", "assembly"}
    group.restarting, group.attempt, group.next_attempt_at, group.waiting_for = True, 3, at, "analysis"
    health = group.member_health("broker")
    assert health["reason"] == "restarting" and health["state"] == "unavailable"
    assert health["attempt"] == 3 and health["next_attempt_at"] == at.isoformat()
    assert health["waiting_for"] == "analysis"
    assert health["restarts"] == 2 and health["last_lost_at"] == at.isoformat()
    assert health["blocked"] == ["assembly", "part_render"]
    group.paused_until = at
    health = group.member_health("broker")
    assert health["reason"] == "restart_paused" and health["until"] == at.isoformat()
    group.broker_blocked = True
    health = group.member_health("broker")
    assert (health["state"], health["reason"], health["blocked_by"]) == ("unavailable", "restart_blocked", "broker")
    for field in ("restarts", "last_lost_at", "blocked"):
        assert field in health


async def test_broker_health_without_supervision_is_the_brokers_own(group, fakes):
    worker_group.MEMBERS["broker"] = replace_health(worker_group.MEMBERS["broker"], {"state": "ready", "reason": None})
    assert group.member_health("broker") == {
        "state": "ready",
        "reason": None,
        "restarts": 0,
        "last_lost_at": None,
        "blocked": [],
    }
    group.recovery_required = True
    assert group.member_health("broker")["reason"] == "recovery_required"


def replace_health(member, raw):
    from dataclasses import replace

    return replace(member, health=lambda **kwargs: raw)


async def test_overlay_keeps_member_fields(group, fakes):
    raw = {"state": "ready", "reason": None, "transport": {"pending": 1}}
    worker_group.MEMBERS["analysis"] = replace_health(worker_group.MEMBERS["analysis"], raw)
    group._overlaid = {"analysis"}
    health = group.member_health("analysis")
    assert health == {"state": "unavailable", "reason": "broker_restarting", "transport": {"pending": 1}}
    assert raw["state"] == "ready"  # the member's own answer is not changed in place
    group._overlaid = set()
    group.blocked = {"analysis"}
    assert group.member_health("analysis")["reason"] == "broker_restart_blocked"


async def test_preview_overlay_is_a_valid_preview_health(group, fakes):
    from backend.app.schemas.system import PreviewHealth

    own = PreviewHealth(state="ready", runtime_dir="x")
    worker_group.MEMBERS["preview"] = replace_health(worker_group.MEMBERS["preview"], own)
    group._overlaid = {"preview"}
    restarting = group.member_health("preview")
    assert isinstance(restarting, PreviewHealth)
    assert PreviewHealth.model_validate(restarting.model_dump()) == restarting
    assert (restarting.reason, restarting.recovery_required, restarting.runtime_dir) == (
        "broker_restarting",
        False,
        "x",
    )
    group._overlaid, group.blocked = set(), {"preview"}
    blocked = group.member_health("preview")
    assert blocked.reason == "broker_restart_blocked" and blocked.recovery_required is True


async def test_overlay_is_gone_after_close(group, fakes):
    raw = {"state": "ready", "reason": None}
    worker_group.MEMBERS["analysis"] = replace_health(worker_group.MEMBERS["analysis"], raw)
    group._overlaid, group.blocked = {"analysis"}, {"assembly"}
    worker_group.MEMBERS["assembly"] = replace_health(worker_group.MEMBERS["assembly"], raw)
    await group.close("test", within=1)
    assert group.member_health("analysis") == raw
    # only broker_restarting goes with close() (spec §3); a blocked member stays blocked until BamDude restarts
    assert group.member_health("assembly") == {"state": "unavailable", "reason": "broker_restart_blocked"}


@pytest.mark.parametrize("closed", [False, True])
async def test_every_member_reads_blocked_when_the_brokers_stop_is_unproven(group, fakes, closed):
    """An unproven broker stop blocks the whole group (spec §2): no member reads not_started (review r1, M3)."""
    raw = {"state": "unavailable", "reason": "not_started"}
    for name in START_ORDER[1:]:
        if worker_group.MEMBERS[name].health is not None and name != "preview":
            worker_group.MEMBERS[name] = replace_health(worker_group.MEMBERS[name], raw)
    group.broker_blocked = True
    if closed:
        await group.close("test", within=1)
    for name in START_ORDER[1:]:
        if worker_group.MEMBERS[name].health is None or name == "preview":
            continue
        assert group.member_health(name) == {"state": "unavailable", "reason": "broker_restart_blocked"}, name


async def test_member_health_passes_its_arguments(group, fakes):
    seen = {}

    def health(**kwargs):
        seen.update(kwargs)
        return {"state": "ready", "reason": None}

    from dataclasses import replace

    worker_group.MEMBERS["part_render"] = replace(worker_group.MEMBERS["part_render"], health=health)
    group.member_health("part_render", cached_only=True)
    assert seen == {"cached_only": True}


# --- the notices (worker group spec §5) --------------------------------------------------------------------------


@pytest.fixture
def delivered(monkeypatch):
    from backend.app.services import worker_group_notices

    calls = []

    async def deliver(event, member, reason_code, *, run_id, **kwargs):
        calls.append((event, member, reason_code, run_id))
        return True

    monkeypatch.setattr(worker_group_notices, "deliver", deliver)
    return calls


async def _settled(group):
    await asyncio.gather(*group._notice_tasks, return_exceptions=True)


async def test_recovery_required_notice_at_start_and_after_attempt_once_per_process(group, fakes, delivered, tmp_path):
    from embedded_nats import RecoveryRequired

    fakes.start_errors["broker"] = RecoveryRequired("held", reason="lease_held", marker_path=tmp_path / "m.json")
    await _start(group, tmp_path)
    group._notify("worker_broker_recovery_required", "broker", "recovery_required")
    await _settled(group)
    assert delivered == [("worker_broker_recovery_required", "broker", "recovery_required", group.run_id)]


async def test_each_blocked_member_is_its_own_notice(group, fakes, delivered):
    group._notify("worker_services_blocked", "assembly", "broker_restart_blocked")
    group._notify("worker_services_blocked", "library_file", "broker_restart_blocked")
    group._notify("worker_services_blocked", "assembly", "broker_restart_blocked")
    await _settled(group)
    assert [member for _, member, _, _ in delivered] == ["assembly", "library_file"]


async def test_paused_sends_nothing(group, fakes, clock, delivered, tmp_path):
    await _start(group, tmp_path)
    fakes.start_errors["broker"] = RuntimeError("no store")
    _lose(group, fakes)
    await _until(lambda: group.paused_until is not None)
    await group.close("shutdown", within=1)
    assert delivered == []


async def test_failed_delivery_does_not_stop_supervision(group, fakes, clock, tmp_path, monkeypatch):
    from backend.app.services import worker_group_notices

    async def deliver(*args, **kwargs):
        raise RuntimeError("inbox unavailable")

    monkeypatch.setattr(worker_group_notices, "deliver", deliver)
    await _start(group, tmp_path)
    fakes.answers["assembly"] = False
    fakes.journal.clear()
    _lose(group, fakes)
    await _until(lambda: group.restarts == 1)
    await _settled(group)
    assert fakes.started() == [n for n in START_ORDER if n != "assembly"]


async def test_close_cancels_a_notice_in_flight(group, fakes, monkeypatch):
    from backend.app.services import worker_group_notices

    gate = asyncio.Event()

    async def deliver(*args, **kwargs):
        await gate.wait()
        return True

    monkeypatch.setattr(worker_group_notices, "deliver", deliver)
    group._notify("worker_services_blocked", "assembly", "broker_restart_blocked")
    (task,) = group._notice_tasks
    await asyncio.sleep(0)
    await group.close("shutdown", within=1)
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
