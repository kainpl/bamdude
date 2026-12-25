"""A swap printer's plate changer counts its plates (upstream #3575, G02 N14).

Counted and shown only in Swap mode with a capacity set (owner, 2026-12-14); every plate change spends one
-- our ``change_table`` (the completion's, the reconcile's owed one, a person's run of it) and a file's own
swap sequence alike. At zero the printer takes no work: its queue waits, AutoQueue passes it over, the
dispatch refuses to start on it, and a downtime wait runs -- until a person refills the changer. A count
that could not be booked reads as empty until it is reset.
"""

from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

import pytest
from sqlalchemy import select

from backend.app.core import database
from backend.app.models.downtime import DowntimeWait
from backend.app.models.macro import Macro
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.settings import Settings
from backend.app.services import downtime_triggers, live_projection, plate_changer
from backend.app.services.downtime_waits import CHANGER
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.live_authority import Entitlements
from backend.app.services.printer_manager import PrinterManager, printer_manager
from backend.tests.unit.services.test_background_dispatch import dispatch_claim_db  # noqa: F401

pytestmark = [pytest.mark.integration]

_BACKEND = Path(__file__).resolve().parents[2]
T0 = datetime(2026, 12, 14, 9, 0)


@pytest.fixture(autouse=True)
def _no_unknown_count_left():
    yield
    plate_changer._count_unknown.clear()


@pytest.fixture
def pushed(monkeypatch):
    from backend.app.core.websocket import ws_manager

    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, "send_printer_plates_changed", sent)
    return sent


@pytest.fixture
def announced(monkeypatch):
    from backend.app.services.notification_service import notification_service

    sent = AsyncMock()
    monkeypatch.setattr(notification_service, "on_plate_changer_empty", sent)
    return sent


async def _swap_printer(printer_factory, *, capacity=5, remaining=5, swap=True, **kwargs):
    return await printer_factory(
        swap_mode_enabled=swap, plate_capacity=capacity, plates_remaining=remaining, model="A1MINI", **kwargs
    )


async def _direct_print(service, kind: str, printer):
    """«Print» on one printer: the library file or the archive ``dispatch_claim_db`` seeds."""
    return await service._dispatch(
        kind=kind,
        source_id=22 if kind == "print_library_file" else 1,
        source_name="cube",
        printer_id=printer.id,
        printer_name=printer.name,
        options={},
        requested_by_user_id=None,
        requested_by_username=None,
    )


async def _count(printer_id: int) -> tuple[int | None, int | None]:
    async with database.async_session() as db:
        row = (
            await db.execute(select(Printer.plate_capacity, Printer.plates_remaining).where(Printer.id == printer_id))
        ).one()
    return row.plate_capacity, row.plates_remaining


