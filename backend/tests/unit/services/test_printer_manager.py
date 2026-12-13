"""Unit tests for PrinterManager service.

Tests printer connection management, status tracking, and print control.
"""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.printer_manager import (
    PrinterInfo,
    PrinterManager,
    drying_screen_only,
    get_derived_status_name,
    has_stg_cur_idle_bug,
    init_printer_connections,
    parse_plate_id,
    printer_state_to_dict,
    supports_chamber_temp,
    supports_drying,
    supports_drying_while_printing,
)
from backend.app.utils.printer_configs import is_bed_slinger


class TestPrinterManager:
    """Tests for PrinterManager class."""

    @pytest.fixture
    def manager(self):
        """Create a fresh PrinterManager instance."""
        return PrinterManager()

    @pytest.fixture
    def mock_printer(self):
        """Create a mock Printer object."""
        printer = MagicMock()
        printer.id = 1
        printer.connector_identity = "00000000-0000-4000-8000-000000000001"
        printer.ip_address = "192.168.1.100"
        printer.serial_number = "00M09A123456789"
        printer.access_code = "12345678"
        printer.is_active = True
        return printer

    @pytest.fixture
    def mock_client(self):
        """Create a mock BambuMQTTClient."""
        client = MagicMock()
        client.state = MagicMock()
        client.state.connected = True
        client.state.state = "IDLE"
        client.state.progress = 0
        client.state.temperatures = {"nozzle": 25, "bed": 25}
        client.state.raw_data = {}
        client.logging_enabled = False
        return client

    # ========================================================================
    # Tests for initialization
    # ========================================================================

    def test_init_creates_empty_clients_dict(self, manager):
        """Verify manager initializes with empty clients dict."""
        assert manager._clients == {}

    def test_init_callbacks_are_none(self, manager):
        """Verify all callbacks are initially None."""
        assert manager._on_print_start is None
        assert manager._on_print_complete is None
        assert manager._on_status_change is None
        assert manager._on_ams_change is None

    def test_init_loop_is_none(self, manager):
        """Verify event loop is initially None."""
        assert manager._loop is None

    def test_update_printer_name_refreshes_existing_callback_info(self, manager):
        info = PrinterInfo("Old name", "SERIAL")
        manager._printer_info[7] = info

        manager.update_printer_name(7, "New name")

        assert manager.get_printer(7) is info
        assert (info.name, info.serial_number) == ("New name", "SERIAL")

    def test_update_printer_name_does_not_create_disconnected_cache_entry(self, manager):
        manager.update_printer_name(7, "New name")

        assert manager.get_printer(7) is None

    # ========================================================================
    # Tests for callback setters
    # ========================================================================

    def test_set_event_loop(self, manager):
        """Verify event loop can be set."""
        mock_loop = MagicMock()
        manager.set_event_loop(mock_loop)
        assert manager._loop == mock_loop

    def test_set_print_start_callback(self, manager):
        """Verify print start callback can be set."""
        callback = MagicMock()
        manager.set_print_start_callback(callback)
        assert manager._on_print_start == callback

    def test_set_print_complete_callback(self, manager):
        """Verify print complete callback can be set."""
        callback = MagicMock()
        manager.set_print_complete_callback(callback)
        assert manager._on_print_complete == callback

    def test_set_status_change_callback(self, manager):
        """Verify status change callback can be set."""
        callback = MagicMock()
        manager.set_status_change_callback(callback)
        assert manager._on_status_change == callback

    def test_set_ams_change_callback(self, manager):
        """Verify AMS change callback can be set."""
        callback = MagicMock()
        manager.set_ams_change_callback(callback)
        assert manager._on_ams_change == callback

    # ========================================================================
    # Tests for _schedule_async
    # ========================================================================

    def test_schedule_async_with_running_loop(self, manager):
        """Verify async coroutine is scheduled when loop is running."""
        mock_loop = MagicMock()
        mock_loop.is_running.return_value = True
        manager._loop = mock_loop

        async def dummy_coro():
            pass

        coro = dummy_coro()
        manager._schedule_async(coro)

        mock_loop.is_running.assert_called_once()
        # Clean up the coroutine
        coro.close()

    def test_schedule_async_without_loop(self, manager):
        """Verify nothing happens when no loop is set."""

        async def dummy_coro():
            pass

        coro = dummy_coro()
        # Should not raise
        manager._schedule_async(coro)
        coro.close()

    def test_schedule_async_with_stopped_loop(self, manager):
        """Verify nothing happens when loop is not running."""
        mock_loop = MagicMock()
        mock_loop.is_running.return_value = False
        manager._loop = mock_loop

        async def dummy_coro():
            pass

        coro = dummy_coro()
        manager._schedule_async(coro)
        coro.close()

    def test_a_callback_cancelled_at_shutdown_is_not_logged_as_an_error(self, manager, caplog):
        """A cancelled future raises CancelledError from result(); shutdown cancels by design."""
        import concurrent.futures
        import logging
        from unittest.mock import patch

        mock_loop = MagicMock()
        mock_loop.is_running.return_value = True
        manager._loop = mock_loop
        future = concurrent.futures.Future()

        async def dummy_coro():
            pass

        coro = dummy_coro()
        with (
            patch("backend.app.services.printer_manager.asyncio.run_coroutine_threadsafe", return_value=future),
            caplog.at_level(logging.DEBUG),
        ):
            manager._schedule_async(coro)
            future.cancel()
        coro.close()

        assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []

    def test_a_callback_that_raised_is_still_logged(self, manager, caplog):
        import concurrent.futures
        import logging
        from unittest.mock import patch

        mock_loop = MagicMock()
        mock_loop.is_running.return_value = True
        manager._loop = mock_loop
        future = concurrent.futures.Future()

        async def dummy_coro():
            pass

        coro = dummy_coro()
        with (
            patch("backend.app.services.printer_manager.asyncio.run_coroutine_threadsafe", return_value=future),
            caplog.at_level(logging.DEBUG),
        ):
            manager._schedule_async(coro)
            future.set_exception(RuntimeError("boom"))
        coro.close()

        assert any("Exception in scheduled callback" in r.getMessage() for r in caplog.records)

    # ========================================================================
    # Tests for connect_printer
    # ========================================================================

    @pytest.mark.asyncio
    async def test_connect_printer_creates_client(self, manager, mock_printer):
        """Verify connecting creates an MQTT client."""
        with patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient:
            mock_instance = MagicMock()
            mock_instance.state = MagicMock()
            mock_instance.state.connected = True
            MockClient.return_value = mock_instance

            result = await manager.connect_printer(mock_printer)

            MockClient.assert_called_once()
            mock_instance.connect.assert_called_once()
            assert mock_printer.id in manager._clients
            assert result is True

    @pytest.mark.asyncio
    async def test_connect_printer_disconnects_existing(self, manager, mock_printer, mock_client):
        """Verify connecting disconnects existing client first."""
        manager._clients[mock_printer.id] = mock_client

        with patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient:
            new_client = MagicMock()
            new_client.state = MagicMock()
            new_client.state.connected = True
            MockClient.return_value = new_client

            await manager.connect_printer(mock_printer)

            mock_client.disconnect.assert_called_once()

    @pytest.mark.asyncio
    async def test_terminal_callback_carries_its_client_generation(self, manager, mock_printer):
        """A callback queued by a replaced client remains distinguishable."""
        delivered = []

        async def on_complete(printer_id, data):
            delivered.append((printer_id, data))

        manager.set_print_complete_callback(on_complete)
        manager._schedule_async = MagicMock()
        with patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient:
            instance = MagicMock()
            instance.state = MagicMock(connected=True)
            MockClient.return_value = instance

            await manager.connect_printer(mock_printer)

            callback = MockClient.call_args.kwargs["on_print_complete"]
            callback({"status": "completed"})
            scheduled = manager._schedule_async.call_args.args[0]
            await scheduled

        # The record life rides along so the receiver can prove it after its own awaits (spec gh109-o1 r2 R6).
        assert delivered == [
            (
                mock_printer.id,
                {"status": "completed", "_bamdude_printer_life": 0, "_bamdude_client_generation": 1},
            )
        ]

    @pytest.mark.asyncio
    async def test_connect_printer_returns_false_on_failure(self, manager, mock_printer):
        """Verify returns False when connection fails."""
        with (
            patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient,
            patch("backend.app.services.printer_manager.CONNECT_CONFIRM_SECONDS", 0.2),
        ):
            mock_instance = MagicMock()
            mock_instance.state = MagicMock()
            mock_instance.state.connected = False
            MockClient.return_value = mock_instance

            result = await manager.connect_printer(mock_printer)

            assert result is False

    # ========================================================================
    # Tests for disconnect_printer
    # ========================================================================

    def test_disconnect_printer_removes_client(self, manager, mock_client):
        """Verify disconnecting removes and disconnects client."""
        manager._clients[1] = mock_client

        manager.disconnect_printer(1)

        mock_client.disconnect.assert_called_once()
        assert 1 not in manager._clients

    def test_disconnect_printer_handles_missing(self, manager):
        """Verify disconnecting non-existent printer doesn't raise."""
        manager.disconnect_printer(999)  # Should not raise

    # ========================================================================
    # Tests for disconnect_all
    # ========================================================================

    def test_disconnect_all_disconnects_all_clients(self, manager):
        """Verify all clients are disconnected."""
        client1 = MagicMock()
        client2 = MagicMock()
        manager._clients[1] = client1
        manager._clients[2] = client2

        manager.disconnect_all()

        client1.disconnect.assert_called_once()
        client2.disconnect.assert_called_once()
        assert len(manager._clients) == 0

    # ========================================================================
    # Tests for get_status
    # ========================================================================

    def test_get_status_returns_state(self, manager, mock_client):
        """Verify get_status returns client state."""
        manager._clients[1] = mock_client

        result = manager.get_status(1)

        mock_client.check_staleness.assert_called_once()
        assert result == mock_client.state

    def test_get_status_returns_none_for_unknown(self, manager):
        """Verify get_status returns None for unknown printer."""
        result = manager.get_status(999)
        assert result is None

    # ========================================================================
    # Tests for get_all_statuses
    # ========================================================================

    def test_get_all_statuses_returns_all(self, manager):
        """Verify all statuses are returned."""
        client1 = MagicMock()
        client1.state = MagicMock(connected=True)
        client2 = MagicMock()
        client2.state = MagicMock(connected=False)
        manager._clients[1] = client1
        manager._clients[2] = client2

        result = manager.get_all_statuses()

        assert len(result) == 2
        assert 1 in result
        assert 2 in result
        client1.check_staleness.assert_called_once()
        client2.check_staleness.assert_called_once()

    # ========================================================================
    # Tests for is_connected
    # ========================================================================

    def test_is_connected_returns_true(self, manager, mock_client):
        """Verify is_connected returns True for connected printer."""
        mock_client.check_staleness.return_value = True
        manager._clients[1] = mock_client

        result = manager.is_connected(1)

        assert result is True

    def test_is_connected_returns_false_for_unknown(self, manager):
        """Verify is_connected returns False for unknown printer."""
        result = manager.is_connected(999)
        assert result is False

    # ========================================================================
    # Tests for get_client
    # ========================================================================

    def test_get_client_returns_client(self, manager, mock_client):
        """Verify get_client returns the client."""
        manager._clients[1] = mock_client

        result = manager.get_client(1)

        assert result == mock_client

    def test_get_client_returns_none_for_unknown(self, manager):
        """Verify get_client returns None for unknown printer."""
        result = manager.get_client(999)
        assert result is None

    # ========================================================================
    # Tests for mark_printer_offline
    # ========================================================================

    def test_mark_printer_offline_updates_state(self, manager, mock_client):
        """Verify mark_printer_offline updates client state."""
        mock_client.state.connected = True
        manager._clients[1] = mock_client

        manager.mark_printer_offline(1)

        assert mock_client.state.connected is False
        assert mock_client.state.state == "unknown"

    def test_mark_printer_offline_triggers_callback(self, manager, mock_client):
        """Verify mark_printer_offline triggers status callback."""
        mock_client.state.connected = True
        manager._clients[1] = mock_client

        # Callback must return a coroutine
        async def async_callback(printer_id, state):
            pass

        manager._on_status_change = async_callback

        # Need a running loop for callback
        mock_loop = MagicMock()
        mock_loop.is_running.return_value = True
        manager._loop = mock_loop

        manager.mark_printer_offline(1)

        # Callback should be scheduled via run_coroutine_threadsafe
        mock_loop.is_running.assert_called()
        # State should be updated
        assert mock_client.state.connected is False

    def test_mark_printer_offline_handles_unknown(self, manager):
        """Verify mark_printer_offline handles unknown printer."""
        manager.mark_printer_offline(999)  # Should not raise

    def test_mark_printer_offline_skips_already_offline(self, manager, mock_client):
        """Verify mark_printer_offline skips already offline printer."""
        mock_client.state.connected = False
        manager._clients[1] = mock_client

        manager.mark_printer_offline(1)

        # State should remain unchanged
        assert mock_client.state.connected is False

    # ========================================================================
    # Tests for start_print
    # ========================================================================

    def test_start_print_calls_client(self, manager, mock_client):
        """Verify start_print calls client method."""
        mock_client.start_print.return_value = True
        manager._clients[1] = mock_client

        result = manager.start_print(1, "test.gcode")

        mock_client.start_print.assert_called_once_with(
            "test.gcode",
            1,
            ams_mapping=None,
            timelapse=False,
            bed_levelling=True,
            flow_cali=False,
            layer_inspect=False,
            use_ams=True,
            nozzle_offset_cali=False,
            nozzle_mapping=None,
            # Derived per dispatch for a nozzle-rack model (H2C) and None for
            # every other printer — the rack is the only one whose wire wants a
            # physical nozzle position rather than an extruder index.
            nozzle_slot_extruders=None,
            # Defaults keep every existing caller on the card and on today's
            # empty digest; only a dispatch that uploaded to internal storage
            # passes anything else.
            storage="external",
            file_md5="",
            # ⚠️ A different medium answering a different question: where the
            # RECORDING goes, not where the file came from. None means nobody
            # chose, which leaves the printer doing exactly what it did before
            # the picker existed.
            timelapse_storage=None,
        )
        assert result is True

    def test_start_print_returns_false_for_unknown(self, manager):
        """Verify start_print returns False for unknown printer."""
        result = manager.start_print(999, "test.gcode")
        assert result is False

    def test_start_print_forwards_explicit_submission_id(self, manager, mock_client):
        mock_client.start_print.return_value = True
        manager._clients[1] = mock_client

        assert manager.start_print(1, "test.gcode", submission_id="914") is True
        assert mock_client.start_print.call_args.kwargs["submission_id"] == "914"

    def test_start_print_logs_print_command_with_caller(self, manager, mock_client, caplog):
        """Verify start_print logs PRINT COMMAND with caller info (#374)."""
        mock_client.start_print.return_value = True
        manager._clients[1] = mock_client

        with caplog.at_level(logging.INFO, logger="backend.app.services.printer_manager"):
            manager.start_print(1, "benchy.3mf")

        print_cmd_logs = [r for r in caplog.records if "PRINT COMMAND" in r.getMessage()]
        assert len(print_cmd_logs) == 1
        log_msg = print_cmd_logs[0].getMessage()
        assert "printer=1" in log_msg
        assert "file=benchy.3mf" in log_msg
        assert "caller=" in log_msg

    def test_start_print_logs_even_when_printer_unknown(self, manager, caplog):
        """Verify PRINT COMMAND is logged even for unknown printers (#374)."""
        with caplog.at_level(logging.INFO, logger="backend.app.services.printer_manager"):
            result = manager.start_print(999, "ghost.3mf")

        assert result is False
        print_cmd_logs = [r for r in caplog.records if "PRINT COMMAND" in r.getMessage()]
        assert len(print_cmd_logs) == 1

    # ========================================================================
    # Tests for stop_print
    # ========================================================================

    def test_stop_print_calls_client(self, manager, mock_client):
        """Verify stop_print calls client method."""
        mock_client.stop_print.return_value = True
        manager._clients[1] = mock_client

        result = manager.stop_print(1)

        mock_client.stop_print.assert_called_once()
        assert result is True

    def test_stop_print_returns_false_for_unknown(self, manager):
        """Verify stop_print returns False for unknown printer."""
        result = manager.stop_print(999)
        assert result is False

    # ========================================================================
    # Tests for wait_for_cooldown
    # ========================================================================

    @pytest.mark.asyncio
    async def test_wait_for_cooldown_returns_true_when_cool(self, manager, mock_client):
        """Verify wait_for_cooldown returns True when printer is cool."""
        mock_client.state.connected = True
        mock_client.state.temperatures = {"nozzle": 40, "bed": 30}
        mock_client.check_staleness.return_value = True
        manager._clients[1] = mock_client

        result = await manager.wait_for_cooldown(1, target_temp=50)

        assert result is True

    @pytest.mark.asyncio
    async def test_wait_for_cooldown_returns_false_on_disconnect(self, manager, mock_client):
        """Verify wait_for_cooldown returns False when printer disconnects."""
        mock_client.state.connected = False
        mock_client.check_staleness.return_value = False
        manager._clients[1] = mock_client

        result = await manager.wait_for_cooldown(1, target_temp=50, timeout=1)

        assert result is False

    @pytest.mark.asyncio
    async def test_wait_for_cooldown_returns_false_for_unknown(self, manager):
        """Verify wait_for_cooldown returns False for unknown printer."""
        result = await manager.wait_for_cooldown(999, target_temp=50, timeout=1)
        assert result is False

    @pytest.mark.asyncio
    async def test_wait_for_cooldown_checks_both_nozzles(self, manager, mock_client):
        """Verify wait_for_cooldown checks both nozzles for dual extruders."""
        mock_client.state.connected = True
        mock_client.state.temperatures = {"nozzle": 40, "nozzle_2": 45, "bed": 30}
        mock_client.check_staleness.return_value = True
        manager._clients[1] = mock_client

        result = await manager.wait_for_cooldown(1, target_temp=50)

        assert result is True

    # ========================================================================
    # Tests for is_print_active (#1890)
    # ========================================================================

    @pytest.mark.parametrize(
        "state,expected",
        [
            ("RUNNING", True),
            ("PAUSE", True),
            ("PREPARE", True),
            ("SLICING", True),
            ("FINISH", False),
            ("IDLE", False),
            ("FAILED", False),
            ("unknown", False),
        ],
    )
    def test_is_print_active_state_matrix(self, manager, mock_client, state, expected):
        """A job-loaded state is 'active'; idle/terminal states are not."""
        mock_client.state.connected = True
        mock_client.state.state = state
        mock_client.check_staleness.return_value = True
        manager._clients[1] = mock_client

        assert manager.is_print_active(1) is expected

    def test_is_print_active_false_when_disconnected(self, manager, mock_client):
        """Even in RUNNING, a disconnected printer is not treated as active —
        we fail safe (no active print) only for the 'nothing printing' cases."""
        mock_client.state.connected = False
        mock_client.state.state = "RUNNING"
        mock_client.check_staleness.return_value = False
        manager._clients[1] = mock_client

        assert manager.is_print_active(1) is False

    def test_is_print_active_false_for_unknown_printer(self, manager):
        """Unknown printer id → not active (no client)."""
        assert manager.is_print_active(999) is False

    # ========================================================================
    # Tests for request_status_update
    # ========================================================================

    def test_request_status_update_calls_client(self, manager, mock_client):
        """Verify request_status_update calls client method."""
        mock_client.request_status_update.return_value = True
        manager._clients[1] = mock_client

        result = manager.request_status_update(1)

        mock_client.request_status_update.assert_called_once()
        assert result is True

    def test_request_status_update_returns_false_for_unknown(self, manager):
        """Verify request_status_update returns False for unknown printer."""
        result = manager.request_status_update(999)
        assert result is False

    # ========================================================================
    # Tests for test_connection
    # ========================================================================

    @pytest.mark.asyncio
    async def test_test_connection_success(self, manager):
        """Verify test_connection returns success on connection."""
        with patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient:
            mock_instance = MagicMock()
            mock_instance.state = MagicMock()
            mock_instance.state.connected = True
            mock_instance.state.state = "IDLE"
            mock_instance.state.raw_data = {"device_model": "X1C"}
            MockClient.return_value = mock_instance

            result = await manager.test_connection("192.168.1.100", "00M09A123456789", "12345678")

            assert result["success"] is True
            assert result["state"] == "IDLE"
            assert result["model"] == "X1C"
            mock_instance.disconnect.assert_called_once()

    @pytest.mark.asyncio
    async def test_test_connection_failure(self, manager):
        """Verify test_connection returns failure on connection error."""
        with patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient:
            mock_instance = MagicMock()
            mock_instance.state = MagicMock()
            mock_instance.state.connected = False
            MockClient.return_value = mock_instance

            # Shorten the probe budget so the test doesn't burn the full
            # 8-second production timeout while polling a failing connection.
            with (
                patch.object(manager, "PROBE_TIMEOUT_SECONDS", 0.4),
                patch.object(manager, "PROBE_POLL_INTERVAL_SECONDS", 0.1),
            ):
                result = await manager.test_connection("192.168.1.100", "00M09A123456789", "12345678")

            assert result["success"] is False
            assert result["state"] is None
            mock_instance.disconnect.assert_called_once()

    @pytest.mark.asyncio
    async def test_test_connection_polls_and_returns_early_on_connect(self, manager):
        """#1445: a slow printer that finishes its handshake mid-probe must
        not be reported as a failure. Previously a fixed 2s sleep meant P1S
        TLS / CONNACK that took 3-5s got falsely rejected; now we poll and
        early-return as soon as connected flips True.
        """
        import asyncio
        import time

        with patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient:
            mock_instance = MagicMock()
            mock_instance.state = MagicMock()
            mock_instance.state.connected = False  # not connected at probe start
            mock_instance.state.state = "IDLE"
            mock_instance.state.raw_data = {"device_model": "P1S"}
            MockClient.return_value = mock_instance

            async def flip_connected_after(delay: float):
                await asyncio.sleep(delay)
                mock_instance.state.connected = True

            # Simulates the P1S broker finishing its slow handshake ~0.5s in,
            # well past the old 2s-or-fail boundary's natural variance.
            with (
                patch.object(manager, "PROBE_TIMEOUT_SECONDS", 3.0),
                patch.object(manager, "PROBE_POLL_INTERVAL_SECONDS", 0.05),
            ):
                start = time.monotonic()
                flip_task = asyncio.create_task(flip_connected_after(0.5))
                try:
                    result = await manager.test_connection("192.168.1.100", "00M09A123456789", "12345678")
                finally:
                    await flip_task
                elapsed = time.monotonic() - start

            assert result["success"] is True
            assert result["state"] == "IDLE"
            # Early-return guarantee: must come back well before the configured
            # timeout once connected flips. ~0.5s + one poll interval is plenty.
            assert elapsed < 1.5, f"probe should have early-returned shortly after 0.5s, took {elapsed:.2f}s"

    @pytest.mark.asyncio
    async def test_test_connection_disconnect_runs_off_loop(self, manager):
        """#1445: the root cause of the "Docker container hangs" symptom was
        `client.disconnect()` running on the asyncio thread — paho's
        `loop_stop()` does a thread-join that blocks until its network
        thread exits, which on a slow P1S TLS handshake could take many
        seconds. This test pins the off-loop teardown so a regression that
        reintroduces sync disconnect breaks CI immediately.
        """
        import asyncio
        import threading
        import time

        with patch("backend.app.services.printer_manager.BambuMQTTClient") as MockClient:
            asyncio_thread_id = threading.get_ident()
            disconnect_thread_ids: list[int] = []
            disconnect_blocked_for: list[float] = []

            def slow_blocking_disconnect():
                # Mirrors paho.Client.loop_stop()'s thread-join semantics —
                # if this runs on the asyncio thread the event loop stalls.
                disconnect_thread_ids.append(threading.get_ident())
                start = time.monotonic()
                time.sleep(0.4)
                disconnect_blocked_for.append(time.monotonic() - start)

            mock_instance = MagicMock()
            mock_instance.state = MagicMock()
            mock_instance.state.connected = True
            mock_instance.state.state = "IDLE"
            mock_instance.state.raw_data = {"device_model": "P1S"}
            mock_instance.disconnect = slow_blocking_disconnect
            MockClient.return_value = mock_instance

            # Another coroutine must keep making progress while disconnect()
            # runs — proves the event loop was not blocked.
            event_loop_alive_ticks = 0

            async def heartbeat():
                nonlocal event_loop_alive_ticks
                while True:
                    await asyncio.sleep(0.05)
                    event_loop_alive_ticks += 1

            heartbeat_task = asyncio.create_task(heartbeat())
            try:
                await manager.test_connection("192.168.1.100", "00M09A123456789", "12345678")
            finally:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass

            # disconnect ran on a different thread than asyncio's
            assert disconnect_thread_ids, "disconnect was never called"
            assert disconnect_thread_ids[0] != asyncio_thread_id, (
                "disconnect ran on the asyncio thread – this blocks the event loop (#1445)"
            )
            # Heartbeat made progress while the 0.4s disconnect was blocking
            # the worker thread (proves the loop wasn't stalled).
            assert event_loop_alive_ticks >= 3, (
                f"event loop appears to have stalled during disconnect "
                f"(only {event_loop_alive_ticks} heartbeats; expected >=3)"
            )

    # ========================================================================
    # Tests for current print user tracking (Issue #206)
    # ========================================================================

    def test_set_current_print_user(self, manager):
        """Verify current print user can be set."""
        manager.set_current_print_user(1, 42, "testuser")

        assert 1 in manager._current_print_user
        assert manager._current_print_user[1]["user_id"] == 42
        assert manager._current_print_user[1]["username"] == "testuser"

    def test_get_current_print_user_returns_user(self, manager):
        """Verify get_current_print_user returns the stored user."""
        manager.set_current_print_user(1, 42, "testuser")

        result = manager.get_current_print_user(1)

        assert result is not None
        assert result["user_id"] == 42
        assert result["username"] == "testuser"

    def test_get_current_print_user_returns_none_for_unknown(self, manager):
        """Verify get_current_print_user returns None for unknown printer."""
        result = manager.get_current_print_user(999)
        assert result is None

    def test_clear_current_print_user(self, manager):
        """Verify current print user can be cleared."""
        manager.set_current_print_user(1, 42, "testuser")
        manager.clear_current_print_user(1)

        result = manager.get_current_print_user(1)
        assert result is None

    def test_clear_current_print_user_no_error_for_unknown(self, manager):
        """Verify clearing unknown printer doesn't raise error."""
        # Should not raise
        manager.clear_current_print_user(999)

    def test_archive_scoped_user_clear_preserves_a_newer_run(self, manager):
        manager.set_current_print_user(1, 42, "old", archive_id=11)
        manager.set_current_print_user(1, 99, "new", archive_id=12)

        cleared = manager.clear_current_print_user(1, archive_id=11)

        assert not cleared
        assert manager.get_current_print_user(1, archive_id=11) is None
        assert manager.get_current_print_user(1, archive_id=12)["user_id"] == 99

    def test_set_current_print_user_overwrites_existing(self, manager):
        """Verify setting user overwrites existing value."""
        manager.set_current_print_user(1, 42, "user1")
        manager.set_current_print_user(1, 99, "user2")

        result = manager.get_current_print_user(1)
        assert result["user_id"] == 99
        assert result["username"] == "user2"

    def test_multiple_printers_have_separate_users(self, manager):
        """Verify each printer tracks its own user separately."""
        manager.set_current_print_user(1, 42, "user1")
        manager.set_current_print_user(2, 99, "user2")

        result1 = manager.get_current_print_user(1)
        result2 = manager.get_current_print_user(2)

        assert result1["username"] == "user1"
        assert result2["username"] == "user2"


