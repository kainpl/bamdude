"""The slot weight's holds, its Spoolman retry, its doors and the sync gates that read it (G03 §W, review r1 W-1–W-13).

The sender (``services/slot_filament_weight``) asks its holds again right before each publish; the
Spoolman retry replays each waiting printer's pass with its own ``refresh`` as a task the service owns;
no transaction stays open while Spoolman is asked. Every door that reads a tray's ``remain`` back into
the inventory asks ``remain_is_a_reading`` on a model that takes our weight, and the start snapshots of
both writers leave out a tray whose weight is due. The live end and the reconcile send the new weights
only after the print is booked.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.services import slot_filament_weight as weights, usage_tracker
from backend.app.services.slot_filament_weight import FilamentWeight
from backend.tests.integration.test_slot_filament_weight import (
    RFID_UUID,
    _assign,
    _booked,
    _mqtt,
    _pass,
    _Printer,
    _published,
    _setting,
    _tray,
)
from backend.tests.integration.test_weight_sync_waits_for_the_booking import (
    _books,
    _button_state,
    _push,
    _reel,
    _spoolman_client,
    main_db,  # noqa: F401 - a fixture
    spoolman_on,  # noqa: F401 - a fixture
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def service_open():
    """The lifespan's start; its stop at the end cancels what the service still owns."""
    weights.start()
    yield
    await weights.stop()


def _h3c():
    """Every door asks the printer's model through ``printer_manager.get_model``: an H3C here."""
    return patch("backend.app.services.printer_manager.printer_manager.get_model", return_value="H3C")


# ── the holds, asked again right before the publish (W-1, the latch, the life) ──


class TestTheHoldsAtThePublish:
    async def _reads_then(self, change):
        """The built-in reads, then ``change`` — what happens while the weights are read."""
        real = weights._inventory_weights

        async def reads(*args, **kwargs):
            out = await real(*args, **kwargs)
            change()
            return out

        return patch.object(weights, "_inventory_weights", reads)

    async def test_a_print_that_starts_while_the_weights_are_read_gets_none(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])

        with await self._reads_then(lambda: setattr(printer.status, "state", "RUNNING")):
            await _pass(printer)
        assert printer.client.sent == []
        assert (printer_row.id, 0, 0) not in weights._handled  # nothing noted: the booking's pass sends it

        printer.status.state = "FINISH"
        await _booked(printer)
        assert printer.client.sent == [(0, 0, 1000, 965)]

    async def test_a_restore_that_begins_while_the_weights_are_read_sends_none(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])
        guard = SimpleNamespace(restart_required=False)

        with (
            patch("backend.app.services.farm_startup_guard.farm_startup_guard", guard),
            await self._reads_then(lambda: setattr(guard, "restart_required", True)),
        ):
            await _pass(printer)

        assert printer.client.sent == []

    async def test_a_restore_that_wants_a_restart_sends_nothing(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])

        with patch(
            "backend.app.services.farm_startup_guard.farm_startup_guard", SimpleNamespace(restart_required=True)
        ):
            await _pass(printer)

        assert printer.client.sent == []

    async def test_a_record_that_changed_life_sends_nothing(self, db_session, printer_factory):
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])
        manager = printer.manager()
        manager.printer_life_is_current = lambda _pid, _life: False

        with patch("backend.app.services.printer_manager.printer_manager", manager):
            await weights.send_weights(printer_row.id)

        assert printer.client.sent == []

    async def test_a_weight_the_printer_did_not_show_is_not_sent_again(self, db_session, printer_factory):
        """Once per fill and weight (``_fresh``): a printer that ignored it is not asked on every booking."""
        printer_row = await printer_factory()
        await _assign(db_session, printer_row.id, 0)
        printer = _Printer(printer_row.id, [_tray(0)])
        await _pass(printer)
        clock = weights._now() + weights.SHOW_SECONDS + 1

        with patch.object(weights, "_now", lambda: clock):
            await _booked(printer)  # the tray still at -1, the weight unchanged

        assert printer.client.sent == [(0, 0, 1000, 965)]


