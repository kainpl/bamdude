"""«Filament Out of Stock» through the queues' real passes (upstream #3590, G02 N16).

A job pinned to a colour that no printer holds waits in either queue. With the
farm's ``filament_override_inventory`` on and the inventory holding none of that
filament, its waiting reason says «none left in inventory» and the event is sent
once per channel the job newly waits for -- never while the setting is off, and
never for a filament the inventory still holds or never knew. A pass that did not
ask the inventory about the channel (a busy printer, a reconnect) keeps what was
sent, and so does a pass whose inventory read failed; a restart does not send
again a channel whose «none left» the row showed before it, whatever the row
said meanwhile and whichever channel answered first (review r1 M2, m1; r2 m1,
m2; r3 m1, n1). A printer queue's filament wait names its printer and the
colour, whatever the setting.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.services import print_scheduler as print_pass
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.inventory_stock import OutOfStock
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.queue_test_database import test_engine as test_engine
from backend.tests.integration.test_auto_queue_scheduler import (
    _idle_status,
    _make_printer_with_queue,
    _patch_printer_manager,
    routing_item as routing_item,
    scheduler as scheduler,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

NOW = datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def out_of_stock(monkeypatch):
    spy = AsyncMock()
    monkeypatch.setattr("backend.app.services.notification_service.notification_service.on_filament_out_of_stock", spy)
    monkeypatch.setattr(
        "backend.app.services.notification_service.notification_service.on_queue_job_waiting", AsyncMock()
    )
    return spy


async def _setting_on(db) -> None:
    db.add(Settings(key="filament_override_inventory", value="true"))
    await db.commit()


def _white_pla(*, archived: bool) -> Spool:
    return Spool(
        material="PLA", rgba="FFFFFFFF", label_weight=1000, weight_used=0, archived_at=NOW if archived else None
    )


class TestAutoQueue:
    async def _waiting_job(self, db_session, printer_factory, routing_item):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI")
        item = routing_item(target_model="A1MINI", status="pending", position=1, force_color_match=True)
        db_session.add(item)
        await db_session.commit()
        # Loaded: red PLA only. The job wants white.
        return printer, item, {printer.id: _idle_status(["PLA"], ["FF0000FF"])}

    async def test_none_left_is_said_and_sent_once(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock
    ):
        printer, item, states = await self._waiting_job(db_session, printer_factory, routing_item)
        db_session.add(_white_pla(archived=True))
        await _setting_on(db_session)

        one, two = _patch_printer_manager({printer.id}, states)
        with one, two:
            await scheduler.tick()
            await scheduler.tick()

        assert item.status == "pending"
        assert "none left in inventory" in item.waiting_reason
        assert out_of_stock.await_count == 1
        kwargs = out_of_stock.await_args.kwargs
        assert kwargs["target_model"] == "A1 Mini"
        # The filament as the reason names it; the template itself says «none left in inventory».
        assert kwargs["filament"].startswith("PLA in ") and "none left" not in kwargs["filament"]
        assert "printer_id" not in kwargs  # a job aimed at a model: no printer's providers

    async def test_nothing_is_said_while_the_setting_is_off(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock
    ):
        printer, item, states = await self._waiting_job(db_session, printer_factory, routing_item)
        db_session.add(_white_pla(archived=True))
        await db_session.commit()

        one, two = _patch_printer_manager({printer.id}, states)
        with one, two:
            await scheduler.tick()

        assert item.waiting_reason and "none left" not in item.waiting_reason
        out_of_stock.assert_not_awaited()

    @pytest.mark.parametrize("archived", [False, None])
    async def test_stock_left_or_never_held_is_not_out_of_stock(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock, archived
    ):
        printer, item, states = await self._waiting_job(db_session, printer_factory, routing_item)
        if archived is not None:
            db_session.add(_white_pla(archived=archived))
        await _setting_on(db_session)

        one, two = _patch_printer_manager({printer.id}, states)
        with one, two:
            await scheduler.tick()

        assert item.waiting_reason and "none left" not in item.waiting_reason
        out_of_stock.assert_not_awaited()

    async def test_a_pass_that_asks_nothing_keeps_what_was_sent(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock, monkeypatch
    ):
        """A busy printer is refused before routing and asks the inventory nothing: the channel's notice holds
        through that pass, and the printer's next free moment does not say it again."""
        from backend.app.services import auto_queue_scheduler as aqs

        printer, item, states = await self._waiting_job(db_session, printer_factory, routing_item)
        db_session.add(_white_pla(archived=True))
        await _setting_on(db_session)
        real_busy = aqs.busy_printer_ids
        busy = {"on": False}

        async def busy_ids(db, now):
            ids = set(await real_busy(db, now))
            return ids | {printer.id} if busy["on"] else ids

        monkeypatch.setattr(aqs, "busy_printer_ids", busy_ids)

        one, two = _patch_printer_manager({printer.id}, states)
        with one, two:
            await scheduler.tick()
            busy["on"] = True
            await scheduler.tick()
            busy["on"] = False
            await scheduler.tick()

        assert "none left in inventory" in item.waiting_reason
        assert out_of_stock.await_count == 1

    async def test_a_restart_does_not_send_again_what_the_row_showed(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock
    ):
        printer, item, states = await self._waiting_job(db_session, printer_factory, routing_item)
        db_session.add(_white_pla(archived=True))
        await _setting_on(db_session)

        one, two = _patch_printer_manager({printer.id}, states)
        with one, two:
            await scheduler.tick()
            scheduler.stop()  # what a new process remembers: nothing
            await scheduler.tick()

        assert out_of_stock.await_count == 1

    async def test_a_restart_while_another_printer_changed_says_nothing_new(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock, monkeypatch
    ):
        """Review r2 m1: the waiting reason names every printer; one that took other work during the restart changes
        the sentence, not the job's fact."""
        import backend.app.services.auto_queue_scheduler as aqs

        a, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", name="A")
        b, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", name="B")
        item = routing_item(target_model="A1MINI", status="pending", position=1, force_color_match=True)
        db_session.add_all([item, _white_pla(archived=True)])
        await db_session.commit()
        await _setting_on(db_session)
        red = _idle_status(["PLA"], ["FF0000FF"])
        real_busy = aqs.busy_printer_ids
        busy: set[int] = set()

        async def busy_ids(db, now):
            return set(await real_busy(db, now)) | busy

        monkeypatch.setattr(aqs, "busy_printer_ids", busy_ids)
        one, two = _patch_printer_manager({a.id, b.id}, {a.id: red, b.id: red})
        with one, two:
            await scheduler.tick()
            before = item.waiting_reason
            scheduler.stop()  # what a new process remembers: nothing
            busy.add(b.id)
            await scheduler.tick()

        assert item.waiting_reason != before and "none left in inventory" in item.waiting_reason
        assert out_of_stock.await_count == 1

    async def test_a_restart_whose_first_answer_is_another_channel_says_nothing_new(
        self, db_session, printer_factory, scheduler, out_of_stock, tmp_path
    ):
        """Review r3 m1: A holds red and refuses the white channel (none left); B holds a white spool the inventory
        has used up and refuses the red channel (in stock). After a restart B is up a tick before A: the job's first
        answer is the red channel's, and the white one's comes after it -- still the fact the row showed."""
        path = write_routing_3mf(
            tmp_path / "two-colour.3mf",
            {
                1: [
                    {"id": 1, "type": "PLA", "color": "#FFFFFF", "used_g": "1"},
                    {"id": 2, "type": "PLA", "color": "#FF0000", "used_g": "1"},
                ]
            },
            model="A1MINI",
        )
        item = AutoQueueItem(
            library_file=LibraryFile(
                filename=path.name, file_path=str(path), file_type="gcode", file_size=path.stat().st_size
            ),
            target_model="A1MINI",
            status="pending",
            position=1,
            force_color_match=True,
        )
        a, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", name="A")
        b, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", name="B")
        red = Spool(material="PLA", rgba="FF0000FF", label_weight=1000, weight_used=0)
        db_session.add_all([item, _white_pla(archived=True), red])
        await db_session.commit()
        await _setting_on(db_session)
        states = {a.id: _idle_status(["PLA"], ["FF0000FF"]), b.id: _idle_status(["PLA"], ["FFFFFFFF"])}

        one, two = _patch_printer_manager({a.id, b.id}, states)
        with one, two:
            await scheduler.tick()
        before = item.waiting_reason
        scheduler.stop()  # what a new process remembers: nothing
        one, two = _patch_printer_manager({b.id}, states)
        with one, two:
            await scheduler.tick()
        one, two = _patch_printer_manager({a.id, b.id}, states)
        with one, two:
            await scheduler.tick()

        assert "none left in inventory" in before and item.waiting_reason == before
        assert out_of_stock.await_count == 1

    async def test_a_failed_inventory_read_keeps_what_was_sent(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock, monkeypatch
    ):
        """Review r2 m2: a locked database for one pass is no answer about the filament."""
        import backend.app.services.inventory_stock as inventory

        printer, item, states = await self._waiting_job(db_session, printer_factory, routing_item)
        db_session.add(_white_pla(archived=True))
        await _setting_on(db_session)
        real = inventory.inventory_stock
        failing = {"on": False}

        async def flaky(*args, **kwargs):
            if failing["on"]:
                raise RuntimeError("database is locked")
            return await real(*args, **kwargs)

        monkeypatch.setattr(inventory, "inventory_stock", flaky)
        one, two = _patch_printer_manager({printer.id}, states)
        with one, two:
            await scheduler.tick()
            failing["on"] = True
            await scheduler.tick()
            failing["on"] = False
            await scheduler.tick()

        assert "none left in inventory" in item.waiting_reason
        assert out_of_stock.await_count == 1

    async def test_a_channel_out_of_stock_again_is_said_again(
        self, db_session, printer_factory, scheduler, routing_item, out_of_stock
    ):
        """Stock came back and ran out again: a new fact, said again -- the restart rule hides nothing here."""
        printer, item, states = await self._waiting_job(db_session, printer_factory, routing_item)
        db_session.add(_white_pla(archived=True))
        await _setting_on(db_session)
        bought = _white_pla(archived=False)

        one, two = _patch_printer_manager({printer.id}, states)
        with one, two:
            await scheduler.tick()
            db_session.add(bought)
            await db_session.commit()
            await scheduler.tick()
            assert "none left" not in item.waiting_reason
            bought.archived_at = NOW
            await db_session.commit()
            await scheduler.tick()

        assert out_of_stock.await_count == 2


