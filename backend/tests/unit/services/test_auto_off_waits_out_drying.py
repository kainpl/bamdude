"""Auto-off never cuts power under an AMS drying cycle (upstream #3660).

A print that finishes while an AMS dries, a queue job's auto-off, or one
unit's drying finishing while another still dries: the off waits until no
unit dries, then the plug's delay, and only then switches the plug off.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import smart_plug_manager as spm
from backend.app.services.smart_plug_manager import SmartPlugManager

DRYING = {"dry_time": 600, "dry_status": 2}
COOLING = {"dry_time": 0, "dry_status": 3}
IDLE = {"dry_time": 0, "dry_status": 0}
# A look after BamDude switched the printer's mains plug off: out of sight,
# and its client says so until the printer is heard again.
CUT = object()


class _Late:
    """A frame the printer sent before BamDude's cut, handled after it: seen, and the cut stands."""

    def __init__(self, report):
        self.report = report


class _Printer:
    """The printer's AMS reports, one per look at its status; the last repeats.

    ``held`` is the last report its client still holds while the printer is
    out of sight, and how many seconds ago it arrived.
    """

    def __init__(self, *reports, held=None):
        self.reports = list(reports)
        self.offs: list[float] = []
        self.held = held
        self.cut = False

    def status(self, _printer_id):
        report = self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]
        if report is CUT:
            self.cut = True
            return None
        if report is None:
            return None
        if isinstance(report, _Late):
            report = report.report
        else:
            self.cut = False
        return SimpleNamespace(connected=True, raw_data={"ams": report}, temperatures={"nozzle": 20}, state="IDLE")

    def power_cut(self, _printer_id):
        return self.cut

    def peek(self, _printer_id):
        if self.held is None:
            return None, None, False
        units, seconds_ago = self.held
        state = SimpleNamespace(connected=False, raw_data={"ams": units}, last_ams_update=time.time() - seconds_ago)
        return state, None, True


def _target():
    return SimpleNamespace(id=1, plug_type="tasmota", printer_id=7, controls_printer_power=True)


@pytest.fixture
def run():
    """Run an off task with a printer and a clock that only counts."""

    async def _run(printer: _Printer, coro_factory):
        manager = SmartPlugManager()
        slept: list[float] = []
        service = MagicMock(turn_off=AsyncMock(side_effect=lambda _p: printer.offs.append(sum(slept)) or True))

        async def sleep(seconds):
            slept.append(seconds)

        with (
            patch.object(spm, "printer_manager") as pm,
            patch.object(spm.asyncio, "sleep", sleep),
            patch.object(manager, "_off_target", AsyncMock(return_value=_target())),
            patch.object(manager, "get_service_for_plug", AsyncMock(return_value=service)),
            patch.object(manager, "_mark_auto_off_executed", AsyncMock()),
            patch.object(manager, "_mark_auto_off_pending", AsyncMock()),
            patch.object(spm, "plug_switched", AsyncMock()),
        ):
            pm.get_status.side_effect = printer.status
            pm.peek_status.side_effect = printer.peek
            pm.power_cut_by_bamdude.side_effect = printer.power_cut
            pm.is_print_active.return_value = False
            await coro_factory(manager)
        return slept

    return _run


def _delayed(after_drying_seconds=300):
    return lambda m: m._delayed_off(1, "tasmota", 7, 300, after_drying_seconds=after_drying_seconds)


@pytest.mark.asyncio
async def test_without_drying_the_plug_goes_off_after_its_delay(run):
    printer = _Printer([IDLE])
    await run(printer, _delayed())
    assert printer.offs == [300]


@pytest.mark.asyncio
async def test_a_print_finished_during_drying_waits_for_it(run):
    # Drying for two more looks, then cooling (still a live cycle), then over.
    printer = _Printer([DRYING], [DRYING], [DRYING], [COOLING], [IDLE])
    await run(printer, _delayed(after_drying_seconds=300))
    # 300 s print delay, four 30 s looks while it dried and cooled, then the
    # 300 s after drying.
    assert printer.offs == [300 + 4 * 30 + 300]