# ── Spoolman: the tag, the stamp, the transaction, the retry (W-2, W-3, W-6, W-9) ──


class TestSpoolmanSlots:
    async def _bind(self, db, printer_id, *, registered=None):
        from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment

        db.add(
            SpoolmanSlotAssignment(
                printer_id=printer_id, ams_id=0, tray_id=0, spoolman_spool_id=7, spool_registered=registered
            )
        )
        await db.commit()

    def _client(self, spool):
        client = AsyncMock()
        client.get_spool = AsyncMock(return_value=spool)
        return patch("backend.app.services.spoolman.get_spoolman_client", AsyncMock(return_value=client)), client

    async def test_a_tag_in_the_tray_that_is_not_the_spools_gets_nothing(
        self, db_session, printer_factory, spoolman_on
    ):
        printer_row = await printer_factory()
        await self._bind(db_session, printer_row.id)
        printer = _Printer(printer_row.id, [_tray(0, uuid=RFID_UUID)])
        spoolman, _client = self._client({"id": 7, "initial_weight": 1000, "remaining_weight": 640, "extra": {}})

        with spoolman:
            await _pass(printer)

        assert printer.client.sent == []

    async def test_a_binding_with_no_stamp_yet_is_adopted(self, db_session, printer_factory, spoolman_on):
        printer_row = await printer_factory()
        await self._bind(db_session, printer_row.id)
        printer = _Printer(printer_row.id, [_tray(0)])
        spool = {"id": 7, "registered": "2026-06-01T00:00:00Z", "initial_weight": 1000, "remaining_weight": 640}
        spoolman, _client = self._client(spool)
        adopt = AsyncMock()

        with spoolman, patch("backend.app.services.spoolman_spool_identity.adopt_now", adopt):
            await _pass(printer)

        adopt.assert_awaited_once_with(7, "2026-06-01T00:00:00Z")
        assert printer.client.sent == [(0, 0, 1000, 640)]

    async def test_no_transaction_is_open_while_spoolman_is_asked(self, db_session, printer_factory, spoolman_on):
        from backend.app.core import database

        printer_row = await printer_factory()
        await self._bind(db_session, printer_row.id)
        printer = _Printer(printer_row.id, [_tray(0)])
        real = database.async_session
        open_sessions: list[int] = []
        seen: list[int] = []

        @asynccontextmanager
        async def counted():
            open_sessions.append(1)
            try:
                async with real() as db:
                    yield db
            finally:
                open_sessions.pop()

        async def get_spool(_number):
            seen.append(len(open_sessions))
            return {"id": 7, "initial_weight": 1000, "remaining_weight": 640}

        spoolman, client = self._client(None)
        client.get_spool = AsyncMock(side_effect=get_spool)
        with spoolman, patch.object(database, "async_session", counted):
            await _pass(printer)

        assert seen == [0]
        assert printer.client.sent == [(0, 0, 1000, 640)]

    async def test_a_booking_that_waited_for_spoolman_is_replayed_as_a_booking(
        self, db_session, printer_factory, spoolman_on, service_open
    ):
        from backend.app.services.spoolman import SpoolmanUnavailableError

        printer_row = await printer_factory()
        await self._bind(db_session, printer_row.id)
        printer = _Printer(printer_row.id, [_tray(0, remain=96)])
        spoolman, client = self._client(None)
        client.get_spool = AsyncMock(side_effect=SpoolmanUnavailableError("down"))
        replayed: list[tuple[int, bool]] = []

        async def recorded(printer_id, *, refresh=False, only=None):
            replayed.append((printer_id, refresh))

        with spoolman, patch.object(weights, "RETRY_DELAYS", (3600.0,)):
            await _booked(printer)
            assert weights._waiting_for_spoolman == {printer_row.id: True}
            weights._retry_task.cancel()  # the probe's delay is not waited out: the replay alone
            with (
                patch.object(weights, "_spoolman_answers", AsyncMock(return_value=True)),
                patch.object(weights, "RETRY_DELAYS", (0.0,)),
                patch.object(weights, "send_weights", recorded),
            ):
                await weights._retry_when_spoolman_answers()
                await asyncio.gather(*weights._tasks)

        assert replayed == [(printer_row.id, True)]

    async def test_the_replayed_passes_are_the_services_own_and_stop_cancels_them(self, service_open):
        started = asyncio.Event()
        cancelled: list[int] = []

        async def held(printer_id, *, refresh=False, only=None):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(printer_id)
                raise

        weights._waiting_for_spoolman[5] = False
        with (
            patch.object(weights, "_spoolman_answers", AsyncMock(return_value=True)),
            patch.object(weights, "RETRY_DELAYS", (0.0,)),
            patch.object(weights, "send_weights", held),
        ):
            retry = asyncio.create_task(weights._retry_when_spoolman_answers())
            await started.wait()
            owned = set(weights._tasks)  # the replay, while it runs

            await weights.stop()
            retry.cancel()  # a replay awaited by the retry itself would still hold it here
            await asyncio.gather(retry, return_exceptions=True)

        assert len(owned) == 1 and cancelled == [5]
        weights.start()  # the fixture's stop runs on an open service

    async def test_stop_cancels_the_retry_task(self, service_open):
        with patch.object(weights, "RETRY_DELAYS", (3600.0,)):
            weights._spoolman_failed(5, refresh=False)
            task = weights._retry_task
            assert task is not None and not task.done()

            await weights.stop()

        assert task.cancelled()
        weights.start()