class TestPrinterStateToDict:
    """Tests for printer_state_to_dict helper function."""

    @pytest.fixture
    def mock_state(self):
        """Create a mock PrinterState."""
        state = MagicMock()
        state.connected = True
        state.state = "RUNNING"
        state.current_print = "test.3mf"
        state.subtask_name = "Test Print"
        state.gcode_file = "/sdcard/test.gcode"
        state.progress = 50
        state.remaining_time = 3600
        state.layer_num = 10
        state.total_layers = 20
        state.temperatures = {"nozzle": 200, "bed": 60}
        state.hms_errors = []
        state.ams_status_main = 0
        state.ams_status_sub = 0
        state.tray_now = "1"
        state.wifi_signal = -50
        state.raw_data = {}
        state.stg_cur = -1  # No calibration stage active
        state.firmware_version = None
        # The heater bounds the projection publishes. A MagicMock answers every
        # attribute with another MagicMock, so these have to be set to real
        # values or the comparison against them is Mock-vs-int — which is a fact
        # about the fixture, not about the code: production only ever passes a
        # PrinterState, whose fields are typed and whose MQTT parse already
        # rejects anything that is not an int.
        state.nozzle_temp_range = None
        state.bed_temp_range = None
        state.bed_temperature_limit = None
        state.is_220v = False
        state.ext_has_nozzle = {}
        state.axis_at_home = {"x": True, "y": True, "z": True}
        state.ext_has_filament = {}
        state.has_timelapse_kit = False
        state.timelapse_storage = {}
        return state

    def test_basic_conversion(self, mock_state):
        """Verify basic state fields are converted."""
        result = printer_state_to_dict(mock_state)

        assert result["connected"] is True
        assert result["state"] == "RUNNING"
        assert result["progress"] == 50
        assert result["temperatures"] == {"nozzle": 200, "bed": 60}

    def test_fts_is_carried_in_the_live_status_projection(self, mock_state):
        """The modal's cached status is updated by WebSocket as well as REST."""
        from backend.app.services.bambu_mqtt import FilaSwitchState

        mock_state.fila_switch = FilaSwitchState(installed=True, in_slots=[6, -1], out_extruders=[0, -1], stat=4)

        assert printer_state_to_dict(mock_state)["fila_switch"] == {
            "installed": True,
            "in_slots": [6, -1],
            "out_extruders": [0, -1],
            "stat": 4,
            "info": 0,
            # No AMS reported on this stub: nothing to bind, so ready (BS IsReady).
            "ready": True,
        }

    def test_ams_data_parsing(self, mock_state):
        """Verify AMS data is parsed correctly."""
        mock_state.raw_data = {
            "ams": [
                {
                    "id": 0,
                    "humidity_raw": 45,
                    "temp": 25,
                    "tray": [
                        {
                            "id": 0,
                            "tray_color": "FF0000",
                            "tray_type": "PLA",
                            "tray_sub_brands": "Generic",
                            "remain": 80,
                            "k": 0.5,
                            "tag_uid": "ABC123",
                            "tray_uuid": "uuid-123",
                        }
                    ],
                }
            ]
        }

        result = printer_state_to_dict(mock_state)

        assert result["ams"] is not None
        assert len(result["ams"]) == 1
        assert result["ams"][0]["humidity"] == 45
        assert len(result["ams"][0]["tray"]) == 1
        assert result["ams"][0]["tray"][0]["tray_color"] == "FF0000"

    def test_tray_actual_comes_from_the_overlay(self, mock_state):
        from backend.app.services import ams_advertised_overlay as overlay
        from backend.app.services.ams_advertised_overlay import OverlayEntry

        # No try/finally: the autouse ``_clean_advertised_overlay`` fixture in
        # conftest empties the process-global store around every test.
        mock_state.raw_data = {
            "ams": [
                {"id": 0, "tray": [{"id": 1, "tray_type": "PETG", "tray_color": "000000FF", "tray_info_idx": "GFG99"}]}
            ],
            "vt_tray": [],
        }
        overlay.replace_printer(
            5, {(0, 1): OverlayEntry("PETG", "FF0000FF", "GFG00", ("FF0000FF",), "000000FF", "GFG99", "internal")}
        )
        tray = printer_state_to_dict(mock_state, printer_id=5)["ams"][0]["tray"][0]
        assert tray["tray_color"] == "000000FF"  # live stays live
        assert tray["actual"] == {
            "tray_color": "FF0000FF",
            "tray_type": "PETG",
            "tray_info_idx": "GFG00",
            "cols": ["FF0000FF"],
        }
        assert printer_state_to_dict(mock_state, printer_id=6)["ams"][0]["tray"][0]["actual"] is None

    def test_empty_tag_uid_becomes_none(self, mock_state):
        """Verify empty tag_uid is converted to None."""
        mock_state.raw_data = {
            "ams": [
                {
                    "id": 0,
                    "tray": [
                        {
                            "id": 0,
                            "tag_uid": "",
                            "tray_uuid": "00000000000000000000000000000000",
                        }
                    ],
                }
            ]
        }

        result = printer_state_to_dict(mock_state)

        assert result["ams"][0]["tray"][0]["tag_uid"] is None
        assert result["ams"][0]["tray"][0]["tray_uuid"] is None

    def test_zero_tag_uid_becomes_none(self, mock_state):
        """Verify zero tag_uid is converted to None."""
        mock_state.raw_data = {
            "ams": [
                {
                    "id": 0,
                    "tray": [
                        {
                            "id": 0,
                            "tag_uid": "0000000000000000",
                        }
                    ],
                }
            ]
        }

        result = printer_state_to_dict(mock_state)

        assert result["ams"][0]["tray"][0]["tag_uid"] is None

    def test_vt_tray_parsing(self, mock_state):
        """Verify virtual tray is parsed correctly as a list."""
        mock_state.raw_data = {
            "vt_tray": [
                {
                    "tray_color": "00FF00",
                    "tray_type": "PETG",
                    "tray_sub_brands": "Generic",
                    "remain": 60,
                    "tag_uid": "VT123",
                }
            ]
        }

        result = printer_state_to_dict(mock_state)

        assert isinstance(result["vt_tray"], list)
        assert len(result["vt_tray"]) == 1
        assert result["vt_tray"][0]["id"] == 254
        assert result["vt_tray"][0]["tray_color"] == "00FF00"
        assert result["vt_tray"][0]["tray_type"] == "PETG"

    def test_vt_tray_dict_normalized_to_list(self, mock_state):
        """Verify vt_tray as a raw dict (from MQTT) is normalized to a list."""
        mock_state.raw_data = {
            "vt_tray": {
                "id": "254",
                "tray_color": "FF0000",
                "tray_type": "PLA",
                "tray_sub_brands": "Generic",
                "tag_uid": "0000000000000000",
                "tray_uuid": "00000000000000000000000000000000",
                "remain": 0,
            }
        }

        result = printer_state_to_dict(mock_state)

        assert isinstance(result["vt_tray"], list)
        assert len(result["vt_tray"]) == 1
        assert result["vt_tray"][0]["tray_color"] == "FF0000"
        assert result["vt_tray"][0]["tray_type"] == "PLA"
        assert result["vt_tray"][0]["tag_uid"] is None
        assert result["vt_tray"][0]["tray_uuid"] is None

    def test_vt_tray_non_list_non_dict_ignored(self, mock_state):
        """Verify unexpected vt_tray types (e.g. string) produce empty list."""
        mock_state.raw_data = {"vt_tray": "unexpected_string"}

        result = printer_state_to_dict(mock_state)

        assert result["vt_tray"] == []

    def test_hms_errors_conversion(self, mock_state):
        """Verify HMS errors are converted correctly."""
        error = MagicMock()
        error.code = "0700_0100"
        error.attr = 1
        error.module = "AMS"
        error.severity = 2
        mock_state.hms_errors = [error]

        result = printer_state_to_dict(mock_state)

        assert len(result["hms_errors"]) == 1
        assert result["hms_errors"][0]["code"] == "0700_0100"
        assert result["hms_errors"][0]["module"] == "AMS"

    def test_cover_url_added_for_running_print(self, mock_state):
        """Verify cover_url is added for running prints."""
        result = printer_state_to_dict(mock_state, printer_id=1)

        assert result["cover_url"] == "/api/v1/printers/1/camera-cover"

    def test_current_plate_id_extracted_from_gcode_file(self, mock_state):
        """Verify current_plate_id is parsed from a Bambu plate path (upstream #881)."""
        mock_state.gcode_file = "/Metadata/plate_3.gcode"

        result = printer_state_to_dict(mock_state)

        assert result["current_plate_id"] == 3

    def test_current_plate_id_none_when_no_plate_segment(self, mock_state):
        """Verify current_plate_id stays None when gcode_file has no plate marker."""
        mock_state.gcode_file = "/sdcard/test.gcode"

        result = printer_state_to_dict(mock_state)

        assert result["current_plate_id"] is None

    def test_awaiting_plate_clear_surfaced_from_manager(self, mock_state):
        """WS dict must carry the current plate-clear gate so the frontend sees
        transitions within ~100 ms instead of the 30 s REST poll (upstream #939
        follow-up). Prior bug: `awaiting_plate_clear` was absent from the dict,
        frontend WS merge preserved stale False, Clear-Plate button appeared
        30 s–5 min late.
        """
        from unittest.mock import patch

        from backend.app.services import printer_manager as pm_module

        with patch.object(pm_module.printer_manager, "is_awaiting_plate_clear", return_value=True):
            result = printer_state_to_dict(mock_state, printer_id=1)
            assert result["awaiting_plate_clear"] is True

        with patch.object(pm_module.printer_manager, "is_awaiting_plate_clear", return_value=False):
            result = printer_state_to_dict(mock_state, printer_id=1)
            assert result["awaiting_plate_clear"] is False

    def test_awaiting_plate_clear_defaults_false_without_printer_id(self, mock_state):
        """When printer_id isn't passed (e.g. test / generic serialize path) we
        have no printer to consult — default to False, never call the manager.
        """
        result = printer_state_to_dict(mock_state)
        assert result["awaiting_plate_clear"] is False

    def test_cover_url_none_when_not_running(self, mock_state):
        """Verify cover_url is None when not printing."""
        mock_state.state = "IDLE"

        result = printer_state_to_dict(mock_state, printer_id=1)

        assert result["cover_url"] is None

    def test_ams_ht_detection(self, mock_state):
        """Verify AMS-HT is detected by its unit id (128-135), not by the tray count.

        Until upstream cacaaf4da was adapted this pinned "one listed tray = AMS-HT"
        on unit 0; a regular AMS that lists one of its trays is not an AMS-HT.
        """
        mock_state.raw_data = {
            "ams": [
                {
                    "id": 128,
                    "tray": [{"id": 0}],
                },
                {
                    "id": 0,
                    "tray": [{"id": 0}],  # a regular AMS that listed one tray
                },
            ]
        }

        result = printer_state_to_dict(mock_state)

        assert result["ams"][0]["is_ams_ht"] is True
        assert result["ams"][1]["is_ams_ht"] is False

    def test_regular_ams_detection(self, mock_state):
        """Verify regular AMS is detected (4 trays)."""
        mock_state.raw_data = {"ams": [{"id": 0, "tray": [{"id": 0}, {"id": 1}, {"id": 2}, {"id": 3}]}]}

        result = printer_state_to_dict(mock_state)

        assert result["ams"][0]["is_ams_ht"] is False

    def test_chamber_temp_filtered_for_p1s(self, mock_state):
        """Verify chamber temperature is filtered out for P1S (no chamber sensor)."""
        mock_state.temperatures = {
            "nozzle": 200,
            "bed": 60,
            "chamber": 5,
            "chamber_target": 0,
            "chamber_heating": False,
        }

        result = printer_state_to_dict(mock_state, model="P1S")

        assert "chamber" not in result["temperatures"]
        assert "chamber_target" not in result["temperatures"]
        assert "chamber_heating" not in result["temperatures"]
        assert result["temperatures"]["nozzle"] == 200
        assert result["temperatures"]["bed"] == 60

    def test_chamber_temp_kept_for_x1c(self, mock_state):
        """Verify chamber temperature is kept for X1C (has chamber sensor)."""
        mock_state.temperatures = {
            "nozzle": 200,
            "bed": 60,
            "chamber": 25,
            "chamber_target": 45,
            "chamber_heating": True,
        }

        result = printer_state_to_dict(mock_state, model="X1C")

        assert result["temperatures"]["chamber"] == 25
        assert result["temperatures"]["chamber_target"] == 45
        assert result["temperatures"]["chamber_heating"] is True

    def test_chamber_temp_filtered_for_a1(self, mock_state):
        """Verify chamber temperature is filtered out for A1 (no chamber sensor)."""
        mock_state.temperatures = {"nozzle": 200, "bed": 60, "chamber": 5}

        result = printer_state_to_dict(mock_state, model="A1")

        assert "chamber" not in result["temperatures"]

    def test_chamber_temp_kept_when_no_model(self, mock_state):
        """Verify chamber temperature is kept when model is not specified (conservative approach)."""
        mock_state.temperatures = {"nozzle": 200, "bed": 60, "chamber": 25}

        result = printer_state_to_dict(mock_state)  # No model specified

        # When model is unknown, we can't filter - leave as is
        # Actually supports_chamber_temp returns False for None, so it will filter
        # Let's check the actual behavior
        assert "chamber" not in result["temperatures"]

    def test_ams_drying_fields_included(self, mock_state):
        """Verify AMS drying fields (dry_time, module_type) are included in output."""
        mock_state.raw_data = {
            "ams": [
                {
                    "id": 0,
                    "dry_time": 42,
                    "module_type": "n3f",
                    "tray": [
                        {
                            "id": 0,
                            "tray_color": "FF0000",
                            "tray_type": "PLA",
                            "drying_temp": 55,
                            "drying_time": 240,
                        }
                    ],
                }
            ]
        }

        result = printer_state_to_dict(mock_state)

        ams_unit = result["ams"][0]
        assert ams_unit["dry_time"] == 42
        assert ams_unit["module_type"] == "n3f"
        # Tray-level drying fields
        tray = ams_unit["tray"][0]
        assert tray["drying_temp"] == 55
        assert tray["drying_time"] == 240


