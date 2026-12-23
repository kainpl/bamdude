"""A switched-off printer is powered on only for a job it could start (upstream #3345, #3965, #4021).

Its plate still waits for a person, or its last print failed and the job runs only after a successful one: a
printer woken for either boots, draws power and starts nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services import downtime_triggers, order_auto_eject, print_scheduler as print_pass
from backend.app.services.auto_queue_eligibility import offline_candidates_for
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_auto_queue_scheduler import _make_printer_with_queue, _patch_printer_manager

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture
def dispatcher(monkeypatch, test_engine):  # noqa: F811
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(print_pass, "async_session", factory)
    scheduler = print_pass.PrintScheduler()
    monkeypatch.setattr(scheduler, "_check_auto_drying", AsyncMock())
    monkeypatch.setattr(scheduler, "_get_smart_plugs", AsyncMock(return_value=[]))
    monkeypatch.setattr(scheduler, "_wake_plugs", lambda plugs: [SimpleNamespace(id=1)])
    monkeypatch.setattr(scheduler, "_begin_power_on", AsyncMock(return_value="booting"))
    monkeypatch.setattr(print_pass.notification_service, "on_queue_job_skipped", AsyncMock())
    return scheduler


async def _pass(dispatcher, *, awaiting=frozenset()):
    elig, sched = _patch_printer_manager(set(), awaiting_ids=set(awaiting))  # nothing connected
    with elig, sched:
        await dispatcher.check_queue()


async def _row(db, item_id: int) -> PrintQueueItem:
    return await db.scalar(
        select(PrintQueueItem).where(PrintQueueItem.id == item_id).execution_options(populate_existing=True)
    )


async def _failed_print(db, queue_id: int) -> None:
    db.add(
        PrintQueueItem(
            queue_id=queue_id, position=0, status="failed", completed_at=datetime.utcnow() - timedelta(hours=1)
        )
    )


async def _printer(db, printer_factory):
    printer, _ = await _make_printer_with_queue(db, printer_factory, model="A1MINI")
    return printer


class TestThePlate:
    async def test_a_printer_with_an_uncleared_plate_stays_off(self, db_session, printer_factory, dispatcher):
        printer = await _printer(db_session, printer_factory)
        item = PrintQueueItem(queue_id=printer.id, position=1)
        db_session.add(item)
        await db_session.commit()

        await _pass(dispatcher, awaiting={printer.id})

        dispatcher._begin_power_on.assert_not_awaited()
        row = await _row(db_session, item.id)
        assert (row.status, row.waiting_reason_code, row.waiting_reason) == (
            "pending",
            "plate_not_cleared",
            "Plate not cleared",
        )

        # Confirmed while the printer is still off: the next pass switches it on.
        await _pass(dispatcher)
        dispatcher._begin_power_on.assert_awaited_once()

    async def test_a_printer_that_asks_for_no_confirmation_holds_nothing(self, db_session, printer_factory, dispatcher):
        printer = await _printer(db_session, printer_factory)
        printer.require_plate_clear = False
        db_session.add(PrintQueueItem(queue_id=printer.id, position=1))
        await db_session.commit()

        await _pass(dispatcher, awaiting={printer.id})

        dispatcher._begin_power_on.assert_awaited_once()

    async def test_a_plate_the_printer_ejects_itself_holds_nothing(
        self, db_session, printer_factory, dispatcher, monkeypatch
    ):
        printer = await _printer(db_session, printer_factory)
        db_session.add(PrintQueueItem(queue_id=printer.id, position=1))
        await db_session.commit()
        monkeypatch.setattr(order_auto_eject, "automatic_predecessor", AsyncMock(return_value=True))

        await _pass(dispatcher, awaiting={printer.id})

        dispatcher._begin_power_on.assert_awaited_once()

    @pytest.mark.parametrize("plugs", [[SimpleNamespace(id=1)], []])
    async def test_the_startup_pause_reads_the_printer_as_the_pass_does(
        self, db_session, printer_factory, archive_factory, dispatcher, monkeypatch, plugs
    ):
        """The downtime journal's plate wait: left off for its plate, or simply off -- the same answer both ways."""
        printer = await _printer(db_session, printer_factory)
        printer.awaiting_plate_clear_archive_id = (await archive_factory(printer.id, filename="b.gcode.3mf")).id
        item = PrintQueueItem(queue_id=printer.id, position=1)
        db_session.add(item)
        await db_session.commit()
        printer_id, item_id = printer.id, item.id
        monkeypatch.setattr(dispatcher, "_wake_plugs", lambda _plugs: plugs)
        monkeypatch.setattr(print_pass, "scheduler", dispatcher)

        elig, sched = _patch_printer_manager(set(), awaiting_ids={printer_id})
        with elig, sched:
            await dispatcher.check_queue()
            plate, farm_hold, _changer = await downtime_triggers._waiting_under_the_hold(db_session, datetime.utcnow())

        marked = (await _row(db_session, item_id)).waiting_reason_code == "plate_not_cleared"
        assert (marked, set(plate), farm_hold) == (bool(plugs), {printer_id} if plugs else set(), set())

    async def test_without_a_plug_to_switch_the_row_still_says_offline(
        self, db_session, printer_factory, dispatcher, monkeypatch
    ):
        printer = await _printer(db_session, printer_factory)
        item = PrintQueueItem(queue_id=printer.id, position=1)
        db_session.add(item)
        await db_session.commit()
        monkeypatch.setattr(dispatcher, "_wake_plugs", lambda plugs: [])

        await _pass(dispatcher, awaiting={printer.id})

        assert (await _row(db_session, item.id)).waiting_reason_code == "printer_offline"


