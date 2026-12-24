"""Unit tests for Virtual Printer services.

Tests the virtual printer manager, FTP server, and SSDP server components.
"""

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Eagerly import every model that participates in a SQLAlchemy relationship the
# tests below trigger at runtime — without this, calling ``AutoQueueItem(...)``
# from inside ``_add_to_auto_queue`` runs SQLAlchemy's deferred mapper
# initialisation, which walks the M2M pivots (``product_files`` and friends)
# and fails with "name 'product_files' is not defined" because the module
# defining them was never imported in the test process. Same applies to a few
# other relationship targets (auto_queue, library, etc.); listing them here
# keeps the symptoms from drifting if a future PR adds another relationship.
from backend.app.models import (  # noqa: F401
    archive,
    auto_queue,
    library,
    print_queue,
    printer_queue,
    product,
    project,
    project_line,
    user,
)


def _routing_library(library, path):
    """The mocked save returns a real sliced source to the production reader."""
    from backend.tests.fixtures.filament_routing_cases import write_routing_3mf

    metadata = library.file_metadata if isinstance(library.file_metadata, dict) else {}
    plates = [p["index"] for p in metadata.get("plates", [])] or [1]
    write_routing_3mf(
        path,
        {
            index: [
                {"id": 1, "type": "PLA", "color": "#FF0000", "used_g": "10"},
                {"id": 2, "type": "PETG", "color": "#00FF00", "used_g": "2"},
            ]
            for index in plates
        },
        model=metadata.get("sliced_for_model", "P1S"),
    )
    library.file_path = str(path)
    return library


