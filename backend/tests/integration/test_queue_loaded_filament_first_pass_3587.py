"""«Loaded filament first» in the printer queue's pass (upstream #3587 / #3659, G02 N12).

Off, the queue is as strict as ever. On, a head waiting for filament is passed over -- the row behind it is
judged and claimed in the same pass -- until its maximum wait gives it priority; a planned spool too short by the
inventory waits as well unless a person said «Print anyway»; the wait is announced once; a switched-off printer is
not woken for a job its last known trays cannot run.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.settings import Settings
from backend.app.services import filament_deficit, print_scheduler as print_pass
from backend.app.services.filament_deficit import SlotShortfall
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.queue_row_basis import row_basis
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_auto_queue_scheduler import _make_printer_with_queue, _patch_printer_manager

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

GUARD = SimpleNamespace(plan=SimpleNamespace(mapping=[1]))
LOADED = [{"global_tray_id": 1, "type": "PLA"}]
SHORT = [SlotShortfall(slot_label="A2", global_tray_id=1, needed_grams=40.0, available_grams=12.0)]


@pytest.fixture
def dispatcher(monkeypatch, test_engine):  # noqa: F811
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(print_pass, "async_session", factory)
    scheduler = print_pass.PrintScheduler()
    monkeypatch.setattr(scheduler, "_check_auto_drying", AsyncMock())
    return scheduler


@pytest.fixture
def notices(monkeypatch):
    waiting = AsyncMock()
    monkeypatch.setattr(print_pass.notification_service, "on_queue_job_waiting", waiting)
    return waiting


async def _setting(db, key: str, value: str) -> None:
    db.add(Settings(key=key, value=value))
    await db.commit()


async def _two_rows(db, printer_factory, *, head_age_hours: float = 0, head_skip: bool = False):
    printer, _ = await _make_printer_with_queue(db, printer_factory, model="A1MINI")
    created = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=head_age_hours)
    head = PrintQueueItem(queue_id=printer.id, position=1, created_at=created, skip_filament_check=head_skip)
    behind = PrintQueueItem(queue_id=printer.id, position=2)
    db.add_all([head, behind])
    await db.commit()
    return printer, head, behind


def _preflight_by_row(head_id: int, head_outcome):
    """The head's preflight answers ``head_outcome`` (a deferral raised, or a guard returned); the rest pass."""

    async def preflight(db, item, printer_id, *, cache=None, prefer_lowest=None):
        if item.id == head_id:
            if isinstance(head_outcome, Exception):
                raise head_outcome
            return head_outcome
        return GUARD

    return preflight


async def _pass(dispatcher, printer, monkeypatch, preflight, *, shortfalls=None):
    start = AsyncMock(return_value=True)
    monkeypatch.setattr(dispatcher, "_start_print", start)
    monkeypatch.setattr(print_pass, "preflight_item", preflight)

    async def shortfalls_for(db, item, printer_id, mapping, *, cache=None):
        return shortfalls(item) if shortfalls else ([], [])

    monkeypatch.setattr(filament_deficit, "shortfalls_for", shortfalls_for)
    elig, sched = _patch_printer_manager({printer.id})
    with elig, sched:
        await dispatcher.check_queue()
    return [call.args[1].id for call in start.await_args_list]


async def _row(db, item_id: int) -> PrintQueueItem:
    return await db.scalar(
        select(PrintQueueItem).where(PrintQueueItem.id == item_id).execution_options(populate_existing=True)
    )