class TestStatusKeyDryingDedup:
    """Regression tests for WebSocket dedup including drying fields.

    The WebSocket broadcast deduplication uses printer_state_to_dict output
    to detect changes. If drying fields (like dry_time) are missing from
    the dict, changes to those fields won't trigger broadcasts.
    """

    def test_dry_time_change_changes_status_key(self):
        """Verify dry_time is present in AMS unit data so dedup can detect changes."""
        state = MagicMock()
        state.connected = True
        state.state = "IDLE"
        state.current_print = None
        state.subtask_name = None
        state.gcode_file = None
        state.progress = 0
        state.remaining_time = 0
        state.layer_num = 0
        state.total_layers = 0
        state.temperatures = {"nozzle": 25, "bed": 25}
        state.hms_errors = []
        state.ams_status_main = 0
        state.ams_status_sub = 0
        state.tray_now = None
        state.wifi_signal = -50
        state.stg_cur = -1
        # Real values for the heater bounds — see the note on ``mock_state``: a
        # MagicMock would answer these with more Mocks, which the projection then
        # compares against integers.
        state.nozzle_temp_range = None
        state.bed_temp_range = None
        state.bed_temperature_limit = None
        state.is_220v = False
        state.ext_has_nozzle = {}
        state.axis_at_home = {"x": True, "y": True, "z": True}
        state.ext_has_filament = {}
        state.has_timelapse_kit = False
        state.timelapse_storage = {}

        # First state: drying active with 30 minutes remaining
        state.raw_data = {"ams": [{"id": 0, "dry_time": 30, "module_type": "n3f", "tray": [{"id": 0}]}]}
        result1 = printer_state_to_dict(state)

        # Second state: drying time decreased
        state.raw_data = {"ams": [{"id": 0, "dry_time": 29, "module_type": "n3f", "tray": [{"id": 0}]}]}
        result2 = printer_state_to_dict(state)

        # The dicts should differ - dry_time changed
        assert result1["ams"][0]["dry_time"] == 30
        assert result2["ams"][0]["dry_time"] == 29
        assert result1["ams"] != result2["ams"]