class TestAPlateChange:
    async def test_counts_one_plate_down_and_pushes_the_count(self, db_session, printer_factory, pushed, announced):
        printer = await _swap_printer(printer_factory, capacity=3, remaining=2)

        await plate_changer.spend_plate(printer.id, cause=plate_changer.CAUSE_CHANGE_TABLE)

        assert await _count(printer.id) == (3, 1)
        pushed.assert_awaited_once_with(printer.id, 1, 3)
        announced.assert_not_awaited()

    async def test_the_last_plate_is_announced_once_and_the_count_never_goes_below_zero(
        self, db_session, printer_factory, pushed, announced
    ):
        printer = await _swap_printer(printer_factory, capacity=3, remaining=1, name="Mini 1")

        await plate_changer.spend_plate(printer.id, cause=plate_changer.CAUSE_CHANGE_TABLE)
        await plate_changer.spend_plate(printer.id, cause=plate_changer.CAUSE_BAKED)

        assert await _count(printer.id) == (3, 0)
        announced.assert_awaited_once_with(printer.id, "Mini 1", 3, ANY, count_unknown=False)
        pushed.assert_awaited_once_with(printer.id, 0, 3)
        async with database.async_session() as db:
            assert await plate_changer.empty_printer_ids(db) == {printer.id}

    @pytest.mark.parametrize(("swap", "capacity"), [(False, 5), (True, None)])
    async def test_a_printer_that_does_not_count_spends_nothing(
        self, db_session, printer_factory, pushed, announced, swap, capacity
    ):
        remaining = 4 if capacity else None
        printer = await _swap_printer(printer_factory, capacity=capacity, remaining=remaining, swap=swap)

        await plate_changer.spend_plate(printer.id, cause=plate_changer.CAUSE_CHANGE_TABLE)

        assert await _count(printer.id) == (capacity, remaining)
        pushed.assert_not_awaited()
        announced.assert_not_awaited()
        async with database.async_session() as db:
            assert await plate_changer.empty_printer_ids(db) == set()

    async def test_a_count_that_cannot_be_booked_reads_as_empty_until_it_is_reset(
        self, db_session, printer_factory, pushed, announced, monkeypatch
    ):
        printer = await _swap_printer(printer_factory, capacity=5, remaining=3, name="Mini 2")
        real = database.async_session
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("database is locked")
            return real()

        monkeypatch.setattr(database, "async_session", flaky)

        await plate_changer.spend_plate(printer.id, cause=plate_changer.CAUSE_CHANGE_TABLE)

        monkeypatch.setattr(database, "async_session", real)
        assert plate_changer.is_count_unknown(printer.id)
        assert await _count(printer.id) == (5, 0)
        pushed.assert_awaited_once_with(printer.id, 0, 5)
        announced.assert_awaited_once_with(printer.id, "Mini 2", 5, ANY, count_unknown=True)


class TestEmpty:
    @pytest.mark.parametrize(
        ("swap", "capacity", "remaining", "empty"),
        [
            (True, 5, 0, True),
            (True, 5, 2, False),
            (True, 5, None, True),
            (True, None, None, False),
            (False, 5, 0, False),  # outside Swap mode nothing is counted, whatever is stored
        ],
    )
    def test_reads_the_rows_own_columns(self, swap, capacity, remaining, empty):
        row = SimpleNamespace(id=1, swap_mode_enabled=swap, plate_capacity=capacity, plates_remaining=remaining)
        assert plate_changer.is_empty(row) is empty

    def test_an_unknown_count_is_empty(self):
        row = SimpleNamespace(id=9, swap_mode_enabled=True, plate_capacity=5, plates_remaining=4)
        plate_changer._count_unknown.add(9)
        assert plate_changer.is_empty(row)


class TestTheRefill:
    async def test_fills_the_changer_and_trusts_the_count_again(
        self, async_client, db_session, printer_factory, pushed
    ):
        from backend.app.services.print_scheduler import scheduler

        printer = await _swap_printer(printer_factory, capacity=5, remaining=0)
        plate_changer._count_unknown.add(printer.id)

        with patch.object(scheduler, "wake") as wake:
            response = await async_client.post(f"/api/v1/printers/{printer.id}/refill-plates")

        assert response.status_code == 200, response.text
        # The job the empty changer held is looked at now (upstream #3968).
        wake.assert_called_once_with()
        assert (response.json()["plate_capacity"], response.json()["plates_remaining"]) == (5, 5)
        assert await _count(printer.id) == (5, 5)
        assert not plate_changer.is_count_unknown(printer.id)
        assert response.json()["plates_count_unknown"] is False
        pushed.assert_awaited_once_with(printer.id, 5, 5)

    async def test_a_count_nobody_knows_is_said_by_the_printer_whatever_is_stored(
        self, async_client, db_session, printer_factory
    ):
        """Review r1 m4: the database may refuse the zero too; the card reads the changer as the server does."""
        printer = await _swap_printer(printer_factory, capacity=5, remaining=3)
        plate_changer._count_unknown.add(printer.id)

        body = (await async_client.get(f"/api/v1/printers/{printer.id}")).json()

        assert (body["plates_remaining"], body["plates_count_unknown"]) == (3, True)

    @pytest.mark.parametrize(("swap", "capacity"), [(False, 5), (True, None)])
    async def test_a_printer_that_counts_nothing_has_no_unknown_count(
        self, async_client, db_session, printer_factory, swap, capacity
    ):
        """Review r2 n1: the mark is read only where the server reads it -- Swap mode with a capacity."""
        printer = await _swap_printer(printer_factory, capacity=capacity, remaining=None, swap=swap)
        plate_changer._count_unknown.add(printer.id)

        body = (await async_client.get(f"/api/v1/printers/{printer.id}")).json()

        assert body["plates_count_unknown"] is False

    @pytest.mark.parametrize(("swap", "capacity"), [(False, 5), (True, None)])
    async def test_a_printer_that_counts_nothing_is_refused(
        self, async_client, db_session, printer_factory, swap, capacity
    ):
        printer = await _swap_printer(printer_factory, capacity=capacity, remaining=None, swap=swap)

        response = await async_client.post(f"/api/v1/printers/{printer.id}/refill-plates")

        assert response.status_code == 400
        assert "counts no plates" in response.json()["detail"]

    async def test_a_missing_printer_is_404(self, async_client, db_session):
        assert (await async_client.post("/api/v1/printers/987654/refill-plates")).status_code == 404