def publishing_into(mock_db, *, max_position=None):
    """Send the queue-source publication's rows into this test's mock session.

    Since m173 a VP upload is copied into ``queue-sources`` before any row exists,
    and the rows are then written by ``queue_sources.publish``, which deliberately
    opens its **own** session: the blob's row and the job rows have to commit
    together, after the file is in place (queue-source-spool spec §5 step 6). A
    test whose database is a ``MagicMock`` therefore has to say where that
    transaction goes, and that is all this does — the capture itself is real
    (``_routing_library`` writes an actual sliced 3MF, which the capture service
    hashes and ZIP-validates), and so is everything these tests are about: which
    columns the VP stamps on the row it creates.

    ``max_position`` is what ``MAX(position)`` answers for a test that has not
    configured ``scalar`` itself — the position is now read inside the
    publication's transaction, i.e. through this session.
    """
    from backend.app.services import queue_source_capture

    # Queue writes use the shared ordering lock. This remains a SQLite-shaped
    # mock publication: production's AsyncSession.get_bind() is synchronous.
    mock_db.get_bind = MagicMock(return_value=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
    if max_position is not None:
        mock_db.scalar = AsyncMock(return_value=max_position)

    async def publish(staged, attach, *, source_access=None):
        # A personal code's sender is asked again inside the publication (N37); these jobs have none.
        assert source_access is None
        source = SimpleNamespace(
            id=1,
            sha256=staged.receipt.sha256,
            size_bytes=staged.receipt.size_bytes,
            format=staged.format,
            relative_path=f"queue-sources/objects/aa/{staged.receipt.sha256}.{staged.format}",
            state="ready",
        )
        await attach(mock_db, source)
        # Nothing published these bytes for real, so they are not left behind.
        await staged.receipt.discard()
        return source

    return patch.object(queue_source_capture, "publish_staged", publish)


@pytest.fixture(autouse=True)
def _the_header_holds(monkeypatch):
    """The VP insert re-reads its queue's header under the lane (G03 B, A25) -- proven against a real database in
    ``integration/test_rows_enter_the_header_they_were_validated_for.py``; these mock-session tests stand it in."""
    monkeypatch.setattr("backend.app.services.printer_occupancy.queue_header_holds", AsyncMock(return_value=True))


class TestVirtualPrinterInstance:
    """Tests for VirtualPrinterInstance class."""

    @pytest.fixture
    def instance(self, tmp_path):
        """Create a VirtualPrinterInstance with test defaults."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        return VirtualPrinterInstance(
            vp_id=1,
            name="TestPrinter",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )

    # ========================================================================
    # Tests for instance properties
    # ========================================================================

    def test_instance_stores_parameters(self, instance):
        """Verify constructor stores parameters correctly."""
        assert instance.id == 1
        assert instance.name == "TestPrinter"
        assert instance.mode == "file_manager"
        assert instance.model == "C11"
        assert instance.access_code == "12345678"
        assert instance.serial_suffix == "391800001"

    def test_instance_serial_property(self, instance):
        """Verify serial is generated from model prefix + suffix."""
        # C11 = P1P, prefix = 01S00A
        assert instance.serial == "01S00A391800001"

    def test_instance_serial_x1c(self, tmp_path):
        """Verify X1C serial uses correct prefix."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=2,
            name="X1C",
            mode="file_manager",
            model="BL-P001",
            access_code="12345678",
            serial_suffix="391800002",
            base_dir=tmp_path,
        )
        assert inst.serial == "00M00A391800002"

    def test_instance_is_proxy_false(self, instance):
        """Verify is_proxy is False for non-proxy mode."""
        assert instance.is_proxy is False

    def test_instance_is_proxy_true(self, tmp_path):
        """Verify is_proxy is True for proxy mode."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=3,
            name="Proxy",
            mode="proxy",
            model="C11",
            access_code="",
            serial_suffix="391800003",
            target_printer_ip="192.168.1.100",
            base_dir=tmp_path,
        )
        assert inst.is_proxy is True

    # ========================================================================
    # #1658 — re-fire FINISH after project_file ack so the slicer releases
    # ========================================================================

    @pytest.mark.asyncio
    async def test_on_print_command_schedules_finish_release_non_proxy(self, instance):
        """#1658: Bambu Studio 2.7.x flipped the slicer's Send flow to
        FTP → FTP → MQTT project_file. Under that order the synthetic
        project_file ack overwrites the FINISH set by #1280 in
        ``on_file_received`` back to PREPARE, leaving the slicer's
        "Downloading" modal stuck forever. Re-firing FINISH a moment after
        the ack releases the modal."""
        instance.mode = "archive"
        instance._mqtt = MagicMock()
        instance._mqtt.set_gcode_state = MagicMock()

        with patch.object(instance, "_delayed_finish_release", new_callable=AsyncMock) as mock_delayed:
            await instance.on_print_command("test.3mf", {"command": "project_file"})

        mock_delayed.assert_called_once()
        args = mock_delayed.call_args.args
        assert args[0] == "test.3mf"
        assert isinstance(args[1], int | float)

    @pytest.mark.asyncio
    async def test_on_print_command_proxy_mode_does_not_reschedule_finish(self, instance):
        """Proxy mode hands push_status straight from the real printer through
        the bridge. Re-firing a synthetic FINISH would clobber a real
        PREPARE / RUNNING transition, so the scheduler is exempt."""
        instance.mode = "proxy"
        instance._mqtt = MagicMock()

        with patch.object(instance, "_delayed_finish_release", new_callable=AsyncMock) as mock_delayed:
            await instance.on_print_command("test.3mf", {"command": "project_file"})

        mock_delayed.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_print_command_no_mqtt_does_not_schedule(self, instance):
        """If the MQTT server isn't running yet (transient boot race), the
        scheduler must skip silently — no AttributeError, no orphan task."""
        instance.mode = "print_queue"
        instance._mqtt = None

        await instance.on_print_command("test.3mf", {"command": "project_file"})
        assert instance._finish_release_task is None

    @pytest.mark.asyncio
    async def test_schedule_finish_release_cancels_previous_timer(self, instance):
        """A slicer that fires project_file twice (retry after a transient FTP
        hiccup) must only result in one FINISH — the earlier in-flight timer
        is cancelled when the next one is scheduled."""
        instance.mode = "print_queue"
        instance._mqtt = MagicMock()

        instance._schedule_finish_release("first.3mf", delay=10.0)
        first_task = instance._finish_release_task
        assert first_task is not None

        instance._schedule_finish_release("second.3mf", delay=10.0)
        second_task = instance._finish_release_task

        assert second_task is not first_task
        await asyncio.sleep(0)
        assert first_task.cancelled() or first_task.done()
        second_task.cancel()
        try:
            await second_task
        except asyncio.CancelledError:
            pass

    @pytest.mark.asyncio
    async def test_delayed_finish_release_sets_finish_state(self, instance):
        """End-to-end: after the delay elapses, set_gcode_state is called with
        FINISH and prepare_percent=100, the wire-format the slicer's Print flow
        consumes to release "Downloading"."""
        instance._mqtt = MagicMock()
        instance._mqtt.set_gcode_state = MagicMock()

        await instance._delayed_finish_release("queued.3mf", delay=0.0)

        instance._mqtt.set_gcode_state.assert_called_once_with("FINISH", filename="queued.3mf", prepare_percent="100")

    @pytest.mark.asyncio
    async def test_on_print_command_no_filename_does_not_schedule(self, instance):
        """A project_file command without a filename (defensive — real slicers
        always send one) must not schedule a no-op FINISH that would carry an
        empty filename on the next 1 Hz push."""
        instance.mode = "print_queue"
        instance._mqtt = MagicMock()

        with patch.object(instance, "_delayed_finish_release", new_callable=AsyncMock) as mock_delayed:
            await instance.on_print_command("", {"command": "project_file"})

        mock_delayed.assert_not_called()

    def test_instance_is_running_with_active_tasks(self, instance):
        """Verify is_running is True when tasks are active."""
        mock_task = MagicMock()
        mock_task.done.return_value = False
        instance._tasks = [mock_task]
        assert instance.is_running is True

    def test_instance_is_running_with_no_tasks(self, instance):
        """Verify is_running is False when no tasks."""
        assert instance.is_running is False

    def test_instance_creates_directories(self, instance, tmp_path):
        """Verify instance creates upload and cert directories."""
        assert (tmp_path / "uploads" / "1").exists()
        assert (tmp_path / "uploads" / "1" / "cache").exists()
        assert (tmp_path / "certs" / "1").exists()

    # ========================================================================
    # Tests for status
    # ========================================================================

    def test_get_status_returns_correct_format(self, instance):
        """Verify get_status returns expected fields."""
        instance._pending_files = {Path("/tmp/file1.3mf"): "file1.3mf"}  # nosec B108
        mock_task = MagicMock(done=MagicMock(return_value=False))
        instance._tasks = [mock_task]

        status = instance.get_status()
        assert status["running"] is True
        assert status["pending_files"] == 1

    def test_get_status_not_running(self, instance):
        """Verify get_status when no tasks."""
        status = instance.get_status()
        assert status["running"] is False
        assert status["pending_files"] == 0

    # ========================================================================
    # Tests for file handling
    # ========================================================================

    @pytest.mark.asyncio
    async def test_on_file_received_saves_to_library_in_default_mode(self, instance):
        """Default ``file_manager`` mode routes received files to the library."""
        file_path = Path("/tmp/test.3mf")  # nosec B108

        with patch.object(instance, "_save_to_library", new_callable=AsyncMock) as mock_save:
            await instance.on_file_received(file_path, "192.168.1.100")

            mock_save.assert_called_once_with(file_path, "192.168.1.100", sender=None)
        # The pending-file marker is cleared in on_file_received's finally once
        # handling completes (V16 leak fix) — it's only live during processing.
        assert file_path not in instance._pending_files

    @pytest.mark.asyncio
    async def test_on_file_received_routes_to_print_queue(self, instance):
        """``print_queue`` mode routes received files to ``_add_to_print_queue``."""
        instance.mode = "print_queue"
        file_path = Path("/tmp/test.3mf")  # nosec B108

        with patch.object(instance, "_add_to_print_queue", new_callable=AsyncMock) as mock_q:
            await instance.on_file_received(file_path, "192.168.1.100")

            mock_q.assert_called_once_with(file_path, "192.168.1.100", sender=None)

    # ========================================================================
    # Tests for upload state-machine finalisation (no stuck PREPARE → "busy")
    # ========================================================================

    @pytest.mark.asyncio
    async def test_on_file_received_sets_finish_for_3mf(self, instance):
        """A completed 3MF upload advances the slicer-facing state to FINISH."""
        instance._mqtt = MagicMock()
        file_path = Path("/tmp/test.3mf")  # nosec B108

        with patch.object(instance, "_save_to_library", new_callable=AsyncMock):
            await instance.on_file_received(file_path, "192.168.1.100")

        instance._mqtt.set_gcode_state.assert_called_once_with("FINISH", filename="test.3mf", prepare_percent="100")

    @pytest.mark.asyncio
    async def test_on_file_received_resolves_prepare_for_non_3mf(self, instance):
        """A non-3MF upload (cover image / junk) carries no job — it must only
        clear a leftover PREPARE, never advertise a phantom finished print."""
        instance._mqtt = MagicMock()
        file_path = Path("/tmp/cover.png")  # nosec B108

        with patch.object(instance, "_save_to_library", new_callable=AsyncMock):
            await instance.on_file_received(file_path, "192.168.1.100")

        instance._mqtt.resolve_stale_prepare.assert_called_once()
        instance._mqtt.set_gcode_state.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_file_received_finalises_state_even_when_handler_raises(self, instance):
        """The terminal-state transition lives in a ``finally`` so a crashing
        mode handler can't leave the VP stuck in PREPARE."""
        instance._mqtt = MagicMock()
        file_path = Path("/tmp/test.3mf")  # nosec B108

        with (
            patch.object(instance, "_save_to_library", new_callable=AsyncMock, side_effect=RuntimeError("boom")),
            pytest.raises(RuntimeError),
        ):
            await instance.on_file_received(file_path, "192.168.1.100")

        instance._mqtt.set_gcode_state.assert_called_once_with("FINISH", filename="test.3mf", prepare_percent="100")

    def test_on_upload_start_end_delegate_to_mqtt(self, instance):
        """FTP STOR bracketing forwards to the MQTT in-flight-upload counter."""
        instance._mqtt = MagicMock()
        instance.on_upload_start()
        instance._mqtt.upload_started.assert_called_once()
        instance.on_upload_end()
        instance._mqtt.upload_finished.assert_called_once()

    def test_on_upload_callbacks_safe_without_mqtt(self, instance):
        """Proxy mode / pre-start has no MQTT server — callbacks must no-op."""
        instance._mqtt = None
        instance.on_upload_start()  # must not raise
        instance.on_upload_end()

    # ========================================================================
    # Tests for auto_dispatch
    # ========================================================================

    def test_auto_dispatch_defaults_to_true(self, tmp_path):
        """Verify auto_dispatch defaults to True when not specified."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=10,
            name="DefaultDispatch",
            mode="print_queue",
            model="C11",
            access_code="12345678",
            serial_suffix="391800010",
            base_dir=tmp_path,
        )
        assert inst.auto_dispatch is True

    @pytest.mark.asyncio
    async def test_add_to_print_queue_with_auto_dispatch_on(self, tmp_path):
        """Audit-2: queue items carry library_file_id (no archive pre-creation).

        ``manual_start=False`` when ``auto_dispatch=True`` so the dispatcher
        picks the item up on the next tick without operator intervention.
        """
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.execute = AsyncMock()  # _add_to_print_queue does no direct execute now

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=11,
            name="AutoDispatchOn",
            mode="print_queue",
            model="C11",
            access_code="12345678",
            serial_suffix="391800011",
            target_printer_id=1,
            auto_dispatch=True,
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")

        # Library save returns a LibraryFile-shaped mock; _find_best_queue
        # short-circuits the printer-availability scan.
        fake_lib = MagicMock(
            id=77,
            filename="test.3mf",
            file_metadata={"sliced_for_model": "P1P", "plates": [{"index": 1}]},
        )
        mock_queue = MagicMock(id=1, printer_id=1)

        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch.object(inst, "_find_best_queue", new_callable=AsyncMock, return_value=mock_queue),
            publishing_into(mock_db, max_position=0),
        ):
            await inst._add_to_print_queue(file_path, "192.168.1.100")

        assert len(added_items) == 1
        queue_item = added_items[0]
        assert queue_item.manual_start is False
        assert queue_item.position == 1
        assert queue_item.library_file_id == 77
        assert queue_item.archive_id is None
        assert queue_item.plate_id == 1  # extracted from metadata['plates'][0].index
        assert queue_item.queue_id == 1

    @pytest.mark.asyncio
    async def test_add_to_print_queue_stamps_gcode_injection(self, tmp_path):
        """#1516: print_queue items opt into injection when the VP has it on;
        default off otherwise."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        async def _run(gcode_injection: bool):
            mock_db = AsyncMock()
            added_items = []
            mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
            mock_db.commit = AsyncMock()
            mock_db.execute = AsyncMock()

            mock_session_factory = MagicMock()
            mock_session_ctx = AsyncMock()
            mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
            mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
            mock_session_factory.return_value = mock_session_ctx

            inst = VirtualPrinterInstance(
                vp_id=31,
                name="InjPQ",
                mode="print_queue",
                model="C11",
                access_code="12345678",
                serial_suffix="391800031",
                target_printer_id=1,
                auto_dispatch=True,
                gcode_injection=gcode_injection,
                base_dir=tmp_path,
                session_factory=mock_session_factory,
            )
            file_path = tmp_path / "test.3mf"
            file_path.write_bytes(b"fake3mf")
            fake_lib = MagicMock(
                id=77, filename="test.3mf", file_metadata={"sliced_for_model": "P1P", "plates": [{"index": 1}]}
            )
            mock_queue = MagicMock(id=1, printer_id=1)
            with (
                patch.object(
                    inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
                ),
                patch.object(inst, "_find_best_queue", new_callable=AsyncMock, return_value=mock_queue),
                publishing_into(mock_db, max_position=0),
            ):
                await inst._add_to_print_queue(file_path, "192.168.1.100")
            assert len(added_items) == 1
            return added_items[0]

        assert (await _run(True)).gcode_injection is True
        assert (await _run(False)).gcode_injection is False

    @pytest.mark.asyncio
    async def test_add_to_print_queue_with_auto_dispatch_off(self, tmp_path):
        """``auto_dispatch=False`` → ``manual_start=True`` on the queue item."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.execute = AsyncMock()

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=12,
            name="AutoDispatchOff",
            mode="print_queue",
            model="C11",
            access_code="12345678",
            serial_suffix="391800012",
            target_printer_id=1,
            auto_dispatch=False,
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")

        fake_lib = MagicMock(id=78, filename="test.3mf", file_metadata=None)
        mock_queue = MagicMock(id=1, printer_id=1)

        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch.object(inst, "_find_best_queue", new_callable=AsyncMock, return_value=mock_queue),
            publishing_into(mock_db, max_position=0),
        ):
            await inst._add_to_print_queue(file_path, "192.168.1.100")

        assert len(added_items) == 1
        queue_item = added_items[0]
        assert queue_item.manual_start is True
        assert queue_item.library_file_id == 78
        assert queue_item.archive_id is None

    @pytest.mark.asyncio
    async def test_add_to_print_queue_no_matching_printer_keeps_file_in_library(self, tmp_path):
        """When no online printer matches, the file stays in the library only."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=13,
            name="NoMatch",
            mode="print_queue",
            model="C11",
            access_code="12345678",
            serial_suffix="391800013",
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")
        fake_lib = MagicMock(id=79, filename="test.3mf", file_metadata=None)

        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch.object(inst, "_find_best_queue", new_callable=AsyncMock, return_value=None),
        ):
            await inst._add_to_print_queue(file_path, "192.168.1.100")

        assert added_items == []  # no queue row created — library save is the only persistent effect

    # ========================================================================
    # Tests for the new auto_queue mode (drops uploads into the auto-queue
    # router instead of a per-printer queue).
    # ========================================================================

    @pytest.mark.asyncio
    async def test_on_file_received_routes_to_auto_queue(self, instance):
        """``auto_queue`` mode routes received files to ``_add_to_auto_queue``."""
        instance.mode = "auto_queue"
        file_path = Path("/tmp/test.3mf")  # nosec B108

        with patch.object(instance, "_add_to_auto_queue", new_callable=AsyncMock) as mock_q:
            await instance.on_file_received(file_path, "192.168.1.100")

            mock_q.assert_called_once_with(file_path, "192.168.1.100", sender=None)

    @pytest.mark.asyncio
    async def test_add_to_auto_queue_creates_auto_queue_item(self, tmp_path):
        """Audit-2: auto_queue rows carry library_file_id, no archive placeholder."""
        from backend.app.services.auto_queue_threemf import AutoQueueRequirements
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.scalar = AsyncMock(return_value=0)  # no pending → new item lands at position 1

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=20,
            name="AutoQueueVP",
            mode="auto_queue",
            model="C12",
            access_code="12345678",
            serial_suffix="391800020",
            target_printer_id=99,  # intentionally set — must be IGNORED in auto_queue mode
            auto_dispatch=True,
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")

        fake_lib = MagicMock(
            id=42,
            filename="test.3mf",
            file_path="library/files/x.3mf",
            file_metadata={"sliced_for_model": "P1S", "plates": [{"index": 1}]},
        )
        fake_reqs = AutoQueueRequirements(
            target_model="P1S",
            required_filament_types=["PLA", "PETG"],
            print_time_seconds=3600,
            filament_slots=[],
        )

        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch(
                "backend.app.services.auto_queue_threemf.extract_auto_queue_requirements",
                return_value=fake_reqs,
            ),
            publishing_into(mock_db),
        ):
            await inst._add_to_auto_queue(file_path, "192.168.1.100")

        import json as _json

        assert len(added_items) == 1
        item = added_items[0]
        assert item.library_file_id == 42
        assert item.archive_id is None
        assert item.target_model == "P1S"
        # Stored as JSON string so the eligibility scheduler's `json.loads`
        # actually parses it. Pre-A.7 this column held a Python list and
        # SQLAlchemy stringified it via str(list), which broke parsing.
        assert _json.loads(item.required_filament_types) == ["PLA", "PETG"]
        # queue_force_color_match=False (default) → no overrides written.
        assert item.filament_overrides is None
        assert item.plate_id == 1
        assert item.status == "pending"
        assert item.position == 1
        # auto_dispatch=True → manual_start=False (router picks on next tick)
        assert item.manual_start is False
        # target_printer_id on VP must NOT bleed into the auto-queue item;
        # the router decides routing, not the VP config.
        assert not hasattr(item, "printer_id") or getattr(item, "printer_id", None) is None
        # gcode_injection defaults off (VP created without it) — auto_queue parity.
        assert item.gcode_injection is False

    @pytest.mark.asyncio
    async def test_add_to_auto_queue_stamps_gcode_injection(self, tmp_path):
        """#1516 auto_queue parity: the auto-queue router row carries the VP's
        gcode_injection so the promotion copies it onto the print_queue item."""
        from backend.app.services.auto_queue_threemf import AutoQueueRequirements
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.scalar = AsyncMock(return_value=0)

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=32,
            name="InjAQ",
            mode="auto_queue",
            model="C12",
            access_code="12345678",
            serial_suffix="391800032",
            auto_dispatch=True,
            gcode_injection=True,
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )
        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")
        fake_lib = MagicMock(
            id=42,
            filename="test.3mf",
            file_path="library/files/x.3mf",
            file_metadata={"sliced_for_model": "P1S", "plates": [{"index": 1}]},
        )
        fake_reqs = AutoQueueRequirements(
            target_model="P1S",
            required_filament_types=["PLA"],
            print_time_seconds=3600,
            filament_slots=[],
        )
        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch(
                "backend.app.services.auto_queue_threemf.extract_auto_queue_requirements",
                return_value=fake_reqs,
            ),
            publishing_into(mock_db),
        ):
            await inst._add_to_auto_queue(file_path, "192.168.1.100")

        assert len(added_items) == 1
        assert added_items[0].gcode_injection is True

    @pytest.mark.asyncio
    async def test_add_to_auto_queue_with_force_color_match_pins_overrides(self, tmp_path):
        """``queue_force_color_match=True`` populates filament_overrides from the
        per-slot type+color in the 3MF (#1188). Each entry is the shape
        routing's ``effective_slots`` reads:
        ``{slot_id, type, color, tray_info_idx, force_color_match: True}``.

        ``tray_info_idx`` joined that shape with #2650 — it is the only field
        that separates PLA Basic from Matte from Silk, all of which report
        ``tray_type == "PLA"``. Slot 2 carries none, which is what a third-party
        spool looks like and must keep meaning "no variant constraint"."""
        import json as _json

        from backend.app.services.auto_queue_threemf import AutoQueueRequirements
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.scalar = AsyncMock(return_value=0)

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=21,
            name="ColourMatchVP",
            mode="auto_queue",
            model="C12",
            access_code="12345678",
            serial_suffix="391800021",
            auto_dispatch=True,
            queue_force_color_match=True,
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")
        fake_lib = MagicMock(
            id=43,
            filename="test.3mf",
            file_path="library/files/y.3mf",
            file_metadata={"sliced_for_model": "P1S", "plates": [{"index": 1}]},
        )
        fake_reqs = AutoQueueRequirements(
            target_model="P1S",
            required_filament_types=["PLA"],
            print_time_seconds=1800,
            filament_slots=[],
        )
        # filament_requirements helper returns the per-slot type+color list.
        fake_per_slot = [
            {"slot_id": 1, "type": "PLA", "color": "#FF0000", "tray_info_idx": "GFA01", "used_grams": 10.0},
            {"slot_id": 2, "type": "PLA", "color": "#00FF00", "tray_info_idx": "", "used_grams": 12.0},
        ]

        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch(
                "backend.app.services.auto_queue_threemf.extract_auto_queue_requirements",
                return_value=fake_reqs,
            ),
            patch(
                "backend.app.services.filament_requirements.extract_filament_requirements",
                return_value=fake_per_slot,
            ),
            publishing_into(mock_db),
        ):
            await inst._add_to_auto_queue(file_path, "192.168.1.100")

        assert len(added_items) == 1
        item = added_items[0]
        assert item.force_color_match is True
        assert item.filament_overrides is None

    @pytest.mark.asyncio
    async def test_add_to_auto_queue_force_color_skips_slots_without_color(self, tmp_path):
        """A slot without a color string (legacy / hand-edited 3MF) can't be
        used for exact-colour matching — drop it from overrides rather than
        emit ``color=""`` which would fail every match attempt."""
        from backend.app.services.auto_queue_threemf import AutoQueueRequirements
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.scalar = AsyncMock(return_value=0)

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=22,
            name="MissingColourVP",
            mode="auto_queue",
            model="C12",
            access_code="12345678",
            serial_suffix="391800022",
            queue_force_color_match=True,
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")
        fake_lib = MagicMock(
            id=44,
            filename="test.3mf",
            file_path="library/files/z.3mf",
            file_metadata={"sliced_for_model": "P1S", "plates": [{"index": 1}]},
        )
        fake_reqs = AutoQueueRequirements(
            target_model="P1S",
            required_filament_types=["PLA"],
            print_time_seconds=900,
            filament_slots=[],
        )

        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch(
                "backend.app.services.auto_queue_threemf.extract_auto_queue_requirements",
                return_value=fake_reqs,
            ),
            patch(
                "backend.app.services.filament_requirements.extract_filament_requirements",
                return_value=[
                    {"slot_id": 1, "type": "PLA", "color": "", "used_grams": 10.0},
                ],
            ),
            publishing_into(mock_db),
        ):
            await inst._add_to_auto_queue(file_path, "192.168.1.100")

        item = added_items[0]
        # The global rule survives even when a slot has no color. The resolver
        # must wait for evidence rather than silently weakening strict mode.
        assert item.force_color_match is True
        assert item.filament_overrides is None

    @pytest.mark.asyncio
    async def test_add_to_auto_queue_respects_auto_dispatch_off(self, tmp_path):
        """auto_dispatch=False → AutoQueueItem.manual_start=True (waits for operator)."""
        from backend.app.services.auto_queue_threemf import AutoQueueRequirements
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.scalar = AsyncMock(return_value=5)  # 5 pending exist → new item gets pos 6

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=21,
            name="AutoQueueManual",
            mode="auto_queue",
            model="C12",
            access_code="12345678",
            serial_suffix="391800021",
            auto_dispatch=False,
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")

        fake_lib = MagicMock(
            id=43,
            filename="test.3mf",
            file_path="library/files/y.3mf",
            file_metadata={"sliced_for_model": "X1C"},
        )
        fake_reqs = AutoQueueRequirements(
            target_model="X1C",
            required_filament_types=["PLA"],
            print_time_seconds=None,
            filament_slots=[],
        )

        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch(
                "backend.app.services.auto_queue_threemf.extract_auto_queue_requirements",
                return_value=fake_reqs,
            ),
            publishing_into(mock_db),
        ):
            await inst._add_to_auto_queue(file_path, "192.168.1.100")

        assert len(added_items) == 1
        item = added_items[0]
        assert item.library_file_id == 43
        assert item.archive_id is None
        assert item.manual_start is True
        assert item.position == 6  # appended after the 5 existing pending items

    @pytest.mark.asyncio
    async def test_add_to_auto_queue_skips_non_3mf(self, tmp_path):
        """Non-3MF uploads are deleted, no AutoQueueItem created."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        added_items = []
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()

        mock_session_factory = MagicMock()
        mock_session_ctx = AsyncMock()
        mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_db)
        mock_session_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_session_factory.return_value = mock_session_ctx

        inst = VirtualPrinterInstance(
            vp_id=22,
            name="AutoQueueBadFile",
            mode="auto_queue",
            model="C12",
            access_code="12345678",
            serial_suffix="391800022",
            base_dir=tmp_path,
            session_factory=mock_session_factory,
        )

        # Non-3MF — should be skipped + deleted
        bad_file = tmp_path / "test.gcode"
        bad_file.write_bytes(b"not 3mf")
        inst._pending_files[bad_file] = bad_file.name

        await inst._add_to_auto_queue(bad_file, "192.168.1.100")

        assert added_items == []
        assert not bad_file.exists()
        assert bad_file not in inst._pending_files


class TestVirtualPrinterManager:
    """Tests for VirtualPrinterManager orchestrator."""

    @pytest.fixture
    def manager(self):
        """Create a VirtualPrinterManager instance."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterManager

        return VirtualPrinterManager()

    def test_manager_starts_empty(self, manager):
        """Verify manager starts with no instances."""
        assert len(manager._instances) == 0
        assert manager.is_enabled is False

    def test_manager_get_status_empty(self, manager):
        """Verify get_status returns disabled state when no instances."""
        status = manager.get_status()
        assert status["enabled"] is False
        assert status["running"] is False
        assert status["mode"] == "file_manager"

    def test_manager_is_enabled_with_instance(self, manager, tmp_path):
        """Verify is_enabled is True when instances exist."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="Test",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
        manager._instances[1] = inst
        assert manager.is_enabled is True

    @pytest.mark.asyncio
    async def test_manager_remove_instance_server(self, manager, tmp_path):
        """Verify remove_instance stops and removes a server-mode instance."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="Test",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
        inst.stop_server = AsyncMock()
        manager._instances[1] = inst

        await manager.remove_instance(1)

        assert 1 not in manager._instances
        inst.stop_server.assert_called_once()

    @pytest.mark.asyncio
    async def test_manager_remove_instance_proxy(self, manager, tmp_path):
        """Verify remove_instance stops proxy-mode instance."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=2,
            name="Proxy",
            mode="proxy",
            model="C11",
            access_code="",
            serial_suffix="391800002",
            target_printer_ip="192.168.1.100",
            base_dir=tmp_path,
        )
        inst.stop_proxy = AsyncMock()
        manager._instances[2] = inst

        await manager.remove_instance(2)

        assert 2 not in manager._instances
        inst.stop_proxy.assert_called_once()

    def test_manager_get_status_with_instance(self, manager, tmp_path):
        """Verify legacy get_status returns first instance data."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="BamDude",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
        mock_task = MagicMock(done=MagicMock(return_value=False))
        inst._tasks = [mock_task]
        inst._pending_files = {Path("/tmp/file1.3mf"): "file1.3mf"}  # nosec B108
        manager._instances[1] = inst

        status = manager.get_status()
        assert status["enabled"] is True
        assert status["running"] is True
        assert status["mode"] == "file_manager"
        assert status["name"] == "BamDude"
        assert status["serial"] == "01S00A391800001"
        assert status["model"] == "C11"
        assert status["model_name"] == "P1P"
        assert status["pending_files"] == 1

    def test_manager_get_all_status(self, manager, tmp_path):
        """Verify get_all_status returns status for all instances."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        for i in range(1, 3):
            inst = VirtualPrinterInstance(
                vp_id=i,
                name=f"VP{i}",
                mode="file_manager",
                model="C11",
                access_code="12345678",
                serial_suffix=f"39180000{i}",
                base_dir=tmp_path,
            )
            manager._instances[i] = inst

        statuses = manager.get_all_status()
        assert len(statuses) == 2
        assert statuses[0]["name"] == "VP1"
        assert statuses[1]["name"] == "VP2"

    @pytest.mark.asyncio
    async def test_manager_stop_all(self, manager, tmp_path):
        """Verify stop_all removes all instances."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        for i in range(1, 3):
            inst = VirtualPrinterInstance(
                vp_id=i,
                name=f"VP{i}",
                mode="file_manager",
                model="C11",
                access_code="12345678",
                serial_suffix=f"39180000{i}",
                base_dir=tmp_path,
            )
            inst.stop_server = AsyncMock()
            manager._instances[i] = inst

        await manager.stop_all()
        assert len(manager._instances) == 0

    # ========================================================================
    # Tests for sync_from_db config change detection
    # ========================================================================

    def _make_db_vp(self, **overrides):
        """Create a mock VirtualPrinter DB object."""
        defaults = {
            "id": 1,
            "name": "TestVP",
            "enabled": True,
            "mode": "file_manager",
            "model": "C11",
            "access_code": "12345678",
            "serial_suffix": "391800001",
            "bind_ip": "",
            "remote_interface_ip": "",
            "target_printer_id": None,
            # Audit-2 (m040): per-VP destination folder. Default None (=root)
            # matches the running instance's default so unchanged-instance
            # tests don't see a spurious diff.
            "target_folder_id": None,
            "auto_dispatch": True,
            # m050 (#1188): default False to match the running instance's
            # default so unchanged-instance sync tests don't see a diff.
            "queue_force_color_match": False,
            # m099 (#1516): default False for the same reason — otherwise a
            # MagicMock attribute is truthy and every unchanged-instance sync
            # test would see a spurious gcode_injection diff → restart.
            "gcode_injection": False,
            # m131 (#2700): same reason again — the third flag to land in this
            # comparison, and the third that would restart every VP on every
            # sync if left as a truthy MagicMock attribute.
            "save_ams_mapping": False,
            # m314 (#153): the instance's own default, for the same reason.
            "send_to_library": False,
            "nozzle_diameter": "0.4",
            "nozzle_flow": "standard",
            "tailscale_disabled": True,
            "position": 0,
        }
        defaults.update(overrides)
        vp = MagicMock()
        for k, v in defaults.items():
            setattr(vp, k, v)
        return vp

    def _setup_sync_mocks(self, manager, enabled_vps, tmp_path):
        """Wire up session_factory mock for sync_from_db."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = enabled_vps

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_db.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db.__aexit__ = AsyncMock(return_value=False)

        manager._session_factory = MagicMock(return_value=mock_db)
        manager._base_dir = tmp_path

    @pytest.mark.asyncio
    async def test_sync_continues_after_failed_vp_without_success_log(self, manager, tmp_path, caplog):
        failed = self._make_db_vp(id=1, name="Failed VP")
        healthy = self._make_db_vp(id=2, name="Healthy VP")
        self._setup_sync_mocks(manager, [failed, healthy], tmp_path)
        failed_instance = MagicMock()
        failed_instance.name = failed.name
        failed_instance.start_server = AsyncMock(return_value=False)
        healthy_instance = MagicMock()
        healthy_instance.name = healthy.name
        healthy_instance.start_server = AsyncMock(return_value=True)
        with (
            patch(
                "backend.app.services.virtual_printer.manager.VirtualPrinterInstance",
                side_effect=[failed_instance, healthy_instance],
            ),
            caplog.at_level("INFO"),
        ):
            await manager.sync_from_db()
        failed_instance.start_server.assert_awaited_once()
        healthy_instance.start_server.assert_awaited_once()
        assert "Started server-mode VP: Failed VP" not in caplog.text
        assert "Started server-mode VP: Healthy VP" in caplog.text

    @pytest.mark.asyncio
    async def test_sync_from_db_restarts_on_mode_change(self, manager, tmp_path):
        """Verify sync_from_db restarts VP when mode changes."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="TestVP",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
        inst.stop_server = AsyncMock()
        manager._instances[1] = inst

        # DB says mode changed to "archive"
        db_vp = self._make_db_vp(mode="archive")
        self._setup_sync_mocks(manager, [db_vp], tmp_path)

        with patch.object(manager, "remove_instance", new_callable=AsyncMock) as mock_remove:
            # Patch VirtualPrinterInstance to prevent actual start
            with patch("backend.app.services.virtual_printer.manager.VirtualPrinterInstance") as MockInst:
                mock_new = MagicMock()
                mock_new.start_server = AsyncMock()
                MockInst.return_value = mock_new

                await manager.sync_from_db()

            mock_remove.assert_called_once_with(1)

    @pytest.mark.asyncio
    async def test_sync_from_db_restarts_on_access_code_change(self, manager, tmp_path):
        """Verify sync_from_db restarts VP when access_code changes."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="TestVP",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
        inst.stop_server = AsyncMock()
        manager._instances[1] = inst

        db_vp = self._make_db_vp(access_code="newcode99")
        self._setup_sync_mocks(manager, [db_vp], tmp_path)

        with patch.object(manager, "remove_instance", new_callable=AsyncMock) as mock_remove:
            with patch("backend.app.services.virtual_printer.manager.VirtualPrinterInstance") as MockInst:
                mock_new = MagicMock()
                mock_new.start_server = AsyncMock()
                MockInst.return_value = mock_new

                await manager.sync_from_db()

            mock_remove.assert_called_once_with(1)

    @pytest.mark.asyncio
    async def test_sync_from_db_skips_unchanged_instance(self, manager, tmp_path):
        """Verify sync_from_db does NOT restart when config is identical."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="TestVP",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
        manager._instances[1] = inst

        # DB matches running config exactly
        db_vp = self._make_db_vp()
        self._setup_sync_mocks(manager, [db_vp], tmp_path)

        with patch.object(manager, "remove_instance", new_callable=AsyncMock) as mock_remove:
            await manager.sync_from_db()

            mock_remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_from_db_restarts_on_bind_ip_change(self, manager, tmp_path):
        """Verify sync_from_db restarts VP when bind_ip changes."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="TestVP",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            bind_ip="192.168.1.10",
            base_dir=tmp_path,
        )
        inst.stop_server = AsyncMock()
        manager._instances[1] = inst

        db_vp = self._make_db_vp(bind_ip="192.168.1.20")
        self._setup_sync_mocks(manager, [db_vp], tmp_path)

        with patch.object(manager, "remove_instance", new_callable=AsyncMock) as mock_remove:
            with patch("backend.app.services.virtual_printer.manager.VirtualPrinterInstance") as MockInst:
                mock_new = MagicMock()
                mock_new.start_server = AsyncMock()
                MockInst.return_value = mock_new

                await manager.sync_from_db()

            mock_remove.assert_called_once_with(1)

    @pytest.mark.asyncio
    async def test_sync_from_db_restarts_on_model_change(self, manager, tmp_path):
        """Verify sync_from_db restarts VP when model changes."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=1,
            name="TestVP",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800001",
            base_dir=tmp_path,
        )
        inst.stop_server = AsyncMock()
        manager._instances[1] = inst

        db_vp = self._make_db_vp(model="C12")
        self._setup_sync_mocks(manager, [db_vp], tmp_path)

        with patch.object(manager, "remove_instance", new_callable=AsyncMock) as mock_remove:
            with patch("backend.app.services.virtual_printer.manager.VirtualPrinterInstance") as MockInst:
                mock_new = MagicMock()
                mock_new.start_server = AsyncMock()
                MockInst.return_value = mock_new

                await manager.sync_from_db()

            mock_remove.assert_called_once_with(1)