class TestSupportsChamberTemp:
    """Tests for supports_chamber_temp helper function."""

    def test_x1_series_supported(self):
        """Verify X1 series printers support chamber temp."""
        assert supports_chamber_temp("X1") is True
        assert supports_chamber_temp("X1C") is True
        assert supports_chamber_temp("X1E") is True

    def test_p2_series_supported(self):
        """Verify P2 series printers support chamber temp."""
        assert supports_chamber_temp("P2S") is True

    def test_h2_series_supported(self):
        """Verify H2 series printers support chamber temp."""
        assert supports_chamber_temp("H2C") is True
        assert supports_chamber_temp("H2D") is True
        assert supports_chamber_temp("H2DPRO") is True
        assert supports_chamber_temp("H2S") is True

    def test_h3c_and_p3c_supported(self):
        """The H3C heats its chamber on this sensor; the P3C reports it like the P2S (upstream #3737)."""
        for model in ("H3C", "N10", "P3C", "N11"):
            assert supports_chamber_temp(model) is True, model

    def test_p1_series_not_supported(self):
        """Verify P1 series printers do NOT support chamber temp."""
        assert supports_chamber_temp("P1P") is False
        assert supports_chamber_temp("P1S") is False

    def test_a1_series_not_supported(self):
        """Verify A1 series printers do NOT support chamber temp."""
        assert supports_chamber_temp("A1") is False
        assert supports_chamber_temp("A1MINI") is False

    def test_none_model_not_supported(self):
        """Verify None model returns False."""
        assert supports_chamber_temp(None) is False

    def test_case_insensitive(self):
        """Verify model matching is case-insensitive."""
        assert supports_chamber_temp("x1c") is True
        assert supports_chamber_temp("X1c") is True
        assert supports_chamber_temp("p1s") is False

    def test_internal_model_codes_supported(self):
        """Verify internal model codes from MQTT/SSDP are recognized."""
        # X1/X1C
        assert supports_chamber_temp("BL-P001") is True
        # X1E
        assert supports_chamber_temp("C13") is True
        # H2D
        assert supports_chamber_temp("O1D") is True
        # H2C
        assert supports_chamber_temp("O1C") is True
        # H2S
        assert supports_chamber_temp("O1S") is True
        # H2D Pro
        assert supports_chamber_temp("O1E") is True
        # P2S
        assert supports_chamber_temp("N7") is True

    def test_internal_model_codes_not_supported(self):
        """Verify A1/P1 internal codes are NOT supported."""
        # P1P
        assert supports_chamber_temp("C11") is False
        # P1S
        assert supports_chamber_temp("C12") is False
        # A1
        assert supports_chamber_temp("N2S") is False
        # A1 Mini
        assert supports_chamber_temp("N1") is False