class TestTheQueuePageSeesTheChanger:
    """The queue page says why an empty queue gets nothing: the printer queue carries the dispatch's own rule."""

    @staticmethod
    async def _queue(db_session, printer):
        db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
        await db_session.commit()

    @pytest.mark.parametrize(
        ("swap", "capacity", "remaining", "unknown", "empty", "shown_capacity"),
        [
            (True, 5, 0, False, True, 5),
            (True, 5, None, False, True, 5),
            (True, 5, 3, True, True, 5),
            (True, 5, 3, False, False, 5),
            (False, 5, 0, False, False, None),
            (True, None, 0, False, False, None),
        ],
    )
    async def test_the_list_and_one_queue_carry_the_changer(
        self, async_client, db_session, printer_factory, swap, capacity, remaining, unknown, empty, shown_capacity
    ):
        printer = await _swap_printer(printer_factory, capacity=capacity, remaining=remaining, swap=swap)
        await self._queue(db_session, printer)
        if unknown:
            plate_changer._count_unknown.add(printer.id)

        listed = next(q for q in (await async_client.get("/api/v1/queues/")).json() if q["printer_id"] == printer.id)
        one = (await async_client.get(f"/api/v1/queues/{printer.id}")).json()

        for body in (listed, one):
            assert (body["plate_changer_empty"], body["plate_capacity"]) == (empty, shown_capacity)

    async def test_a_refill_clears_the_mark(self, async_client, db_session, printer_factory, pushed):
        printer = await _swap_printer(printer_factory, capacity=5, remaining=0)
        await self._queue(db_session, printer)
        assert (await async_client.get(f"/api/v1/queues/{printer.id}")).json()["plate_changer_empty"] is True

        assert (await async_client.post(f"/api/v1/printers/{printer.id}/refill-plates")).status_code == 200

        assert (await async_client.get(f"/api/v1/queues/{printer.id}")).json()["plate_changer_empty"] is False

    @pytest.mark.parametrize("swap", [False, True])
    async def test_switching_swap_mode_tells_the_open_pages(
        self, async_client, db_session, printer_factory, pushed, swap
    ):
        """Swap mode decides whether the changer counts, so the queue page's mark moves with it at once."""
        printer = await _swap_printer(printer_factory, capacity=5, remaining=0, swap=not swap)

        response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"swap_mode_enabled": swap})

        assert response.status_code == 200, response.text
        pushed.assert_awaited_once_with(printer.id, 0, 5)