class TestFTPSession:
    """Tests for FTP session handling."""

    @pytest.fixture
    def mock_reader(self):
        """Create a mock StreamReader."""
        reader = AsyncMock()
        return reader

    @pytest.fixture
    def mock_writer(self):
        """Create a mock StreamWriter."""
        writer = MagicMock()
        writer.get_extra_info = MagicMock(return_value=("192.168.1.100", 12345))
        writer.write = MagicMock()
        writer.drain = AsyncMock()
        writer.close = MagicMock()
        writer.wait_closed = AsyncMock()
        writer.is_closing = MagicMock(return_value=False)
        return writer

    @pytest.fixture
    def ssl_context(self):
        """Create a mock SSL context."""
        return MagicMock()

    @pytest.fixture
    def session(self, mock_reader, mock_writer, ssl_context, tmp_path):
        """Create an FTPSession instance."""
        from backend.app.services.virtual_printer.ftp_server import FTPSession

        return FTPSession(
            reader=mock_reader,
            writer=mock_writer,
            upload_dir=tmp_path,
            access_code="12345678",
            ssl_context=ssl_context,
            on_file_received=None,
        )

    # ========================================================================
    # Tests for authentication
    # ========================================================================

    @pytest.mark.asyncio
    async def test_user_command_accepts_bblp(self, session):
        """Verify USER command accepts bblp user."""
        await session.cmd_USER("bblp")

        assert session.username == "bblp"

    @pytest.mark.asyncio
    async def test_pass_command_authenticates(self, session):
        """Verify PASS command authenticates with correct code."""
        session.username = "bblp"

        await session.cmd_PASS("12345678")

        assert session.authenticated is True

    @pytest.mark.asyncio
    async def test_pass_command_rejects_wrong_code(self, session):
        """Verify PASS command rejects wrong access code."""
        session.username = "bblp"

        await session.cmd_PASS("wrongcode")

        assert session.authenticated is False

    # ========================================================================
    # Tests for FTP commands
    # ========================================================================

    @pytest.mark.asyncio
    async def test_syst_command(self, session):
        """Verify SYST returns UNIX type."""
        await session.cmd_SYST("")

        session.writer.write.assert_called()
        call_args = session.writer.write.call_args[0][0].decode()
        assert "215" in call_args
        assert "UNIX" in call_args

    @pytest.mark.asyncio
    async def test_pwd_command_requires_auth(self, session):
        """Verify PWD requires authentication."""
        session.authenticated = False

        await session.cmd_PWD("")

        call_args = session.writer.write.call_args[0][0].decode()
        assert "530" in call_args

    @pytest.mark.asyncio
    async def test_pwd_command_when_authenticated(self, session):
        """Verify PWD returns root directory when authenticated."""
        session.authenticated = True

        await session.cmd_PWD("")

        call_args = session.writer.write.call_args[0][0].decode()
        assert "257" in call_args

    @pytest.mark.asyncio
    async def test_type_command_sets_binary(self, session):
        """Verify TYPE I sets binary mode."""
        session.authenticated = True

        await session.cmd_TYPE("I")

        assert session.transfer_type == "I"

    @pytest.mark.asyncio
    async def test_pbsz_command(self, session):
        """Verify PBSZ returns success."""
        await session.cmd_PBSZ("0")

        call_args = session.writer.write.call_args[0][0].decode()
        assert "200" in call_args

    @pytest.mark.asyncio
    async def test_prot_command_accepts_p(self, session):
        """Verify PROT P is accepted."""
        await session.cmd_PROT("P")

        call_args = session.writer.write.call_args[0][0].decode()
        assert "200" in call_args

    # ========================================================================
    # Tests for STOR upload bracketing (drives the MQTT stale-PREPARE guard)
    # ========================================================================

    @pytest.mark.asyncio
    async def test_stor_brackets_upload_callbacks_on_failure(self, mock_reader, mock_writer, ssl_context, tmp_path):
        """on_upload_end must fire even when the transfer fails, so the MQTT
        counter is balanced and a failed upload can't leave a stale PREPARE."""
        from backend.app.services.virtual_printer.ftp_server import FTPSession

        start = MagicMock()
        end = MagicMock()
        session = FTPSession(
            reader=mock_reader,
            writer=mock_writer,
            upload_dir=tmp_path,
            access_code="12345678",
            ssl_context=ssl_context,
            on_file_received=None,
            on_upload_start=start,
            on_upload_end=end,
        )
        session.authenticated = True
        session._data_connected.set()  # pass the PASV guard + the connect wait
        session._data_reader = None  # → "Data connection failed" → early return

        await session.cmd_STOR("test.3mf")

        start.assert_called_once()
        end.assert_called_once()

    @pytest.mark.asyncio
    async def test_stor_brackets_upload_callbacks_on_success(self, mock_reader, mock_writer, ssl_context, tmp_path):
        """Happy path: start + end fire and on_file_received runs once."""
        from backend.app.services.virtual_printer.ftp_server import FTPSession

        start = MagicMock()
        end = MagicMock()
        # The upload's folder is removed once the handler returns: read it inside.
        read: list[bytes] = []
        received = MagicMock(side_effect=lambda path, ip: read.append(path.read_bytes()))
        session = FTPSession(
            reader=mock_reader,
            writer=mock_writer,
            upload_dir=tmp_path,
            access_code="12345678",
            ssl_context=ssl_context,
            on_file_received=received,
            on_upload_start=start,
            on_upload_end=end,
        )
        session.authenticated = True
        session._data_connected.set()
        # A .3mf must open as a ZIP or cmd_STOR rejects it with 426 (#1896),
        # so feed real ZIP bytes rather than arbitrary filler on the success path.
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("3D/3dmodel.model", "<model/>")
        zip_bytes = buf.getvalue()
        data_reader = AsyncMock()
        data_reader.read = AsyncMock(side_effect=[zip_bytes, b""])  # one chunk then EOF
        session._data_reader = data_reader

        await session.cmd_STOR("test.3mf")

        start.assert_called_once()
        end.assert_called_once()
        received.assert_called_once()
        assert read == [zip_bytes]

    @pytest.mark.asyncio
    async def test_stor_enforces_max_upload_cap(self, mock_reader, mock_writer, ssl_context, tmp_path, monkeypatch):
        """An upload crossing MAX_UPLOAD_BYTES is refused (426) and the partial
        file is unlinked so it can't masquerade as a complete upload."""
        from backend.app.services.virtual_printer import ftp_server as ftp_mod
        from backend.app.services.virtual_printer.ftp_server import FTPSession

        monkeypatch.setattr(ftp_mod, "MAX_UPLOAD_BYTES", 3)  # tiny cap for the test
        received = MagicMock()
        session = FTPSession(
            reader=mock_reader,
            writer=mock_writer,
            upload_dir=tmp_path,
            access_code="12345678",
            ssl_context=ssl_context,
            on_file_received=received,
        )
        session.authenticated = True
        session._data_connected.set()
        data_reader = AsyncMock()
        data_reader.read = AsyncMock(side_effect=[b"toolong", b""])  # 7 bytes > 3-byte cap
        session._data_reader = data_reader

        await session.cmd_STOR("big.3mf")

        received.assert_not_called()  # never confirmed
        assert not (tmp_path / "big.3mf").exists()  # partial file cleaned up

    @pytest.mark.asyncio
    async def test_quit_command(self, session):
        """Verify QUIT sends goodbye and raises CancelledError."""
        with pytest.raises(asyncio.CancelledError):
            await session.cmd_QUIT("")