class TestThePass:
    async def test_off_the_head_waits_and_nothing_behind_it_starts(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, _behind = await _two_rows(db_session, printer_factory)

        started = await _pass(
            dispatcher, printer, monkeypatch, _preflight_by_row(head.id, RoutingDeferred("material_mismatch"))
        )

        assert started == []
        assert (await _row(db_session, head.id)).waiting_reason_code == "filament_unavailable"
        assert dispatcher._filament_passed_over == set()
        notices.assert_not_awaited()

    async def test_on_the_head_is_passed_over_and_the_row_behind_it_starts(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, behind = await _two_rows(db_session, printer_factory)
        await _setting(db_session, "queue_loaded_filament_first", "true")

        started = await _pass(
            dispatcher, printer, monkeypatch, _preflight_by_row(head.id, RoutingDeferred("material_mismatch"))
        )

        assert started == [behind.id]
        row = await _row(db_session, head.id)
        assert row.waiting_reason_code == "filament_wait"
        assert row.waiting_reason.startswith("Waiting for filament: ")
        assert row.waiting_reason.endswith(" · priority in 48 h")
        assert dispatcher._filament_passed_over == {head.id}
        # With a limit the one notice is the job gaining priority, not the start of its wait.
        notices.assert_not_awaited()

    async def test_the_claim_takes_the_row_behind_a_passed_over_head(
        self, db_session, printer_factory, dispatcher, monkeypatch
    ):
        printer, head, behind = await _two_rows(db_session, printer_factory)
        elig, sched = _patch_printer_manager({printer.id})

        async def claim():
            return await dispatcher._claim_for_dispatch(
                item_id=behind.id, queue_id=printer.id, printer_id=printer.id, plan_fields={}, basis=row_basis(behind)
            )

        with elig, sched:
            refused = await claim()
            dispatcher._filament_passed_over.add(head.id)
            claimed = await claim()

        assert (refused.claimed, refused.reason) == (False, "not_first_runnable")
        assert claimed.claimed, claimed.reason

    async def test_past_its_maximum_wait_the_head_holds_its_queue_and_is_announced_once(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, _behind = await _two_rows(db_session, printer_factory, head_age_hours=49)
        await _setting(db_session, "queue_loaded_filament_first", "true")
        preflight = _preflight_by_row(head.id, RoutingDeferred("color_mismatch"))

        assert await _pass(dispatcher, printer, monkeypatch, preflight) == []
        assert await _pass(dispatcher, printer, monkeypatch, preflight) == []

        row = await _row(db_session, head.id)
        assert row.waiting_reason.endswith(" · has priority")
        assert dispatcher._filament_passed_over == set()
        notices.assert_awaited_once()
        assert notices.await_args.kwargs["printer_id"] == printer.id
        assert notices.await_args.kwargs["waiting_reason"] == row.waiting_reason

    async def test_a_restart_does_not_announce_what_the_row_already_showed(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, _behind = await _two_rows(db_session, printer_factory, head_age_hours=49)
        await _setting(db_session, "queue_loaded_filament_first", "true")
        preflight = _preflight_by_row(head.id, RoutingDeferred("color_mismatch"))
        await _pass(dispatcher, printer, monkeypatch, preflight)
        notices.reset_mock()

        dispatcher._filament_wait_notified.clear()  # what a new process remembers
        await _pass(dispatcher, printer, monkeypatch, preflight)

        notices.assert_not_awaited()

    async def test_without_a_limit_the_wait_is_announced_once_when_it_starts(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, behind = await _two_rows(db_session, printer_factory)
        await _setting(db_session, "queue_loaded_filament_first", "true")
        await _setting(db_session, "queue_max_wait_hours", "None")
        preflight = _preflight_by_row(head.id, RoutingDeferred("material_mismatch"))

        assert await _pass(dispatcher, printer, monkeypatch, preflight) == [behind.id]
        await _pass(dispatcher, printer, monkeypatch, preflight)

        row = await _row(db_session, head.id)
        assert "priority" not in row.waiting_reason
        notices.assert_awaited_once()

    async def test_a_refusal_no_spool_answers_is_not_a_filament_wait(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, _behind = await _two_rows(db_session, printer_factory)
        await _setting(db_session, "queue_loaded_filament_first", "true")

        started = await _pass(
            dispatcher, printer, monkeypatch, _preflight_by_row(head.id, RoutingDeferred("filament_not_allowed"))
        )

        assert started == []
        assert (await _row(db_session, head.id)).waiting_reason_code == "filament_unavailable"

    async def test_a_short_spool_waits_and_the_row_behind_it_starts(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, behind = await _two_rows(db_session, printer_factory)
        await _setting(db_session, "queue_loaded_filament_first", "true")
        await _setting(db_session, "queue_max_wait_hours", "None")

        started = await _pass(
            dispatcher,
            printer,
            monkeypatch,
            _preflight_by_row(head.id, GUARD),
            shortfalls=lambda item: (SHORT, LOADED) if item.id == head.id else ([], []),
        )

        assert started == [behind.id]
        row = await _row(db_session, head.id)
        assert row.waiting_reason_code == "filament_short"
        assert row.waiting_reason == "Waiting for filament: PLA in A2 (12 g left, needs 40 g)"
        notices.assert_awaited_once()
        assert notices.await_args.kwargs["waiting_reason"].startswith("Not enough filament on ")
        assert notices.await_args.kwargs["waiting_reason"].endswith(": PLA in A2 (12 g left, needs 40 g)")

    async def test_print_anyway_lets_a_short_spool_go(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, _behind = await _two_rows(db_session, printer_factory, head_skip=True)
        await _setting(db_session, "queue_loaded_filament_first", "true")

        started = await _pass(
            dispatcher, printer, monkeypatch, _preflight_by_row(head.id, GUARD), shortfalls=lambda item: (SHORT, LOADED)
        )

        assert started == [head.id]

    async def test_off_a_short_spool_never_waits(self, db_session, printer_factory, dispatcher, monkeypatch, notices):
        printer, head, _behind = await _two_rows(db_session, printer_factory)

        started = await _pass(
            dispatcher, printer, monkeypatch, _preflight_by_row(head.id, GUARD), shortfalls=lambda item: (SHORT, LOADED)
        )

        assert started == [head.id]

    async def test_a_switched_off_printer_is_not_woken_for_a_job_it_cannot_run(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        printer, head, behind = await _two_rows(db_session, printer_factory)
        await _setting(db_session, "queue_loaded_filament_first", "true")
        asked: list[int] = []

        async def offline_wait(db, item, printer_id, max_wait_hours, feeds, cache):
            asked.append(item.id)
            if item.id != head.id:
                return None
            return dispatcher._filament_wait_for(item, "filament_wait", "PLA is not loaded", max_wait_hours)

        wake = AsyncMock(return_value="booting")
        monkeypatch.setattr(dispatcher, "_offline_filament_wait", offline_wait)
        monkeypatch.setattr(dispatcher, "_get_smart_plugs", AsyncMock(return_value=[]))
        monkeypatch.setattr(dispatcher, "_wake_plugs", lambda plugs: [SimpleNamespace(id=1)])
        monkeypatch.setattr(dispatcher, "_begin_power_on", wake)
        start = AsyncMock(return_value=True)
        monkeypatch.setattr(dispatcher, "_start_print", start)
        elig, sched = _patch_printer_manager(set())  # nothing connected
        with elig, sched:
            await dispatcher.check_queue()

        assert asked == [head.id, behind.id]
        # Woken once, for the row behind the head -- never for the head.
        wake.assert_awaited_once()
        row = await _row(db_session, head.id)
        assert (row.waiting_reason_code, row.waiting_reason) == (
            "filament_wait",
            "Waiting for filament: PLA is not loaded · priority in 48 h",
        )
        start.assert_not_awaited()

    async def test_a_switched_off_printers_wait_with_none_left_is_sent_once(
        self, db_session, printer_factory, dispatcher, monkeypatch, notices
    ):
        """Review r1 m1: the queue does not wake this printer for the head, so nothing else would send the head's
        «Filament Out of Stock»: it goes out with the wait, once."""
        from backend.app.services.inventory_stock import OutOfStock

        printer, head, _behind = await _two_rows(db_session, printer_factory)
        await _setting(db_session, "queue_loaded_filament_first", "true")
        answer = print_pass.StockAnswer(1, OutOfStock(1, "PLA", "#FFFFFF", "", text="PLA in White"))

        async def offline_wait(db, item, printer_id, max_wait_hours, feeds, cache):
            if item.id != head.id:
                return None
            return dispatcher._filament_wait_for(
                item, "filament_wait", "PLA in White is not loaded", max_wait_hours, stock=answer
            )

        out_of_stock = AsyncMock()
        monkeypatch.setattr(print_pass.notification_service, "on_filament_out_of_stock", out_of_stock)
        monkeypatch.setattr(dispatcher, "_offline_filament_wait", offline_wait)
        monkeypatch.setattr(dispatcher, "_get_smart_plugs", AsyncMock(return_value=[]))
        monkeypatch.setattr(dispatcher, "_wake_plugs", lambda plugs: [SimpleNamespace(id=1)])
        monkeypatch.setattr(dispatcher, "_begin_power_on", AsyncMock(return_value="booting"))
        monkeypatch.setattr(dispatcher, "_start_print", AsyncMock(return_value=True))
        for _ in range(2):
            elig, sched = _patch_printer_manager(set())  # nothing connected
            with elig, sched:
                await dispatcher.check_queue()

        out_of_stock.assert_awaited_once()
        assert (out_of_stock.await_args.kwargs["printer_id"], out_of_stock.await_args.kwargs["filament"]) == (
            printer.id,
            "PLA in White",
        )