@pytest.mark.asyncio
async def test_one_unit_still_drying_holds_the_off(run):
    # Unit 0 is done (its own drying-complete off), unit 1 still dries.
    printer = _Printer([IDLE, DRYING], [IDLE, DRYING], [IDLE, IDLE])
    await run(printer, _delayed(after_drying_seconds=0))
    assert printer.offs == [300 + 2 * 30]


@pytest.mark.asyncio
async def test_drying_that_starts_again_in_the_wait_after_it_is_waited_out(run):
    printer = _Printer([DRYING], [IDLE], [DRYING], [IDLE])
    await run(printer, _delayed(after_drying_seconds=60))
    # Each cycle that ends is followed by the delay.
    assert printer.offs == [300 + 30 + 60 + 30 + 60]


@pytest.mark.asyncio
async def test_a_parked_countdown_is_no_cycle(run):
    printer = _Printer([{"dry_time": 600, "dry_countdown_stalled": True}])
    await run(printer, _delayed())
    assert printer.offs == [300]


@pytest.mark.asyncio
async def test_a_printer_that_has_not_reported_is_given_a_while(run):
    # Just after a restart: no status yet, then a report with a cycle running.
    printer = _Printer(None, None, [DRYING], [IDLE])
    await run(printer, _delayed(after_drying_seconds=0))
    assert printer.offs == [300 + 2 * 30 + 30]


@pytest.mark.asyncio
async def test_a_printer_that_never_reports_is_switched_off_as_before(run):
    printer = _Printer(None)
    await run(printer, _delayed())
    assert printer.offs == [300 + spm._DRYING_UNKNOWN_WAIT_SECONDS]


@pytest.mark.asyncio
async def test_a_printer_out_of_sight_under_a_cycle_is_waited_for(run):
    # A ten-minute Wi-Fi drop in a ten-hour cycle: the plug stays on.
    printer = _Printer([DRYING], *([None] * 20), [IDLE])
    await run(printer, _delayed(after_drying_seconds=300))
    assert printer.offs == [300 + 30 + 20 * 30 + 300]


@pytest.mark.asyncio
async def test_short_drops_never_add_up_to_an_off(run):
    # Each drop used to spend the not-reported allowance, and the fifth one
    # switched the plug off under the cycle.
    printer = _Printer(*([[DRYING], None] * 6), [IDLE])
    await run(printer, _delayed(after_drying_seconds=0))
    assert printer.offs == [300 + 12 * 30]


@pytest.mark.asyncio
async def test_out_of_sight_past_the_cycle_s_own_countdown_goes_off(run):
    # Two minutes were left: once they and the slack are over, the printer is
    # given the not-reported allowance, then switched off as before.
    printer = _Printer([{"dry_time": 2, "dry_status": 2}], None)
    await run(printer, _delayed(after_drying_seconds=0))
    assert printer.offs == [300 + 30 + 2 * 60 + spm._DRYING_UNSEEN_SLACK_SECONDS + spm._DRYING_UNKNOWN_WAIT_SECONDS]


@pytest.mark.asyncio
async def test_a_printer_already_out_of_sight_under_a_cycle_is_waited_for(run):
    # The Wi-Fi dropped four minutes before the wait's first look, with twenty
    # minutes of a cycle left: the plug used to go off two minutes later.
    printer = _Printer(*([None] * 30), [IDLE], held=([{"dry_time": 20, "dry_status": 2}], 240.5))
    await run(printer, _delayed(after_drying_seconds=300))
    assert printer.offs == [300 + 30 * 30 + 300]


@pytest.mark.asyncio
async def test_out_of_sight_past_the_held_countdown_goes_off_as_before(run):
    # Twenty minutes were left, twenty-five minutes ago: only the not-reported
    # allowance is left to give.
    printer = _Printer(None, held=([{"dry_time": 20, "dry_status": 2}], 25 * 60 + 0.5))
    await run(printer, _delayed(after_drying_seconds=300))
    assert printer.offs == [300 + spm._DRYING_UNKNOWN_WAIT_SECONDS]