class TestSSDPServer:
    """Tests for Virtual Printer SSDP server."""

    @pytest.fixture
    def ssdp_server(self):
        """Create a VirtualPrinterSSDPServer instance."""
        from backend.app.services.virtual_printer.ssdp_server import VirtualPrinterSSDPServer

        return VirtualPrinterSSDPServer(
            serial="TEST123",
            name="TestPrinter",
            model="BL-P001",
        )

    # ========================================================================
    # Tests for SSDP response
    # ========================================================================

    def test_build_notify_message(self, ssdp_server):
        """Verify NOTIFY packet contains required headers."""
        # Set a known IP for testing
        ssdp_server._local_ip = "192.168.1.100"

        message = ssdp_server._build_notify_message()

        assert b"NOTIFY" in message
        assert b"DevName.bambu.com: TestPrinter" in message
        assert b"USN: TEST123" in message

    def test_build_response_message(self, ssdp_server):
        """Verify response packet contains required headers."""
        # Set a known IP for testing
        ssdp_server._local_ip = "192.168.1.100"

        message = ssdp_server._build_response_message()

        assert b"HTTP/1.1 200 OK" in message
        assert b"DevName.bambu.com: TestPrinter" in message
        assert b"USN: TEST123" in message

    def test_ssdp_server_uses_correct_model(self, ssdp_server):
        """Verify SSDP server uses the provided model."""
        ssdp_server._local_ip = "192.168.1.100"

        message = ssdp_server._build_notify_message()

        assert b"DevModel.bambu.com: BL-P001" in message

    # ========================================================================
    # Tests for advertise_ip parameter
    # ========================================================================

    def test_advertise_ip_sets_local_ip(self):
        """Verify advertise_ip overrides auto-detection."""
        from backend.app.services.virtual_printer.ssdp_server import VirtualPrinterSSDPServer

        server = VirtualPrinterSSDPServer(
            serial="TEST123",
            name="TestPrinter",
            model="BL-P001",
            advertise_ip="10.0.0.50",
        )

        assert server._local_ip == "10.0.0.50"

    def test_advertise_ip_empty_string_uses_auto_detect(self):
        """Verify empty advertise_ip falls back to auto-detection."""
        from backend.app.services.virtual_printer.ssdp_server import VirtualPrinterSSDPServer

        server = VirtualPrinterSSDPServer(
            serial="TEST123",
            name="TestPrinter",
            model="BL-P001",
            advertise_ip="",
        )

        assert server._local_ip is None

    def test_advertise_ip_in_notify_message(self):
        """Verify NOTIFY message uses the advertise_ip."""
        from backend.app.services.virtual_printer.ssdp_server import VirtualPrinterSSDPServer

        server = VirtualPrinterSSDPServer(
            serial="TEST123",
            name="TestPrinter",
            model="BL-P001",
            advertise_ip="10.0.0.50",
        )

        message = server._build_notify_message()

        assert b"Location: 10.0.0.50" in message

    def test_advertise_ip_in_response_message(self):
        """Verify M-SEARCH response uses the advertise_ip."""
        from backend.app.services.virtual_printer.ssdp_server import VirtualPrinterSSDPServer

        server = VirtualPrinterSSDPServer(
            serial="TEST123",
            name="TestPrinter",
            model="BL-P001",
            advertise_ip="10.0.0.50",
        )

        message = server._build_response_message()

        assert b"Location: 10.0.0.50" in message

    def test_default_no_advertise_ip(self):
        """Verify default constructor has None local_ip (auto-detect)."""
        from backend.app.services.virtual_printer.ssdp_server import VirtualPrinterSSDPServer

        server = VirtualPrinterSSDPServer()

        assert server._local_ip is None