class TestTheEdit:
    async def _patch(self, client, printer_id, body):
        return await client.patch(f"/api/v1/printers/{printer_id}", json=body)

    async def test_a_capacity_turns_counting_on_with_a_full_changer(
        self, async_client, db_session, printer_factory, pushed
    ):
        printer = await _swap_printer(printer_factory, capacity=None, remaining=None)

        response = await self._patch(async_client, printer.id, {"plate_capacity": 10})

        assert response.status_code == 200, response.text
        assert await _count(printer.id) == (10, 10)
        pushed.assert_awaited_once_with(printer.id, 10, 10)

    async def test_a_null_capacity_turns_counting_off(self, async_client, db_session, printer_factory):
        printer = await _swap_printer(printer_factory, capacity=10, remaining=3)

        assert (await self._patch(async_client, printer.id, {"plate_capacity": None})).status_code == 200

        assert await _count(printer.id) == (None, None)

    async def test_plates_left_above_the_capacity_are_refused(self, async_client, db_session, printer_factory):
        printer = await _swap_printer(printer_factory, capacity=10, remaining=5)

        alone = await self._patch(async_client, printer.id, {"plates_remaining": 11})
        both = await self._patch(async_client, printer.id, {"plate_capacity": 4, "plates_remaining": 6})

        assert alone.status_code == 400
        assert both.status_code == 422
        assert await _count(printer.id) == (10, 5)

    async def test_a_rename_repeating_the_capacity_is_no_reset(self, async_client, db_session, printer_factory, pushed):
        printer = await _swap_printer(printer_factory, capacity=10, remaining=4)
        plate_changer._count_unknown.add(printer.id)

        response = await self._patch(async_client, printer.id, {"name": "Renamed", "plate_capacity": 10})

        assert response.status_code == 200, response.text
        assert await _count(printer.id) == (10, 4)
        assert plate_changer.is_count_unknown(printer.id), "only a person's new count is trusted again"
        pushed.assert_not_awaited()

    async def test_a_smaller_capacity_clamps_the_count_and_a_larger_one_keeps_it(
        self, async_client, db_session, printer_factory
    ):
        printer = await _swap_printer(printer_factory, capacity=10, remaining=7)

        assert (await self._patch(async_client, printer.id, {"plate_capacity": 4})).status_code == 200
        assert await _count(printer.id) == (4, 4)
        assert (await self._patch(async_client, printer.id, {"plate_capacity": 10})).status_code == 200
        assert await _count(printer.id) == (10, 4)

    async def test_plates_left_set_by_a_person_are_trusted_again(self, async_client, db_session, printer_factory):
        printer = await _swap_printer(printer_factory, capacity=10, remaining=0)
        plate_changer._count_unknown.add(printer.id)

        assert (await self._patch(async_client, printer.id, {"plates_remaining": 6})).status_code == 200

        assert await _count(printer.id) == (10, 6)
        assert not plate_changer.is_count_unknown(printer.id)

    async def test_the_display_flag_takes_a_value_and_ignores_a_null(self, async_client, db_session, printer_factory):
        printer = await _swap_printer(printer_factory)

        assert (await self._patch(async_client, printer.id, {"plate_changer_show_count": None})).json()[
            "plate_changer_show_count"
        ] is True
        assert (await self._patch(async_client, printer.id, {"plate_changer_show_count": False})).json()[
            "plate_changer_show_count"
        ] is False