@pytest.mark.asyncio
async def test_a_printer_bamdude_switched_off_is_not_waited_for(run):
    # A person (or the schedule) switched the mains plug off in the off delay,
    # eight hours of a cycle left, and on again an hour later: the pending
    # off used to hold for the cut cycle and switch the printer off once more
    # after the On. An air-filter plug of the same printer stayed on as long.
    printer = _Printer(*([CUT] * 120), [IDLE], held=([{"dry_time": 480, "dry_status": 2}], 60.5))
    await run(printer, _delayed(after_drying_seconds=300))
    assert printer.offs == [300 + spm._DRYING_UNKNOWN_WAIT_SECONDS]


@pytest.mark.asyncio
async def test_a_cycle_the_wait_saw_and_bamdude_then_cut_is_not_waited_for(run):
    # The wait saw the cycle; BamDude switched the printer off under it. As
    # for any silent printer: the not-reported allowance, the drying delay, off.
    printer = _Printer([DRYING], [DRYING], CUT)
    await run(printer, _delayed(after_drying_seconds=300))
    assert printer.offs == [300 + 2 * 30 + spm._DRYING_UNKNOWN_WAIT_SECONDS + 300]


@pytest.mark.asyncio
async def test_a_frame_sent_before_the_cut_does_not_bring_the_wait_back(run):
    # A frame the printer sent before the power went shows the cycle once
    # more; then the dead link times out. The cut still stands, so the wait
    # goes on as for any silent printer instead of holding the cycle again.
    printer = _Printer([DRYING], CUT, _Late([DRYING]), None)
    await run(printer, _delayed(after_drying_seconds=300))
    # The look that saw the cycle, the late frame's look, the not-reported
    # allowance (spent at the cut and after the timeout), the drying delay.
    assert printer.offs == [300 + 30 + 30 + spm._DRYING_UNKNOWN_WAIT_SECONDS + 300]


@pytest.mark.asyncio
async def test_a_printer_heard_again_after_the_cut_is_waited_for_as_before(run):
    # Back on and drying again (a person started a cycle): seen, so waited out.
    printer = _Printer(CUT, [DRYING], None, [IDLE])
    await run(printer, _delayed(after_drying_seconds=0))
    assert printer.offs == [300 + 3 * 30]


def test_the_seconds_an_out_of_sight_printer_may_still_dry():
    with patch.object(spm, "printer_manager") as pm:
        for held, expected in (
            (None, 0),
            (([IDLE], 10.5), 0),
            (([{"dry_time": 600, "dry_countdown_stalled": True}], 10.5), 0),
            (([IDLE, {"dry_time": 20, "dry_status": 2}], 60.5), 20 * 60 + spm._DRYING_UNSEEN_SLACK_SECONDS - 60),
            (([COOLING], 0.5), 60 + spm._DRYING_UNSEEN_SLACK_SECONDS),
        ):
            pm.peek_status.side_effect = _Printer(None, held=held).peek
            assert spm._unseen_drying_seconds(7) == expected
        # A client that never had an AMS report: nothing to date a countdown by.
        pm.peek_status.side_effect = None
        pm.peek_status.return_value = (SimpleNamespace(raw_data={"ams": [DRYING]}, last_ams_update=0.0), None, True)
        assert spm._unseen_drying_seconds(7) == 0


def test_the_minutes_a_printer_may_still_dry():
    with patch.object(spm, "printer_manager") as pm:
        for units, expected in (
            ([IDLE], 0),
            ([IDLE, DRYING, {"dry_time": 90, "dry_status": 2}], 600),
            ([COOLING], 1),
            ([{"dry_time": 600, "dry_countdown_stalled": True}], 0),
        ):
            pm.get_status.return_value = SimpleNamespace(connected=True, raw_data={"ams": units})
            assert spm._printer_drying(7) == expected
        pm.get_status.return_value = SimpleNamespace(connected=False, raw_data={"ams": [DRYING]})
        assert spm._printer_drying(7) is None