def _new_dispatcher(monkeypatch) -> print_pass.PrintScheduler:
    """A printer-queue scheduler as a new process has it: nothing in memory."""
    scheduler = print_pass.PrintScheduler()
    monkeypatch.setattr(scheduler, "_check_auto_drying", AsyncMock())
    monkeypatch.setattr(scheduler, "_start_print", AsyncMock(return_value=True))
    return scheduler


@pytest.fixture
def dispatcher(monkeypatch, test_engine):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(print_pass, "async_session", factory)
    return _new_dispatcher(monkeypatch)


class TestPrinterQueue:
    DEFERRED = RoutingDeferred(
        "color_mismatch",
        params={"slot": 1, "wanted": "PLA", "colour": "Jade White", "loaded": "PLA (#FF0000)"},
    )

    async def _row(self, db_session, printer_factory, monkeypatch, *, none_left: bool, deferrals=None):
        printer, _ = await _make_printer_with_queue(db_session, printer_factory, model="A1MINI", name="Bench A1 mini")
        item = PrintQueueItem(queue_id=printer.id, position=1)
        db_session.add(item)
        await db_session.commit()

        async def preflight(db, row, printer_id, *, cache=None, prefer_lowest=None):
            raise deferrals.pop(0) if deferrals else self.DEFERRED

        asked = AsyncMock(return_value=OutOfStock(1, "PLA", "#FFFFFF", "") if none_left else None)
        monkeypatch.setattr(print_pass, "preflight_item", preflight)
        monkeypatch.setattr(print_pass, "none_left_channel", asked)
        monkeypatch.setattr(
            "backend.app.services.filament_intake.read_item_requirements",
            AsyncMock(return_value=SimpleNamespace(status="ok")),
        )
        monkeypatch.setattr(print_pass, "effective_slots", lambda requirements, policy: [{"slot_id": 1}])
        return printer, item, asked

    async def _pass(self, dispatcher, printer):
        one, two = _patch_printer_manager({printer.id})
        with one, two:
            await dispatcher.check_queue()

    async def _reason(self, db_session, item_id) -> str:
        row = await db_session.scalar(
            select(PrintQueueItem).where(PrintQueueItem.id == item_id).execution_options(populate_existing=True)
        )
        assert row.waiting_reason_code == "filament_unavailable"
        return row.waiting_reason

    async def test_the_wait_names_its_printer_and_colour_whatever_the_setting(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        printer, item, asked = await self._row(db_session, printer_factory, monkeypatch, none_left=True)

        await self._pass(dispatcher, printer)

        reason = await self._reason(db_session, item.id)
        assert reason.startswith("Bench A1 mini: ")
        assert "PLA in Jade White" in reason and "none left" not in reason
        asked.assert_not_awaited()  # the setting is off: the inventory is not asked
        out_of_stock.assert_not_awaited()

    async def test_none_left_is_said_and_sent_once_to_the_printers_providers(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        printer, item, _asked = await self._row(db_session, printer_factory, monkeypatch, none_left=True)
        await _setting_on(db_session)

        await self._pass(dispatcher, printer)
        await self._pass(dispatcher, printer)

        assert "PLA in Jade White – none left in inventory" in await self._reason(db_session, item.id)
        assert out_of_stock.await_count == 1
        kwargs = out_of_stock.await_args.kwargs
        assert (kwargs["printer_id"], kwargs["printer_name"]) == (printer.id, "Bench A1 mini")
        assert kwargs["filament"] == "PLA in Jade White"

    async def test_stock_left_sends_nothing(self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock):
        printer, item, asked = await self._row(db_session, printer_factory, monkeypatch, none_left=False)
        await _setting_on(db_session)

        await self._pass(dispatcher, printer)

        assert "none left" not in await self._reason(db_session, item.id)
        asked.assert_awaited()
        out_of_stock.assert_not_awaited()

    async def test_a_wait_the_inventory_was_not_asked_about_keeps_what_was_sent(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        """A reconnect between two colour refusals (the AMS not known for one pass) names no channel: it is no
        answer about the filament, and the notice is not said again."""
        transient = RoutingDeferred("feed_state_unavailable")
        printer, item, _asked = await self._row(
            db_session, printer_factory, monkeypatch, none_left=True, deferrals=[self.DEFERRED, transient]
        )
        await _setting_on(db_session)

        for _ in range(3):
            await self._pass(dispatcher, printer)

        assert "none left in inventory" in await self._reason(db_session, item.id)
        assert out_of_stock.await_count == 1

    async def test_a_restart_does_not_send_again_what_the_row_showed(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        printer, item, _asked = await self._row(db_session, printer_factory, monkeypatch, none_left=True)
        await _setting_on(db_session)

        await self._pass(dispatcher, printer)
        dispatcher = _new_dispatcher(monkeypatch)  # a restart
        await self._pass(dispatcher, printer)

        assert out_of_stock.await_count == 1

    async def test_a_restart_whose_first_pass_finds_the_printer_offline_says_nothing_new(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        """Review r2 m1: the first pass after a start runs before the printer's session is up and writes «Printer
        offline»; the next one finds the same «none left». The row showed it before the restart."""
        printer, item, _asked = await self._row(db_session, printer_factory, monkeypatch, none_left=True)
        await _setting_on(db_session)

        await self._pass(dispatcher, printer)
        before = await self._reason(db_session, item.id)
        dispatcher = _new_dispatcher(monkeypatch)  # a restart
        one, two = _patch_printer_manager(set())
        with one, two:
            await dispatcher.check_queue()
        await self._pass(dispatcher, printer)

        assert await self._reason(db_session, item.id) == before
        assert out_of_stock.await_count == 1

    async def test_a_restart_whose_first_answer_is_another_channel_says_nothing_new(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        """Review r3 m1: before the restart the wait names channel 1 (none left, announced); the first answer after
        it is channel 2's (in stock); then channel 1 again, in the words the row showed."""
        white = self.DEFERRED
        red = RoutingDeferred("color_mismatch", params={"slot": 2, "wanted": "PLA", "colour": "Red", "loaded": "-"})
        printer, item, asked = await self._row(
            db_session, printer_factory, monkeypatch, none_left=True, deferrals=[white, red, white]
        )

        async def by_slot(db, stock, slots, slot_id):
            return OutOfStock(1, "PLA", "#FFFFFF", "") if slot_id == 1 else None

        asked.side_effect = by_slot
        monkeypatch.setattr(
            print_pass, "effective_slots", lambda requirements, policy: [{"slot_id": 1}, {"slot_id": 2}]
        )
        await _setting_on(db_session)

        await self._pass(dispatcher, printer)
        before = await self._reason(db_session, item.id)
        dispatcher = _new_dispatcher(monkeypatch)  # a restart
        await self._pass(dispatcher, printer)
        await self._pass(dispatcher, printer)

        assert await self._reason(db_session, item.id) == before
        assert out_of_stock.await_count == 1

    async def test_a_phrase_inside_another_channels_phrase_was_not_shown(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        """Review r3 n1: «PA-CF in Black – none left» is inside «PPA-CF in Black – none left». The row showed only
        the PPA-CF channel before the restart; the PA-CF channel running out after it is a new fact."""
        ppa = RoutingDeferred("color_mismatch", params={"slot": 2, "wanted": "PPA-CF", "colour": "Black"})
        pa = RoutingDeferred("color_mismatch", params={"slot": 1, "wanted": "PA-CF", "colour": "Black"})
        printer, item, asked = await self._row(
            db_session, printer_factory, monkeypatch, none_left=True, deferrals=[ppa, pa]
        )

        async def by_slot(db, stock, slots, slot_id):
            return OutOfStock(slot_id, "PPA-CF" if slot_id == 2 else "PA-CF", "#000000", "")

        asked.side_effect = by_slot
        monkeypatch.setattr(
            print_pass, "effective_slots", lambda requirements, policy: [{"slot_id": 1}, {"slot_id": 2}]
        )
        await _setting_on(db_session)

        await self._pass(dispatcher, printer)
        dispatcher = _new_dispatcher(monkeypatch)  # a restart
        await self._pass(dispatcher, printer)

        assert "PA-CF in Black – none left in inventory" in await self._reason(db_session, item.id)
        assert [call.kwargs["filament"] for call in out_of_stock.await_args_list] == [
            "PPA-CF in Black",
            "PA-CF in Black",
        ]

    async def test_a_failed_inventory_read_keeps_what_was_sent(
        self, db_session, printer_factory, dispatcher, monkeypatch, out_of_stock
    ):
        """Review r2 m2: a pass whose inventory read failed gives no answer about the channel."""
        printer, item, asked = await self._row(db_session, printer_factory, monkeypatch, none_left=True)
        await _setting_on(db_session)
        found = asked.return_value

        async def locked(db, stock, slots, slot_id):
            stock.failed = True
            return None

        await self._pass(dispatcher, printer)
        asked.side_effect = locked
        await self._pass(dispatcher, printer)
        asked.side_effect = None
        asked.return_value = found
        await self._pass(dispatcher, printer)

        assert "none left in inventory" in await self._reason(db_session, item.id)
        assert out_of_stock.await_count == 1