class TestEveryChangeTableSpendsAPlate:
    async def test_a_persons_run_from_the_printer_card(
        self, async_client, db_session, printer_factory, pushed, monkeypatch
    ):
        printer = await _swap_printer(printer_factory, capacity=5, remaining=5)
        macro = Macro(
            name="Change table",
            event="swap_mode_change_table",
            action_type="gcode",
            gcode="M400",
            printer_models='["*"]',
            enabled=True,
        )
        db_session.add(macro)
        await db_session.commit()
        monkeypatch.setattr(printer_manager, "ensure_fresh_connection_for_printer", AsyncMock(return_value=True))
        monkeypatch.setattr(
            printer_manager,
            "get_client",
            lambda _pid: SimpleNamespace(state=SimpleNamespace(connected=True, state="IDLE")),
        )
        monkeypatch.setattr(
            "backend.app.services.macro_executor.send_macro_and_await_ack", AsyncMock(return_value=(True, ""))
        )

        response = await async_client.post(f"/api/v1/macros/{macro.id}/execute", params={"printer_id": printer.id})

        assert response.status_code == 200, response.text
        assert await _count(printer.id) == (5, 4)

    async def test_the_wait_calls_on_send_right_before_the_command(self, monkeypatch):
        manager = PrinterManager()
        manager._clients[1] = SimpleNamespace(state=SimpleNamespace(connected=True))
        order: list[str] = []

        async def ack(*_args, **_kwargs):
            order.append("sent")
            event, result = manager._macro_waiters[1]
            result["status"] = "completed"
            event.set()
            return True, "ack"

        async def spend():
            order.append("spent")

        monkeypatch.setattr("backend.app.services.macro_executor.send_macro_and_await_ack", ack)

        ok, _msg = await asyncio.wait_for(manager.execute_macro_and_wait(1, "M400", "Change table", on_send=spend), 5)

        assert ok
        assert order == ["spent", "sent"]

    async def test_a_command_that_may_not_run_spends_nothing(self):
        manager = PrinterManager()
        manager._clients[1] = SimpleNamespace(state=SimpleNamespace(connected=True))
        spend = AsyncMock()

        ok, msg = await manager.execute_macro_and_wait(1, "M400", "Change table", may_run=lambda: False, on_send=spend)

        assert (ok, msg) == (False, "Print superseded")
        spend.assert_not_awaited()


