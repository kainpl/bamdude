"""Only the Retry of the very same queue row may reclaim an unacknowledged start."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app import main
from backend.app.services import background_dispatch, printer_file_guard as guard
from backend.app.utils.failure_reasons import DISPATCH_ACCEPTED_NOT_STARTED, DISPATCH_NO_ACKNOWLEDGEMENT
from backend.tests.integration.test_reprint_creates_new_archive import run_reprint

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

FILE = "retry.3mf"


@pytest.fixture
async def held(monkeypatch, printer_factory, archive_factory):
    printer = await printer_factory()
    identity = str(uuid4())
    holder = await archive_factory(
        printer.id,
        filename=FILE,
        queue_item_identity=identity,
        status="failed",
        failure_reason=DISPATCH_NO_ACKNOWLEDGEMENT,
        completed_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    own = await archive_factory(printer.id, filename=FILE, queue_item_identity=identity, status="printing")
    state = SimpleNamespace(connected=True, state="IDLE", gcode_file=None, subtask_name=None)
    monkeypatch.setattr(guard.printer_manager, "peek_status", lambda _: (state, 1.0, False))
    main.register_expected_print(printer.id, FILE, holder.id, archive_identity=holder.recovery_identity)
    try:
        yield printer.id, holder, own, state
    finally:
        main.withdraw_expected_print(printer.id, FILE)


@pytest.mark.parametrize("in_trash", [False, True])
async def test_retry_takes_back_every_name_variant(db_session, held, in_trash):
    printer_id, holder, own, _ = held
    if in_trash:
        holder.deleted_at = holder.completed_at
        await db_session.flush()
    assert guard.file_refusal(printer_id, FILE, own_archive_id=own.id) == guard.EXPECTED_PRINT
    assert await guard.release_own_unacknowledged(db_session, printer_id, FILE, own.id) == holder.id
    for name in (FILE, "retry", "retry.gcode"):
        assert main.expected_print_archive(printer_id, name) is None
    assert guard.file_refusal(printer_id, FILE, own_archive_id=own.id) is None


@pytest.mark.parametrize(
    "case", ["different_row", "no_lineage", "accepted", "printing", "unfinished", "own", "missing"]
)
async def test_unproven_or_unrelated_holder_stays(db_session, held, case):
    printer_id, holder, own, _ = held
    if case == "different_row":
        own.queue_item_identity = str(uuid4())
    elif case == "no_lineage":
        holder.queue_item_identity = own.queue_item_identity = None
    elif case == "accepted":
        holder.failure_reason = DISPATCH_ACCEPTED_NOT_STARTED
    elif case == "printing":
        holder.status = "printing"
    elif case == "unfinished":
        holder.completed_at = None
    await db_session.flush()
    target = {"own": holder.id, "missing": -1}.get(case, own.id)
    assert await guard.release_own_unacknowledged(db_session, printer_id, FILE, target) is None
    assert main.expected_print_archive(printer_id, FILE) == holder.id
    assert guard.file_refusal(printer_id, FILE, own_archive_id=own.id) == guard.EXPECTED_PRINT


@pytest.mark.parametrize("case", ["stale", "disconnected", "RUNNING", "PAUSE", "PREPARE", "unknown"])
async def test_only_fresh_safe_observations_allow_takeover(db_session, held, monkeypatch, case):
    printer_id, holder, own, state = held
    if case == "stale":
        monkeypatch.setattr(guard.printer_manager, "peek_status", lambda _: (state, 1.0, True))
    elif case == "disconnected":
        state.connected = False
    else:
        state.state = case
    assert await guard.release_own_unacknowledged(db_session, printer_id, FILE, own.id) is None
    assert main.expected_print_archive(printer_id, FILE) == holder.id


@pytest.mark.parametrize("change", ["late_start", "replacement"])
async def test_recheck_after_archive_read(db_session, held, monkeypatch, change):
    printer_id, holder, own, state = held
    execute = db_session.execute

    async def changed(*args, **kwargs):
        result = await execute(*args, **kwargs)
        if change == "late_start":
            state.state = "RUNNING"
        else:
            main.register_expected_print(printer_id, FILE, own.id, archive_identity=own.recovery_identity)
        return result

    monkeypatch.setattr(db_session, "execute", changed)
    assert await guard.release_own_unacknowledged(db_session, printer_id, FILE, own.id) is None
    assert main.expected_print_archive(printer_id, FILE) == (holder.id if change == "late_start" else own.id)


@pytest.mark.parametrize("from_library", [False, True])
async def test_dispatch_checks_takeover_after_observation_before_first_file_gate(
    db_session, test_engine, tmp_path, monkeypatch, printer_factory, from_library
):
    events = []
    wait = background_dispatch._FileGate.wait_until_observed
    refusal = guard.file_refusal

    async def observed(gate):
        result = await wait(gate)
        events.append("observed")
        return result

    async def takeover(db, printer_id, filename, own_archive_id):
        events.append((printer_id, filename, own_archive_id))

    def checked(*args, **kwargs):
        events.append("checked")
        return refusal(*args, **kwargs)

    monkeypatch.setattr(background_dispatch._FileGate, "wait_until_observed", observed)
    monkeypatch.setattr(guard, "release_own_unacknowledged", takeover)
    monkeypatch.setattr(guard, "file_refusal", checked)
    ran = await run_reprint(db_session, test_engine, tmp_path, monkeypatch, printer_factory, from_library=from_library)
    job = ran["job"]
    assert job.execution_archive_id is not None
    assert events[:3] == ["observed", (job.printer_id, "source.3mf", job.execution_archive_id), "checked"]
    assert ran["upload"].await_count == 1
