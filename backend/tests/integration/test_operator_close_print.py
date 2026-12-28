"""Operator close through HTTP and cancellation, with real database writers."""

import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import Session

from backend.app.models.print_state_recovery_action import PrintStateRecoveryAction
from backend.app.services import (
    print_state_recovery_preview as tokens,
    print_state_recovery_store as store,
    runtime_context_release,
    usage_tracker,
)
from backend.app.services.print_run_binding import bind_print_run, current_print_run
from backend.app.services.printer_manager import printer_manager
from backend.tests.integration.test_print_state_recovery import prepare_stuck_print
from backend.tests.unit.services.test_terminal_queue_repair import telemetry  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.mark.parametrize(
    "state,outcome,status",
    [
        ("IDLE", "interrupted", "failed"),
        ("IDLE", "unknown", "cancelled"),
        ("FAILED", "interrupted", "failed"),
        ("FINISH", "completed", "completed"),
        ("IDLE", "completed", "completed"),
    ],
)
async def test_operator_close_http_preserves_history_and_gate(
    async_client, db_session, printer_factory, archive_factory, telemetry, monkeypatch, state, outcome, status
):
    telemetry.state = state
    (printer, queue, archive, item, pending), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch
    )
    await async_client.get("/api/v1/system/print-state-issues")
    tick[0] += 11
    path = f"/api/v1/system/printers/{printer.id}/print-state"
    preview = await async_client.post(
        path + "/preview",
        json={
            "kind": "item",
            "target_id": item.id,
            "action": "close_interrupted_print",
            "confirmed_idle": True,
            "operator_outcome": outcome,
        },
    )
    assert preview.status_code == 200, preview.text
    request = {"preview_token": preview.json()["preview_token"], "confirmed": True}
    applied = await async_client.post(path + "/apply", json=request)
    assert applied.status_code == 200, applied.text
    repeated = await async_client.post(path + "/apply", json=request)
    assert applied.json()["context_released"] is True
    assert repeated.status_code == 200
    assert repeated.json() == {key: value for key, value in applied.json().items() if key != "context_released"}
    history = await async_client.get(path + "/history")
    assert history.status_code == 200
    assert history.json()["actions"][0]["operator_outcome"] == outcome
    assert "context_released" not in history.json()["actions"][0]
    for row in (printer, queue, archive, item, pending):
        await db_session.refresh(row)
    assert archive.status == item.status == status
    if outcome == "completed":
        assert archive.failure_reason is None and item.error_code is None
        assert not archive.extra_data.get("recovered_outcome_uncertain")
    assert queue.is_paused and queue.current_item_id is None
    assert printer.awaiting_plate_clear_token == "existing-gate"
    assert pending.status == "pending"
    # A success is the printer's print; a stop nobody measured is settled and adds nothing.
    assert archive.printer_counted and printer.print_count == (outcome == "completed")


async def test_a_confirmed_success_is_counted_and_releases_older_failures(
    async_client, db_session, printer_factory, archive_factory, telemetry, monkeypatch
):
    """As at every other completed close: the older failures stop gating the queue for good, the printer's
    maintenance counters take the print once, and the shelf's row names the person who confirmed it."""
    from unittest.mock import AsyncMock

    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.services import part_stock
    from backend.app.services.previous_print_gate import previous_print_succeeded

    follow = AsyncMock(wraps=part_stock.follow_status_change)
    monkeypatch.setattr(part_stock, "follow_status_change", follow)
    (printer, queue, archive, item, _), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch
    )
    archive.filament_used_grams = 12.5
    older = PrintQueueItem(queue_id=queue.id, status="failed", position=99, completed_at=datetime(2026, 1, 1))
    db_session.add(older)
    await db_session.commit()
    telemetry.state = "FINISH"
    await async_client.get("/api/v1/system/print-state-issues")
    tick[0] += 11
    path = f"/api/v1/system/printers/{printer.id}/print-state"
    preview = await async_client.post(
        path + "/preview",
        json={
            "kind": "item",
            "target_id": item.id,
            "action": "close_interrupted_print",
            "confirmed_idle": True,
            "operator_outcome": "completed",
        },
    )
    assert preview.status_code == 200, preview.text
    request = {"preview_token": preview.json()["preview_token"], "confirmed": True}
    for _ in range(2):
        assert (await async_client.post(path + "/apply", json=request)).status_code == 200
    for row in (printer, archive, item, older):
        await db_session.refresh(row)
    assert older.status == "failed" and older.gate_acknowledged
    assert archive.printer_counted and (printer.print_count, printer.filament_grams_total) == (1, 12.5)
    assert isinstance(follow.await_args.kwargs["created_by"], int)
    await db_session.delete(item)
    await db_session.commit()
    assert await previous_print_succeeded(db_session, printer.id)