class TestNoWorkOnAnEmptyChanger:
    async def test_the_dispatch_refuses_to_start(self, db_session, printer_factory):
        empty = await _swap_printer(printer_factory, capacity=5, remaining=0)
        full = await _swap_printer(printer_factory, capacity=5, remaining=1)
        from backend.app.services.background_dispatch import refuse_empty_plate_changer

        with pytest.raises(RoutingDeferred) as refused:
            await refuse_empty_plate_changer(db_session, empty.id)
        assert refused.value.reason == plate_changer.EMPTY
        await refuse_empty_plate_changer(db_session, full.id)

    @pytest.mark.parametrize("kind", ["print_library_file", "reprint_archive"])
    async def test_a_direct_print_is_refused_before_the_file_is_copied(
        self, monkeypatch, db_session, printer_factory, dispatch_claim_db, kind
    ):
        """Print from the library or the archive: an empty changer answers at once, with no upload to wait for."""
        from backend.app.services import queue_source_capture
        from backend.app.services.background_dispatch import BackgroundDispatchService, DispatchEnqueueRejected

        empty = await _swap_printer(printer_factory, capacity=5, remaining=0, name="Swap A1")
        service = BackgroundDispatchService()
        monkeypatch.setattr(service, "_printer_is_busy_printing", lambda *_: False)
        capture = AsyncMock(side_effect=AssertionError("the file must not be copied"))
        monkeypatch.setattr(queue_source_capture, "capture_staged", capture)

        with pytest.raises(DispatchEnqueueRejected) as refused:
            await _direct_print(service, kind, empty)

        detail = refused.value.detail()
        assert detail["code"] == plate_changer.EMPTY and detail["printer_id"] == empty.id
        assert "Swap A1" in detail["message"]
        capture.assert_not_awaited()
        assert not service.has_work_for_printer(empty.id)

    @pytest.mark.parametrize("kind", ["print_library_file", "reprint_archive"])
    async def test_a_changer_emptied_while_the_file_was_copied_refuses_the_claim(
        self, monkeypatch, db_session, printer_factory, dispatch_claim_db, kind
    ):
        """The answer that decides is the one under the claim: a count booked to zero during the copy stops it."""
        from backend.app.services import queue_batch, queue_source_capture
        from backend.app.services.background_dispatch import BackgroundDispatchService, DispatchEnqueueRejected

        printer = await _swap_printer(printer_factory, capacity=5, remaining=1)
        service = BackgroundDispatchService()
        monkeypatch.setattr(service, "_printer_is_busy_printing", lambda *_: False)
        staged = SimpleNamespace(receipt=SimpleNamespace(swap_fact=SimpleNamespace(value=False)))

        async def the_last_plate_went_while_copying(*_args, **_kwargs):
            printer.plates_remaining = 0
            await db_session.commit()
            return staged

        monkeypatch.setattr(
            queue_source_capture, "capture_staged", AsyncMock(side_effect=the_last_plate_went_while_copying)
        )
        discard = AsyncMock()
        monkeypatch.setattr(queue_source_capture, "discard_staged", discard)
        claim = AsyncMock(side_effect=AssertionError("claimed a printer with an empty changer"))
        monkeypatch.setattr(queue_batch, "claim_printer_for_direct_print", claim)

        with pytest.raises(DispatchEnqueueRejected) as refused:
            await _direct_print(service, kind, printer)

        assert refused.value.detail()["code"] == plate_changer.EMPTY
        discard.assert_awaited_once_with(staged)
        claim.assert_not_awaited()
        assert not service.has_work_for_printer(printer.id)

    @pytest.mark.parametrize(("swap", "capacity", "remaining"), [(True, 5, 1), (True, None, None), (False, 5, 0)])
    async def test_a_printer_with_a_plate_or_no_count_is_claimed(
        self, monkeypatch, db_session, printer_factory, dispatch_claim_db, swap, capacity, remaining
    ):
        from backend.app.services import queue_batch, queue_source_capture
        from backend.app.services.background_dispatch import BackgroundDispatchService

        printer = await _swap_printer(printer_factory, capacity=capacity, remaining=remaining, swap=swap)
        service = BackgroundDispatchService()
        monkeypatch.setattr(service, "_printer_is_busy_printing", lambda *_: False)
        staged = SimpleNamespace(receipt=SimpleNamespace(swap_fact=SimpleNamespace(value=False)))
        monkeypatch.setattr(queue_source_capture, "capture_staged", AsyncMock(return_value=staged))
        monkeypatch.setattr(queue_source_capture, "discard_staged", AsyncMock())

        class Claimed(Exception):
            pass

        monkeypatch.setattr(queue_batch, "claim_printer_for_direct_print", AsyncMock(side_effect=Claimed))

        with pytest.raises(Claimed):
            await _direct_print(service, "print_library_file", printer)

    async def test_the_refusal_speaks_ukrainian(self):
        from backend.app.i18n.api_errors import translate_sentence

        sentence = (
            "The plate changer of printer Swap A1 is empty – refill it, empty its bin and reset the count "
            "on the printer card."
        )
        assert "Swap A1" in translate_sentence(sentence, "uk") != sentence

    async def test_the_forecast_reads_it_as_a_halted_lane(self, db_session, printer_factory):
        """The rebalancer and the timeline read the forecast: an empty changer receives nothing there either."""
        empty = await _swap_printer(printer_factory, capacity=5, remaining=0)
        full = await _swap_printer(printer_factory, capacity=5, remaining=2)
        for printer in (empty, full):
            db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
        await db_session.commit()
        from backend.app.services import farm_forecast

        snapshot = await farm_forecast.load_snapshot(db_session, T0)

        states = {m.printer_id: (m.accepts_new_work, m.queue_halted) for m in snapshot.printers}
        assert states[empty.id] == (False, True)
        assert states[full.id] == (True, False)


class TestTheLivePush:
    def _access(self, *permissions, printers=None):
        return Entitlements(frozenset(permissions), None if printers is None else frozenset(printers), 7, "account")

    def test_carries_the_count_to_a_reader_of_the_printer_only(self):
        prepared = live_projection.PreparedEvent(
            {"type": "printer_plates_changed", "printer_id": 2, "data": {"plates_remaining": 3, "plate_capacity": 5}}
        )
        assert live_projection.shape(prepared, self._access("printers:read", printers=[2])) == {
            "type": "printer_plates_changed",
            "printer_id": 2,
            "data": {"plates_remaining": 3, "plate_capacity": 5},
        }
        assert live_projection.shape(prepared, self._access("printers:read", printers=[1])) is None
        assert live_projection.shape(prepared, self._access("websocket:connect")) is None