# ── the setting's answer (W-4, W-10 c) ──────────────────────────────────────


class TestTheSettingAnswerOnTheWire:
    def test_the_answer_reaches_the_sender_through_the_message_handler(self):
        client, accepted = _mqtt()
        _setting(client)
        seq = _published(client)[-1]["sequence_id"]

        client._process_message({"print": {"command": "ams_filament_setting", "sequence_id": seq, "result": "success"}})

        assert accepted == [(0, 0)]

    def test_an_answer_that_never_comes_expires_with_a_log_line(self, caplog):
        client, accepted = _mqtt()
        client._weight_after_setting_timeout = -1.0
        _setting(client)

        with caplog.at_level(logging.INFO, logger="backend.app.services.bambu_mqtt"):
            assert not client.setting_awaits_answer(0, 0)

        assert client._settings_awaiting_answer == {}
        assert any("got no answer" in record.getMessage() for record in caplog.records)
        assert accepted == []


# ── the weight's address on a direct rack ───────────────────────────────────


class TestTheAddress:
    def _h3c(self):
        from backend.tests.unit.test_h3c_p3c_dispatch import _client
        from backend.tests.unit.test_h3c_p3c_telemetry import H3C_FRAME

        return _client(H3C_FRAME, "H3C")

    def test_a_rack_slot_goes_in_its_rack_form(self):
        client = self._h3c()
        assert client.ams_set_filament_weight(32, 5, FilamentWeight(1000, 640))
        command = client._client.sent[-1]["print"]
        assert (command["ams_id"], command["slot_id"]) == (32, 5)

    def test_an_ams_ht_is_its_single_slot(self):
        client = self._h3c()
        assert client.ams_set_filament_weight(128, 0, FilamentWeight(1000, 640))
        command = client._client.sent[-1]["print"]
        assert (command["ams_id"], command["slot_id"]) == (128, 0)


# ── the start snapshots leave out a tray whose weight is due (W5) ───────────