class TestThePreviousPrint:
    async def test_a_gated_job_after_a_failure_is_skipped_without_waking_the_printer(
        self, db_session, printer_factory, dispatcher
    ):
        printer = await _printer(db_session, printer_factory)
        await _failed_print(db_session, printer.id)
        item = PrintQueueItem(queue_id=printer.id, position=1, require_previous_success=True)
        db_session.add(item)
        await db_session.commit()

        await _pass(dispatcher)

        dispatcher._begin_power_on.assert_not_awaited()
        assert (await _row(db_session, item.id)).status == "skipped"

    async def test_the_job_behind_a_skipped_one_wakes_the_printer_in_the_same_pass(
        self, db_session, printer_factory, dispatcher
    ):
        printer = await _printer(db_session, printer_factory)
        await _failed_print(db_session, printer.id)
        gated = PrintQueueItem(queue_id=printer.id, position=1, require_previous_success=True)
        behind = PrintQueueItem(queue_id=printer.id, position=2)
        db_session.add_all([gated, behind])
        await db_session.commit()

        await _pass(dispatcher)

        dispatcher._begin_power_on.assert_awaited_once()
        assert (await _row(db_session, gated.id)).status == "skipped"
        assert (await _row(db_session, behind.id)).status == "pending"

    async def test_a_gated_job_wakes_a_printer_whose_last_print_went_well(
        self, db_session, printer_factory, dispatcher
    ):
        printer = await _printer(db_session, printer_factory)
        db_session.add(PrintQueueItem(queue_id=printer.id, position=1, require_previous_success=True))
        await db_session.commit()

        await _pass(dispatcher)

        dispatcher._begin_power_on.assert_awaited_once()

    async def test_the_router_passes_a_failed_printer_over_and_wakes_the_next(self, db_session, printer_factory):
        failed = await _printer(db_session, printer_factory)
        good = await _printer(db_session, printer_factory)
        await _failed_print(db_session, failed.id)
        await db_session.commit()

        async def woken(gated: bool) -> set[int]:
            item = AutoQueueItem(target_model="A1MINI", require_previous_success=gated)
            elig, sched = _patch_printer_manager(set())
            with elig, sched:
                return {p.id for p in await offline_candidates_for(db_session, item, set())}

        assert await woken(gated=True) == {good.id}
        assert await woken(gated=False) == {failed.id, good.id}
