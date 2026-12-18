"""The worker group: one registry starts and stops every worker on the shared broker (worker group spec §1).

Most tests replace ``MEMBERS`` with fakes that write into one journal; the member callbacks of the real registry
are tested against monkeypatched module functions."""

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.app.services import worker_group
from backend.app.services.worker_group import START_ORDER, STOP_ORDER, Member, StartContext, WorkerGroup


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
            if name in self.start_gates:
                await self.start_gates[name].wait()
            if name in self.start_errors:
                raise self.start_errors[name]
            self.objects[name] = object()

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