async def _switch_downtime(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    value = "true" if on else "false"
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value=value))
    else:
        row.value = value
    await db.commit()


async def _waits(db) -> list[DowntimeWait]:
    query = select(DowntimeWait).order_by(DowntimeWait.id).execution_options(populate_existing=True)
    return list((await db.execute(query)).scalars().all())


class TestTheDowntimeWait:
    @pytest.fixture
    async def held(self, db_session, printer_factory, monkeypatch):
        """A connected swap printer with an empty changer and a job the queue pass marked."""
        await _switch_downtime(db_session, True)
        moment = {"now": T0}
        monkeypatch.setattr(downtime_triggers, "_now", lambda: moment["now"])
        printer = await _swap_printer(printer_factory, capacity=5, remaining=0)
        db_session.add(PrinterQueue(id=printer.id, printer_id=printer.id))
        await db_session.flush()
        item = PrintQueueItem(queue_id=printer.id, status="pending", position=1)
        item.waiting_reason = "Plate changer empty"
        item.waiting_reason_code = CHANGER
        db_session.add(item)
        await db_session.commit()
        connected = {printer.id}
        monkeypatch.setattr(printer_manager, "is_connected", lambda pid: pid in connected)
        return SimpleNamespace(printer=printer, item=item, clock=moment, connected=connected)

    async def test_opens_on_the_pass_and_closes_on_the_refill(self, db_session, held, async_client):
        await downtime_triggers.plate_pass()
        [wait] = await _waits(db_session)
        assert (wait.printer_id, wait.reason, wait.ended_at) == (held.printer.id, CHANGER, None)

        held.clock["now"] = T0 + timedelta(minutes=20)
        response = await async_client.post(f"/api/v1/printers/{held.printer.id}/refill-plates")
        assert response.status_code == 200, response.text

        [closed] = await _waits(db_session)
        assert closed.ended_at == T0 + timedelta(minutes=20)

    async def test_a_printer_switched_off_waits_for_nobody(self, db_session, held):
        held.connected.clear()

        await downtime_triggers.plate_pass()

        assert await _waits(db_session) == []

    async def test_a_count_set_by_hand_closes_it_on_the_next_pass(self, db_session, held):
        await downtime_triggers.plate_pass()
        held.printer.plates_remaining = 5
        await db_session.commit()
        held.clock["now"] = T0 + timedelta(minutes=10)

        await downtime_triggers.plate_pass()

        [closed] = await _waits(db_session)
        assert closed.ended_at == T0 + timedelta(minutes=10)


def test_the_count_has_one_writer():
    """Only ``services/plate_changer.py`` writes ``plates_remaining`` -- an attribute assignment, a keyword
    (``.values(plates_remaining=...)``) or a ``setattr`` naming it. The model declares it, the migration adds
    it, the schemas carry it; nothing else writes it. A guard, not a proof: a field name held in a variable is
    outside it."""
    allowed = {
        "app/services/plate_changer.py",
        "app/models/printer.py",
        "app/schemas/printer.py",
    }
    offenders = []
    for path in sorted((_BACKEND / "app").rglob("*.py")):
        rel = path.relative_to(_BACKEND).as_posix()
        if rel in allowed or "/migrations/" in rel:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            for target in targets:
                if isinstance(target, ast.Attribute) and target.attr == "plates_remaining":
                    offenders.append(f"{rel}:{node.lineno}")
            if isinstance(node, ast.keyword) and node.arg == "plates_remaining":
                offenders.append(f"{rel}:{getattr(node.value, 'lineno', '?')}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "setattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == "plates_remaining"
            ):
                offenders.append(f"{rel}:{node.lineno}")
    assert offenders == []