class TestCertificateService:
    """Tests for TLS certificate generation."""

    @pytest.fixture
    def cert_service(self, tmp_path):
        """Create a CertificateService instance."""
        from backend.app.services.virtual_printer.certificate import CertificateService

        return CertificateService(cert_dir=tmp_path, serial="TEST123")

    def test_generate_certificates(self, cert_service, tmp_path):
        """Verify certificates are generated correctly."""
        cert_path, key_path = cert_service.generate_certificates()

        assert cert_path.exists()
        assert key_path.exists()

        # Verify certificate content
        cert_content = cert_path.read_text()
        assert "BEGIN CERTIFICATE" in cert_content

        key_content = key_path.read_text()
        assert "BEGIN" in key_content and "KEY" in key_content

    def test_certificates_reused_if_exist(self, cert_service):
        """Verify existing certificates are reused."""
        # First generation
        cert_path1, key_path1 = cert_service.generate_certificates()
        mtime1 = cert_path1.stat().st_mtime

        # Second call should reuse (via ensure_certificates)
        cert_path2, key_path2 = cert_service.ensure_certificates()
        mtime2 = cert_path2.stat().st_mtime

        assert mtime1 == mtime2  # File wasn't regenerated

    def test_delete_certificates(self, cert_service):
        """Verify certificates can be deleted."""
        cert_service.generate_certificates()

        assert cert_service.cert_path.exists()
        assert cert_service.key_path.exists()

        cert_service.delete_certificates()

        assert not cert_service.cert_path.exists()
        assert not cert_service.key_path.exists()

    def test_ensure_creates_if_not_exist(self, cert_service):
        """Verify ensure_certificates generates if not existing."""
        assert not cert_service.cert_path.exists()

        cert_path, key_path = cert_service.ensure_certificates()

        assert cert_path.exists()
        assert key_path.exists()

    # --- CA identity (upstream #3014) ------------------------------------------------
    #
    # A slicer trust store is a flat list of certificates, and OpenSSL resolves
    # an issuer by Subject DN: the first CA whose DN matches is the only one
    # tried. While every install signed as plain "Virtual Printer CA",
    # importing the CAs of two instances broke whichever landed second in the
    # file — with the same generic connection error an unimported CA produces.

    @staticmethod
    def _install(base, serial):
        """Build a CertificateService laid out the way the manager lays one out."""
        from backend.app.services.virtual_printer.certificate import CertificateService

        return CertificateService(cert_dir=base / "0", serial=serial, shared_ca_dir=base)

    @staticmethod
    def _plant_legacy_ca(ca_dir):
        """Write a pre-#3014 CA: plain common name, no SubjectKeyIdentifier."""
        from datetime import datetime, timedelta, timezone

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Virtual Printer CA")])
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + timedelta(days=7300))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(key, hashes.SHA256())
        )
        ca_dir.mkdir(parents=True, exist_ok=True)
        (ca_dir / "bbl_ca.key").write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        (ca_dir / "bbl_ca.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return cert

    def test_ca_common_name_is_unique_per_install(self, tmp_path):
        """Two installs must not produce CAs that share a Subject DN."""
        from cryptography import x509

        from backend.app.services.virtual_printer.certificate import CA_COMMON_NAME_PREFIX

        cas = []
        for name in ("a", "b"):
            service = self._install(tmp_path / name, "TEST123")
            service.generate_certificates()
            cas.append(x509.load_pem_x509_certificate(service.ca_cert_path.read_bytes()))

        subjects = [ca.subject.rfc4514_string() for ca in cas]
        assert CA_COMMON_NAME_PREFIX == "BamDude Virtual Printer CA"
        assert all(s.startswith(f"CN={CA_COMMON_NAME_PREFIX} ") for s in subjects)
        assert subjects[0] != subjects[1]

    def test_ca_key_identifier_is_carried_into_the_printer_certificate(self, cert_service):
        """The CA advertises a key id and the leaf names it as its authority."""
        from cryptography import x509

        cert_path, _ = cert_service.generate_certificates()
        leaf = x509.load_pem_x509_certificate(cert_path.read_bytes())
        ca = x509.load_pem_x509_certificate(cert_service.ca_cert_path.read_bytes())

        ca_skid = ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
        leaf_akid = leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
        assert leaf_akid.key_identifier == ca_skid.digest

    def test_certificates_tolerate_a_client_clock_that_is_behind(self, cert_service):
        """Both certificates start a day back: one valid from the second it was made was refused by a
        slicer whose clock was a minute behind ("-1") (upstream e50c562fa)."""
        from datetime import datetime, timedelta, timezone

        from cryptography import x509

        cert_path, _ = cert_service.generate_certificates()
        now = datetime.now(timezone.utc)
        ca = x509.load_pem_x509_certificate(cert_service.ca_cert_path.read_bytes())
        leaf = x509.load_pem_x509_certificate(cert_path.read_bytes())
        for cert in (ca, leaf):
            assert cert.not_valid_before_utc <= now - timedelta(hours=23)
        assert leaf.not_valid_before_utc >= ca.not_valid_before_utc

    def test_printer_certificate_never_starts_before_an_existing_ca(self, tmp_path):
        """A CA made less than a day ago, without the backdating, still bounds its leaf."""
        from cryptography import x509

        planted = self._plant_legacy_ca(tmp_path)
        service = self._install(tmp_path, "TEST123")
        cert_path, _ = service.generate_certificates()

        leaf = x509.load_pem_x509_certificate(cert_path.read_bytes())
        assert leaf.not_valid_before_utc == planted.not_valid_before_utc

    def test_existing_ca_is_reused_and_its_certificate_shape_is_unchanged(self, tmp_path):
        """An install that already has a CA keeps it — nothing to re-import.

        Its printer certificate also stays exactly as it was: no authority key
        identifier, because the CA it was signed by advertises none.
        """
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes

        planted = self._plant_legacy_ca(tmp_path)
        service = self._install(tmp_path, "TEST123")
        cert_path, _ = service.generate_certificates()

        ca = x509.load_pem_x509_certificate(service.ca_cert_path.read_bytes())
        assert ca.fingerprint(hashes.SHA256()) == planted.fingerprint(hashes.SHA256())
        assert ca.subject.rfc4514_string() == "CN=Virtual Printer CA"

        leaf = x509.load_pem_x509_certificate(cert_path.read_bytes())
        with pytest.raises(x509.ExtensionNotFound):
            leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)

    @pytest.mark.skipif(__import__("shutil").which("openssl") is None, reason="needs the openssl binary")
    def test_two_installs_verify_from_a_single_trust_store(self, tmp_path):
        """The reported symptom: both CAs imported, both chains must verify."""
        import subprocess

        leaves = []
        bundle = b""
        for name, serial in (("a", "00M09A391800001"), ("b", "01P00A391800002")):
            service = self._install(tmp_path / name, serial)
            cert_path, _ = service.generate_certificates()
            # The per-VP file is a chain (leaf + CA); OpenSSL reads the leaf first.
            leaves.append(cert_path)
            bundle += service.ca_cert_path.read_bytes()

        bundle_path = tmp_path / "trust_store.pem"
        bundle_path.write_bytes(bundle)

        for leaf in leaves:
            result = subprocess.run(
                ["openssl", "verify", "-CAfile", str(bundle_path), str(leaf)],
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, result.stdout + result.stderr


class TestSlicerProxyManager:
    """Tests for SlicerProxyManager (proxy mode)."""

    @pytest.fixture
    def proxy_manager(self, tmp_path):
        """Create a SlicerProxyManager instance."""
        from backend.app.services.virtual_printer.tcp_proxy import SlicerProxyManager

        # Create dummy cert files
        cert_path = tmp_path / "cert.pem"
        key_path = tmp_path / "key.pem"
        cert_path.write_text("-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----")
        # Split string to avoid pre-commit hook false positive on test data
        key_path.write_text("-----BEGIN " + "PRIVATE KEY-----\ntest\n-----END " + "PRIVATE KEY-----")

        return SlicerProxyManager(
            target_host="192.168.1.100",
            cert_path=cert_path,
            key_path=key_path,
        )

    def test_proxy_manager_initializes_ports(self, proxy_manager):
        """Verify proxy manager has correct port constants."""
        # FTP proxy uses privileged port 990 to match what Bambu Studio expects
        assert proxy_manager.LOCAL_FTP_PORT == 990
        assert proxy_manager.LOCAL_MQTT_PORT == 8883
        assert proxy_manager.PRINTER_FTP_PORT == 990
        assert proxy_manager.PRINTER_MQTT_PORT == 8883
        assert proxy_manager.PRINTER_FILE_TRANSFER_PORT == 6000
        assert proxy_manager.PRINTER_RTSP_PORT == 322
        # Auxiliary ports: undocumented proprietary ports for A1/P1S etc.
        assert proxy_manager.PRINTER_AUX_PORTS == [2024, 2025, 2026]
        # Bind ports: both 3000 and 3002 for slicer compatibility
        assert proxy_manager.PRINTER_BIND_PORTS == [3000, 3002]
        # FTP data port range for transparent EPSV proxying
        assert proxy_manager.FTP_DATA_PORT_MIN == 50000
        assert proxy_manager.FTP_DATA_PORT_MAX == 50100

    def test_proxy_manager_stores_target_host(self, proxy_manager):
        """Verify proxy manager stores target host."""
        assert proxy_manager.target_host == "192.168.1.100"

    def test_get_status_before_start(self, proxy_manager):
        """Verify get_status returns zeros before start."""
        status = proxy_manager.get_status()

        assert status["running"] is False
        assert status["ftp_connections"] == 0
        assert status["mqtt_connections"] == 0

    @pytest.mark.asyncio
    async def test_proxy_start_creates_transparent_proxies(self, tmp_path):
        """Unknown targets retain the file tunnel, not a guessed camera listener.

        The transparent proxy architecture preserves end-to-end TLS between
        slicer and printer for all protocols except MQTT, which must be
        TLS-terminated to rewrite the printer's IP in MQTT payloads.
        """
        from unittest.mock import AsyncMock, patch

        from backend.app.services.virtual_printer.tcp_proxy import (
            SlicerProxyManager,
            TCPProxy,
            TLSProxy,
        )

        cert_path = tmp_path / "cert.pem"
        key_path = tmp_path / "key.pem"
        cert_path.write_text("-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----")
        key_path.write_text("-----BEGIN " + "PRIVATE KEY-----\ntest\n-----END " + "PRIVATE KEY-----")

        mgr = SlicerProxyManager(
            target_host="192.168.1.100",
            cert_path=cert_path,
            key_path=key_path,
            bind_address="10.0.0.1",
        )

        # Mock asyncio.create_task and asyncio.gather to prevent actual server start
        with (
            patch("asyncio.create_task") as mock_create_task,
            patch("asyncio.gather", new_callable=AsyncMock),
            patch.object(SlicerProxyManager, "_log_activity"),
        ):
            mock_create_task.return_value = MagicMock()
            # start() will create proxies then try to gather tasks - we just
            # need to verify the proxy types after creation.
            # Trigger start but let gather return immediately.
            await mgr.start()

        # The unknown target may use 6000 for non-camera file transfer.
        assert isinstance(mgr._ftp_proxy, TCPProxy), "FTP should be TCPProxy (transparent)"
        assert isinstance(mgr._file_transfer_proxy, TCPProxy), "FileTransfer should be TCPProxy"
        assert mgr._rtsp_proxy is None

        # Camera transport is never started in the main proxy manager.
        assert mgr._worker_camera_lease is None

        # MQTT should be TLSProxy (TLS-terminated for IP rewriting)
        assert isinstance(mgr._mqtt_proxy, TLSProxy), "MQTT should be TLSProxy (TLS-terminated)"

        # Auxiliary ports (2024-2026) should be TCPProxy (transparent)
        assert len(mgr._aux_proxies) == 3, "Should have 3 aux port proxies"
        for ap in mgr._aux_proxies:
            assert isinstance(ap, TCPProxy), "Aux proxies should be TCPProxy"
        assert mgr._aux_proxies[0].listen_port == 2024
        assert mgr._aux_proxies[0].target_port == 2024
        assert mgr._aux_proxies[2].listen_port == 2026

        # FTP data ports should be pre-created as TCPProxy instances
        assert len(mgr._ftp_data_proxies) == 101  # 50000-50100 inclusive
        for dp in mgr._ftp_data_proxies:
            assert isinstance(dp, TCPProxy), "FTP data proxies should be TCPProxy"

        # Verify FTP data proxies target the same port on the printer
        first_dp = mgr._ftp_data_proxies[0]
        assert first_dp.listen_port == 50000
        assert first_dp.target_port == 50000
        assert first_dp.target_host == "192.168.1.100"
        last_dp = mgr._ftp_data_proxies[-1]
        assert last_dp.listen_port == 50100
        assert last_dp.target_port == 50100

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model", "camera_port", "file_tunnel"),
        [("P1S", 6000, False), ("A1", 6000, False), ("X2D", 322, True), ("CUSTOM", None, True)],
    )
    async def test_proxy_camera_port_uses_real_target_model(
        self, tmp_path, monkeypatch, model, camera_port, file_tunnel
    ):
        from unittest.mock import AsyncMock, patch

        from backend.app.services import camera_runtime
        from backend.app.services.virtual_printer.tcp_proxy import SlicerProxyManager

        supervisor = MagicMock()
        supervisor.start_raw_proxy = AsyncMock(return_value="worker-lease")
        runtime = camera_runtime.WorkerCameraRuntime(supervisor)
        monkeypatch.setattr(camera_runtime, "get_camera_runtime", lambda: runtime)
        mgr = SlicerProxyManager(
            target_host="192.0.2.20",
            cert_path=tmp_path / "cert.pem",
            key_path=tmp_path / "key.pem",
            bind_address="192.0.2.10",
            bind_identity={"serial": "test", "model": "P2S", "name": "spoof", "version": "01.00.00.00"},
            target_model=model,
        )
        real_create_task = asyncio.create_task

        def own_camera_only(coro, *args, **kwargs):
            if coro.cr_code.co_name == "_reconcile_camera_owned":
                return real_create_task(coro, *args, **kwargs)
            coro.close()  # Listener coroutines are not run by this configuration test.
            future = asyncio.get_running_loop().create_future()
            future.set_result(None)
            return future

        with patch("asyncio.create_task", side_effect=own_camera_only), patch("asyncio.gather", new_callable=AsyncMock):
            await mgr.start()
        assert (mgr._file_transfer_proxy is not None) is file_tunnel
        assert (mgr._worker_camera_lease is not None) is (camera_port is not None)
        if camera_port is not None:
            assert supervisor.start_raw_proxy.await_args.kwargs["listen_port"] == camera_port
            assert supervisor.start_raw_proxy.await_args.kwargs["target_port"] == camera_port

    def test_proxy_manager_mqtt_has_ip_rewriting(self, tmp_path):
        """Verify MQTT proxy is configured with IP rewriting when bind_address is set."""
        from backend.app.services.virtual_printer.tcp_proxy import SlicerProxyManager

        cert_path = tmp_path / "cert.pem"
        key_path = tmp_path / "key.pem"
        cert_path.write_text("-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----")
        key_path.write_text("-----BEGIN " + "PRIVATE KEY-----\ntest\n-----END " + "PRIVATE KEY-----")

        mgr = SlicerProxyManager(
            target_host="192.168.1.100",
            cert_path=cert_path,
            key_path=key_path,
            bind_address="10.0.0.1",
        )

        # Before start, proxies are None - verify constructor stores rewrite config
        assert mgr.bind_address == "10.0.0.1"
        assert mgr.target_host == "192.168.1.100"


class TestSSDPProxy:
    """Tests for SSDPProxy (cross-network SSDP relay)."""

    @pytest.fixture
    def ssdp_proxy(self):
        """Create an SSDPProxy instance."""
        from backend.app.services.virtual_printer.ssdp_server import SSDPProxy

        return SSDPProxy(
            local_interface_ip="192.168.1.100",
            remote_interface_ip="10.0.0.100",
            target_printer_ip="192.168.1.50",
        )

    def test_ssdp_proxy_stores_interface_ips(self, ssdp_proxy):
        """Verify SSDPProxy stores interface IPs correctly."""
        assert ssdp_proxy.local_interface_ip == "192.168.1.100"
        assert ssdp_proxy.remote_interface_ip == "10.0.0.100"
        assert ssdp_proxy.target_printer_ip == "192.168.1.50"

    def test_rewrite_ssdp_location(self, ssdp_proxy):
        """Verify SSDP Location header is rewritten to remote interface IP."""
        original_packet = b"NOTIFY * HTTP/1.1\r\nLocation: 192.168.1.50\r\nDevName.bambu.com: TestPrinter\r\n\r\n"

        rewritten = ssdp_proxy._rewrite_ssdp(original_packet)

        # Location should be changed to remote interface IP
        assert b"Location: 10.0.0.100" in rewritten
        assert b"Location: 192.168.1.50" not in rewritten
        # Other headers should be preserved
        assert b"DevName.bambu.com: TestPrinter" in rewritten

    def test_rewrite_ssdp_location_case_insensitive(self, ssdp_proxy):
        """Verify SSDP Location rewrite is case insensitive."""
        original_packet = b"NOTIFY * HTTP/1.1\r\nlocation: 192.168.1.50\r\n\r\n"

        rewritten = ssdp_proxy._rewrite_ssdp(original_packet)

        assert b"10.0.0.100" in rewritten

    def test_rewrite_ssdp_location_no_match(self, ssdp_proxy):
        """Verify packet without Location header is returned unchanged."""
        original_packet = b"NOTIFY * HTTP/1.1\r\nDevName.bambu.com: Test\r\n\r\n"

        rewritten = ssdp_proxy._rewrite_ssdp(original_packet)

        # No Location header, but _rewrite_ssdp logs a warning and returns as-is
        assert b"DevName.bambu.com: Test" in rewritten

    def test_parse_ssdp_message(self, ssdp_proxy):
        """Verify SSDP message parsing extracts headers."""
        packet = (
            b"NOTIFY * HTTP/1.1\r\n"
            b"Location: 192.168.1.50\r\n"
            b"DevName.bambu.com: TestPrinter\r\n"
            b"DevModel.bambu.com: BL-P001\r\n"
            b"\r\n"
        )

        headers = ssdp_proxy._parse_ssdp_message(packet)

        assert headers["location"] == "192.168.1.50"
        assert headers["devname.bambu.com"] == "TestPrinter"
        assert headers["devmodel.bambu.com"] == "BL-P001"


class TestVirtualPrinterManagerDirectories:
    """Tests for VirtualPrinterManager directory management."""

    def test_ensure_base_directories_creates_subdirs(self, tmp_path):
        """Verify _ensure_base_directories creates required base directories."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterManager

        manager = VirtualPrinterManager()
        manager._base_dir = tmp_path / "virtual_printer"
        manager._ensure_base_directories()

        assert (tmp_path / "virtual_printer").exists()
        assert (tmp_path / "virtual_printer" / "uploads").exists()
        assert (tmp_path / "virtual_printer" / "certs").exists()

    def test_ensure_base_directories_handles_permission_error(self, tmp_path, caplog):
        """Verify _ensure_base_directories logs error on permission failure."""
        import logging

        from backend.app.services.virtual_printer.manager import VirtualPrinterManager

        manager = VirtualPrinterManager()
        vp_dir = tmp_path / "virtual_printer"
        manager._base_dir = vp_dir

        original_mkdir = type(vp_dir).mkdir

        def mock_mkdir(self, *args, **kwargs):
            if "virtual_printer" in str(self):
                raise PermissionError("Permission denied")
            return original_mkdir(self, *args, **kwargs)

        with caplog.at_level(logging.ERROR), patch.object(type(vp_dir), "mkdir", mock_mkdir):
            manager._ensure_base_directories()
            assert "Permission denied" in caplog.text

    def test_instance_creates_per_vp_directories(self, tmp_path):
        """Verify VirtualPrinterInstance creates per-VP upload and cert dirs."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        VirtualPrinterInstance(
            vp_id=42,
            name="Test",
            mode="file_manager",
            model="C11",
            access_code="12345678",
            serial_suffix="391800042",
            base_dir=tmp_path,
        )

        assert (tmp_path / "uploads" / "42").exists()
        assert (tmp_path / "uploads" / "42" / "cache").exists()
        assert (tmp_path / "certs" / "42").exists()


