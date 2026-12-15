"""What already stands against a start is found before the swap start macro moves the plate.

A refusal after the macro fails the attempt and halts the queue (it may have run); the same refusal before it is
an ordinary deferral. So the checks that do not depend on the swap run once before it as well, and the final checks
after it stay as they are.
"""

import inspect
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.app.services import background_dispatch as bd
from backend.app.services.background_dispatch import BackgroundDispatchService, PrintDispatchJob
from backend.app.services.filament_routing import RoutingDeferred


def _job(**options):
    return PrintDispatchJob(
        id=7,
        kind="print_library_file",
        source_id=1,
        source_name="plate.gcode.3mf",
        printer_id=3,
        printer_name="P1S",
        options={"execute_swap_macros": True, "swap_macro_events": ["swap_mode_start"], **options},
    )


@pytest.fixture
def macro(monkeypatch):
    @asynccontextmanager
    async def session():
        yield None

    monkeypatch.setattr("backend.app.core.database.async_session", session)
    found = SimpleNamespace(gcode="M400", name="Swap start")
    monkeypatch.setattr("backend.app.services.macro_executor.find_swap_macro", AsyncMock(return_value=found))
    sent = AsyncMock(return_value=(True, "ok"))
    monkeypatch.setattr(bd.printer_manager, "execute_macro_and_wait", sent)
    return sent


@pytest.mark.asyncio
async def test_a_refusal_before_the_start_macro_sends_nothing_and_marks_nothing(macro):
    service = BackgroundDispatchService()
    service._set_active_message = AsyncMock()
    record = AsyncMock()
    job = _job()

    async def refuse():
        raise RoutingDeferred("planned_source_empty")

    with pytest.raises(RoutingDeferred):
        await service._run_swap_macro_if_needed(
            job, SimpleNamespace(name="P1S"), "swap_mode_start", "Running…", record=record, before_send=refuse
        )
    macro.assert_not_awaited()
    record.assert_not_awaited()
    # Nothing may have run: the deferral path returns the row to pending instead of failing it.
    assert job.swap_start_effect == "not_called"


@pytest.mark.asyncio
async def test_the_pre_check_runs_only_when_a_macro_will_be_sent(macro, monkeypatch):
    service = BackgroundDispatchService()
    service._set_active_message = AsyncMock()
    before = AsyncMock()
    printer = SimpleNamespace(name="P1S")

    await service._run_swap_macro_if_needed(
        _job(execute_swap_macros=False), printer, "swap_mode_start", "…", before_send=before
    )
    before.assert_not_awaited()
    monkeypatch.setattr("backend.app.services.macro_executor.find_swap_macro", AsyncMock(return_value=None))
    await service._run_swap_macro_if_needed(_job(), printer, "swap_mode_start", "…", before_send=before)
    before.assert_not_awaited()
    macro.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_passed_pre_check_is_followed_by_the_macro(macro):
    service = BackgroundDispatchService()
    service._set_active_message = AsyncMock()
    order = []

    async def passed():
        order.append("check")

    macro.side_effect = lambda *a, **k: order.append("macro") or (True, "ok")
    job = _job()
    await service._run_swap_macro_if_needed(
        job, SimpleNamespace(name="P1S"), "swap_mode_start", "…", before_send=passed
    )
    assert order == ["check", "macro"]
    assert job.swap_start_effect == "fired"


@pytest.mark.asyncio
async def test_the_pre_check_asks_cancel_claim_and_plan_and_keeps_no_refreshed_guard(monkeypatch):
    service = BackgroundDispatchService()
    order = []
    service._raise_if_cancel_requested = lambda job: order.append("cancel")
    service._verify_routing_claim = AsyncMock(side_effect=lambda db, job: order.append("claim"))
    guard = object()

    async def settle(g, printer_id, **kwargs):
        assert g is guard
        order.append("settle")
        return False

    async def final(g, printer_id, **kwargs):
        assert g is guard and "bind_generation" not in kwargs
        order.append("final")
        return object()  # a refreshed guard the pre-check must not keep

    async def plates(db, printer_id):
        order.append("plates")  # N14: a swap printer with no plate left starts nothing

    monkeypatch.setattr(bd, "settle_plan", settle)
    monkeypatch.setattr(bd, "final_guard", final)
    monkeypatch.setattr(bd, "refuse_empty_plate_changer", plates)
    job = _job()
    job.routing_guard = guard
    await service._before_swap_start(None, job, "P1S")
    assert order == ["cancel", "claim", "plates", "settle", "final"]
    assert job.routing_guard is guard

    async def refuse(g, printer_id, **kwargs):
        raise RoutingDeferred("material_mismatch")

    monkeypatch.setattr(bd, "final_guard", refuse)
    with pytest.raises(RoutingDeferred, match="material_mismatch"):
        await service._before_swap_start(None, job, "P1S")


def test_both_runners_check_before_the_swap_and_again_before_the_start():
    for runner in (BackgroundDispatchService._run_reprint_archive, BackgroundDispatchService._run_print_library_file):
        source = inspect.getsource(runner)
        start = source.index('"swap_mode_start"')
        assert "before_send=lambda: self._before_swap_start(db, job, printer_name)" in source[start:], runner.__name__
        # The final checks still come after the macro: fresh before the start, the plate photo after the swap.
        for check in ("await settle_plan(", "await final_guard(", "await dispatch_check("):
            assert source.index(check) > start, (runner.__name__, check)