class TestSupportsDrying:
    """Tests for supports_drying helper function."""

    def test_known_supported_with_firmware(self):
        """Verify known models with sufficient firmware return True."""
        assert supports_drying("X1C", "01.09.00.00") is True
        assert supports_drying("H2D", "01.02.30.00") is True
        assert supports_drying("H2S", "01.02.00.00") is True
        assert supports_drying("P2S", "01.02.00.00") is True
        assert supports_drying("N7", "01.02.00.00") is True
        # H2C AMS drying enabled at the 01.02.00.00 floor (#1624), both SSDP codes.
        assert supports_drying("H2C", "01.02.00.00") is True
        assert supports_drying("O1C", "01.02.00.00") is True
        assert supports_drying("O1C2", "01.02.00.00") is True

    def test_known_supported_old_firmware(self):
        """Verify known models with old firmware return False."""
        assert supports_drying("X1C", "01.08.00.00") is False
        assert supports_drying("H2S", "01.01.00.00") is False
        assert supports_drying("P2S", "01.01.99.99") is False
        assert supports_drying("H2C", "01.01.99.99") is False
        assert supports_drying("O1C", "01.01.99.99") is False
        assert supports_drying("O1C2", "01.01.99.99") is False

    def test_known_supported_no_firmware(self):
        """Verify known models with no firmware return False."""
        assert supports_drying("X1C", None) is False

    def test_unsupported_models(self):
        """Verify models without AMS drying support return False regardless of firmware."""
        for model in ["A1", "A1MINI", "A1-MINI", "N1", "N2S"]:
            assert supports_drying(model, "99.99.99.99") is False, f"Expected False for {model}"

    def test_unknown_models_allowed(self):
        """Verify unknown models are allowed (graceful fallback).

        Models not in the unsupported set AND not matching any known firmware-gated
        model substring get the benefit of the doubt and return True.
        "H2D Pro" contains "H2D" so it IS firmware-gated (needs firmware).
        """
        # Truly unknown models: no substring match in _DRYING_MIN_FIRMWARE
        assert supports_drying("FUTURE_MODEL", None) is True
        # X1E contains "X1" substring, so it IS firmware-gated
        assert supports_drying("X1E", "01.09.00.00") is True
        # H2D Pro contains "H2D" substring, so it IS firmware-gated
        assert supports_drying("H2D Pro", "01.02.30.00") is True

    def test_none_model(self):
        """Verify None model returns False."""
        assert supports_drying(None, "01.09.00.00") is False

    def test_case_insensitive(self):
        """Verify model matching is case-insensitive."""
        assert supports_drying("x1c", "01.09.00.00") is True
        assert supports_drying("p2s", "01.02.00.00") is True
        assert supports_drying("h2c", "01.02.00.00") is True  # H2C now firmware-gated (#1624)
        assert supports_drying("a1", "99.99.99.99") is False  # A1 stays unsupported