async def test_a_failed_count_leaves_the_close_standing(
    async_client, db_session, printer_factory, archive_factory, telemetry, monkeypatch
):
    """The counters are a consequence of the close, never a condition of it: a restart counts what is owed."""
    from unittest.mock import AsyncMock

    from backend.app.services import printer_counters

    monkeypatch.setattr(printer_counters, "_take", AsyncMock(side_effect=RuntimeError("synthetic")))
    (printer, _, archive, item, _), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch
    )
    await async_client.get("/api/v1/system/print-state-issues")
    tick[0] += 11
    preview = await _preview_close(async_client, printer, item)
    response = await async_client.post(
        f"/api/v1/system/printers/{printer.id}/print-state/apply",
        json={"preview_token": preview.json()["preview_token"], "confirmed": True},
    )
    assert response.status_code == 200, response.text
    await db_session.refresh(archive)
    assert archive.status == "failed" and not archive.printer_counted


async def test_confirming_output_requires_archive_update(
    async_client, db_session, printer_factory, archive_factory, telemetry, monkeypatch
):
    (printer, _, _, item, _), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch, with_context=False
    )
    telemetry.state = "FAILED"
    made = await async_client.post(
        "/api/v1/api-keys/",
        json={"name": "queue", "can_queue": True, "can_control_printer": True, "can_manage_archives": False},
    )
    assert made.status_code == 200
    async_client.headers.pop("Authorization", None)
    async_client.headers["X-API-Key"] = made.json()["key"]
    path = "/api/v1/system/print-state-issues"
    await async_client.get(path)
    tick[0] += 11
    issues = (await async_client.get(path)).json()["issues"]
    row = next(r for r in issues if r["kind"] == "item" and r["item_id"] == item.id)
    assert row["actions"] == ["close_interrupted_print"]
    assert row["can_confirm_completed"] is False
    response = await async_client.post(
        f"/api/v1/system/printers/{printer.id}/print-state/preview",
        json={
            "kind": "item",
            "target_id": item.id,
            "action": "close_interrupted_print",
            "confirmed_idle": True,
            "operator_outcome": "completed",
        },
    )
    assert response.status_code == 403
    assert (await _preview_close(async_client, printer, item)).status_code == 200


async def _preview_close(async_client, printer, item):
    return await async_client.post(
        f"/api/v1/system/printers/{printer.id}/print-state/preview",
        json={
            "kind": "item",
            "target_id": item.id,
            "action": "close_interrupted_print",
            "confirmed_idle": True,
            "operator_outcome": "interrupted",
        },
    )


async def test_a_stopped_print_of_a_swap_printer_can_be_closed(
    async_client, db_session, printer_factory, archive_factory, telemetry, monkeypatch
):
    """The macros dispatch asked for AFTER the print are no debt of a print that never completed.

    The list is written at dispatch and removed by the completion handler, so it stood on every stopped print
    of a swap-mode printer and vetoed the only close the operator has: the queue stayed blocked until a restart.
    """
    (printer, queue, archive, item, pending), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch
    )
    archive.extra_data = {**(archive.extra_data or {}), "swap_macro_events_pending": ["swap_mode_change_table"]}
    await db_session.commit()
    await async_client.get("/api/v1/system/print-state-issues")
    tick[0] += 11

    preview = await _preview_close(async_client, printer, item)
    assert preview.status_code == 200, preview.text
    applied = await async_client.post(
        f"/api/v1/system/printers/{printer.id}/print-state/apply",
        json={"preview_token": preview.json()["preview_token"], "confirmed": True},
    )
    assert applied.status_code == 200, applied.text

    for row in (queue, archive, item):
        await db_session.refresh(row)
    assert archive.status == item.status == "failed"
    assert "swap_macro_events_pending" not in archive.extra_data
    assert archive.extra_data["operator_interrupted_print"]["swap_macros_not_run"] == ["swap_mode_change_table"]
    assert queue.is_paused and queue.current_item_id is None


