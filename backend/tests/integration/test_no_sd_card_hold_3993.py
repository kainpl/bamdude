"""A printer that takes no print for want of a usable SD card gets no jobs (upstream #3993, #4039).

Every upload to it is refused, so a job sent there spent its attempts and failed. What such a printer is, is
answered by the dispatch's own rule (``utils/printer_storage``): a model that prints from its internal storage
without a card goes on, a card nobody has reported yet holds nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.i18n.filament_routing import speaking
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.services import background_dispatch, print_scheduler as print_pass, print_storage_hold
from backend.app.services.auto_queue_eligibility import find_eligible_printer, printers_for_item
from backend.app.utils.timelapse import SDCARD_ABNORMAL, SDCARD_NONE, SDCARD_NORMAL, SDCARD_READONLY
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_auto_queue_scheduler import (  # noqa: F401
    _idle_status,
    _make_printer_with_queue,
    _patch_printer_manager,
    routing_item,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

NO_CARD = "no_card_no_internal"
UNUSABLE = "card_unusable"


def _status(card: int | None, *, support: dict | None = None):
    status = _idle_status(["PLA"])
    status.sdcard_state_seen = card is not None
    status.sdcard_state = card or 0
    status.print_option_support = support or {}
    return status


class TestTheAnswer:
    @pytest.mark.parametrize(
        ("model", "card", "support", "hold"),
        [
            ("P1S", SDCARD_NORMAL, {}, None),
            ("P1S", SDCARD_NONE, {}, NO_CARD),
            ("P1S", None, {}, None),  # nothing said since it connected
            ("P1S", SDCARD_ABNORMAL, {}, UNUSABLE),
            # A model that may print from its internal storage: the printer's own word grants it.
            ("X2D", SDCARD_NONE, {"print_with_emmc": True}, None),
            ("X2D", SDCARD_NONE, {"print_with_emmc": False}, NO_CARD),
            ("X2D", SDCARD_NONE, {}, None),  # not said yet
            ("X2D", SDCARD_NONE, {"flow_calibration": True}, NO_CARD),  # it said what it can, and not this
            ("X2D", SDCARD_READONLY, {"print_with_emmc": True}, UNUSABLE),
        ],
    )
    async def test_follows_the_dispatchs_own_rule(self, monkeypatch, model, card, support, hold):
        monkeypatch.setattr(print_storage_hold.printer_manager, "is_connected", lambda pid: True)
        monkeypatch.setattr(
            print_storage_hold.printer_manager, "get_status", lambda pid: _status(card, support=support)
        )

        assert print_storage_hold.storage_hold(1, model) == hold

    async def test_a_switched_off_printer_says_nothing_about_its_card(self, monkeypatch):
        monkeypatch.setattr(print_storage_hold.printer_manager, "is_connected", lambda pid: False)
        monkeypatch.setattr(print_storage_hold.printer_manager, "get_status", lambda pid: _status(SDCARD_NONE))

        assert print_storage_hold.storage_hold(1, "P1S") is None


@pytest.fixture
def dispatcher(monkeypatch, test_engine):  # noqa: F811
    from sqlalchemy.ext.asyncio import async_sessionmaker

    monkeypatch.setattr(print_pass, "async_session", async_sessionmaker(test_engine, expire_on_commit=False))
    scheduler = print_pass.PrintScheduler()
    monkeypatch.setattr(scheduler, "_check_auto_drying", AsyncMock())
    monkeypatch.setattr(scheduler, "_get_smart_plugs", AsyncMock(return_value=[]))
    monkeypatch.setattr(scheduler, "_start_print", AsyncMock())
    return scheduler


class TestThePrintersOwnQueue:
    @pytest.mark.parametrize(
        ("card", "code", "text"),
        [
            (SDCARD_NONE, NO_CARD, "No SD card"),
            (SDCARD_READONLY, UNUSABLE, "SD card unreadable or write-protected"),
        ],
    )
    async def test_waits_and_says_why(self, db_session, printer_factory, dispatcher, card, code, text):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        item = PrintQueueItem(queue_id=printer.id, position=1)
        db_session.add(item)
        await db_session.commit()

        elig, sched = _patch_printer_manager({printer.id}, {printer.id: _status(card)})
        with elig, sched:
            await dispatcher.check_queue()

        dispatcher._start_print.assert_not_awaited()
        row = await db_session.scalar(
            select(PrintQueueItem).where(PrintQueueItem.id == item.id).execution_options(populate_existing=True)
        )
        assert (row.status, row.waiting_reason_code, row.waiting_reason) == ("pending", code, text)

    async def test_the_card_put_in_clears_the_wait_of_every_row(
        self, db_session, printer_factory, dispatcher, monkeypatch
    ):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        db_session.add_all([PrintQueueItem(queue_id=printer.id, position=position) for position in (1, 2, 3)])
        await db_session.commit()
        printer_id = printer.id
        monkeypatch.setattr(print_pass, "preflight_item", AsyncMock(return_value=None))

        async def codes(card):
            elig, sched = _patch_printer_manager({printer_id}, {printer_id: _status(card)})
            with elig, sched:
                await dispatcher.check_queue()
            await db_session.rollback()
            return list(
                await db_session.scalars(select(PrintQueueItem.waiting_reason_code).order_by(PrintQueueItem.position))
            )

        assert await codes(SDCARD_NONE) == [NO_CARD] * 3
        assert await codes(SDCARD_NORMAL) == [None] * 3

    async def test_a_hold_that_ended_during_a_print_leaves_the_next_job_too(
        self, db_session, printer_factory, dispatcher
    ):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        waiting = PrintQueueItem(
            queue_id=printer.id,
            position=2,
            waiting_reason="Plate changer empty",
            waiting_reason_code="plate_changer_empty",
        )
        db_session.add_all([PrintQueueItem(queue_id=printer.id, position=1, status="printing"), waiting])
        await db_session.commit()
        printer_id, item_id = printer.id, waiting.id

        elig, sched = _patch_printer_manager({printer_id}, {printer_id: _status(SDCARD_NORMAL)})
        with elig, sched:
            await dispatcher.check_queue()
        await db_session.rollback()

        code = await db_session.scalar(select(PrintQueueItem.waiting_reason_code).where(PrintQueueItem.id == item_id))
        assert code is None


class TestTheAutoQueue:
    async def test_places_the_job_on_the_printer_with_a_card(
        self,
        db_session,
        printer_factory,
        routing_item,  # noqa: F811
    ):
        bare, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        ready, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        item = routing_item(target_model="P1S", status="pending", position=1)
        db_session.add(item)
        await db_session.commit()

        elig, sched = _patch_printer_manager({bare.id, ready.id}, {bare.id: _status(SDCARD_NONE)})
        with elig, sched:
            found = await find_eligible_printer(db_session, item, set())

        assert found.printer.id == ready.id

    async def test_names_the_missing_card_for_a_forced_colour_only_that_printer_has(
        self,
        db_session,
        printer_factory,
        routing_item,  # noqa: F811
    ):
        bare, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S", name="Bare")
        item = routing_item(target_model="P1S", status="pending", position=1, force_color_match=True)
        db_session.add(item)
        await db_session.commit()

        elig, sched = _patch_printer_manager({bare.id}, {bare.id: _status(SDCARD_NONE)})
        with elig, sched, speaking("en"):
            found = await find_eligible_printer(db_session, item, set())

        assert found.printer is None
        (fact,) = found.facts
        assert (fact.code, fact.printer_id, fact.actionable) == (NO_CARD, bare.id, True)
        assert found.reason.startswith("Bare: The printer has no SD card")

    async def test_the_candidates_leave_it_out_and_say_which_hold(self, db_session, printer_factory):
        bare, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S")
        elig, sched = _patch_printer_manager({bare.id}, {bare.id: _status(SDCARD_ABNORMAL)})
        held: list = []
        with elig, sched:
            printers, _, _ = await printers_for_item(db_session, AutoQueueItem(target_model="P1S"), held=held)

        assert printers == []
        assert [(printer.id, code) for printer, code in held] == [(bare.id, UNUSABLE)]


async def test_the_forecast_reads_a_halted_lane(db_session, printer_factory, monkeypatch):
    from backend.app.services import farm_forecast

    bare, _ = await _make_printer_with_queue(db_session, printer_factory, model="P1S")
    monkeypatch.setattr(print_storage_hold.printer_manager, "is_connected", lambda pid: True)
    monkeypatch.setattr(print_storage_hold.printer_manager, "get_status", lambda pid: _status(SDCARD_NONE))

    snapshot = await farm_forecast.load_snapshot(db_session, datetime(2026, 12, 24, tzinfo=timezone.utc))

    (state,) = [machine for machine in snapshot.printers if machine.printer_id == bare.id]
    assert (state.accepts_new_work, state.queue_halted) == (False, True)


@pytest.mark.parametrize(("card", "code"), [(SDCARD_NONE, NO_CARD), (SDCARD_READONLY, UNUSABLE)])
async def test_the_todo_list_asks_for_the_card(async_client, db_session, printer_factory, monkeypatch, card, code):
    printer = await printer_factory(name="A", model="P1S")
    db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
    await db_session.commit()
    row = PrintQueueItem(queue_id=printer.id, position=1)
    db_session.add_all([row, AutoQueueItem(status="pending", target_model="P1S", position=1)])
    await db_session.commit()
    monkeypatch.setattr(print_storage_hold.printer_manager, "is_connected", lambda pid: True)
    monkeypatch.setattr(print_storage_hold.printer_manager, "get_status", lambda pid: _status(card))

    body = (await async_client.get("/api/v1/queue/todo")).json()

    (group,) = [g for g in body["groups"] if g["printer_id"] == printer.id]
    (entry,) = [e for e in group["entries"] if e["kind"] == code]
    # The printer's own job and the AutoQueue's: a card gives both work.
    assert [job["queue"] for job in entry["jobs"]] == ["printer", "auto"]


class TestAnUploadThatFailed:
    """The card was pulled while the file was going there: the printer's refusal reads as a path problem."""

    @pytest.mark.parametrize("kind", ["not_found", "storage"])
    async def test_names_the_card_the_printer_no_longer_reports(self, monkeypatch, kind):
        from backend.app.services.bambu_ftp import FtpFailure

        monkeypatch.setattr(print_storage_hold.printer_manager, "is_connected", lambda pid: True)
        monkeypatch.setattr(print_storage_hold.printer_manager, "get_status", lambda pid: _status(SDCARD_NONE))
        report = SimpleNamespace(failure=FtpFailure(kind=kind))

        text = background_dispatch._upload_failure_message("external", report, 1, "P1S")

        assert text == "This printer needs an SD card to accept a print, and none is inserted."

    async def test_a_refused_login_is_not_the_cards_fault(self, monkeypatch):
        from backend.app.services.bambu_ftp import FtpFailure

        monkeypatch.setattr(print_storage_hold.printer_manager, "is_connected", lambda pid: True)
        monkeypatch.setattr(print_storage_hold.printer_manager, "get_status", lambda pid: _status(SDCARD_NONE))
        report = SimpleNamespace(failure=FtpFailure(kind="auth"))

        text = background_dispatch._upload_failure_message("external", report, 1, "P1S")

        assert "none is inserted" not in text