@pytest.mark.asyncio
async def test_the_temperature_off_waits_for_drying_too(run):
    printer = _Printer([DRYING], [DRYING], [IDLE])
    slept = await run(printer, lambda m: m._temp_based_off(1, "tasmota", 7, 50, after_drying_seconds=0))
    assert len(printer.offs) == 1
    assert slept == [30]


@pytest.mark.asyncio
async def test_a_print_start_cancels_a_postponed_off():
    manager = SmartPlugManager()
    plug = MagicMock(
        id=1,
        plug_type="tasmota",
        off_delay_mode="time",
        off_delay_minutes=0,
        auto_off_after_drying=False,
        off_delay_after_drying_minutes=10,
    )
    service = MagicMock(turn_off=AsyncMock(return_value=True))
    with (
        patch.object(spm, "printer_manager") as pm,
        patch.object(spm, "_DRYING_POLL_SECONDS", 0.01),
        patch.object(manager, "_off_target", AsyncMock(return_value=_target())),
        patch.object(manager, "get_service_for_plug", AsyncMock(return_value=service)),
        patch.object(manager, "_mark_auto_off_pending", AsyncMock()),
        patch.object(spm, "spawn_background_task", MagicMock()),
    ):
        pm.is_print_active.return_value = False
        pm.get_status.return_value = SimpleNamespace(connected=True, raw_data={"ams": [DRYING]})
        manager._schedule_delayed_off(plug, 7, 0)
        task = manager._pending_off[1]
        await asyncio.sleep(0.05)
        assert not task.done()
        manager._cancel_pending_off(1)
        await asyncio.gather(task, return_exceptions=True)

    service.turn_off.assert_not_called()


@pytest.mark.parametrize(
    ("after_drying", "expected"),
    [
        # The drying auto-off takes over then, with its own delay.
        (True, 600),
        (False, 300),
    ],
)
def test_the_delay_after_drying(after_drying, expected):
    plug = MagicMock(auto_off_after_drying=after_drying, off_delay_after_drying_minutes=10, off_delay_minutes=5)
    assert spm._after_drying_seconds(plug) == expected


@pytest.mark.asyncio
async def test_an_off_resumed_after_a_restart_waits_for_drying():
    # Time mode: its delay ran out while BamDude was down, so it goes off at
    # once, but not under a drying cycle.
    manager = SmartPlugManager()
    plug = MagicMock(
        id=1,
        printer_id=7,
        plug_type="tasmota",
        enabled=True,
        off_delay_mode="time",
        off_delay_minutes=0,
        auto_off_after_drying=False,
        auto_off_pending_since=None,
    )
    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(scalars=lambda: MagicMock(all=lambda: [plug])))
    session = MagicMock()
    session.return_value.__aenter__ = AsyncMock(return_value=db)
    session.return_value.__aexit__ = AsyncMock(return_value=False)
    service = MagicMock(turn_off=AsyncMock(return_value=True))
    with (
        patch("backend.app.core.database.async_session", session),
        patch.object(spm, "printer_manager") as pm,
        patch.object(spm, "_DRYING_POLL_SECONDS", 0.01),
        patch.object(manager, "_off_target", AsyncMock(return_value=_target())),
        patch.object(manager, "get_service_for_plug", AsyncMock(return_value=service)),
        patch.object(manager, "_mark_auto_off_pending", AsyncMock()),
        patch.object(manager, "_mark_auto_off_executed", AsyncMock()),
        patch.object(spm, "plug_switched", AsyncMock()),
        patch.object(spm, "spawn_background_task", MagicMock()),
    ):
        pm.is_print_active.return_value = False
        pm.get_status.return_value = SimpleNamespace(connected=True, raw_data={"ams": [DRYING]})
        await manager.resume_pending_auto_offs()
        task = manager._pending_off[1]
        await asyncio.sleep(0.05)
        service.turn_off.assert_not_called()

        pm.get_status.return_value = SimpleNamespace(connected=True, raw_data={"ams": [IDLE]})
        await task

    service.turn_off.assert_awaited_once()
