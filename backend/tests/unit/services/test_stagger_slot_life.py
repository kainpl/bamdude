"""A stagger place belongs to one attempt: from the leave to start, through the upload, to a warm bed."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.app.services import print_scheduler as ps, stagger_gate
from backend.app.services.print_scheduler import PrintScheduler
from backend.app.services.stagger_groups import StaggerGroupResolver

INTERVAL = 300
BOTH_MODES = pytest.mark.parametrize("wait_for_bed", [True, False], ids=["waits-for-bed", "interval-only"])


class _Farm:
    """A clock and what each printer shows."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.shown: dict[int, SimpleNamespace] = {}

    def show(self, printer_id: int, state: str, bed: float = 25, target: float = 0) -> None:
        self.shown[printer_id] = SimpleNamespace(
            state=state, connected=True, temperatures={"bed": bed, "bed_target": target}
        )

    def get_status(self, printer_id: int):
        return self.shown.get(printer_id)

    def get_printer(self, printer_id: int):
        return SimpleNamespace(name=f"P{printer_id}")


@pytest.fixture
def farm(monkeypatch):
    farm = _Farm()
    monkeypatch.setattr(stagger_gate, "printer_manager", farm)
    monkeypatch.setattr(ps, "printer_manager", farm)
    monkeypatch.setattr(stagger_gate.time, "monotonic", lambda: farm.now)
    monkeypatch.setattr(ps.ws_manager, "send_stagger_changed", AsyncMock())
    return farm


@pytest.fixture
def scheduler(farm):
    return PrintScheduler()


def _holders(scheduler, wait_for_bed: bool) -> list[int]:
    scheduler.stagger.refresh(wait_for_bed)
    return [s.printer_id for s in scheduler.stagger.slots]


@BOTH_MODES
def test_a_long_upload_keeps_the_place(scheduler, farm, wait_for_bed):
    farm.show(1, "FINISH")
    scheduler.stagger.prepare(1, "a", INTERVAL)
    for _ in range(12):
        farm.now += 60
        assert _holders(scheduler, wait_for_bed) == [1]


@BOTH_MODES
@pytest.mark.parametrize("interval", [0, 60, INTERVAL])
def test_a_slow_answer_keeps_the_place(scheduler, farm, wait_for_bed, interval):
    """Four minutes of upload, then an H2D Pro that leaves FINISH 250 s after its command."""
    farm.show(1, "FINISH")
    gate = scheduler.stagger

    def nobody_else():
        gate.refresh(wait_for_bed)
        assert gate.peek(2, StaggerGroupResolver.global_only(), 1), (
            f"printer 2 got the place at {farm.now - 1000:.0f} s"
        )

    gate.prepare(1, "a", interval)
    farm.now += 240
    gate.commanded(1, "a", interval)
    for _ in range(250):
        farm.now += 1
        nobody_else()
        assert gate.heats(gate.slots[0], wait_for_bed)
        assert gate.seconds_to_free(gate.slots[0], wait_for_bed) == interval
    farm.show(1, "PREPARE", bed=30, target=60)
    farm.now += 2  # it runs, and our wait has not looked yet
    nobody_else()
    gate.answered(1, "a", interval)
    gate.end("a")
    for _ in range(interval - 1):  # the heating it now begins is counted in full
        farm.now += 1
        nobody_else()