class TestTheStartSnapshots:
    def _state(self):
        return SimpleNamespace(
            state="RUNNING",
            connected=True,
            raw_data={"ams": [{"id": 0, "tray": [_tray(0, remain=80), _tray(1, remain=70)]}]},
            tray_change_log=[(0, 0)],
            tray_now=0,
            progress=0,
            layer_num=0,
        )

    async def test_the_built_in_tracker(self, printer_factory):
        printer_row = await printer_factory()
        state = MagicMock()
        for name, value in vars(self._state()).items():
            setattr(state, name, value)
        manager = MagicMock()
        manager.get_status.return_value = state
        with _h3c():
            weights.mark_pending((printer_row.id, 0, 0))
        try:
            await usage_tracker.on_print_start(printer_row.id, {"subtask_name": "bracket"}, manager)
            assert usage_tracker._active_sessions[printer_row.id].tray_remain_start == {(0, 1): 70}
        finally:
            usage_tracker._active_sessions.pop(printer_row.id, None)

    async def test_spoolmans_report(self, db_session, printer_factory, spoolman_on, monkeypatch, test_engine):
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

        from backend.app.models.active_print_spoolman import ActivePrintSpoolman
        from backend.app.services import spoolman_tracking

        monkeypatch.setattr(
            "backend.app.services.spoolman_tracking.async_session",
            async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False),
        )
        printer_row = await printer_factory()
        archive = PrintArchive(
            printer_id=printer_row.id,
            filename="bracket.gcode.3mf",
            print_name="bracket",
            file_path="",
            file_size=0,
            status="printing",
            started_at=datetime.now(timezone.utc),
        )
        db_session.add(archive)
        await db_session.commit()
        state = self._state()
        with _h3c():
            weights.mark_pending((printer_row.id, 0, 0))

        await spoolman_tracking.store_print_data(
            printer_row.id, archive.id, "", db_session, SimpleNamespace(get_status=lambda _pid: state), ams_mapping=[0]
        )

        row = (
            await db_session.execute(select(ActivePrintSpoolman).where(ActivePrintSpoolman.archive_id == archive.id))
        ).scalar_one()
        assert set(row.tray_remain_start or {}) == {"0-1"}


# ── every door that reads a tray back asks it (W7) ──────────────────────────


class TestTheSyncGates:
    async def test_the_automatic_sync(self, db_session, printer_factory, main_db):
        printer, spool = await _reel(db_session, printer_factory)
        with _h3c():
            weights.mark_pending((printer.id, 0, 0))  # its weight is due: the tray shows no reading
            await _push(printer.id, 65, "IDLE")

        assert await _books(db_session, spool) == (200.0, [])

    async def test_the_automatic_sync_reads_a_tagged_tray_that_shows_a_reading(
        self, db_session, printer_factory, main_db
    ):
        """The control: the same H3C reel with nothing due is synced as before."""
        printer, spool = await _reel(db_session, printer_factory)
        with _h3c():
            await _push(printer.id, 65, "IDLE")

        assert await _books(db_session, spool) == (350.0, [("ams_sync", 150.0)])

    async def test_the_sync_button(self, async_client, db_session, printer_factory):
        printer, spool = await _reel(db_session, printer_factory)
        with _h3c():
            weights.mark_pending((printer.id, 0, 0))
            with patch(
                "backend.app.services.printer_manager.printer_manager.get_status",
                return_value=_button_state(65, "IDLE"),
            ):
                response = await async_client.post("/api/v1/inventory/sync-ams-weights")

        assert response.json() == {"synced": 0, "skipped": 1}
        assert await _books(db_session, spool) == (200.0, [])

    async def test_spoolmans_tagged_spool_sync(self, db_session, printer_factory, main_db, spoolman_on):
        """Spoolman's spool carries no tag of the tray's: on an H3C the tray shows our figure."""
        printer = await printer_factory()
        client = _spoolman_client()
        with _h3c(), patch("backend.app.main.get_spoolman_client", AsyncMock(return_value=client)):
            await _push(printer.id, 50, "FINISH")

        client.use_spool.assert_not_awaited()

    async def test_spoolmans_sync_button(self, async_client, db_session, printer_factory, spoolman_on):
        from backend.app.api.routes import spoolman_inventory
        from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
        from backend.tests.unit.services.spoolman_weighing_fake import WeighingSpoolman, client_for

        fake = WeighingSpoolman()
        fake.add_vendor(3, "Bambu Lab")
        fake.add_filament(7, vendor_id=3, name="PLA Basic", material="PLA", color_hex="FF0000", weight=1000)
        fake.add_spool(42, 7, initial_weight=1000, used_weight=200.0)
        printer = await printer_factory()
        db_session.add(SpoolmanSlotAssignment(printer_id=printer.id, ams_id=0, tray_id=0, spoolman_spool_id=42))
        await db_session.commit()
        client = client_for(fake)
        spoolman_inventory._health_check_cache.clear()
        try:
            with (
                _h3c(),
                patch("backend.app.api.routes.spoolman_inventory.get_spoolman_client", AsyncMock(return_value=client)),
                patch("backend.app.api.routes.spoolman_inventory.init_spoolman_client", AsyncMock(return_value=client)),
                patch(
                    "backend.app.api.routes.spoolman_inventory.printer_manager.get_status",
                    return_value=_button_state(65, "IDLE"),
                ),
            ):
                response = await async_client.post("/api/v1/spoolman/inventory/sync-ams-weights")
        finally:
            spoolman_inventory._health_check_cache.clear()

        assert response.json()["synced"] == 0
        assert fake.view(42)["remaining_weight"] == 800.0


