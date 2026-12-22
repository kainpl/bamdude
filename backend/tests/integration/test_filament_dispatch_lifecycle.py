"""Drive both real runners through public owners with only device I/O mocked."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.core.config import settings
from backend.app.models.archive import PrintArchive
from backend.app.models.print_queue import PrintQueueItem
from backend.app.services.background_dispatch import BackgroundDispatchService, PrintDispatchJob
from backend.app.services.filament_policy_write import prepare_routing
from backend.app.services.filament_preflight import preflight_item
from backend.app.services.filament_routing import RoutingDeferred
from backend.app.services.library_identity import LibraryIdentity
from backend.app.services.print_scheduler import PrintScheduler
from backend.app.services.printer_manager import printer_manager
from backend.app.services.queue_counters import get_queue_terminal_counts
from backend.tests.auth_helpers import mint_admin_authority
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _settle_without_production_pacing(monkeypatch):
    """A refused plan here is refused by ``final_guard``; the window before it is production pacing.

    ``settle_plan`` binds its poll and converge defaults when it is defined, so the module constants
    cannot shorten them: the dispatcher's own name is wrapped instead. A slot that does not fit is
    still waited on and still refused; only the five-second converge window becomes 50 ms.
    """
    import functools

    from backend.app.services import background_dispatch as bd, filament_preflight

    monkeypatch.setattr(bd, "settle_plan", functools.partial(filament_preflight.settle_plan, poll=0.01, converge=0.05))


@pytest.fixture(autouse=True)
def _clear_synthetic_run_bindings():
    """This harness stops synthetic runs before their MQTT terminal event.

    Each parametrized case owns a fresh database but the manager is process
    global. Do not let a deliberately unfinished fake run veto the next case
    as if it were a competing live print.
    """
    attributes = (
        "_print_run_bindings",
        "_print_run_finishing_bindings",
        "_print_start_resolutions",
        "_pending_print_terminals",
    )
    for attribute in attributes:
        registry = getattr(printer_manager, attribute, None)
        if isinstance(registry, dict):
            registry.clear()
    yield
    for attribute in attributes:
        registry = getattr(printer_manager, attribute, None)
        if isinstance(registry, dict):
            registry.clear()


@pytest.mark.parametrize("kind", ["print_library_file", "reprint_archive"])
@pytest.mark.parametrize("owner", ["direct", "queue"])
@pytest.mark.parametrize(
    "change",
    ["upload", "preheat", "calibration", "source", "cancel", "reclaim", "delete", "success", "silence", "reconnect"],
)
async def test_late_refusal_restores_source_and_does_not_count_a_print(
    db_session,
    test_engine,
    tmp_path,
    printer_factory,
    monkeypatch,
    kind,
    owner,
    change,
):
    import time

    import backend.app.services.background_dispatch as bd

    # "silence" is the 2026-09-24 incident and must START the print like "success".
    # "source" changes the ORIGINAL mid-upload: this row has no captured bytes, so the attempt copied the source
    # before anything read it and prints that one copy -- a later change of the original is not this attempt's
    # (swap-source-lifecycle spec r4 §6). A change BEFORE the copy is a changed source; see
    # test_swap_source_transient_capture.py.
    ok = change in {"success", "silence", "reconnect", "source"}

    source, printer, queue, mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    monkeypatch.setattr(settings, "base_dir", tmp_path)
    monkeypatch.setattr(settings, "archive_dir", tmp_path / "archives")
    settings.archive_dir.mkdir()
    source_archive = None
    if kind == "reprint_archive":
        source_archive = PrintArchive(
            printer_id=printer.id,
            filename=source.filename,
            file_path=source.file_path,
            file_size=source.file_size,
            status="completed",
            plate_index=15,
        )
        db_session.add(source_archive)
        await db_session.commit()
    archive_id = source_archive.id if source_archive else None
    library_id = None if source_archive else source.id
    routing, plate = await prepare_routing(
        db_session, printer_id=printer.id, archive_id=archive_id, library_file_id=library_id, filament_scope=None
    )
    item = PrintQueueItem(
        queue_id=queue.id,
        archive_id=archive_id,
        library_file_id=library_id,
        filament_routing=routing,
        plate_id=plate,
        status="printing",
        started_at=datetime.now(),
        origin=owner,
        # A stale copy: only a CONFIRMED start may overwrite it with what was sent.
        ams_mapping="[0]",
    )
    db_session.add(item)
    await db_session.flush()
    queue.current_item_id, queue.status = item.id, "printing"
    await db_session.commit()
    item_id, queue_id, printer_id = item.id, queue.id, printer.id
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(bd, "async_session", factory)
    monkeypatch.setattr("backend.app.services.print_scheduler.async_session", factory)
    monkeypatch.setattr(bd, "resolve_dispatch_storage", lambda *_: ("external", None))
    monkeypatch.setattr(bd, "_wait_for_storage_report", AsyncMock())  # this printer reports no card
    monkeypatch.setattr(bd, "delete_file_async", AsyncMock(return_value=True))
    monkeypatch.setattr(bd, "list_files_async", AsyncMock(return_value=[]))
    monkeypatch.setattr(bd, "get_ftp_retry_settings", AsyncMock(return_value=(False, 0, 0, 30)))
    monkeypatch.setattr(bd.printer_manager, "ensure_fresh_connection_for_printer", AsyncMock(return_value=True))
    # The printer this harness stands in for has just reported and is idle: that
    # is what the file guard needs before the runner may clear or upload anything
    # (G10 B).
    monkeypatch.setattr(
        "backend.app.services.printer_file_guard.observe",
        lambda _printer_id: __import__("types").SimpleNamespace(
            connected=True, state="FINISH", gcode_file=None, subtask_name=None
        ),
    )
    monkeypatch.setattr(bd, "_warn_on_filament_deficit", AsyncMock())
    monkeypatch.setattr(bd.ws_manager, "broadcast", AsyncMock())
    register, withdraw, rollback = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr("backend.app.main.register_expected_print", register)
    monkeypatch.setattr("backend.app.main.withdraw_expected_print", withdraw)
    monkeypatch.setattr("backend.app.services.preheat.rollback", rollback)
    failure = AsyncMock()
    monkeypatch.setattr("backend.app.services.notification_service.notification_service.on_queue_job_failed", failure)

    def report_again():
        mqtt._process_message(
            {
                "print": {
                    "command": "push_status",
                    "ams": {"ams": []},
                    "vt_tray": {"id": 254, "tray_type": "PLA", "tray_color": "0000FF"},
                }
            }
        )

    def mutate():
        mqtt._process_message({"print": {"vt_tray": {"id": 254, "tray_type": "PETG"}}})

    async def upload(*args, **kwargs):
        if change == "upload":
            mutate()
        elif change == "source":
            with Path(source.file_path).open("ab") as stream:
                stream.write(b"source revision changed")
        elif change == "silence":
            # The incident (vault a1-mini-reprint-silently-cancelled-2026-09-25): the
            # printer goes quiet past the stale timeout mid-upload and a status read
            # lands meanwhile — the session must survive it.
            mqtt._last_message_time = time.time() - 2 * mqtt.STALE_TIMEOUT
            printer_manager.get_status(printer_id)
            assert mqtt.state.connected, "a stale reconnect mid-upload would empty the feed cache"
        elif change == "reconnect":
            # The session DID change mid-upload (spec direct-print-silent-cancel
            # §4.3): a new generation, an empty feed cache, then the printer's first
            # full report — the runner settles and starts instead of refusing.
            from backend.app.services.printer_feed_snapshot import FeedTelemetry

            monkeypatch.setattr(printer_manager, "request_status_update", MagicMock(return_value=True))
            mqtt.state.connection_generation += 1
            mqtt.state.feed_telemetry = FeedTelemetry()
            asyncio.get_running_loop().call_later(0.05, report_again)
        return True

    async def preheat(*args, **kwargs):
        if change == "preheat":
            mutate()

    async def calibration(*args, **kwargs):
        if change == "calibration":
            mutate()
        elif change in {"cancel", "reclaim", "delete"}:
            from backend.app.models.printer_queue import PrinterQueue

            async with factory() as concurrent:
                claimed = await concurrent.get(PrintQueueItem, item_id)
                if change == "cancel":
                    claimed.status = "cancelled"
                elif change == "reclaim":
                    claimed.started_at += timedelta(seconds=1)
                else:
                    owned_queue = await concurrent.get(PrinterQueue, queue_id)
                    owned_queue.current_item_id, owned_queue.status = None, "idle"
                    await concurrent.delete(claimed)
                await concurrent.commit()
        return frozenset()  # the keys of what it bound — none, in this harness

    upload_mock = AsyncMock(side_effect=upload)
    monkeypatch.setattr(bd, "upload_file_async", upload_mock)
    monkeypatch.setattr("backend.app.services.preheat.preheat_and_soak", AsyncMock(side_effect=preheat))
    calibrate = AsyncMock(side_effect=calibration)
    monkeypatch.setattr(bd, "_apply_calibrations_for_print", calibrate)
    # The bind is stubbed, so what it would bind now is stubbed with it: only a
    # session change re-sends it here (the key comparison has its own unit test).
    monkeypatch.setattr(bd, "_calibration_bind_keys", AsyncMock(return_value=frozenset()))
    service = BackgroundDispatchService()
    monkeypatch.setattr(service, "_ensure_live_connection_before_start", AsyncMock())
    monkeypatch.setattr(service, "_run_swap_macro_if_needed", AsyncMock())
    monkeypatch.setattr(service, "_await_print_response", AsyncMock(return_value="accepted"))
    monkeypatch.setattr(service, "_strict_stagger_refuses", AsyncMock(return_value=False))
    monkeypatch.setattr("backend.app.services.print_scheduler.scheduler.acquire_stagger_slot", AsyncMock())
    options = {"plate_id": plate, "mesh_mode_fast_check": True}
    if owner == "queue":
        monkeypatch.setattr(bd, "background_dispatch", service)
        await PrintScheduler()._dispatch_and_finalize(
            queue_item_id=item_id,
            printer_id=printer_id,
            printer_name=printer.name,
            printer_serial=printer.serial_number,
            dispatch_kind=kind,
            dispatch_source_id=archive_id or library_id,
            dispatch_source_name=source.filename,
            options=options,
            requested_by_user_id=None,
            project_id=None,
            project_line_id=None,
            job_name_short="part",
            swap_events=[],
        )
    else:
        job = PrintDispatchJob(
            id=1,
            kind=kind,
            source_id=archive_id or library_id,
            source_name=source.filename,
            printer_id=printer_id,
            printer_name=printer.name,
            options=options,
            queue_item_id=item_id,
            cleanup_library_after_dispatch=True,
            library_identity=LibraryIdentity.capture(source) if library_id is not None else None,
            # The removal is a delayed write: it is asked again of whoever printed.
            authority=await mint_admin_authority(db_session) if library_id is not None else None,
        )
        await service._run_active_job(job)
        assert job.completion_event.is_set()
        assert bool(job.outcome.get("deferred")) == (not ok), job.outcome
        refused = change in {"upload", "preheat", "calibration"}
        # A direct refusal is a failed dispatch to the batch — the toast closes as
        # "1 failed" instead of spinning on "Starting prints" (spec
        # direct-print-silent-cancel §4.1). A row somebody else took counts nothing.
        # ⚠️ Read off the broadcast, not the service: the batch tallies reset to 0
        # right after it once the batch is empty — which is also why the counters
        # themselves always read 0 here.
        finished = [
            call.args[0]["data"]
            for call in bd.ws_manager.broadcast.await_args_list
            if ((call.args[0].get("data") or {}).get("recent_event") or {}).get("status") == "deferred"
        ]
        if not ok:
            assert [event["failed"] for event in finished] == [1 if refused else 0]
        assert service._batch_failed == 0
        assert service._batch_completed == 0  # No UI batch is registered by this direct wrapper harness.
        if ok:
            assert job.outcome["success"] is True
    if ok:
        from backend.app.services.filament_policy import clear_routing_runtime

        await db_session.refresh(item)
        assert item.status == "printing"
        mqtt._client.publish.assert_called_once()
        command = json.loads(mqtt._client.publish.call_args.args[1])["print"]
        assert command["use_ams"] is False and command["param"] == "Metadata/plate_15.gcode"
        register.assert_called_once()
        assert register.call_args.kwargs["ams_mapping"] == [-1, -1, 254]
        assert json.loads(item.ams_mapping) == [-1, -1, 254]  # the row keeps what was sent
        withdraw.assert_not_called()
        failure.assert_not_awaited()
        # The reconnect happens during the upload, so the pre-start K bind is
        # sent on the NEW session already: the generation it was sent on is
        # recorded, and it is not re-sent (final review I2).
        assert calibrate.await_count == 1
        if owner == "direct" and kind == "print_library_file":
            saved = json.loads(item.filament_routing)
            assert saved["source_identity"]["kind"] == "archive"
            assert saved["source_identity"]["id"] == item.archive_id
            clear_routing_runtime(item)
            assert (await preflight_item(db_session, item, printer_id)).plan.mapping == [-1, -1, 254]
        return
    if change == "delete":
        db_session.expunge(item)
        assert await db_session.get(PrintQueueItem, item_id) is None
    else:
        await db_session.refresh(item)
        assert json.loads(item.ams_mapping) == [0]  # nothing was started, nothing recorded
    if change in {"cancel", "reclaim"}:
        assert item.status == ("cancelled" if change == "cancel" else "printing")
    elif change != "delete":
        assert item.status == ("pending" if owner == "queue" else "failed"), item.error_message
        if owner == "direct":
            assert item.error_message and item.gate_acknowledged is True
        assert (item.archive_id, item.library_file_id) == (archive_id, library_id)
    rows = (await db_session.execute(select(PrintArchive).order_by(PrintArchive.id))).scalars().all()
    execution = [a for a in rows if a.id != archive_id]
    assert len(execution) == 1
    if owner == "direct" and change not in {"cancel", "reclaim", "delete"}:
        # The refusal ENDED the direct attempt: a «Dispatch errors» archive with its class,
        # still never a print (post-rebuild D-R4 row 2).
        from backend.app.utils.failure_reasons import DISPATCH_FAILURE_REASONS

        assert execution[0].status == "failed" and execution[0].failure_reason in DISPATCH_FAILURE_REASONS
    else:
        assert execution[0].status == "cancelled" and execution[0].extra_data["dispatch_aborted"] is True
    assert execution[0].plate_index == 15
    if source_archive:
        await db_session.refresh(source_archive)
        assert source_archive.status == "completed"
    counts = await get_queue_terminal_counts(db_session, queue_id)
    if owner == "direct" and change not in {"cancel", "reclaim", "delete"}:
        assert (counts["completed_count"], counts["failed_count"]) == (0, 1)  # the failed job, no print
    else:
        assert counts["total_count"] == 0
    assert Path(source.file_path).exists()
    assert upload_mock.await_count == 1
    mqtt._client.publish.assert_not_called()
    if owner == "direct" and change in {"upload", "preheat", "calibration"}:
        # Announced once, in words — the silent cancellation of 2026-09-24.
        failure.assert_awaited_once()
        assert failure.await_args.kwargs["reason"] == job.outcome["reason"]["message"]
    else:
        failure.assert_not_awaited()
    register.assert_called_once()
    assert register.call_args.kwargs["ams_mapping"] == [-1, -1, 254]
    withdraw.assert_called_once()
    if change == "reclaim":
        rollback.assert_not_called()
    else:
        rollback.assert_called_with(printer_id)
    if owner == "queue" and change not in {"cancel", "reclaim", "delete"}:
        with pytest.raises(RoutingDeferred):
            await preflight_item(db_session, item, printer_id)


async def test_the_row_keeps_the_mapping_the_printer_was_sent(
    db_session, test_engine, tmp_path, printer_factory, monkeypatch
):
    from types import SimpleNamespace

    from backend.app.services import background_dispatch as bd
    from backend.app.services.background_dispatch import _record_dispatched_mapping

    monkeypatch.setattr(bd, "async_session", async_sessionmaker(test_engine, expire_on_commit=False))
    _source, _printer, queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    started = datetime.now(timezone.utc)
    intent = PrintQueueItem(
        queue_id=queue.id, status="printing", started_at=started, filament_routing="{}", ams_mapping="[0]"
    )
    legacy = PrintQueueItem(
        queue_id=queue.id, status="printing", started_at=started, filament_routing=None, ams_mapping="[0]"
    )
    db_session.add_all([intent, legacy])
    await db_session.commit()

    for row in (intent, legacy):
        # The dispatcher's claim stamp is the value it READ off the row.
        await db_session.refresh(row)
        job = SimpleNamespace(
            queue_item_id=row.id,
            claim_started_at=row.started_at,
            routing_guard=SimpleNamespace(plan=SimpleNamespace(mapping=[1], use_ams=True)),
        )
        await _record_dispatched_mapping(job)
    await db_session.refresh(intent)
    await db_session.refresh(legacy)
    assert json.loads(intent.ams_mapping) == [1]
    assert json.loads(legacy.ams_mapping) == [0]  # a legacy row's mapping IS its pins