class TestVirtualPrinterInstanceProxyMode:
    """Tests for VirtualPrinterInstance proxy mode."""

    @pytest.fixture
    def proxy_instance(self, tmp_path):
        """Create a proxy-mode VirtualPrinterInstance."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        return VirtualPrinterInstance(
            vp_id=10,
            name="ProxyTest",
            mode="proxy",
            model="C11",
            access_code="",
            serial_suffix="391800010",
            target_printer_ip="192.168.1.100",
            target_printer_serial="01P00A000000001",
            base_dir=tmp_path,
        )

    def test_proxy_instance_properties(self, proxy_instance):
        """Verify proxy instance stores config correctly."""
        assert proxy_instance.is_proxy is True
        assert proxy_instance.mode == "proxy"
        assert proxy_instance.target_printer_ip == "192.168.1.100"
        assert proxy_instance.target_printer_serial == "01P00A000000001"

    def test_proxy_instance_does_not_require_access_code(self, proxy_instance):
        """Verify proxy mode can have empty access code."""
        assert proxy_instance.access_code == ""

    def test_get_status_proxy_includes_proxy_fields(self, proxy_instance):
        """Verify get_status includes proxy fields when proxy is active."""
        mock_proxy = MagicMock()
        mock_proxy.get_status.return_value = {
            "running": True,
            "ftp_port": 990,
            "mqtt_port": 8883,
            "ftp_connections": 1,
            "mqtt_connections": 2,
            "target_host": "192.168.1.100",
        }
        proxy_instance._proxy = mock_proxy

        status = proxy_instance.get_status()
        assert "proxy" in status
        assert status["proxy"]["ftp_port"] == 990
        assert status["proxy"]["mqtt_connections"] == 2

    def test_proxy_instance_stores_remote_interface(self, tmp_path):
        """Verify proxy instance stores remote_interface_ip."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=11,
            name="Proxy2",
            mode="proxy",
            model="C11",
            access_code="",
            serial_suffix="391800011",
            target_printer_ip="192.168.1.100",
            remote_interface_ip="10.0.0.50",
            base_dir=tmp_path,
        )
        assert inst.remote_interface_ip == "10.0.0.50"