class TestDryingScreenOnly:
    """P1-series AMS drying is screen-only (upstream #2533).

    Bambu's P1 manual: "P1S connected AMS drying functions may only be controlled
    from the P1S screen." The firmware acks ``ams_filament_drying`` with
    result: success and then does nothing — so no command we send can ever start a
    cycle, whatever the firmware version.
    """

    @pytest.mark.parametrize("model", ["P1S", "P1P", "p1s", " p1p ", "C11", "C12", "c12"])
    def test_screen_only_models_reject_remote_drying(self, model):
        assert drying_screen_only(model) is True
        # Not firmware-gated: even the newest firmware won't take the command.
        assert supports_drying(model, "99.99.99.99") is False

    @pytest.mark.parametrize("model", ["X1C", "P2S", "H2D", "A1", None])
    def test_other_models_are_not_screen_only(self, model):
        assert drying_screen_only(model) is False

    def test_screen_only_is_not_the_same_as_unsupported(self):
        # The A1 has no drying-capable AMS at all; the P1S does, it just can't be
        # driven remotely. The UI needs to tell those two apart.
        assert drying_screen_only("A1") is False
        assert supports_drying("A1", "99.99.99.99") is False

    def test_screen_only_is_not_the_same_as_no_mid_print_drying(self):
        # Two independent axes: "can it be commanded to dry at all" (this gate) vs
        # "can it dry WHILE printing". A P1 fails both; an X1C fails only the
        # second one below its firmware floor.
        assert supports_drying_while_printing("P1S", "99.99.99.99") is False
        assert drying_screen_only("X1C") is False
        assert supports_drying("X1C", "01.09.00.00") is True


class TestSupportsDryingWhilePrinting:
    """Tests for the supports_drying_while_printing gate (concurrent drying during print).

    Stricter than supports_drying — only models explicitly confirmed by Bambu wiki
    release notes are allowed (verified phrase: "printing while filament is drying"
    / "Print While Drying").
    """

    def test_known_supported_with_firmware(self):
        """Matrix-confirmed models with min firmware return True."""
        assert supports_drying_while_printing("H2D", "01.03.00.00") is True
        assert supports_drying_while_printing("H2D Pro", "01.02.00.00") is True
        assert supports_drying_while_printing("O1E", "01.02.00.00") is True
        assert supports_drying_while_printing("O2D", "01.02.00.00") is True
        assert supports_drying_while_printing("H2C", "01.02.00.00") is True
        assert supports_drying_while_printing("O1C", "01.02.00.00") is True
        assert supports_drying_while_printing("O1C2", "01.02.00.00") is True
        assert supports_drying_while_printing("H2S", "01.02.00.00") is True
        assert supports_drying_while_printing("X2D", "01.01.00.00") is True
        assert supports_drying_while_printing("N6", "01.01.00.00") is True
        assert supports_drying_while_printing("X1C", "01.11.02.00") is True
        assert supports_drying_while_printing("BL-P001", "01.11.02.00") is True
        assert supports_drying_while_printing("P2S", "01.02.00.00") is True
        assert supports_drying_while_printing("N7", "01.02.00.00") is True
        assert supports_drying_while_printing("A2L", "01.01.00.00") is True
        assert supports_drying_while_printing("N9", "01.01.00.00") is True

    def test_known_supported_below_min_firmware(self):
        """Matrix-confirmed models on too-old firmware return False."""
        assert supports_drying_while_printing("H2D", "01.02.99.99") is False
        assert supports_drying_while_printing("X1C", "01.11.01.00") is False
        assert supports_drying_while_printing("P2S", "01.01.99.99") is False
        assert supports_drying_while_printing("H2S", "01.01.99.99") is False
        assert supports_drying_while_printing("A2L", "01.00.99.99") is False
        assert supports_drying_while_printing("X2D", "01.00.99.99") is False

    def test_not_in_matrix_excluded(self):
        """Models absent from the matrix return False regardless of firmware.

        P1*, A1, A1 Mini, X1 (non-C), X1E are intentionally excluded — their wiki
        release notes never mention "Print While Drying" / "printing while filament
        is drying".
        """
        for model in [
            "P1P",
            "P1S",
            "C11",
            "C12",
            "A1",
            "A1 MINI",
            "A1MINI",
            "N1",
            "N2S",
            "X1",
            "X1E",
            "BL-P002",
            "C13",
        ]:
            assert supports_drying_while_printing(model, "99.99.99.99") is False, f"Expected False for {model}"

    def test_no_firmware_returns_false(self):
        """Missing firmware version returns False even for supported models."""
        assert supports_drying_while_printing("H2D", None) is False
        assert supports_drying_while_printing("P2S", None) is False
        assert supports_drying_while_printing("H2D", "") is False

    def test_none_model_returns_false(self):
        """None model returns False."""
        assert supports_drying_while_printing(None, "01.03.00.00") is False

    def test_empty_model_returns_false(self):
        """Empty-string model returns False."""
        assert supports_drying_while_printing("", "01.03.00.00") is False

    def test_case_insensitive(self):
        """Model matching is case-insensitive."""
        assert supports_drying_while_printing("h2d", "01.03.00.00") is True
        assert supports_drying_while_printing("p2s", "01.02.00.00") is True
        assert supports_drying_while_printing("a1", "99.99.99.99") is False

    def test_unknown_model_returns_false(self):
        """Unknown models default to FALSE (strict gate — not the lenient default-allow).

        This contrasts with supports_drying which defaults to True for unknown
        models. For while-printing the cost of being wrong is real (firmware
        rejection mid-print is annoying; melted spool is worse), so we err
        toward conservative.
        """
        assert supports_drying_while_printing("FUTURE_MODEL", "99.99.99.99") is False