@BOTH_MODES
@pytest.mark.parametrize("echo", [3, 30, None], ids=["echo-at-3s", "echo-at-30s", "no-echo"])
@pytest.mark.parametrize("starts", [100, 170, 200, 210])
@pytest.mark.parametrize("interval", [60, 180, INTERVAL])
async def test_a_late_start_never_finds_its_place_given_away(
    scheduler, farm, monkeypatch, wait_for_bed, echo, starts, interval
):
    """The real wait for the answer: it may give up at 90 or 183 s, before a slow H2D Pro leaves FINISH."""
    from backend.app.services import background_dispatch as bd

    farm.show(1, "FINISH")
    gate = scheduler.stagger
    gate.commanded(1, "a", interval)
    sent = farm.now

    def step(seconds: float) -> None:
        for _ in range(int(seconds)):
            farm.now += 1
            if farm.now - sent >= starts:
                farm.show(1, "PREPARE", bed=30, target=60)
            gate.refresh(wait_for_bed)
            assert gate.peek(2, StaggerGroupResolver.global_only(), 1), (
                f"free {farm.now - sent:.0f} s after the command"
            )

    async def sleep(seconds):
        step(seconds)

    def status(_printer_id):
        now = farm.now - sent
        return SimpleNamespace(
            state="PREPARE" if now >= starts else "FINISH",
            subtask_id="new" if echo is not None and now >= echo else "old",
            gcode_file=None,
            hms_errors=[],
        )

    monkeypatch.setattr(bd, "time", SimpleNamespace(monotonic=lambda: farm.now))
    monkeypatch.setattr(bd, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(bd, "printer_manager", SimpleNamespace(get_status=status, get_client=lambda _p: None))

    answer = await bd.BackgroundDispatchService._await_print_response(1, "P", "FINISH", pre_subtask_id="old")
    if answer == bd.RESPONSE_ACCEPTED:
        gate.answered(1, "a", interval)
    gate.end("a")
    step(max(0, sent + starts + 20 - farm.now))  # 20 s of PREPARE, which nobody reports to the gate
    gate.observed(1, interval)  # RUNNING: the printer reports its print, whoever still waits for it
    step(interval - 5)


@BOTH_MODES
def test_a_start_nobody_answered_gives_its_place_back_once_we_stop_waiting(scheduler, farm, wait_for_bed):
    farm.show(1, "FINISH")
    gate = scheduler.stagger
    gate.commanded(1, "a", INTERVAL)
    farm.now += 270
    assert _holders(scheduler, wait_for_bed) == [1]
    assert gate.end("a") is False
    assert _holders(scheduler, wait_for_bed) == []
    farm.show(1, "PREPARE", bed=30, target=60)  # it starts after all, seen on the printer itself
    gate.observed(1, INTERVAL)
    assert _holders(scheduler, wait_for_bed) == [1]


def test_a_place_seen_on_the_printer_counts_from_then_though_no_pass_looks(scheduler, farm):
    """A crash-start pause holds the farm for 20 minutes: the interval does not begin at its release."""
    farm.show(1, "RUNNING", bed=60, target=60)
    scheduler.stagger.observed(1, INTERVAL)
    farm.now += 1200
    assert _holders(scheduler, False) == []


def test_only_its_own_preheat_is_told_apart(scheduler, farm):
    """The stage tells the gate by the attempt its job carries."""
    scheduler.stagger.prepare(1, "a", INTERVAL)
    scheduler.stagger.preheating("b")
    assert scheduler.stagger.slots[0].preheating_since is None
    scheduler.stagger.preheating("a")
    assert scheduler.stagger.slots[0].preheating_since == farm.now


@BOTH_MODES
def test_a_bed_warmed_by_this_attempts_preheat_takes_no_second_place(scheduler, farm, wait_for_bed):
    farm.show(1, "FINISH")
    gate = scheduler.stagger
    gate.prepare(1, "a", INTERVAL)
    gate.preheating("a")
    farm.now += 120
    farm.show(1, "FINISH", bed=60, target=60)
    assert _holders(scheduler, wait_for_bed) == [1]
    farm.now += INTERVAL
    assert _holders(scheduler, wait_for_bed) == []  # the soak goes on, the heating is over
    gate.commanded(1, "a", INTERVAL)
    farm.show(1, "PREPARE", bed=60, target=60)
    gate.observed(1, INTERVAL)
    gate.answered(1, "a", INTERVAL)
    assert _holders(scheduler, wait_for_bed) == []


@BOTH_MODES
def test_a_warm_bed_counts_its_interval_out_instead_of_starting_a_new_one(scheduler, farm, wait_for_bed):
    farm.show(1, "FINISH")
    gate = scheduler.stagger
    gate.prepare(1, "a", INTERVAL)
    gate.preheating("a")
    farm.now += 120
    farm.show(1, "FINISH", bed=60, target=60)
    gate.refresh(wait_for_bed)
    farm.now += INTERVAL - 10
    gate.commanded(1, "a", INTERVAL)
    gate.answered(1, "a", INTERVAL)
    gate.end("a")  # the attempt succeeded: its place stays for what is left of the interval
    assert _holders(scheduler, wait_for_bed) == [1]
    farm.now += 10
    assert _holders(scheduler, wait_for_bed) == []


@BOTH_MODES
def test_a_bed_warmed_between_two_passes_is_seen_at_the_command(scheduler, farm, wait_for_bed):
    farm.show(1, "FINISH")
    gate = scheduler.stagger
    gate.prepare(1, "a", INTERVAL)
    gate.preheating("a")
    farm.now += 60
    farm.show(1, "FINISH", bed=60, target=60)
    gate.commanded(1, "a", INTERVAL)
    farm.now += INTERVAL
    assert _holders(scheduler, wait_for_bed) == []


@BOTH_MODES
def test_a_hot_bed_of_the_previous_print_is_no_preheat(scheduler, farm, wait_for_bed):
    farm.show(1, "FINISH", bed=60, target=60)
    gate = scheduler.stagger
    gate.prepare(1, "a", INTERVAL)
    farm.now += 5
    assert _holders(scheduler, wait_for_bed) == [1]
    gate.preheating("a")
    farm.now += 2  # the target it shows may still be the old one
    gate.commanded(1, "a", INTERVAL)
    assert gate.slots[0].warm is False
    farm.now += INTERVAL - 1
    farm.show(1, "RUNNING", bed=40, target=100)
    assert _holders(scheduler, wait_for_bed) == [1]


@BOTH_MODES
def test_a_preparing_place_shows_its_full_interval(scheduler, farm, wait_for_bed):
    farm.show(1, "FINISH")
    scheduler.stagger.prepare(1, "a", INTERVAL)
    farm.now += 200
    slot = scheduler.stagger.slots[0]
    assert scheduler.stagger.heats(slot, wait_for_bed) is True
    assert scheduler.stagger.seconds_to_free(slot, wait_for_bed) == INTERVAL


def test_a_late_end_leaves_the_next_attempts_place(scheduler, farm):
    gate = scheduler.stagger
    gate.prepare(1, "a", INTERVAL)
    gate.prepare(1, "b", INTERVAL)
    assert gate.end("a") is False
    assert [s.attempt for s in gate.slots] == ["b"]
    assert gate.end("b") is True
    assert gate.slots == []


def test_the_end_of_a_started_attempt_leaves_its_place(scheduler, farm):
    scheduler.stagger.prepare(1, "a", INTERVAL)
    scheduler.stagger.commanded(1, "a", INTERVAL)
    assert scheduler.stagger.end("a") is False
    assert len(scheduler.stagger.slots) == 1


def test_a_print_started_on_the_screen_meanwhile_owns_the_place(scheduler, farm):
    gate = scheduler.stagger
    gate.prepare(1, "a", INTERVAL)
    gate.observed(1, INTERVAL)
    assert gate.end("a") is False
    assert [s.printer_id for s in gate.slots] == [1]


# ── the direct print's wait ──────────────────────────────────────────────────


def _wired(scheduler, settings, printer=None):
    """The scheduler's reads, answered in memory."""
    return (
        patch.object(ps, "async_session"),
        patch.object(scheduler, "_get_stagger_settings", settings),
        patch.object(scheduler, "_get_printer", AsyncMock(return_value=printer)),
        patch.object(scheduler, "_load_stagger_resolver", AsyncMock(return_value=StaggerGroupResolver.global_only())),
    )


async def _acquire(scheduler, printer_id, *, settings, tries=5, cancelled=lambda: False, printer=None, sleep=None):
    left = tries

    async def _sleep(_seconds):
        nonlocal left
        left -= 1
        if sleep is not None:
            sleep()
        if left <= 0:
            raise TimeoutError("still waiting")

    a, b, c, d = _wired(scheduler, settings, printer)
    with a, b, c, d, patch.object(ps.asyncio, "sleep", _sleep):
        return await scheduler.acquire_stagger_slot(printer_id, f"direct-{printer_id}", cancelled=cancelled)


async def test_a_direct_print_on_the_previous_prints_place_takes_its_own(scheduler, farm):
    farm.show(1, "FINISH")
    scheduler.stagger.commanded(1, "previous", INTERVAL)
    assert await _acquire(scheduler, 1, settings=AsyncMock(return_value=(True, 1, INTERVAL, True))) is True
    assert [(s.printer_id, s.attempt, s.commanded) for s in scheduler.stagger.slots] == [(1, "direct-1", False)]


async def test_it_asks_for_room_even_while_the_previous_place_stands(scheduler, farm):
    farm.show(1, "FINISH")
    farm.show(2, "RUNNING", bed=30, target=60)
    scheduler.stagger.commanded(1, "previous", INTERVAL)
    scheduler.stagger.commanded(2, "other", INTERVAL)
    with pytest.raises(TimeoutError):
        await _acquire(scheduler, 1, settings=AsyncMock(return_value=(True, 1, INTERVAL, True)))


async def test_a_cancel_reaches_a_direct_print_that_waits_for_room(scheduler, farm):
    farm.show(2, "RUNNING", bed=30, target=60)
    scheduler.stagger.commanded(2, "other", INTERVAL)
    asked = False

    def cancel():
        nonlocal asked
        asked = True

    got = await _acquire(
        scheduler, 1, settings=AsyncMock(return_value=(True, 1, INTERVAL, True)), cancelled=lambda: asked, sleep=cancel
    )
    assert got is False
    assert [s.printer_id for s in scheduler.stagger.slots] == [2]


@pytest.mark.parametrize(
    "later", [(False, 0, 0, False), (True, 2, INTERVAL, True)], ids=["switched-off", "limit-raised"]
)
async def test_a_waiting_direct_print_sees_new_settings(scheduler, farm, later):
    farm.show(2, "RUNNING", bed=30, target=60)
    scheduler.stagger.commanded(2, "other", INTERVAL)
    assert await _acquire(scheduler, 1, settings=AsyncMock(side_effect=[(True, 1, INTERVAL, True), later])) is True


async def test_the_direct_place_counts_the_printers_own_interval(scheduler, farm):
    printer = SimpleNamespace(stagger_interval_minutes=12)
    await _acquire(scheduler, 1, settings=AsyncMock(return_value=(True, 1, INTERVAL, True)), printer=printer)
    assert scheduler.stagger.slots[0].interval_seconds == 720


async def test_a_settings_read_that_fails_after_the_command_keeps_the_place(scheduler, farm):
    farm.show(1, "FINISH")
    scheduler.stagger.prepare(1, "a", 720)
    with patch.object(ps, "async_session", side_effect=RuntimeError("no database")):
        await scheduler.stagger_commanded(1, "a")
    assert [(s.commanded, s.interval_seconds) for s in scheduler.stagger.slots] == [(True, 720)]


# ── every exit of an attempt ─────────────────────────────────────────────────


@pytest.mark.parametrize("raised", [None, RuntimeError("boom")])
async def test_a_queued_attempt_gives_its_place_back_however_it_ends(scheduler, farm, raised):
    scheduler.stagger.prepare(1, "a", INTERVAL)
    with patch.object(scheduler, "_dispatch_queued_attempt", AsyncMock(side_effect=raised)):
        if raised is None:
            await scheduler._dispatch_and_finalize(stagger_attempt="a")
        else:
            with pytest.raises(RuntimeError):
                await scheduler._dispatch_and_finalize(stagger_attempt="a")
    assert scheduler.stagger.slots == []


@pytest.mark.parametrize("exit_", ["cancelled", "deferred", "raised", "returned"])
async def test_a_direct_attempt_gives_its_place_back_however_it_ends(farm, monkeypatch, exit_):
    from backend.app.services import background_dispatch as bd
    from backend.app.services.filament_routing import RoutingDeferred

    scheduler = PrintScheduler()
    monkeypatch.setattr(ps, "scheduler", scheduler)
    service = bd.BackgroundDispatchService()
    for name in ("_release_direct_claim", "_mark_job_cancelled", "_mark_job_finished", "_close_execution_archive"):
        monkeypatch.setattr(service, name, AsyncMock())
    monkeypatch.setattr(service, "_handle_routing_deferred", AsyncMock())
    monkeypatch.setattr(bd, "report_failure_if_unwatched", AsyncMock())
    job = bd.PrintDispatchJob(
        id=1, kind="reprint_archive", source_id=1, source_name="a.3mf", printer_id=1, printer_name="P1"
    )
    ends = {
        "cancelled": bd.DispatchJobCancelled("cancelled"),
        "deferred": RoutingDeferred("dispatch_claim_changed"),
        "raised": RuntimeError("upload failed"),
        "returned": None,
    }

    async def run(running):
        scheduler.stagger.prepare(1, running.stagger_attempt, INTERVAL)
        if ends[exit_] is not None:
            raise ends[exit_]

    monkeypatch.setattr(service, "_process_job", run)
    await service._run_active_job(job)
    assert scheduler.stagger.slots == []