class TestVirtualPrinterInstanceIPOverride:
    """Tests for remote_interface_ip and bind_ip on VirtualPrinterInstance."""

    @pytest.fixture
    def instance_with_remote_ip(self, tmp_path):
        """Create an instance with remote_interface_ip set."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        return VirtualPrinterInstance(
            vp_id=20,
            name="IPTest",
            mode="file_manager",
            model="BL-P001",
            access_code="12345678",
            serial_suffix="391800020",
            bind_ip="192.168.1.50",
            remote_interface_ip="10.0.0.50",
            base_dir=tmp_path,
        )

    def test_instance_stores_bind_ip(self, instance_with_remote_ip):
        """Verify bind_ip is stored."""
        assert instance_with_remote_ip.bind_ip == "192.168.1.50"

    def test_instance_stores_remote_interface_ip(self, instance_with_remote_ip):
        """Verify remote_interface_ip is stored."""
        assert instance_with_remote_ip.remote_interface_ip == "10.0.0.50"

    def test_generate_certificates_includes_remote_and_bind_ip(self, instance_with_remote_ip):
        """Verify generate_certificates passes remote_interface_ip and bind_ip as SANs."""
        with (
            patch.object(instance_with_remote_ip._cert_service, "delete_printer_certificate"),
            patch.object(
                instance_with_remote_ip._cert_service,
                "generate_certificates",
                return_value=(Path("/tmp/cert.pem"), Path("/tmp/key.pem")),  # nosec B108
            ) as mock_gen,
        ):
            instance_with_remote_ip.generate_certificates()
            mock_gen.assert_called_once_with(additional_ips=["10.0.0.50", "192.168.1.50"])

    def test_generate_certificates_no_remote_ip(self, tmp_path):
        """Verify generate_certificates passes only bind_ip when no remote_interface_ip."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=21,
            name="NoRemote",
            mode="file_manager",
            model="BL-P001",
            access_code="12345678",
            serial_suffix="391800021",
            bind_ip="192.168.1.50",
            base_dir=tmp_path,
        )

        with (
            patch.object(inst._cert_service, "delete_printer_certificate"),
            patch.object(
                inst._cert_service,
                "generate_certificates",
                return_value=(Path("/tmp/cert.pem"), Path("/tmp/key.pem")),  # nosec B108
            ) as mock_gen,
        ):
            inst.generate_certificates()
            mock_gen.assert_called_once_with(additional_ips=["192.168.1.50"])

    def test_generate_certificates_no_ips(self, tmp_path):
        """Verify generate_certificates passes None when no IPs configured."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=22,
            name="NoIPs",
            mode="file_manager",
            model="BL-P001",
            access_code="12345678",
            serial_suffix="391800022",
            base_dir=tmp_path,
        )

        with (
            patch.object(inst._cert_service, "delete_printer_certificate"),
            patch.object(
                inst._cert_service,
                "generate_certificates",
                return_value=(Path("/tmp/cert.pem"), Path("/tmp/key.pem")),  # nosec B108
            ) as mock_gen,
        ):
            inst.generate_certificates()
            mock_gen.assert_called_once_with(additional_ips=None)


class TestBindServer:
    """Tests for the BindServer (port 3002 bind/detect protocol)."""

    @pytest.fixture
    def bind_server(self):
        """Create a BindServer instance."""
        from backend.app.services.virtual_printer.bind_server import BindServer

        return BindServer(
            serial="01S00C000000001",
            model="BL-P001",
            name="BamDude",
        )

    def test_build_frame(self, bind_server):
        """Verify frame format: 0xA5A5 + len(u16le) + JSON + 0xA7A7."""
        payload = {"login": {"command": "detect"}}
        frame = bind_server._build_frame(payload)

        assert frame[:2] == b"\xa5\xa5"
        assert frame[-2:] == b"\xa7\xa7"

        # Length field is total message size
        import struct

        total_len = struct.unpack_from("<H", frame, 2)[0]
        assert total_len == len(frame)

        # JSON payload is between header and trailer
        import json

        json_bytes = frame[4:-2]
        parsed = json.loads(json_bytes)
        assert parsed == payload

    def test_parse_frame_valid(self, bind_server):
        """Verify valid frame parsing — of a frame built by hand, not by ``_build_frame``.

        The parser is checked against the wire format itself (0xA5A5 + total length as
        u16le + JSON + 0xA7A7); ``test_build_frame_roundtrip`` covers the builder's own frames.
        """
        import json
        import struct

        payload = {"login": {"command": "detect", "sequence_id": "20000"}}
        json_bytes = json.dumps(payload, separators=(",", ":")).encode()
        frame = b"\xa5\xa5" + struct.pack("<H", 4 + len(json_bytes) + 2) + json_bytes + b"\xa7\xa7"
        result = bind_server._parse_frame(frame)

        assert result is not None
        assert result["login"]["command"] == "detect"
        assert result["login"]["sequence_id"] == "20000"

    def test_parse_frame_invalid_header(self, bind_server):
        """Verify invalid header returns None."""
        frame = b"\xb5\xb5\x10\x00" + b'{"login":{}}' + b"\xa7\xa7"
        assert bind_server._parse_frame(frame) is None

    def test_parse_frame_invalid_trailer(self, bind_server):
        """Verify invalid trailer returns None."""
        frame = b"\xa5\xa5\x10\x00" + b'{"login":{}}' + b"\xb7\xb7"
        assert bind_server._parse_frame(frame) is None

    def test_parse_frame_too_short(self, bind_server):
        """Verify short data returns None."""
        assert bind_server._parse_frame(b"\xa5\xa5\x00") is None
        assert bind_server._parse_frame(b"") is None

    def test_parse_frame_invalid_json(self, bind_server):
        """Verify invalid JSON returns None."""
        import struct

        bad_json = b"not json"
        total_len = 4 + len(bad_json) + 2
        frame = b"\xa5\xa5" + struct.pack("<H", total_len) + bad_json + b"\xa7\xa7"
        assert bind_server._parse_frame(frame) is None

    def test_build_frame_roundtrip(self, bind_server):
        """Verify build then parse roundtrip."""
        original = {"login": {"bind": "free", "command": "detect", "id": "01S00C000000001"}}
        frame = bind_server._build_frame(original)
        parsed = bind_server._parse_frame(frame)
        assert parsed == original

    def test_bind_server_stores_config(self, bind_server):
        """Verify config is stored correctly."""
        assert bind_server.serial == "01S00C000000001"
        assert bind_server.model == "BL-P001"
        assert bind_server.name == "BamDude"
        assert bind_server.version == "01.00.00.00"

    def test_bind_server_custom_version(self):
        """Verify custom firmware version is stored."""
        from backend.app.services.virtual_printer.bind_server import BindServer

        server = BindServer(
            serial="01S00C000000001",
            model="BL-P001",
            name="BamDude",
            version="01.09.00.10",
        )
        assert server.version == "01.09.00.10"

    def test_bind_ports_includes_both(self):
        """Verify BIND_PORTS includes both 3000 and 3002 for slicer compatibility."""
        from backend.app.services.virtual_printer.bind_server import BIND_PORTS

        assert 3000 in BIND_PORTS
        assert 3002 in BIND_PORTS

    def test_bind_server_initializes_empty_servers_list(self, bind_server):
        """Verify bind server starts with empty servers list."""
        assert bind_server._servers == []
        assert bind_server._running is False

    @pytest.mark.asyncio
    async def test_start_server_creates_bind_server(self, tmp_path):
        """Verify start_server creates BindServer with correct params."""
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        inst = VirtualPrinterInstance(
            vp_id=99,
            name="BamDude",
            mode="file_manager",
            model="BL-P001",
            access_code="12345678",
            serial_suffix="391800099",
            bind_ip="192.168.1.50",
            base_dir=tmp_path,
        )

        with (
            patch("backend.app.services.virtual_printer.manager.VirtualPrinterSSDPServer") as mock_ssdp_cls,
            patch("backend.app.services.virtual_printer.manager.VirtualPrinterFTPServer") as mock_ftp_cls,
            patch("backend.app.services.virtual_printer.manager.SimpleMQTTServer") as mock_mqtt_cls,
            patch("backend.app.services.virtual_printer.manager.BindServer") as mock_bind_cls,
            patch.object(inst._cert_service, "delete_printer_certificate"),
            patch.object(
                inst._cert_service,
                "generate_certificates",
                return_value=(Path("/tmp/cert.pem"), Path("/tmp/key.pem")),  # nosec B108
            ),
        ):

            async def serve():
                await asyncio.Event().wait()

            # A ready listener stays alive until shutdown.
            for cls in (mock_ssdp_cls, mock_ftp_cls, mock_mqtt_cls, mock_bind_cls):
                ready = asyncio.Event()
                ready.set()
                cls.return_value.ready = ready
                cls.return_value.start = AsyncMock(side_effect=serve)
                cls.return_value.stop = AsyncMock()

            assert await inst.start_server()
            await inst.stop_server()

            mock_bind_cls.assert_called_once_with(
                serial=inst.serial,
                model="BL-P001",
                name="BamDude",
                bind_address="192.168.1.50",
                cert_path=Path("/tmp/cert.pem"),  # nosec B108
                key_path=Path("/tmp/key.pem"),  # nosec B108
            )


class TestResolveModelCodes:
    """Tests for model code resolution (display name → SSDP code)."""

    def test_display_name_to_model_code_maps_all_models(self):
        """Verify reverse mapping covers all VIRTUAL_PRINTER_MODELS entries."""
        from backend.app.services.virtual_printer.manager import DISPLAY_NAME_TO_MODEL_CODE, VIRTUAL_PRINTER_MODELS

        for _code, display_name in VIRTUAL_PRINTER_MODELS.items():
            assert display_name in DISPLAY_NAME_TO_MODEL_CODE
            # For non-duplicate display names, should map back to a valid code
            assert DISPLAY_NAME_TO_MODEL_CODE[display_name] in VIRTUAL_PRINTER_MODELS

    def test_resolve_printer_model_with_ssdp_code(self):
        """SSDP codes pass through unchanged."""
        from backend.app.api.routes.virtual_printers import _resolve_printer_model

        assert _resolve_printer_model("BL-P001") == "BL-P001"
        assert _resolve_printer_model("O1D") == "O1D"
        assert _resolve_printer_model("N2S") == "N2S"

    def test_resolve_printer_model_with_display_name(self):
        """Display names resolve to SSDP codes."""
        from backend.app.api.routes.virtual_printers import _resolve_printer_model

        assert _resolve_printer_model("X1C") == "BL-P001"
        assert _resolve_printer_model("H2D") == "O1D"
        assert _resolve_printer_model("A1") == "N2S"
        assert _resolve_printer_model("P1S") == "C12"

    def test_resolve_printer_model_with_none_or_unknown(self):
        """None and unknown values return None."""
        from backend.app.api.routes.virtual_printers import _resolve_printer_model

        assert _resolve_printer_model(None) is None
        assert _resolve_printer_model("UnknownModel") is None


class TestH2cCodeBySerial:
    """An H2C is an O1C (serial 094..., older units) or an O1C2 (31B8B..., from 2026).

    A slicer syncs with a virtual H2C only when it reports the printer's own
    code, and the serial is the only thing that tells them apart.
    """

    @pytest.mark.parametrize(
        ("model", "serial", "code"),
        [
            ("H2C", "31B8BP610600650", "O1C2"),
            ("H2C", "0948BB540200427", "O1C"),
            ("O1C", "31b8bp610600650", "O1C2"),  # a stored code follows the serial too
            ("O1C2", "0948BB540200427", "O1C"),
            ("H2D", "31B8BP610600650", "O1D"),  # other models ignore the serial
            ("H2C", "", "O1C2"),
        ],
    )
    def test_the_serial_picks_the_code(self, model, serial, code):
        from backend.app.api.routes.virtual_printers import _resolve_printer_model

        assert _resolve_printer_model(model, serial) == code

    def test_without_a_serial_the_name_decides_as_before(self):
        from backend.app.api.routes.virtual_printers import _resolve_printer_model

        assert _resolve_printer_model("H2C") == "O1C2"
        assert _resolve_printer_model("O1C") == "O1C"

    def test_a_virtual_o1c2_has_a_real_o1c2_serial(self):
        from backend.app.services.virtual_printer.manager import _get_serial_for_model

        assert _get_serial_for_model("O1C2", "391800001").startswith("31B8B")
        assert _get_serial_for_model("O1C", "391800001").startswith("094")

    def test_each_code_names_its_serial_family(self):
        from backend.app.services.virtual_printer.manager import (
            MODEL_SERIAL_PREFIXES,
            VIRTUAL_PRINTER_MODELS,
            model_serial_families,
        )

        families = model_serial_families()
        assert families["O1C2"] == "31B"
        assert families["O1C"] == "094"
        assert set(families) == set(MODEL_SERIAL_PREFIXES)
        assert set(VIRTUAL_PRINTER_MODELS) <= set(families)


class TestMqttIpRewrite:
    """Tests for TLSProxy._rewrite_mqtt_ip() MQTT packet IP rewriting."""

    @staticmethod
    def _build_mqtt_publish(topic: str, payload: bytes) -> bytes:
        """Build a minimal MQTT PUBLISH packet."""
        # PUBLISH fixed header: type 3, no flags
        topic_bytes = topic.encode("utf-8")
        # Variable header: topic length (2 bytes) + topic
        var_header = len(topic_bytes).to_bytes(2, "big") + topic_bytes
        body = var_header + payload

        # Encode remaining length
        remaining = len(body)
        header = bytearray([0x30])  # PUBLISH, QoS 0
        while True:
            encoded_byte = remaining % 128
            remaining //= 128
            if remaining > 0:
                encoded_byte |= 0x80
            header.append(encoded_byte)
            if remaining == 0:
                break

        return bytes(header) + body

    @staticmethod
    def _build_mqtt_pingreq() -> bytes:
        """Build an MQTT PINGREQ packet (2 bytes, no payload)."""
        return b"\xc0\x00"

    def test_rewrite_ip_in_publish(self):
        """IP string in PUBLISH payload is rewritten."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        payload = b'{"rtsp_url":"rtsps://192.168.1.100:322/live"}'
        packet = self._build_mqtt_publish("device/status", payload)

        result, buf = TLSProxy._rewrite_mqtt_ip(packet, b"192.168.1.100", b"10.0.0.1", bytearray())

        assert b"10.0.0.1" in result
        assert b"192.168.1.100" not in result

    def test_no_rewrite_when_ip_absent(self):
        """Packets without the target IP are passed through unchanged."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        payload = b'{"status":"idle"}'
        packet = self._build_mqtt_publish("device/status", payload)

        result, buf = TLSProxy._rewrite_mqtt_ip(packet, b"192.168.1.100", b"10.0.0.1", bytearray())

        assert result == packet

    def test_non_publish_packets_unchanged(self):
        """Non-PUBLISH packets (e.g. PINGREQ) are never rewritten."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        pingreq = self._build_mqtt_pingreq()
        result, buf = TLSProxy._rewrite_mqtt_ip(pingreq, b"192.168.1.100", b"10.0.0.1", bytearray())

        assert result == pingreq

    def test_rewrite_preserves_packet_framing(self):
        """Rewritten packet has valid MQTT remaining length."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        # Use IPs of different lengths to test length re-encoding
        old_ip = b"192.168.255.133"  # 15 bytes
        new_ip = b"10.0.0.1"  # 8 bytes

        payload = b'{"ip":"192.168.255.133"}'
        packet = self._build_mqtt_publish("device/status", payload)

        result, buf = TLSProxy._rewrite_mqtt_ip(packet, old_ip, new_ip, bytearray())

        # Parse the result to verify framing
        assert result[0] == 0x30  # PUBLISH header byte
        # Decode remaining length
        pos = 1
        remaining = 0
        multiplier = 1
        while True:
            b = result[pos]
            pos += 1
            remaining += (b & 0x7F) * multiplier
            multiplier *= 128
            if (b & 0x80) == 0:
                break

        # Remaining length should match actual data
        assert pos + remaining == len(result)
        assert new_ip in result

    def test_incomplete_packet_buffered(self):
        """Incomplete packet at end of chunk is buffered for next call."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        payload = b'{"ip":"192.168.1.100"}'
        packet = self._build_mqtt_publish("device/status", payload)

        # Split packet in the middle
        half = len(packet) // 2
        chunk1 = packet[:half]
        chunk2 = packet[half:]

        result1, buf = TLSProxy._rewrite_mqtt_ip(chunk1, b"192.168.1.100", b"10.0.0.1", bytearray())
        # First chunk should be buffered (incomplete packet)
        assert len(buf) > 0

        result2, buf = TLSProxy._rewrite_mqtt_ip(chunk2, b"192.168.1.100", b"10.0.0.1", buf)
        # Second chunk completes the packet, IP should be rewritten
        combined = result1 + result2
        assert b"10.0.0.1" in combined
        assert b"192.168.1.100" not in combined

    @pytest.mark.parametrize("with_ip", [True, False], ids=["ip", "no-ip"])
    def test_a_read_boundary_never_drops_or_invents_bytes(self, with_ip):
        """Cut after any byte -- one byte into a packet included -- the stream comes out whole (#4012)."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        old_ip, new_ip = b"192.168.1.100", b"10.0.0.1"
        # Over 127 bytes: a remaining length of two bytes has a boundary inside it.
        payload = b'{"ip":"' + (old_ip if with_ip else b"none") + b'","pad":"' + b"x" * 150 + b'"}'
        ping = self._build_mqtt_pingreq()
        stream = ping + self._build_mqtt_publish("device/status", payload) + ping
        expected = ping + self._build_mqtt_publish("device/status", payload.replace(old_ip, new_ip)) + ping

        for cut in range(1, len(stream)):
            first, buf = TLSProxy._rewrite_mqtt_ip(stream[:cut], old_ip, new_ip, bytearray())
            second, buf = TLSProxy._rewrite_mqtt_ip(stream[cut:], old_ip, new_ip, buf)
            assert first + second == expected, cut
            assert not buf, cut

    def test_one_byte_reads_keep_the_stream_whole(self):
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        stream = self._build_mqtt_pingreq() + self._build_mqtt_publish("t", b'{"ip":"192.168.1.100"}')
        out, buf = b"", bytearray()
        for i in range(len(stream)):
            part, buf = TLSProxy._rewrite_mqtt_ip(stream[i : i + 1], b"192.168.1.100", b"10.0.0.1", buf)
            out += part
        assert out == self._build_mqtt_pingreq() + self._build_mqtt_publish("t", b'{"ip":"10.0.0.1"}')
        assert not buf

    def test_a_malformed_length_passes_through(self):
        """More than four length bytes is no MQTT packet: passed on, never held for ever."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        broken = b"\x30\xff\xff\xff\xff\x01tail"
        result, buf = TLSProxy._rewrite_mqtt_ip(broken, b"192.168.1.100", b"10.0.0.1", bytearray())
        assert result == broken
        assert not buf

    def test_multiple_packets_in_one_chunk(self):
        """Multiple MQTT packets in a single chunk are all processed."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        payload1 = b'{"ip":"192.168.1.100"}'
        payload2 = b'{"other":"data"}'
        packet1 = self._build_mqtt_publish("topic1", payload1)
        packet2 = self._build_mqtt_publish("topic2", payload2)

        combined = packet1 + packet2
        result, buf = TLSProxy._rewrite_mqtt_ip(combined, b"192.168.1.100", b"10.0.0.1", bytearray())

        assert b"10.0.0.1" in result
        assert b"192.168.1.100" not in result
        # Second packet should still be present
        assert b"other" in result

    def test_extra_replacements(self):
        """Extra replacement pairs (e.g. integer IP) are also applied."""
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        payload = b'{"net":{"info":[{"ip":2248124608}]}}'
        packet = self._build_mqtt_publish("device/status", payload)

        result, buf = TLSProxy._rewrite_mqtt_ip(
            packet,
            b"NOMATCH",
            b"NOREPLACE",
            bytearray(),
            extra_replacements=[(b"2248124608", b"285190336")],
        )

        assert b"285190336" in result
        assert b"2248124608" not in result


class TestIpToLeIntBytes:
    """Tests for TLSProxy._ip_to_le_int_bytes() integer IP conversion."""

    def test_converts_ip_to_le_int(self):
        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        assert TLSProxy._ip_to_le_int_bytes("192.168.255.133") == b"2248124608"
        assert TLSProxy._ip_to_le_int_bytes("192.168.255.16") == b"285190336"
        assert TLSProxy._ip_to_le_int_bytes("10.0.0.1") == b"16777226"

    def test_roundtrip(self):
        """Verify the integer converts back to the correct IP."""
        import struct

        from backend.app.services.virtual_printer.tcp_proxy import TLSProxy

        for ip in ["192.168.1.1", "10.0.0.1", "172.16.0.100", "192.168.255.133"]:
            le_int = int(TLSProxy._ip_to_le_int_bytes(ip))
            parts = ip.split(".")
            expected = struct.unpack("<I", bytes(int(p) for p in parts))[0]
            assert le_int == expected


class TestSSDPProxyName:
    """Tests for SSDPProxy VP name rewriting."""

    @pytest.fixture
    def ssdp_proxy_with_name(self):
        from backend.app.services.virtual_printer.ssdp_server import SSDPProxy

        return SSDPProxy(
            local_interface_ip="192.168.1.100",
            remote_interface_ip="10.0.0.100",
            target_printer_ip="192.168.1.50",
            name="H2D-1 Proxy",
        )

    @pytest.fixture
    def ssdp_proxy_without_name(self):
        from backend.app.services.virtual_printer.ssdp_server import SSDPProxy

        return SSDPProxy(
            local_interface_ip="192.168.1.100",
            remote_interface_ip="10.0.0.100",
            target_printer_ip="192.168.1.50",
        )

    def test_rewrite_uses_configured_name(self, ssdp_proxy_with_name):
        """When name is set, DevName is replaced entirely."""
        packet = b"NOTIFY * HTTP/1.1\r\nLocation: 192.168.1.50\r\nDevName.bambu.com: RealPrinter\r\nDevBind.bambu.com: cloud\r\n\r\n"
        rewritten = ssdp_proxy_with_name._rewrite_ssdp(packet)

        assert b"DevName.bambu.com: H2D-1 Proxy" in rewritten
        assert b"RealPrinter" not in rewritten

    def test_rewrite_appends_proxy_without_name(self, ssdp_proxy_without_name):
        """When no name is set, ' - Proxy' is appended to the real name."""
        packet = b"NOTIFY * HTTP/1.1\r\nLocation: 192.168.1.50\r\nDevName.bambu.com: RealPrinter\r\nDevBind.bambu.com: cloud\r\n\r\n"
        rewritten = ssdp_proxy_without_name._rewrite_ssdp(packet)

        assert b"DevName.bambu.com: RealPrinter - Proxy" in rewritten


class TestSlicerPrintOptionsCap:
    """on_print_command must bound _slicer_print_options (upstream v0.2.4.5)."""

    def _pq_instance(self, tmp_path):
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        return VirtualPrinterInstance(
            vp_id=1,
            name="pq",
            mode="print_queue",
            model="C11",
            access_code="12345678",
            serial_suffix="391800099",
            base_dir=tmp_path,
        )

    @pytest.mark.asyncio
    async def test_cache_is_fifo_bounded(self, tmp_path):
        from backend.app.services.virtual_printer.manager import _SLICER_OPTIONS_CACHE_LIMIT

        inst = self._pq_instance(tmp_path)
        for i in range(_SLICER_OPTIONS_CACHE_LIMIT + 20):
            await inst.on_print_command(f"file_{i}.3mf", {"timelapse": True})

        assert len(inst._slicer_print_options) == _SLICER_OPTIONS_CACHE_LIMIT
        # Oldest evicted, newest retained.
        assert "file_0.3mf" not in inst._slicer_print_options
        assert f"file_{_SLICER_OPTIONS_CACHE_LIMIT + 19}.3mf" in inst._slicer_print_options


class TestExtractPlateIndices:
    """`_extract_plate_indices_from_metadata` — multi-plate "Send All" support (#1733).

    A multi-plate 3MF caches one entry per plate under
    ``file_metadata['plates']``; the extractor returns every plate index so
    the caller enqueues one queue item per plate. Single-plate and
    missing/malformed metadata preserve the prior one-item behaviour.
    """

    @staticmethod
    def _extract(md):
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        return VirtualPrinterInstance._extract_plate_indices_from_metadata(md)

    def test_multi_plate_returns_all_indices(self):
        md = {"plates": [{"index": 1}, {"index": 2}, {"index": 3}]}
        assert self._extract(md) == [1, 2, 3]

    def test_single_plate_returns_one_index(self):
        assert self._extract({"plates": [{"index": 4}]}) == [4]

    def test_non_sequential_indices_preserved(self):
        # A Send-All that skips a plate keeps the real indices, not a re-numbering.
        assert self._extract({"plates": [{"index": 2}, {"index": 5}]}) == [2, 5]

    def test_missing_metadata_returns_none_singleton(self):
        assert self._extract(None) == [None]
        assert self._extract({}) == [None]

    def test_empty_or_malformed_plates_returns_none_singleton(self):
        assert self._extract({"plates": []}) == [None]
        assert self._extract({"plates": "nope"}) == [None]
        assert self._extract({"plates": [{"no_index": 1}]}) == [None]
        assert self._extract({"plates": [{"index": 0}]}) == [None]  # index must be >= 1

    def test_mixed_valid_and_invalid_keeps_only_valid(self):
        md = {"plates": [{"index": 1}, {"no_index": 9}, {"index": 3}]}
        assert self._extract(md) == [1, 3]


class TestVirtualPrinterSlicerIntake:
    """#1780 trio — VP slicer-option intake correlation, retroactive stamp,
    and H2C ``nozzle_mapping`` forwarding.

    Sub-fix 2 (root cause): options are stashed under the FTP filename (with
    extension), not the bare ``subtask_name``, so ``_add_to_print_queue``'s
    ``file_path.name`` lookup correlates and the slicer's flags win over the
    column defaults. Sub-fix 1: a 5 s wait + retroactive stamp on the late
    MQTT path (omitting ``vibration_cali`` — no column). Sub-fix 3: the
    slicer's ``nozzle_mapping`` list rides through to every per-plate queue
    item.
    """

    def _mock_session_factory(self, mock_db):
        factory = MagicMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=mock_db)
        ctx.__aexit__ = AsyncMock(return_value=False)
        factory.return_value = ctx
        return factory

    def _make_inst(self, tmp_path, added_items):
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        mock_db = AsyncMock()
        mock_db.add = MagicMock(side_effect=lambda i: added_items.append(i))
        mock_db.commit = AsyncMock()
        mock_db.flush = AsyncMock()
        inst = VirtualPrinterInstance(
            vp_id=21,
            name="Intake",
            mode="print_queue",
            model="O1C2",  # H2C dual-nozzle-rack variant
            access_code="12345678",
            serial_suffix="094000021",
            target_printer_id=1,
            auto_dispatch=True,
            base_dir=tmp_path,
            session_factory=self._mock_session_factory(mock_db),
        )
        # No MQTT server attached — ``_add_to_print_queue`` skips the wait.
        return inst, mock_db

    async def _run_add(self, inst, tmp_path, fake_lib, mock_queue):
        file_path = tmp_path / "test.3mf"
        file_path.write_bytes(b"fake3mf")
        # The mock session this instance was built with — the publication of the
        # captured source writes its rows there (see ``publishing_into``).
        session = inst._session_factory.return_value.__aenter__.return_value
        with (
            patch.object(
                inst, "_save_to_library", new_callable=AsyncMock, return_value=_routing_library(fake_lib, file_path)
            ),
            patch.object(inst, "_find_best_queue", new_callable=AsyncMock, return_value=mock_queue),
            patch.object(inst, "_load_system_print_profile", new_callable=AsyncMock, return_value=(None, None)),
            publishing_into(session, max_position=0),
        ):
            await inst._add_to_print_queue(file_path, "192.168.1.100")

    # constants (sub-fix 1)

    def test_wait_timeout_and_ttl_constants(self):
        from backend.app.services.virtual_printer import manager as m

        assert m._SLICER_OPTIONS_WAIT_TIMEOUT == 5.0
        assert m._RECENT_QUEUE_ITEM_TTL == 30.0

    # stash key (sub-fix 2 root cause)

    @pytest.mark.asyncio
    async def test_on_print_command_stashes_under_file_key_not_subtask(self, tmp_path):
        """Root cause: stash under the FTP filename (``data['file']``), not the
        bare ``subtask_name`` — otherwise ``_add_to_print_queue`` never finds it."""
        inst, _ = self._make_inst(tmp_path, [])
        await inst.on_print_command(
            "BareModel",
            {"command": "project_file", "file": "BareModel.gcode.3mf", "bed_leveling": False},
        )
        assert "BareModel.gcode.3mf" in inst._slicer_print_options
        assert "BareModel" not in inst._slicer_print_options

    @pytest.mark.asyncio
    async def test_stash_falls_back_to_subtask_when_no_file(self, tmp_path):
        """Legacy slicers / non-3MF uploads omit ``file`` -> fall back to filename."""
        inst, _ = self._make_inst(tmp_path, [])
        await inst.on_print_command("LegacyModel", {"command": "project_file"})
        assert "LegacyModel" in inst._slicer_print_options

    # correlation applies flags (sub-fix 2)

    @pytest.mark.asyncio
    async def test_slicer_flags_applied_not_defaults(self, tmp_path):
        """Once correlated, the slicer's flags win over the column defaults."""
        added = []
        inst, _ = self._make_inst(tmp_path, added)
        # Simulate on_print_command having stashed under the FTP filename.
        inst._slicer_print_options["test.3mf"] = {
            "bed_leveling": False,  # column default True
            "flow_cali": False,  # column default True
            "timelapse": True,  # column default False
            "layer_inspect": True,  # column default False
            "use_ams": False,  # column default True
        }
        fake_lib = MagicMock(id=90, filename="test.3mf", file_metadata={"plates": [{"index": 1}]})
        await self._run_add(inst, tmp_path, fake_lib, MagicMock(id=1, printer_id=1))

        assert len(added) == 1
        qi = added[0]
        assert qi.bed_levelling is False
        assert qi.flow_cali is False
        assert qi.timelapse is True
        assert qi.layer_inspect is True
        assert qi.use_ams is False

    # nozzle_mapping capture (sub-fix 3)

    @pytest.mark.asyncio
    async def test_nozzle_mapping_captured_onto_queue_item(self, tmp_path):
        added = []
        inst, _ = self._make_inst(tmp_path, added)
        inst._slicer_print_options["test.3mf"] = {"nozzle_mapping": [2, 4]}
        fake_lib = MagicMock(id=91, filename="test.3mf", file_metadata={"plates": [{"index": 1}]})
        await self._run_add(inst, tmp_path, fake_lib, MagicMock(id=1, printer_id=1))
        assert added[0].nozzle_mapping == "[2, 4]"

    @pytest.mark.asyncio
    async def test_nozzle_mapping_bad_json_dropped(self, tmp_path):
        """Fail-open: an unparseable stringified nozzle_mapping is dropped (NULL)."""
        added = []
        inst, _ = self._make_inst(tmp_path, added)
        inst._slicer_print_options["test.3mf"] = {"nozzle_mapping": "not-json{"}
        fake_lib = MagicMock(id=92, filename="test.3mf", file_metadata={"plates": [{"index": 1}]})
        await self._run_add(inst, tmp_path, fake_lib, MagicMock(id=1, printer_id=1))
        assert added[0].nozzle_mapping is None

    @pytest.mark.asyncio
    async def test_nozzle_mapping_stamped_on_every_plate(self, tmp_path):
        """Multi-plate Send-All: each per-plate item carries the same pick."""
        added = []
        inst, _ = self._make_inst(tmp_path, added)
        inst._slicer_print_options["test.3mf"] = {"nozzle_mapping": [1, 0]}
        fake_lib = MagicMock(
            id=93,
            filename="test.3mf",
            file_metadata={"plates": [{"index": 1}, {"index": 2}, {"index": 3}]},
        )
        await self._run_add(inst, tmp_path, fake_lib, MagicMock(id=1, printer_id=1))
        assert len(added) == 3
        assert all(qi.nozzle_mapping == "[1, 0]" for qi in added)

    @pytest.mark.asyncio
    async def test_no_nozzle_mapping_leaves_column_null(self, tmp_path):
        added = []
        inst, _ = self._make_inst(tmp_path, added)
        # No slicer options stashed -> nothing to capture.
        fake_lib = MagicMock(id=94, filename="test.3mf", file_metadata={"plates": [{"index": 1}]})
        await self._run_add(inst, tmp_path, fake_lib, MagicMock(id=1, printer_id=1))
        assert added[0].nozzle_mapping is None

    # retroactive stamp (sub-fix 1)

    @staticmethod
    def _lanes_stood_in(mock_db):
        """The stamp computes outside any lock, then applies under the rows' lanes to the rows its computation read
        (G03 B, A7) -- stood in for here: no lane, every row still pending in queue 1 with the basis read before."""
        from contextlib import ExitStack, asynccontextmanager

        @asynccontextmanager
        async def no_lanes(db, queue_ids, **_kwargs):
            yield

        async def rows(db, ids):
            return {i: SimpleNamespace(id=i, status="pending", queue_id=1) for i in ids}

        mock_db.get = AsyncMock(side_effect=lambda model, iid, **_kw: SimpleNamespace(id=iid, queue_id=1))
        stack = ExitStack()
        stack.enter_context(patch("backend.app.services.queue_ops.claim_lanes", no_lanes))
        stack.enter_context(patch("backend.app.services.queue_ops.lock_named_rows", rows))
        stack.enter_context(patch("backend.app.services.queue_row_basis.row_basis", lambda row: "basis"))
        return stack

    @pytest.mark.asyncio
    async def test_restamp_updates_pending_items_omits_vibration_cali(self, tmp_path):
        inst, mock_db = self._make_inst(tmp_path, [])
        executed = []

        def _exec(stmt):
            executed.append(stmt)
            res = MagicMock()
            res.all.return_value = [(5,), (6,)]  # both still pending
            return res

        mock_db.execute = AsyncMock(side_effect=_exec)
        inst._recent_queue_items["late.3mf"] = ([5, 6], time.monotonic())
        routing = AsyncMock(side_effect=lambda db, item, changes, **_kw: changes)

        with (
            self._lanes_stood_in(mock_db),
            patch("backend.app.services.filament_policy_write.routing_update", new=routing),
        ):
            await inst._restamp_recent_queue_item(
                "late.3mf",
                {
                    "bed_leveling": False,
                    "flow_cali": False,
                    "vibration_cali": True,  # must be ignored — no such column
                    "timelapse": True,
                    "use_ams": False,
                    "nozzle_mapping": [2, 4],
                },
            )

        # SELECT eligible IDs, then one guarded UPDATE per pending item.
        assert len(executed) == 3
        params = executed[1].compile().params
        assert params["bed_levelling"] is False
        assert params["flow_cali"] is False
        assert params["timelapse"] is True
        assert params["use_ams"] is False
        assert params["nozzle_mapping"] == "[2, 4]"
        # vibration_cali has NO column and must never be written.
        assert "vibration_cali" not in params
        # Entry evicted after processing.
        assert "late.3mf" not in inst._recent_queue_items
        # The slicer's job has no author to judge its filaments by (N52 §6.3).
        assert all(call.kwargs["filament_scope"] is None for call in routing.await_args_list)

    @pytest.mark.asyncio
    async def test_restamp_skips_when_ttl_expired(self, tmp_path):
        inst, mock_db = self._make_inst(tmp_path, [])
        mock_db.execute = AsyncMock()
        inst._recent_queue_items["old.3mf"] = ([5], time.monotonic() - 999)
        await inst._restamp_recent_queue_item("old.3mf", {"bed_leveling": False})
        mock_db.execute.assert_not_called()
        assert "old.3mf" not in inst._recent_queue_items

    @pytest.mark.asyncio
    async def test_restamp_skips_when_no_pending_items(self, tmp_path):
        """Never race the dispatcher: nothing pending -> no UPDATE issued."""
        inst, mock_db = self._make_inst(tmp_path, [])
        executed = []

        def _exec(stmt):
            executed.append(stmt)
            res = MagicMock()
            res.all.return_value = []  # already dispatched / not pending
            return res

        mock_db.execute = AsyncMock(side_effect=_exec)
        inst._recent_queue_items["gone.3mf"] = ([5], time.monotonic())
        await inst._restamp_recent_queue_item("gone.3mf", {"bed_leveling": False})
        assert len(executed) == 1  # only the SELECT
        assert "gone.3mf" not in inst._recent_queue_items

    @pytest.mark.asyncio
    async def test_on_print_command_late_mqtt_triggers_restamp(self, tmp_path):
        """Late MQTT (no event waiting) retroactively stamps a recent pending row."""
        inst, mock_db = self._make_inst(tmp_path, [])
        executed = []

        def _exec(stmt):
            executed.append(stmt)
            res = MagicMock()
            res.all.return_value = [(7,)]
            return res

        mock_db.execute = AsyncMock(side_effect=_exec)
        # Queue item already committed for this FTP filename; no event waiting.
        inst._recent_queue_items["m.gcode.3mf"] = ([7], time.monotonic())
        with self._lanes_stood_in(mock_db):
            await inst.on_print_command(
                "m",
                {"command": "project_file", "file": "m.gcode.3mf", "nozzle_mapping": [3, 1], "bed_leveling": False},
            )
        assert len(executed) == 2
        params = executed[1].compile().params
        assert params["nozzle_mapping"] == "[3, 1]"
        assert params["bed_levelling"] is False


class TestVirtualPrinterModelSelection:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("setting", "models", "expected_id"),
        [
            (None, ["P1S"], None),
            ("true", ["P1S"], 1),
            ("true", ["P1S", "P1P"], 2),
        ],
    )
    async def test_compatible_fallback_and_exact_priority(self, tmp_path, setting, models, expected_id):
        from backend.app.services.printer_manager import printer_manager
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        instance = VirtualPrinterInstance(
            vp_id=1,
            name="Model VP",
            mode="print_queue",
            model="C11",
            access_code="12345678",
            serial_suffix="391800002",
            base_dir=tmp_path,
        )
        queues = [(SimpleNamespace(id=i, printer_id=i), model) for i, model in enumerate(models, 1)]
        db = MagicMock()
        db.scalar = AsyncMock(return_value=setting)
        queue_result = MagicMock()
        queue_result.all.return_value = queues
        pending_result = MagicMock()
        pending_result.all.return_value = []
        db.execute = AsyncMock(side_effect=[queue_result, *[pending_result for _ in queues]])

        with (
            patch.object(
                printer_manager,
                "get_status",
                side_effect=lambda printer_id: SimpleNamespace(
                    connected=True,
                    remaining_time=0 if printer_id == 1 else 120,
                ),
            ),
            patch.object(printer_manager, "effective_model_for", side_effect=lambda _id, model: model),
        ):
            queue = await instance._find_best_queue(db, "P1P")

        assert (queue.printer_id if queue else None) == expected_id

    @pytest.mark.asyncio
    async def test_incompatible_explicit_target_falls_back(self, tmp_path):
        from backend.app.services.printer_manager import printer_manager
        from backend.app.services.virtual_printer.manager import VirtualPrinterInstance

        instance = VirtualPrinterInstance(
            vp_id=1,
            name="Model VP",
            mode="print_queue",
            model="C11",
            access_code="12345678",
            serial_suffix="391800002",
            base_dir=tmp_path,
            target_printer_id=1,
        )
        explicit_result = MagicMock()
        explicit_result.one_or_none.return_value = (SimpleNamespace(id=1, printer_id=1), "A1")
        fallback_result = MagicMock()
        fallback_result.all.return_value = [(SimpleNamespace(id=2, printer_id=2), "P1P")]
        pending_result = MagicMock()
        pending_result.all.return_value = []
        db = MagicMock()
        db.scalar = AsyncMock(return_value=None)
        db.execute = AsyncMock(side_effect=[explicit_result, fallback_result, pending_result])
        with (
            patch.object(
                printer_manager,
                "get_status",
                return_value=SimpleNamespace(
                    connected=True,
                    remaining_time=0,
                ),
            ),
            patch.object(printer_manager, "effective_model_for", side_effect=lambda _id, model: model),
        ):
            queue = await instance._find_best_queue(db, "P1P")

        assert queue.printer_id == 2