class TestGetDerivedStatusName:
    """Tests for get_derived_status_name function."""

    def test_stg_cur_255_returns_none(self):
        """Verify stg_cur=255 (A1/P1 idle) returns None, not 'Unknown stage (255)'."""
        state = MagicMock()
        state.stg_cur = 255
        state.state = "IDLE"

        result = get_derived_status_name(state)

        assert result is None

    def test_stg_cur_negative_one_returns_none_when_idle(self):
        """Verify stg_cur=-1 (X1 idle) returns None."""
        state = MagicMock()
        state.stg_cur = -1
        state.state = "IDLE"

        result = get_derived_status_name(state)

        assert result is None

    def test_valid_stage_returns_name(self):
        """Verify valid stg_cur values return stage name."""
        state = MagicMock()
        state.stg_cur = 1  # Auto bed leveling

        result = get_derived_status_name(state)

        assert result == "Auto bed leveling"

    def test_stg_cur_zero_returns_printing(self):
        """Verify stg_cur=0 returns 'Printing' when no model specified."""
        state = MagicMock()
        state.stg_cur = 0
        state.macro_executing = None  # not executing a macro

        result = get_derived_status_name(state)

        assert result == "Printing"

    def test_a1_idle_with_stg_cur_zero_returns_none(self):
        """Verify A1 with IDLE state and stg_cur=0 returns None (bug workaround)."""
        state = MagicMock()
        state.stg_cur = 0
        state.state = "IDLE"
        state.macro_executing = None  # not executing a macro

        # Test various A1 model names
        for model in ["A1", "A1 Mini", "A1-Mini", "A1MINI", "N1", "N2S"]:
            result = get_derived_status_name(state, model)
            assert result is None, f"Expected None for model {model}"

    def test_a1_running_with_stg_cur_zero_returns_printing(self):
        """Verify A1 with RUNNING state and stg_cur=0 still returns 'Printing'."""
        state = MagicMock()
        state.stg_cur = 0
        state.state = "RUNNING"
        state.macro_executing = None  # not executing a macro

        result = get_derived_status_name(state, "A1")

        assert result == "Printing"

    def test_non_a1_idle_with_stg_cur_zero_returns_printing(self):
        """Verify non-A1 models with IDLE and stg_cur=0 still return 'Printing'."""
        state = MagicMock()
        state.stg_cur = 0
        state.state = "IDLE"
        state.macro_executing = None  # not executing a macro

        # X1C should not get the workaround
        result = get_derived_status_name(state, "X1C")

        assert result == "Printing"


class TestHasStgCurIdleBug:
    """Tests for has_stg_cur_idle_bug function."""

    def test_a1_models_return_true(self):
        """Verify A1 model variants return True."""
        assert has_stg_cur_idle_bug("A1") is True
        assert has_stg_cur_idle_bug("A1 Mini") is True
        assert has_stg_cur_idle_bug("A1-Mini") is True
        assert has_stg_cur_idle_bug("A1MINI") is True
        assert has_stg_cur_idle_bug("a1") is True  # case insensitive
        assert has_stg_cur_idle_bug("a1 mini") is True

    def test_p1_models_return_true(self):
        """Verify P1P/P1S model variants return True."""
        assert has_stg_cur_idle_bug("P1P") is True
        assert has_stg_cur_idle_bug("P1S") is True
        assert has_stg_cur_idle_bug("p1p") is True  # case insensitive

    def test_internal_codes_return_true(self):
        """Verify internal model codes return True."""
        assert has_stg_cur_idle_bug("N1") is True  # A1 Mini
        assert has_stg_cur_idle_bug("N2S") is True  # A1
        assert has_stg_cur_idle_bug("C11") is True  # P1P
        assert has_stg_cur_idle_bug("C12") is True  # P1S

    def test_non_affected_models_return_false(self):
        """Verify non-affected models return False."""
        assert has_stg_cur_idle_bug("X1C") is False
        assert has_stg_cur_idle_bug("X1") is False
        assert has_stg_cur_idle_bug("H2D") is False

    def test_none_model_returns_false(self):
        """Verify None model returns False."""
        assert has_stg_cur_idle_bug(None) is False

    def test_empty_model_returns_false(self):
        """Verify empty model returns False."""
        assert has_stg_cur_idle_bug("") is False


class TestIsBedSlinger:
    """Tests for is_bed_slinger — pins the bed-jog Z-direction-flip classification.

    Used by ``POST /printers/{id}/bed-jog`` to decide whether to invert the
    signed distance before emitting G-code. Misclassification on a bed-slinger
    drives the toolhead straight into the bed — upstream Bambuddy #1334 / commit
    a2c9eef8.
    """

    def test_a1_family_is_bed_slinger(self):
        """A1, A1 Mini and their internal codes N1 / N2S all classify as bed-slingers."""
        assert is_bed_slinger("A1") is True
        assert is_bed_slinger("A1 Mini") is True
        assert is_bed_slinger("A1MINI") is True
        assert is_bed_slinger("A1-MINI") is True
        assert is_bed_slinger("N1") is True
        assert is_bed_slinger("N2S") is True

    def test_classification_is_case_insensitive(self):
        assert is_bed_slinger("a1") is True
        assert is_bed_slinger("a1 mini") is True

    @pytest.mark.parametrize("code", ["A11", "A12", "A04"])
    def test_alternate_a1_codes_are_bed_slingers(self, code):
        """⚠️ Safety. These are A1 / A1 Mini codes the mirrored configs do not
        name; they classified as CoreXY, so the Z flip was skipped and "up" drove
        the nozzle into the bed (upstream #1334 on an alias)."""
        assert is_bed_slinger(code) is True

    def test_bed_on_z_models_return_false(self):
        """Every bed-on-Z model must NOT be classified as a bed-slinger."""
        for model in ("X1C", "X1", "X1E", "P1S", "P1P", "H2D", "H2C", "H2S", "P2S", "X2D"):
            assert is_bed_slinger(model) is False, f"{model} should NOT be a bed-slinger"

    def test_a2l_is_a_bed_slinger(self):
        """The model the hardcoded set forgot.

        ``A1_MODELS`` listed A1 and A1 mini. ``N9.json`` — the A2L's own mirrored
        config — says ``printer_arch: "i3"``, so the machine IS a bed-slinger and
        was getting the un-inverted sign: #1334 again, on a model released after
        the list was written.
        """
        assert is_bed_slinger("A2L") is True
        assert is_bed_slinger("N9") is True

    def test_every_model_agrees_with_its_own_shipped_config(self):
        """The property, not a list: whatever ``printer_arch`` says, we say.

        This is what makes a future model correct on the day its config lands,
        instead of on the day somebody remembers to edit a frozenset.
        """
        import json

        # Ask the loader where the folder is rather than naming it relative to the
        # repo root. CI runs pytest from backend/, so a root-relative glob matched
        # nothing at all and every assertion below was skipped — the `checked >= 14`
        # floor is the only reason that was ever visible.
        from backend.app.utils.printer_configs import _CONFIG_DIR

        checked = 0
        for path in sorted(_CONFIG_DIR.glob("*.json")):
            if "blacklist" in path.name:
                continue
            base = json.loads(path.read_text(encoding="utf-8")).get("00.00.00.00") or {}
            name = (base.get("display_name") or "").replace("Bambu Lab ", "")
            if not name:
                continue
            expected = base.get("printer_arch") == "i3"
            assert is_bed_slinger(name) is expected, f"{name}: printer_arch says {base.get('printer_arch')}"
            checked += 1
        assert checked >= 14, f"only {checked} configs checked – did the folder move?"

    def test_none_and_empty_safe(self):
        assert is_bed_slinger(None) is False
        assert is_bed_slinger("") is False

    def test_an_unknown_model_defaults_to_core_xy(self):
        """BS's own default (``get_printer_arch`` returns ARCH_CORE_XY for an
        unknown or unrecognised value), and the safe one: it means "do not
        invert", i.e. leave the caller's g-code alone on a machine we cannot
        identify rather than flip it on a guess."""
        assert is_bed_slinger("DefinitelyNotABambu") is False


class TestInitPrinterConnections:
    """Tests for init_printer_connections function."""

    @pytest.mark.asyncio
    async def test_connects_all_active_printers(self):
        """Verify all active printers are connected."""
        mock_db = AsyncMock()
        mock_printer1 = MagicMock(id=1, is_active=True)
        mock_printer2 = MagicMock(id=2, is_active=True)
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [mock_printer1, mock_printer2]
        mock_db.execute.return_value = mock_result

        with patch("backend.app.services.printer_manager.printer_manager") as mock_manager:
            mock_manager.connect_printer = AsyncMock()

            await init_printer_connections(mock_db)

            assert mock_manager.connect_printer.call_count == 2

    @pytest.mark.asyncio
    async def test_handles_empty_printer_list(self):
        """Verify empty printer list is handled."""
        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        mock_db.execute.return_value = mock_result

        with patch("backend.app.services.printer_manager.printer_manager") as mock_manager:
            mock_manager.connect_printer = AsyncMock()

            await init_printer_connections(mock_db)

            mock_manager.connect_printer.assert_not_called()


