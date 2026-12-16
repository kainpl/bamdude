"""A queued job that claims a printer cancels the auto-off its last print scheduled.

Preheat, the stagger wait and the upload all run before the print starts, so ``on_print_start`` cancelled the
delayed off too late: a 300 s auto-off fired mid-preheat and switched the printer off under the job it was
heating for. The real scheduler and runners with device I/O faked (the harness of ``test_claim_basis_and_verdicts``).
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.smart_plug_manager import smart_plug_manager
from backend.tests.integration.test_claim_basis_and_verdicts import (  # noqa: F401 - fixtures
    clean_spool_state,
    dispatch_mocks,
    drain,
    edit_before_the_claim,
    job,
    scheduler_with_captured_dispatch,
    sessions,
)
from backend.tests.integration.test_dispatch_attempt_outcome import reread

pytestmark = pytest.mark.integration


@pytest.fixture
async def pending_off(monkeypatch):
    """Plant a delayed turn-off per (plug, printer) the way ``_schedule_delayed_off`` registers one."""
    monkeypatch.setattr(smart_plug_manager, "_mark_auto_off_pending", AsyncMock())
    monkeypatch.setattr(smart_plug_manager, "_pending_off", {})
    monkeypatch.setattr(smart_plug_manager, "_pending_off_printers", {})
    tasks = []

    def plant(plug_id: int, printer_id: int) -> asyncio.Task:
        task = asyncio.create_task(asyncio.sleep(3600))
        smart_plug_manager._pending_off[plug_id] = task
        smart_plug_manager._pending_off_printers[plug_id] = printer_id
        tasks.append(task)
        return task

    yield plant
    for task in tasks:
        task.cancel()


async def test_the_claim_cancels_the_printer_s_pending_auto_off(db_session, job, pending_off):
    ours = pending_off(101, job.printer_id)
    other = pending_off(102, job.printer_id + 1000)

    assert await job.scheduler.check_queue() is True
    await asyncio.sleep(0)

    assert (await reread(db_session, PrintQueueItem, job.item_id)).status == "printing"
    assert ours.cancelled()
    assert not smart_plug_manager.has_pending_auto_off(job.printer_id)
    assert not other.done(), "another printer's auto-off is not this claim's to cancel"
    await drain(job.spawned)


async def test_a_refused_claim_leaves_the_pending_auto_off(db_session, job, printer_factory, monkeypatch, pending_off):
    from backend.app.models.printer_queue import PrinterQueue

    ours = pending_off(101, job.printer_id)
    moved_to = await printer_factory()
    db_session.add(PrinterQueue(id=moved_to.id, printer_id=moved_to.id))
    await db_session.commit()
    edit_before_the_claim(monkeypatch, job, queue_id=moved_to.id)

    assert await job.scheduler.check_queue() is False
    await asyncio.sleep(0)

    assert not ours.done()
    assert smart_plug_manager.has_pending_auto_off(job.printer_id)


async def _bound_plug(db_session, printer_id: int):
    from backend.app.models.smart_plug import SmartPlug

    plug = SmartPlug(name="X2D-1 Printer", plug_type="tasmota", ip_address="192.168.1.50", printer_id=printer_id)
    db_session.add(plug)
    await db_session.commit()
    return plug.id


@pytest.fixture
def off_effects(monkeypatch):
    """What an off that gets to switch would do: the driver's turn_off, with everything around it quiet."""
    service = AsyncMock()
    service.turn_off = AsyncMock(return_value=True)
    marks = AsyncMock()
    monkeypatch.setattr(smart_plug_manager, "get_service_for_plug", AsyncMock(return_value=service))
    monkeypatch.setattr(smart_plug_manager, "_wait_out_drying", AsyncMock())
    monkeypatch.setattr(smart_plug_manager, "_mark_auto_off_pending", marks)
    monkeypatch.setattr(smart_plug_manager, "_mark_auto_off_executed", AsyncMock())
    monkeypatch.setattr("backend.app.services.smart_plug_manager.plug_switched", AsyncMock())
    monkeypatch.setattr(
        "backend.app.services.smart_plug_manager.printer_manager.is_print_active", lambda printer_id: False
    )
    return service, marks


async def test_an_off_planned_after_the_claim_does_not_switch_under_the_job(db_session, job, off_effects):
    """The completion plans its off in a background task after its queue row has closed, so the next job's claim
    can come first and find nothing to cancel. The off asks again when it is due, and the claimed printer stays on."""
    service, marks = off_effects
    plug_id = await _bound_plug(db_session, job.printer_id)
    assert await job.scheduler.check_queue() is True
    await asyncio.sleep(0)

    await smart_plug_manager._delayed_off(plug_id, "tasmota", job.printer_id, 0)

    service.turn_off.assert_not_awaited()
    assert marks.await_args.args == (plug_id, False)
    await drain(job.spawned)


async def test_with_no_claim_the_planned_off_still_switches(db_session, job, off_effects):
    service, _marks = off_effects
    plug_id = await _bound_plug(db_session, job.printer_id)

    await smart_plug_manager._delayed_off(plug_id, "tasmota", job.printer_id, 0)

    service.turn_off.assert_awaited_once()