# ── the booking's weights go after the booking (W5, N9) ─────────────────────


class TestAfterTheBooking:
    async def test_the_live_end_sends_them_once_the_completion_block_is_over(self):
        from backend.app import main as main_module

        order: list[str] = []

        def where(printer_id):
            return "inside the block" if usage_tracker.print_is_unbooked(printer_id, None) else "after it"

        async def completion(printer_id, _data, _analysis):
            order.append(f"completion {where(printer_id)}")

        async def booked(printer_id):
            order.append(f"weights {where(printer_id)}")

        with (
            patch.object(main_module, "_on_print_complete_impl", completion),
            patch.object(main_module, "_release_unseeded_journal", AsyncMock()),
            patch("backend.app.services.slot_filament_weight.print_booked", booked),
            patch("backend.app.services.queue_leftovers.retire_for_printer", AsyncMock()),
        ):
            await main_module._on_print_complete_windowed(901, {"status": "completed"})

        assert order == ["completion inside the block", "weights after it"]

    async def test_the_reconcile_sends_them_after_its_commit(self, db_session, printer_factory):
        from backend.app.services import print_reconciliation

        class _Stop(Exception):
            pass

        printer = await printer_factory()
        archive = PrintArchive(
            printer_id=printer.id,
            filename="bracket.gcode.3mf",
            print_name="bracket",
            file_path="",
            file_size=0,
            status="printing",
            started_at=datetime.now(timezone.utc),
        )
        db_session.add(archive)
        await db_session.commit()
        order: list[str] = []
        real_commit = db_session.commit

        async def commit():
            # The close's own commit carries the sweep's mark; an earlier one (the usage session's row,
            # cleared in its own statement) does not.
            closed = isinstance(archive.extra_data, dict) and archive.extra_data.get("recovered_by_startup_sweep")
            order.append("commit of the close" if closed else "commit")
            await real_commit()

        async def booking(*_args, **_kwargs):
            order.append("booking")

        async def booked(printer_id):
            order.append(f"weights {printer_id}")
            raise _Stop  # what follows is the plate gate's, not this test's

        with (
            patch.object(db_session, "commit", commit),
            patch("backend.app.services.usage_tracker.on_print_complete", booking),
            patch("backend.app.services.slot_filament_weight.print_booked", booked),
            pytest.raises(_Stop),
        ):
            await print_reconciliation._reconcile_complete_archive(
                db_session, archive, status="completed", uncertain=False
            )

        assert order.index("booking") < order.index("commit of the close") < order.index(f"weights {printer.id}")
        assert order[-1] == f"weights {printer.id}"