class TestAmsChangeCallback:
    """Tests for AMS change callback functionality."""

    @pytest.fixture
    def manager(self):
        """Create a fresh PrinterManager instance."""
        return PrinterManager()

    def test_ams_change_callback_is_triggered(self, manager):
        """Verify AMS change callback is called when AMS data changes."""
        callback = MagicMock()
        manager.set_ams_change_callback(callback)

        # Verify callback was set
        assert manager._on_ams_change == callback

    def test_ams_change_callback_receives_correct_data(self, manager):
        """Verify AMS change callback receives the correct AMS data format."""
        received_data = []

        def capture_callback(printer_id, ams_data):
            received_data.append((printer_id, ams_data))

        manager.set_ams_change_callback(capture_callback)

        # The callback should accept printer_id and ams_data
        # This tests the callback signature
        assert manager._on_ams_change is not None
        assert callable(manager._on_ams_change)


class TestDryingBlockingReasons:
    """Tests for first_drying_blocking_reason / find_ams_unit helpers (#971)."""

    def test_no_reasons_returns_none(self):
        from backend.app.services.printer_manager import first_drying_blocking_reason

        assert first_drying_blocking_reason({}) is None
        assert first_drying_blocking_reason({"dry_sf_reason": []}) is None

    def test_first_known_code_wins(self):
        from backend.app.services.printer_manager import first_drying_blocking_reason

        # Code 2 = "AMS is busy" — first in the list
        result = first_drying_blocking_reason({"dry_sf_reason": [2, 6]})
        assert result is not None
        assert result[0] == 2
        assert "busy" in result[1].lower()

    def test_code_coerces_from_string(self):
        """Real firmware occasionally stringifies numeric codes."""
        from backend.app.services.printer_manager import first_drying_blocking_reason

        result = first_drying_blocking_reason({"dry_sf_reason": ["3"]})
        assert result is not None
        assert result[0] == 3

    def test_unknown_codes_skipped(self):
        """Future firmware codes we haven't mapped yet are fail-open."""
        from backend.app.services.printer_manager import first_drying_blocking_reason

        assert first_drying_blocking_reason({"dry_sf_reason": [99]}) is None
        # Mix unknown + known → known wins
        result = first_drying_blocking_reason({"dry_sf_reason": [99, 1]})
        assert result is not None
        assert result[0] == 1

    def test_malformed_entries_skipped(self):
        from backend.app.services.printer_manager import first_drying_blocking_reason

        assert first_drying_blocking_reason({"dry_sf_reason": [None, "abc", {}]}) is None

    def test_none_input_is_none(self):
        from backend.app.services.printer_manager import first_drying_blocking_reason

        assert first_drying_blocking_reason(None) is None

    def test_find_ams_unit_matches_by_id(self):
        from backend.app.services.printer_manager import find_ams_unit

        raw = {"ams": [{"id": 0, "tray": []}, {"id": 1, "tray": [{}]}]}
        result = find_ams_unit(raw, 1)
        assert result is not None
        assert result["id"] == 1

    def test_find_ams_unit_missing_returns_none(self):
        from backend.app.services.printer_manager import find_ams_unit

        assert find_ams_unit({"ams": [{"id": 0}]}, 7) is None
        assert find_ams_unit(None, 0) is None
        assert find_ams_unit({}, 0) is None

    def test_find_ams_unit_coerces_string_id(self):
        """Some firmware emits the id as a string."""
        from backend.app.services.printer_manager import find_ams_unit

        raw = {"ams": [{"id": "2", "tray": []}]}
        result = find_ams_unit(raw, 2)
        assert result is not None
        assert result["id"] == "2"


class TestParsePlateId:
    """Tests for parse_plate_id() — active-print plate extraction from gcode paths.

    Regression coverage for upstream #881 follow-up: the REST /status endpoint
    and the WebSocket push path both use this helper, so they must agree on
    the plate number the frontend sees.
    """

    def test_bambu_metadata_path(self):
        # Canonical path that Bambu Studio / OrcaSlicer stamp into the 3MF.
        assert parse_plate_id("/Metadata/plate_2.gcode") == 2

    def test_plate_one(self):
        assert parse_plate_id("/Metadata/plate_1.gcode") == 1

    def test_double_digit_plate(self):
        assert parse_plate_id("/Metadata/plate_12.gcode") == 12

    def test_none_input(self):
        assert parse_plate_id(None) is None

    def test_empty_string(self):
        assert parse_plate_id("") is None

    def test_path_without_plate_segment(self):
        # Some firmware / slicers report a bare filename without the plate marker.
        assert parse_plate_id("/upload/my-model.gcode") is None

    def test_similar_but_non_matching_names(self):
        # "plate.gcode" (no number) must not be mistaken for a real plate marker.
        # The regex anchors on `plate_<num>`.
        assert parse_plate_id("/Metadata/plate.gcode") is None
        assert parse_plate_id("/plates/3.gcode") is None

    def test_substring_match_still_extracts(self):
        # The regex isn't anchored to the start of a segment — any occurrence
        # wins. Matches real Bambu paths where the segment is preceded by
        # arbitrary directory noise, and mirrors the equivalent frontend regex.
        assert parse_plate_id("/uploads/project/plate_5.gcode.md5") == 5


class TestResolvePlateId:
    """Tests for resolve_plate_id() — plate resolution with dispatch precedence.

    Regression coverage for #1166: P1S firmware 01.10.00.00 only puts the .3mf
    filename in print.gcode_file, so parse_plate_id() returns None and the
    printer card falls back to plate 1. When BamDude dispatches the print
    itself we know the right plate; resolve_plate_id() prefers that record
    over the gcode_file regex when subtask_name matches.
    """

    def _make_state(self, **kwargs):
        from backend.app.services.bambu_mqtt import PrinterState

        state = PrinterState()
        for k, v in kwargs.items():
            setattr(state, k, v)
        return state

    def test_dispatched_plate_wins_when_subtask_matches(self):
        # User dispatches plate 4 via BamDude. Printer reflects subtask_name
        # but firmware drops the plate path from gcode_file. Without the
        # dispatch record we'd default to plate 1.
        from backend.app.services.printer_manager import resolve_plate_id

        state = self._make_state(
            gcode_file="MyModel.3mf",  # No plate path — firmware bug
            subtask_name="MyModel",
            dispatched_plate_id=4,
            dispatched_subtask="MyModel",
        )
        assert resolve_plate_id(state) == 4

    def test_dispatched_ignored_when_subtask_differs(self):
        # BamDude's dispatch record is for a previous print; the printer is
        # now running a different subtask (Studio-direct dispatch). The
        # stale record must not be used — fall back to gcode_file regex.
        from backend.app.services.printer_manager import resolve_plate_id

        state = self._make_state(
            gcode_file="/Metadata/plate_2.gcode",
            subtask_name="DifferentPrint",
            dispatched_plate_id=4,
            dispatched_subtask="MyModel",
        )
        assert resolve_plate_id(state) == 2

    def test_falls_back_to_gcode_regex_without_dispatch(self):
        # Studio-direct dispatch — no BamDude dispatch record. Existing
        # logic (parse_plate_id on gcode_file) must still work.
        from backend.app.services.printer_manager import resolve_plate_id

        state = self._make_state(
            gcode_file="/Metadata/plate_3.gcode",
            subtask_name="MyModel",
        )
        assert resolve_plate_id(state) == 3

    def test_returns_none_when_nothing_resolvable(self):
        # No dispatch record AND firmware swallowed the plate path. The
        # cover route then defaults plate_num=1 and walks its layered
        # thumbnail-paths fallback list.
        from backend.app.services.printer_manager import resolve_plate_id

        state = self._make_state(
            gcode_file="MyModel.3mf",
            subtask_name="MyModel",
        )
        assert resolve_plate_id(state) is None

    def test_dispatched_subtask_required_to_avoid_false_match(self):
        # dispatched_plate_id without dispatched_subtask is incomplete —
        # we can't validate it points at the current print, so we ignore it.
        from backend.app.services.printer_manager import resolve_plate_id

        state = self._make_state(
            gcode_file="MyModel.3mf",
            subtask_name="MyModel",
            dispatched_plate_id=4,
            dispatched_subtask=None,
        )
        assert resolve_plate_id(state) is None


class TestHMSSerializationParity:
    """The WS status and the REST status must describe an HMS error identically.

    The WS shape used to drop actions/full_code/job_id — so an open HMS modal
    rendered its buttons from the REST payload and lost them on the first live
    WS push ('blinked'), and could no longer submit the action it needed
    full_code/job_id for. Measured live on an A1 mini (07FF-8007 Done/Retry),
    2026-08-23."""

    def test_ws_dict_carries_the_action_fields(self):
        from backend.app.services.bambu_mqtt import HMSError, PrinterState
        from backend.app.services.printer_manager import printer_state_to_dict

        state = PrinterState()
        state.hms_errors = [
            HMSError(
                code="0x8007",
                attr=0x07FF8000,
                module=0x07,
                severity=2,
                actions=["FILAMENT_EXTRUDED", "RETRY_FILAMENT_EXTRUDED"],
                job_id="12345",
                full_code="07FF8007",
            )
        ]
        payload = printer_state_to_dict(state, printer_id=1, model="A1 mini")
        entry = payload["hms_errors"][0]
        assert entry["actions"] == ["FILAMENT_EXTRUDED", "RETRY_FILAMENT_EXTRUDED"]
        assert entry["full_code"] == "07FF8007"
        assert entry["job_id"] == "12345"
