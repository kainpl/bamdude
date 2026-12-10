"""Regression tests for ``PrinterManager._broadcast_status_change`` and
its wiring from ``set_awaiting_plate_clear`` (audit A.10, upstream #1128).

The bug: ``awaiting_plate_clear`` is a BamDude-side flag, so toggling it
doesn't produce an MQTT push from the printer. Before the fix,
``set_awaiting_plate_clear()`` mutated state and persisted to DB but never
notified WebSocket subscribers. The plate-clear button on the printer card
disappeared "immediately" only because of an optimistic React Query cache
update on the click path; any other caller (admin script, second tab, an
automation that hits ``POST /printers/{id}/clear-plate``) silently left
the UI stale until the next coincidental status refresh.

These tests pin the contract: every flip of the flag must schedule a
``printer_status`` broadcast, and the broadcast must carry the new flag
value so subscribers see the right state without polling.
"""

from __future__ import annotations

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.printer_manager import PrinterManager


@pytest.fixture
def manager():
    """Fresh manager per test; the awaiting-plate-clear set is per-instance."""
    return PrinterManager()


def _live_pm_module(manager):
    """Return the printer_manager module that ``manager``'s methods actually
    resolve globals against. Necessary because ``test_code_quality``'s
    importability smoke test calls ``del sys.modules[...]; import_module(...)``,
    which can leave a stale module in ``sys.modules`` while ``manager`` (and
    its bound methods' ``__globals__``) still point at the original module
    object. Looking up via ``manager.__class__.__module__`` always returns the
    module the live class was defined in, so monkeypatches land where the
    method-under-test will actually look."""
    return sys.modules[manager.__class__.__module__]


def _fake_state(**overrides):
    """Minimal stand-in for a ``PrinterState`` — only the attributes
    ``printer_state_to_dict`` reads. We use a MagicMock rather than
    constructing a real PrinterState so this test stays fast and doesn't
    couple to the (large, evolving) PrinterState dataclass shape; MagicMock
    auto-generates any attribute access printer_state_to_dict makes when the
    patch on ``printer_state_to_dict`` doesn't take (cross-test cache
    survival via the printer_manager module-level reference)."""
    state = MagicMock()
    state.connected = True
    state.state = "FINISH"
    state.raw_data = {}
    state.progress = 100.0
    state.kprofiles = []
    state.hms_errors = []
    state.printable_objects = []
    state.nozzle_rack = []
    # temperatures is .items()-iterated by printer_state_to_dict — a real dict
    # avoids "MagicMock is not iterable" if a sibling test happens to leak a
    # patch on the module-level printer_state_to_dict reference.
    state.temperatures = {}
    for k, v in overrides.items():
        setattr(state, k, v)
    return state


class TestSchedulingFromSetAwaitingPlateClear:
    """The hook from the public flag-mutation method into the broadcast."""

    def test_schedules_broadcast_when_loop_running(self, manager):
        """When a real event loop is attached, every call to
        ``set_awaiting_plate_clear`` must enqueue both the persistence
        coroutine and the broadcast coroutine. Both are needed: persist
        survives restarts, broadcast notifies live subscribers."""
        manager._loop = MagicMock()
        manager._loop.is_running.return_value = True

        with patch.object(manager, "_schedule_async") as scheduled:
            manager.set_awaiting_plate_clear(7, True)

        # Two coroutines: persist + broadcast. Order doesn't matter.
        assert scheduled.call_count == 2

    def test_does_not_schedule_when_no_loop_attached(self, manager):
        """Sync unit-test path (no loop attached): nothing must be
        scheduled, otherwise Python emits 'coroutine was never awaited'
        runtime warnings and the test suite goes red on harmless flag
        twiddling."""
        manager._loop = None

        with patch.object(manager, "_schedule_async") as scheduled:
            manager.set_awaiting_plate_clear(7, True)

        scheduled.assert_not_called()

    def test_does_not_schedule_when_loop_not_running(self, manager):
        """A loop attached-but-stopped is the same situation as no loop —
        scheduling onto a dead loop would never fire."""
        manager._loop = MagicMock()
        manager._loop.is_running.return_value = False

        with patch.object(manager, "_schedule_async") as scheduled:
            manager.set_awaiting_plate_clear(7, True)

        scheduled.assert_not_called()

    def test_both_true_and_false_flips_schedule_broadcast(self, manager):
        """The bug only became visible on ``False`` flips (clear), but a
        regression that broadcasts only on ``True`` would re-introduce
        the original symptom for any future flag mutation that goes
        ``False → True`` outside the printer-card optimistic-update
        path. Make both directions a contract."""
        manager._loop = MagicMock()
        manager._loop.is_running.return_value = True

        with patch.object(manager, "_schedule_async") as scheduled:
            manager.set_awaiting_plate_clear(7, True)
            armed = [call.args[0] for call in scheduled.call_args_list]
            scheduled.reset_mock()
            manager.set_awaiting_plate_clear(7, False)
            released = [call.args[0] for call in scheduled.call_args_list]

        def names(coros):
            return [coro.__qualname__.rsplit(".", 1)[-1] for coro in coros]

        # Each flip = persist + broadcast; the release also closes the plate wait («Extended maintenance»).
        assert names(armed) == ["_persist_awaiting_plate_clear", "_broadcast_status_change"]
        assert names(released) == ["_persist_awaiting_plate_clear", "_broadcast_status_change", "_plate_wait_released"]
        for coro in armed + released:
            coro.close()