@pytest.mark.parametrize("stage", ["owed", "attempted", "failed"])
async def test_a_swap_claim_still_refuses_the_close(
    async_client, db_session, printer_factory, archive_factory, telemetry, monkeypatch, stage
):
    """A claim is a fact about a command that was owed or sent, not a request: it keeps its veto."""
    (printer, _queue, archive, item, _pending), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch
    )
    archive.extra_data = {
        **(archive.extra_data or {}),
        "bamdude_terminal_effects": {"swap_change_table": {"stage": stage}},
    }
    await db_session.commit()
    await async_client.get("/api/v1/system/print-state-issues")
    tick[0] += 11

    preview = await _preview_close(async_client, printer, item)

    assert preview.status_code == 409, preview.text
    await db_session.refresh(archive)
    assert archive.status == "printing"


async def test_cancelled_request_does_not_detach_operator_close(
    db_session, test_engine, printer_factory, archive_factory, telemetry, monkeypatch
):
    (printer, queue, archive, item, _), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch
    )
    await store.list_issues(db_session, None)
    tick[0] += 11
    preview = await store.make_preview(
        db_session,
        printer.id,
        "item",
        item.id,
        "close_interrupted_print",
        "user:1",
        confirmed_idle=True,
        operator_outcome="interrupted",
    )
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def recheck(_action, _db):
        nonlocal calls
        calls += 1
        if calls == 2:
            entered.set()
            await release.wait()

    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    payload = tokens.verify(preview["preview_token"])
    waiter = asyncio.create_task(store.apply_preview(factory, payload, "user:1", "Operator", recheck=recheck))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        owned = set(store._runtime_operations)
        assert len(owned) == 1
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert all(not operation.done() for operation in owned)
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*store._runtime_operations), 5)
        if not waiter.done():
            await waiter
    for row in (queue, archive, item):
        await db_session.refresh(row)
    assert queue.is_paused and queue.current_item_id is None
    assert archive.status == item.status == "failed"
    assert await db_session.scalar(select(func.count()).select_from(PrintStateRecoveryAction)) == 1
    result = await store.apply_preview(factory, payload, "user:1", "Operator")
    assert result["id"] == payload["nonce"]


@pytest.mark.parametrize("with_context", [True, False])
@pytest.mark.parametrize("session_owner", ["closed", "successor", "unstamped"])
async def test_close_drops_only_its_usage_session_after_commit(
    db_session, test_engine, printer_factory, archive_factory, telemetry, monkeypatch, with_context, session_owner
):
    (printer, _, archive, item, _), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch, with_context=with_context
    )
    identity = {"closed": archive.recovery_identity, "successor": "another-execution", "unstamped": None}[session_owner]
    session = usage_tracker.PrintSession(printer.id, "stopped", datetime.now(timezone.utc), archive_identity=identity)
    monkeypatch.setattr(usage_tracker, "_active_sessions", {printer.id: session, -1: session})
    # Durable start evidence stays with its owner, not this process-only cleanup.
    await usage_tracker.persist_session(db_session, session)
    await store.list_issues(db_session, None)
    tick[0] += 11
    preview = await store.make_preview(
        db_session,
        printer.id,
        "item",
        item.id,
        "close_interrupted_print",
        "user:1",
        confirmed_idle=True,
        operator_outcome="interrupted",
    )

    class CommitProof(Session):
        pass

    @event.listens_for(CommitProof, "after_commit")
    def before_release(_session):
        assert usage_tracker._active_sessions[printer.id] is session

    factory = async_sessionmaker(test_engine, expire_on_commit=False, sync_session_class=CommitProof)
    result = await store.apply_preview(factory, tokens.verify(preview["preview_token"]), "user:1", "Operator")
    assert result["context_released"] is True
    assert (printer.id in usage_tracker._active_sessions) == (session_owner != "closed")
    assert usage_tracker._active_sessions[-1] is session
    if session_owner != "closed":
        assert usage_tracker._active_sessions[printer.id] is session
    from backend.app.models.active_print_session import ActivePrintSession
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    assert (await db_session.get(ActivePrintSession, printer.id)).archive_identity == identity
    assert await db_session.scalar(select(func.count()).select_from(SpoolUsageHistory)) == 0


