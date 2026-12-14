"""«Read new AMS spools before a job» in the printer queue's pass (upstream #3131, G02 C25).

Off, the pass reads nothing. On, an idle printer a waiting job could take reads the spools it holds but has not
read, its queue waits meanwhile with ``reading_spools``, and a slot that stays unread is not tried again on every
pass. A printer that prints, dries or has filament loaded is left alone; a print seen resets what was tried.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.settings import Settings
from backend.app.services import filament_deficit, print_scheduler as print_pass
from backend.app.utils.tray_ids import TrayLayout
from backend.tests.integration.queue_test_database import test_engine  # noqa: F401
from backend.tests.integration.test_auto_queue_scheduler import (  # noqa: F401
    _make_printer_with_queue,
    _patch_printer_manager,
    routing_item,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

GUARD = SimpleNamespace(plan=SimpleNamespace(mapping=[1]))


class Client:
    """A connected printer whose AMS 0 holds a spool in slots 0 and 1, slot 1 not read."""

    def __init__(self, *, state: str = "IDLE", tray_now: int = 255):
        self.state = SimpleNamespace(
            connected=True,
            state=state,
            tray_now=tray_now,
            raw_data={"ams": [{"id": "0", "tray": [{"id": "0"}, {"id": "1"}, {"id": "2"}, {"id": "3"}]}]},
            tray_exist_bits=0b0011,
            tray_read_done_bits=0b0001,
            tray_reading_bits=0,
        )

    def tray_layout(self):
        return TrayLayout()


@pytest.fixture
def dispatcher(monkeypatch, test_engine):  # noqa: F811
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(print_pass, "async_session", factory)
    scheduler = print_pass.PrintScheduler()
    monkeypatch.setattr(scheduler, "_check_auto_drying", AsyncMock())
    monkeypatch.setattr(scheduler, "_tick_scheduled_drying", AsyncMock())
    return scheduler


@pytest.fixture
def reads(monkeypatch, dispatcher):
    """The read itself held open until ``release``; what each started read was asked to read."""
    gate = asyncio.Event()
    started: list[tuple[int, list[tuple[int, int]]]] = []

    async def run(printer_id, slots):
        started.append((printer_id, slots))
        await gate.wait()

    monkeypatch.setattr(dispatcher, "_run_spool_read", run)

    async def release():
        tasks = list(dispatcher._spool_reads.values())
        gate.set()
        await asyncio.gather(*tasks)

    return SimpleNamespace(started=started, release=release)


async def _setting_on(db) -> None:
    db.add(Settings(key="queue_reread_unidentified_spools", value="true"))
    await db.commit()


async def _pass(dispatcher, printer_id: int, monkeypatch, client: Client | None):
    start = AsyncMock(return_value=True)
    monkeypatch.setattr(dispatcher, "_start_print", start)
    monkeypatch.setattr(print_pass, "preflight_item", AsyncMock(return_value=GUARD))

    async def no_shortfalls(db, item, printer_id, mapping, *, cache=None):
        return [], []

    monkeypatch.setattr(filament_deficit, "shortfalls_for", no_shortfalls)
    monkeypatch.setattr(print_pass.printer_manager, "get_client", lambda pid: client if pid == printer_id else None)
    elig, sched = _patch_printer_manager({printer_id})
    with elig, sched:
        await dispatcher.check_queue()
    await asyncio.sleep(0)
    return [call.args[1].id for call in start.await_args_list]


async def _queued(db, printer_factory):
    printer, _ = await _make_printer_with_queue(db, printer_factory, model="A1MINI")
    row = PrintQueueItem(queue_id=printer.id, position=1)
    db.add(row)
    await db.commit()
    return printer, row


async def _row(db, item_id: int) -> PrintQueueItem:
    return await db.scalar(
        select(PrintQueueItem).where(PrintQueueItem.id == item_id).execution_options(populate_existing=True)
    )


class TestThePass:
    async def test_off_nothing_is_read_and_the_job_starts(
        self, db_session, printer_factory, dispatcher, reads, monkeypatch
    ):
        printer, row = await _queued(db_session, printer_factory)

        started = await _pass(dispatcher, printer.id, monkeypatch, Client())

        assert reads.started == []
        assert started == [row.id]

    async def test_on_the_unread_slot_is_read_while_the_job_waits(
        self, db_session, printer_factory, dispatcher, reads, monkeypatch
    ):
        printer, row = await _queued(db_session, printer_factory)
        await _setting_on(db_session)

        started = await _pass(dispatcher, printer.id, monkeypatch, Client())

        assert reads.started == [(printer.id, [(0, 1)])]
        assert started == []
        waiting = await _row(db_session, row.id)
        assert (waiting.waiting_reason_code, waiting.waiting_reason) == (
            "reading_spools",
            "Reading the AMS spools loaded during a print",
        )

        await reads.release()

        assert dispatcher._spool_reads == {}
        assert dispatcher._wake.is_set()

    async def test_a_slot_that_stayed_unread_is_not_tried_again_and_the_job_goes_on(
        self, db_session, printer_factory, dispatcher, reads, monkeypatch
    ):
        printer, row = await _queued(db_session, printer_factory)
        await _setting_on(db_session)
        client = Client()
        await _pass(dispatcher, printer.id, monkeypatch, client)
        await reads.release()

        started = await _pass(dispatcher, printer.id, monkeypatch, client)

        assert len(reads.started) == 1
        assert started == [row.id]

    async def test_a_print_seen_forgets_what_was_tried(
        self, db_session, printer_factory, dispatcher, reads, monkeypatch
    ):
        printer, _row_ = await _queued(db_session, printer_factory)
        await _setting_on(db_session)
        dispatcher._spool_reads_tried[printer.id] = {(0, 1)}

        await _pass(dispatcher, printer.id, monkeypatch, Client(state="RUNNING"))

        assert dispatcher._spool_reads_tried[printer.id] == set()
        assert reads.started == []

    async def test_with_filament_loaded_nothing_is_tried(
        self, db_session, printer_factory, dispatcher, reads, monkeypatch
    ):
        printer, row = await _queued(db_session, printer_factory)
        await _setting_on(db_session)

        started = await _pass(dispatcher, printer.id, monkeypatch, Client(tray_now=0))

        assert reads.started == []
        assert dispatcher._spool_reads_tried[printer.id] == set()
        assert started == [row.id]

    async def test_a_drying_ams_is_left_alone(self, db_session, printer_factory, dispatcher, reads, monkeypatch):
        printer, _row_ = await _queued(db_session, printer_factory)
        await _setting_on(db_session)
        monkeypatch.setattr(dispatcher, "_drying_holds_queue", lambda pid: pid == printer.id)

        await _pass(dispatcher, printer.id, monkeypatch, Client())

        assert reads.started == []

    async def test_a_paused_queue_reads_nothing(self, db_session, printer_factory, dispatcher, reads, monkeypatch):
        printer, queue = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        queue.is_paused = True
        db_session.add(PrintQueueItem(queue_id=printer.id, position=1))
        await db_session.commit()
        await _setting_on(db_session)

        await _pass(dispatcher, printer.id, monkeypatch, Client())

        assert reads.started == []


class TestAutoQueueWork:
    async def test_a_printer_only_an_autoqueue_job_could_take_reads(
        self, db_session, printer_factory, dispatcher, reads, monkeypatch, routing_item
    ):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(routing_item(target_model="A1MINI", status="pending", position=1))
        await db_session.commit()
        await _setting_on(db_session)

        await _pass(dispatcher, printer.id, monkeypatch, Client())

        assert reads.started == [(printer.id, [(0, 1)])]
        await reads.release()

    async def test_no_waiting_job_reads_nothing(self, db_session, printer_factory, dispatcher, reads, monkeypatch):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        await _setting_on(db_session)

        await _pass(dispatcher, printer.id, monkeypatch, Client())

        assert reads.started == []

    async def test_an_autoqueue_job_for_another_model_reads_nothing(
        self, db_session, printer_factory, dispatcher, reads, monkeypatch, routing_item
    ):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        db_session.add(routing_item(target_model="H2D", status="pending", position=1))
        await db_session.commit()
        await _setting_on(db_session)

        await _pass(dispatcher, printer.id, monkeypatch, Client())

        assert reads.started == []


class TestTheRead:
    async def test_what_the_printer_never_took_is_tried_again_and_a_read_slot_gets_its_k_profile(
        self, dispatcher, monkeypatch
    ):
        from backend.app.api.routes import printers as printer_routes

        class Reading(Client):
            def ams_refresh_tray(self, ams_id, slot):
                if slot == 2:
                    return False, "refused"
                self.state.tray_read_done_bits |= 1 << slot
                return True, "sent"

            async def await_rfid_refresh(self, ams_id, slot):
                return True, "accepted"

        client = Reading()
        client.state.tray_exist_bits = 0b0111
        applied = AsyncMock()
        monkeypatch.setattr(printer_routes, "_apply_pa_after_refresh", applied)
        monkeypatch.setattr(print_pass.printer_manager, "get_client", lambda pid: client)
        dispatcher._spool_reads_tried[7] = {(0, 1), (0, 2)}

        await dispatcher._run_spool_read(7, [(0, 1), (0, 2)])

        assert dispatcher._spool_reads_tried[7] == {(0, 1)}
        applied.assert_awaited_once_with(7, 0, 1)