class TestBroadcastStatusChange:
    """The broadcast coroutine itself."""

    @pytest.mark.asyncio
    async def test_emits_ws_update_when_state_present(self, manager, monkeypatch):
        """Happy path: printer has a known status, broadcast goes out
        with the dict produced by ``printer_state_to_dict``."""
        pm_module = _live_pm_module(manager)

        state = _fake_state()
        to_dict = MagicMock(return_value={"id": 7, "awaiting_plate_clear": False})
        monkeypatch.setattr(pm_module, "printer_state_to_dict", to_dict)
        with (
            patch.object(manager, "get_status", return_value=state),
            patch.object(manager, "get_model", return_value="P1S"),
            patch.object(manager, "get_drying_targets", return_value=None),
            # d93977c8: the broadcast asks the plate-hold whether Repeat may be
            # offered and threads the answer into the dict — a DB read this unit
            # test has no database for.
            patch(
                "backend.app.services.plate_hold.repeat_available",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch(
                "backend.app.core.websocket.ws_manager.send_printer_status",
                new_callable=AsyncMock,
            ) as send_status,
        ):
            await manager._broadcast_status_change(7)

        send_status.assert_awaited_once()
        # First positional arg is the printer ID, second is the status dict.
        printer_id_arg, payload_arg = send_status.await_args.args
        assert printer_id_arg == 7
        assert payload_arg == {"id": 7, "awaiting_plate_clear": False}
        # Verify the dict was built from the right inputs (state + id + model +
        # drying targets + the Repeat answer).
        to_dict.assert_called_once_with(state, 7, "P1S", None, repeat_available=False)

    @pytest.mark.asyncio
    async def test_skips_when_status_unknown(self, manager):
        """Printer not connected / unknown ID → no point broadcasting a
        snapshot we don't have. A future reconnect will produce a fresh
        status push anyway, so we'd only be forcing a stale or bogus
        payload onto subscribers right now."""
        with (
            patch.object(manager, "get_status", return_value=None),
            patch(
                "backend.app.core.websocket.ws_manager.send_printer_status",
                new_callable=AsyncMock,
            ) as send_status,
        ):
            await manager._broadcast_status_change(999)

        send_status.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_swallows_websocket_errors(self, manager):
        """The broadcast is a courtesy, not a correctness path — if the
        WS layer is down, the flag is already mutated in-memory and
        persisted. Letting an exception bubble out of
        ``_broadcast_status_change`` would surface as an
        ``Exception in scheduled callback`` traceback in the log AND
        prevent the persistence coroutine from completing if both were
        gathered together. Swallow + warn instead."""
        with (
            patch.object(manager, "get_status", return_value=_fake_state()),
            patch.object(manager, "get_model", return_value="P1S"),
            patch(
                "backend.app.services.printer_manager.printer_state_to_dict",
                return_value={"id": 7},
            ),
            patch(
                "backend.app.core.websocket.ws_manager.send_printer_status",
                new_callable=AsyncMock,
                side_effect=RuntimeError("websocket layer unavailable"),
            ),
        ):
            # Must not raise.
            await manager._broadcast_status_change(7)


class TestEndToEndUnderRunningLoop:
    """Verify the full flow under a real running event loop — schedule
    → broadcast → ws_manager.send_printer_status — without mocking
    ``_schedule_async``. Catches regressions where individual pieces
    pass but the wiring breaks (e.g. ``_schedule_async`` swallowing the
    broadcast coroutine)."""

    @pytest.mark.asyncio
    async def test_set_false_eventually_emits_broadcast(self, manager, monkeypatch):
        """Reproduces the #1128 fix path end-to-end: set the flag to
        False under a live loop, give the scheduler a tick, the
        ws broadcast must have fired with the new payload."""
        pm_module = _live_pm_module(manager)

        loop = asyncio.get_running_loop()
        manager._loop = loop
        # Pretend the printer has been seen — without a state present
        # the broadcast short-circuits before reaching ws_manager.
        manager._awaiting_plate_clear.add(7)

        monkeypatch.setattr(
            pm_module,
            "printer_state_to_dict",
            MagicMock(return_value={"id": 7, "awaiting_plate_clear": False}),
        )
        with (
            patch.object(manager, "get_status", return_value=_fake_state()),
            patch.object(manager, "get_model", return_value="P1S"),
            patch(
                "backend.app.core.websocket.ws_manager.send_printer_status",
                new_callable=AsyncMock,
            ) as send_status,
            # Persistence path opens a DB session; stub it out so this
            # stays a pure unit test.
            patch.object(manager, "_persist_awaiting_plate_clear", new_callable=AsyncMock),
        ):
            manager.set_awaiting_plate_clear(7, False)
            # Yield repeatedly so run_coroutine_threadsafe has a chance
            # to land its scheduled coroutine on this loop.
            for _ in range(10):
                await asyncio.sleep(0)

        send_status.assert_awaited()
        printer_id_arg, payload_arg = send_status.await_args.args
        assert printer_id_arg == 7
        assert payload_arg["awaiting_plate_clear"] is False


class TestBothPlateDoorsTellWLED:
    """N02 A11: a gate change produces no MQTT push, so both doors tell WLED (upstream tells it from the setter)."""

    def _armed(self, manager):
        manager._loop = MagicMock()
        manager._loop.is_running.return_value = True
        return MagicMock(name="state")

    def test_the_setter_tells_wled_on_every_call(self, manager):
        state = self._armed(manager)
        with (
            patch.object(manager, "_schedule_async"),
            patch.object(manager, "get_status", return_value=state),
            patch("backend.app.services.wled.wled_manager.handle_status") as handle,
        ):
            manager.set_awaiting_plate_clear(7, True)
            manager.set_awaiting_plate_clear(7, True)
        assert [c.args for c in handle.call_args_list] == [(7, state), (7, state)]
        assert all(c.kwargs == {"awaiting_plate_clear": True} for c in handle.call_args_list)

    def test_the_setter_tells_wled_nothing_without_a_running_loop(self, manager):
        manager._loop = None
        with (
            patch.object(manager, "get_status", return_value=MagicMock()),
            patch("backend.app.services.wled.wled_manager.handle_status") as handle,
        ):
            manager.set_awaiting_plate_clear(7, True)
        handle.assert_not_called()

    def test_the_release_confirmation_tells_wled_when_the_gate_was_armed(self, manager):
        state = self._armed(manager)
        manager._awaiting_plate_clear.add(7)
        with (
            patch.object(manager, "_schedule_async"),
            patch.object(manager, "get_status", return_value=state),
            patch("backend.app.services.wled.wled_manager.handle_status") as handle,
        ):
            manager.confirm_awaiting_plate_clear_released(7)
            manager.confirm_awaiting_plate_clear_released(7)
        assert [c.args for c in handle.call_args_list] == [(7, state)]
        assert handle.call_args.kwargs == {"awaiting_plate_clear": False}
