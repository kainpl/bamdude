"""Release an orphan print reservation, never a live or replacement owner."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.app import main
from backend.app.models.printer_queue import PrinterQueue
from backend.app.services import print_state_recovery_store, printer_file_guard as guard
from backend.app.utils.failure_reasons import DISPATCH_NO_ACKNOWLEDGEMENT

FILE = "retry.3mf"


@pytest.fixture
async def held(monkeypatch, printer_factory, archive_factory):
    printer = await printer_factory()
    archive = await archive_factory(
        printer.id,
        filename=FILE,
        status="failed",
        failure_reason=DISPATCH_NO_ACKNOWLEDGEMENT,
        completed_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    state = SimpleNamespace(connected=True, state="IDLE", gcode_file=None, subtask_name=None)
    runtime = {
        "telemetry": {"state": "IDLE", "fresh": True},
        "current": None,
        "admission": None,
        "resolution": False,
        "pending_terminal": False,
        "finishing": 0,
        "owners": {"dispatch_work": False, "dispatch_in_flight": False},
    }
    monkeypatch.setattr(guard.printer_manager, "peek_status", lambda _: (state, 1.0, False))
    monkeypatch.setattr(guard.printer_manager, "current_client_generation", lambda _: 7)
    monkeypatch.setattr(print_state_recovery_store, "runtime_snapshot", lambda _: runtime)
    main.register_expected_print(printer.id, FILE, archive.id, archive_identity=archive.recovery_identity)
    try:
        yield printer, archive, runtime
    finally:
        main.withdraw_expected_print(printer.id, FILE)


@pytest.mark.asyncio
async def test_release_only_the_addressed_reservation(db_session, held):
    printer, archive, _runtime = held
    reservations = await guard.releasable_file_reservations(db_session, printer.id)
    assert len(reservations) == 1
    assert reservations[0]["filename"] == FILE
    assert guard.file_refusal(printer.id, FILE) == guard.EXPECTED_PRINT
    assert await guard.release_file_reservation(db_session, printer.id, archive.id, reservations[0]["revision"])
    assert main.expected_print_archive(printer.id, FILE) is None
    assert main.expected_print_archive(printer.id, FILE.removesuffix(".3mf")) is None
    assert guard.file_refusal(printer.id, FILE) is None
    assert archive.status == "failed"


@pytest.mark.asyncio
async def test_a_new_owner_or_active_dispatch_invalidates_the_old_confirmation(db_session, archive_factory, held):
    printer, archive, runtime = held
    [reservation] = await guard.releasable_file_reservations(db_session, printer.id)
    runtime["owners"]["dispatch_work"] = True
    assert await guard.releasable_file_reservations(db_session, printer.id) == []
    assert not await guard.release_file_reservation(db_session, printer.id, archive.id, reservation["revision"])
    runtime["owners"]["dispatch_work"] = False
    replacement = await archive_factory(printer.id, filename=FILE, status="printing")
    main.register_expected_print(printer.id, FILE, replacement.id, archive_identity=replacement.recovery_identity)
    assert not await guard.release_file_reservation(db_session, printer.id, archive.id, reservation["revision"])
    assert main.expected_print_archive(printer.id, FILE) == replacement.id


@pytest.mark.asyncio
async def test_no_release_when_state_is_stale_or_a_queue_claim_exists(db_session, held):
    printer, archive, runtime = held
    [reservation] = await guard.releasable_file_reservations(db_session, printer.id)
    runtime["telemetry"]["fresh"] = False
    assert await guard.releasable_file_reservations(db_session, printer.id) == []
    runtime["telemetry"]["fresh"] = True
    db_session.add(PrinterQueue(printer_id=printer.id, status="printing"))
    await db_session.flush()
    assert await guard.releasable_file_reservations(db_session, printer.id) == []
    assert not await guard.release_file_reservation(db_session, printer.id, archive.id, reservation["revision"])
    assert main.expected_print_archive(printer.id, FILE) == archive.id


@pytest.mark.asyncio
async def test_no_release_for_a_different_archive_incarnation(db_session, held):
    printer, archive, _runtime = held
    [reservation] = await guard.releasable_file_reservations(db_session, printer.id)
    archive.recovery_identity = "replacement-archive"
    await db_session.flush()
    assert not await guard.release_file_reservation(db_session, printer.id, archive.id, reservation["revision"])
    assert main.expected_print_archive(printer.id, FILE) == archive.id