@pytest.mark.parametrize("release", ["error", "refused", "successor"])
async def test_postcommit_release_failure_does_not_hide_committed_close(
    async_client, db_session, test_engine, printer_factory, archive_factory, telemetry, monkeypatch, caplog, release
):
    (printer, _, archive, item, _), tick = await prepare_stuck_print(
        db_session, printer_factory, archive_factory, monkeypatch
    )
    session = usage_tracker.PrintSession(
        printer.id, "stopped", datetime.now(timezone.utc), archive_identity=archive.recovery_identity
    )
    sessions = {printer.id: session}
    monkeypatch.setattr(usage_tracker, "_active_sessions", sessions)
    await store.list_issues(db_session, None)
    tick[0] += 11
    path = f"/api/v1/system/printers/{printer.id}/print-state"
    preview = await async_client.post(
        path + "/preview",
        json={
            "kind": "item",
            "target_id": item.id,
            "action": "close_interrupted_print",
            "confirmed_idle": True,
            "operator_outcome": "interrupted",
        },
    )
    assert preview.status_code == 200, preview.text
    held = current_print_run(printer_manager, printer.id)
    calls = []

    def unavailable(*_args):
        calls.append(True)
        if release == "error":
            raise RuntimeError("secret diagnostic must not escape")
        return False

    if release == "successor":

        class CommitSuccessor(Session):
            pass

        @event.listens_for(CommitSuccessor, "after_commit")
        def install_successor(_session):
            bind_print_run(printer_manager, printer_id=printer.id, archive_id=archive.id + 1000, listed=True)
            sessions[printer.id] = usage_tracker.PrintSession(
                printer.id, "new", datetime.now(timezone.utc), archive_identity="new-execution"
            )

        factory = async_sessionmaker(test_engine, expire_on_commit=False, sync_session_class=CommitSuccessor)
        payload = tokens.verify(preview.json()["preview_token"])
        result = await store.apply_preview(factory, payload, payload["actor"], "Local operator")
        assert current_print_run(printer_manager, printer.id).archive_id == archive.id + 1000
        assert sessions[printer.id].archive_identity == "new-execution"
    else:
        monkeypatch.setattr(runtime_context_release, "release", unavailable)
        request = {"preview_token": preview.json()["preview_token"], "confirmed": True}
        applied = await async_client.post(path + "/apply", json=request)
        assert applied.status_code == 200, applied.text
        result = applied.json()
        repeated = await async_client.post(path + "/apply", json=request)
        assert repeated.status_code == 200
        assert "context_released" not in repeated.json()
        assert calls == [True]  # Replay never attempts another release.
        assert current_print_run(printer_manager, printer.id) is held
        assert sessions[printer.id] is session
    assert result["context_released"] is False
    assert "secret diagnostic" not in caplog.text
    if release == "error":
        assert "context release unavailable" in caplog.text and "RuntimeError" in caplog.text
    for row in (archive, item):
        await db_session.refresh(row)
        assert row.status == "failed"
    audit = await db_session.get(PrintStateRecoveryAction, result["id"])
    assert "context_released" not in audit.result
    assert await db_session.scalar(select(func.count()).select_from(PrintStateRecoveryAction)) == 1
