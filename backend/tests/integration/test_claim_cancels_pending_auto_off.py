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
