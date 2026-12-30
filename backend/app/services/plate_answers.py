"""One short, run-bound completion operation for web and Telegram plate answers."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.models.print_completion_receipt import PrintCompletionReceipt
from backend.app.models.printer import Printer
from backend.app.services.archive_defects import DefectsResult, DefectsWrite, record_defects
from backend.app.services.archive_parts import load_rows
from backend.app.services.archive_write_scope import (
    archive_write_scope,
    load_active_archive_for_write,
    locked_print,
)
from backend.app.services.order_filing import FILING_FORBIDDEN, resolve_link
from backend.app.services.plate_hold import (
    PlateOwnerRequeued,
    StalePlateAnswer,
    answer_by_clearing,
    answer_by_repeating,
    answered_archive_id,
    printer_queue_ids,
    requeued_gate_owner,
    waiting_archive,
    waiting_row,
)
from backend.app.services.queue_ops import claim_lanes
from backend.app.services.queue_source_link import LIBRARY_FILE, plan_link

_printer_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


@dataclass(frozen=True)
class PlateAnswerResult:
    archive: PrintArchive | None
    action: str
    defects: DefectsResult | None = None
    item_id: int | None = None
    already_answered: bool = False


class PlateAnswerAlreadyHandled(StalePlateAnswer):
    """The held run has a receipt for the other completion action."""


class PlateAnswerBusy(StalePlateAnswer):
    """Retryable contention; no part of the plate answer was written."""


class FilingRefused(Exception):
    """A repeat of a print filed under an order that may not be new work under it
    (WS-13 E13 R11): ``status`` 403 without the filing right, 409 for a closed order;
    ``detail`` is the machine-readable refusal. Nothing was written."""

    def __init__(self, status: int, detail: dict):
        super().__init__(detail.get("message", ""))
        self.status = status
        self.detail = detail


class InvalidPlateAssessment(ValueError):
    """A completion card submitted a partial or foreign part assessment."""


def _assessment_payload(result: DefectsResult) -> dict:
    return {
        "defective_count": result.defective_count,
        "parts": [{"id": row.id, "defective": int(row.defective or 0)} for row in result.parts],
        "ledger_refused_parts": result.ledger_refused,
    }


def completion_assessment_snapshot(archive: PrintArchive, rows) -> tuple:
    """The archive facts a completion form is allowed to decide from.

    This intentionally includes attribution and the existing grade as well as
    part ids/quantities.  A Telegram form is a complete snapshot, not the
    archive editor's forgiving PATCH: if any of these facts moved while an
    operator was answering, they reopen against the current plate.
    """
    return (
        archive.status,
        int(archive.quantity or 0),
        archive.library_file_id,
        archive.project_id,
        archive.project_line_id,
        int(archive.defective_count or 0),
        tuple((row.id, int(row.quantity or 0), int(row.defective or 0)) for row in rows),
    )


async def record_completion_assessment(
    db,
    archive: PrintArchive | int,
    write: DefectsWrite,
    *,
    actor_id: int | None = None,
    expected_snapshot: tuple | None = None,
) -> DefectsResult:
    """Persist a complete Telegram assessment without answering the plate gate.

    A defect grade and Clear/Repeat are separate facts.  The latter may happen
    first, later, or never; recording zero just because a plate was cleared
    would falsify the print history.
    """
    archive_id = archive if isinstance(archive, int) else archive.id
    async with archive_write_scope(db, archive_id):
        current = await load_active_archive_for_write(db, archive_id)
        if current is None:
            raise StalePlateAnswer("This print is no longer available for assessment")
        await _validate_completion_assessment(db, current, write, expected_snapshot=expected_snapshot)
        result = await record_defects(db, current, write, actor_id=actor_id)
        receipt = await db.scalar(
            select(PrintCompletionReceipt).where(PrintCompletionReceipt.archive_id == current.id).with_for_update()
        )
        if receipt is None:
            receipt = PrintCompletionReceipt(archive_id=current.id)
            db.add(receipt)
        receipt.assessment = _assessment_payload(result)
        receipt.assessment_at = datetime.now(timezone.utc)
        receipt.assessment_actor_id = actor_id
        return result


async def _validate_completion_assessment(
    db, archive: PrintArchive, write: DefectsWrite, *, expected_snapshot: tuple | None = None
) -> None:
    """Completion submissions are snapshots, unlike the archive editor's PATCH.

    A stale callback must never silently ignore one of its part rows and then
    store a receipt that looks complete.  Legacy clients do not send a gate
    token, so their established partial-PATCH shape stays accepted until they
    refresh; every new, owned completion card sends the complete snapshot.
    """
    rows = await load_rows(db, archive.id)
    if expected_snapshot is not None and completion_assessment_snapshot(archive, rows) != expected_snapshot:
        raise InvalidPlateAssessment("The print changed while this completion assessment was open")
    if not rows:
        if write.parts:
            raise InvalidPlateAssessment("This print has no part rows to assess")
        if write.flat is None or write.flat < 0 or write.flat > int(archive.quantity or 0):
            raise InvalidPlateAssessment("A completion assessment is outside the current printed quantity")
        return
    submitted_ids = [part_id for part_id, _value in write.parts]
    expected_ids = {row.id for row in rows}
    if len(submitted_ids) != len(set(submitted_ids)):
        raise InvalidPlateAssessment("Each printed part may be assessed only once")
    if set(submitted_ids) != expected_ids:
        raise InvalidPlateAssessment("The completion assessment no longer matches this print's parts")
    quantities = {row.id: int(row.quantity or 0) for row in rows}
    if any(value < 0 or value > quantities[part_id] for part_id, value in write.parts):
        raise InvalidPlateAssessment("A completion assessment is outside the current printed quantity")
    if write.flat is not None:
        raise InvalidPlateAssessment("A multipart completion assessment cannot carry a flat defect count")


async def answer_plate_run(
    db,
    *,
    printer_id: int,
    expected_archive_id: int | None,
    action: str,
    defects: DefectsWrite | None = None,
    actor_id: int | None = None,
    expected_gate_token: str | None = None,
    may_file_future: bool = False,
    without_order: bool = False,
    automatic: bool = False,
) -> PlateAnswerResult:
    """Write defects and answer exactly the held run, then release the gate.

    «Repeat» makes a new print of the held row, so a row filed under an order is new
    work under it (WS-13 E13 R11): ``may_file_future`` — the door's own answer to the
    Workshop's filing right (the route's credentials, the Telegram chat's role; this
    service reads no rights) — and an open order, asked after an already accepted
    receipt is returned and before anything is written (:class:`FilingRefused`).
    ``without_order`` is the caller's explicit choice to repeat it without the order:
    only the ROW loses it, the finished print keeps its own.

    The lock is intentionally process-local: BamDude has one scheduler and one
    Telegram poller in this process.  It closes the SQLite read-to-write window;
    the exact archive check remains the database-independent final guard.
    """
    if action not in {"clear", "repeat"}:
        raise ValueError(f"Unsupported plate answer: {action}")

    from backend.app.services import queue_sources
    from backend.app.services.printer_manager import printer_manager

    async with _printer_locks[printer_id], AsyncExitStack() as write_scopes:

        async def enter_guard(scope):
            # A caller that may own SQLite's writer must never wait for a
            # process guard. locked() alone misses an unlocked lock handing off
            # to a queued waiter. With an active SQLite transaction the scope's
            # entry has NO database I/O: it either enters immediately or a zero
            # timeout cancels its first suspension, leaving caller work intact.
            if db.get_bind().dialect.name == "sqlite" and db.in_transaction():
                try:
                    async with asyncio.timeout(0):
                        await write_scopes.enter_async_context(scope)
                except TimeoutError as exc:
                    raise PlateAnswerBusy("This print is being changed; try clearing the plate again") from exc
            else:
                await write_scopes.enter_async_context(scope)

        # A Repeat may put its row back onto captured bytes, which needs the storage
        # guard. It is taken FIRST, before any archive guard: storage -> archive ->
        # lane is the order every writer of both keeps, operator recovery's apply
        # among them, and taking it under the archive (inside ``reusing_sources``)
        # deadlocked against that apply (spec plate-gate-owner-requeue RG-1). Held
        # until the answer's commit, as the re-arm's own guard always was.
        if action == "repeat":
            await enter_guard(queue_sources.storage_mutation())

        # The footprint, read before any guard (G03 B, A21, r6 H6): the archive this answer is about -- the
        # expected one, else the armed gate's own, else a legacy gate's waiting row's -- the printer's queues and,
        # for a Repeat, the archive its routing intent names (R17). Then the printer's lanes after those archives
        # (storage -> archive -> lane), and SQLite's writer, before the receipt, the gate and the rows are read.
        # No path locks the printer row and then waits for an archive's guard.
        fresh = not db.in_transaction()
        gate_owner = None
        if expected_archive_id is not None:
            answered = expected_archive_id
        else:
            gate_owner = await db.scalar(
                select(Printer.awaiting_plate_clear_archive_id).where(
                    Printer.id == printer_id, Printer.awaiting_plate_clear.is_(True)
                )
            )
            answered = gate_owner if gate_owner is not None else await answered_archive_id(db, printer_id)
        queues = await printer_queue_ids(db, printer_id)
        guarded = {answered} - {None}
        if action == "repeat":
            held = await waiting_row(db, printer_id)
            plan = plan_link(held) if held is not None else None
            if plan is not None and plan.needs_parent and plan.candidate.kind != LIBRARY_FILE:
                guarded.add(plan.candidate.id)
        if fresh:
            await db.commit()  # the footprint read ends before the guards

        async def printer_first(session):
            # PostgreSQL: the printer row is an early row, before the database guards -- the order printer deletion
            # (its printer row, then the lanes) and an archive's deletion (its gate printers, then the guards) keep.
            # Taken under the lanes instead, it met a printer deletion holding the row and waiting for the lane:
            # 40P01 (G03 B, found by TA26). NO KEY UPDATE: the answer writes only the gate's columns. SQLite: the
            # writer that claim_lanes takes next serialises it.
            if session.get_bind().dialect.name == "postgresql":
                await session.execute(
                    select(Printer.id).where(Printer.id == printer_id).with_for_update(key_share=True)
                )

        await enter_guard(claim_lanes(db, queues, archive_ids=sorted(guarded), before_db=printer_first))
        if await printer_queue_ids(db, printer_id) != queues:
            raise PlateAnswerBusy("This print is being changed; try clearing the plate again")
        # A fresh manual Clear can answer a physical gate even if its print was
        # trashed. It cannot grade or repeat the deleted print, and an addressed
        # completion card must still be refused.
        manual_gate_owner = (
            gate_owner
            if action == "clear" and not automatic and expected_gate_token is None and defects is None
            else None
        )

        # Receipt lookup happens only inside the same write transaction as the
        # gate mutation. A retry cannot observe half of a previous answer.
        if expected_archive_id is not None:
            receipt = await db.scalar(
                select(PrintCompletionReceipt)
                .where(PrintCompletionReceipt.archive_id == expected_archive_id)
                .with_for_update()
            )
            if receipt is not None and receipt.plate_action is not None:
                if receipt.plate_action != action:
                    raise PlateAnswerAlreadyHandled("This completed print was already answered differently")
                archive = await load_active_archive_for_write(db, expected_archive_id)
                return PlateAnswerResult(
                    archive=archive,
                    action=action,
                    item_id=receipt.rearmed_queue_item_id,
                    already_answered=True,
                )

        # PostgreSQL locks the durable gate as well as this process's normal
        # one-printer operation. SQLite already owns the writer at this point.
        printer = await db.scalar(
            select(Printer)
            .where(Printer.id == printer_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        # The gate still names the archive the footprint read and the answer entered with (r6 H6).
        if gate_owner is not None and (
            printer is None or not printer.awaiting_plate_clear or printer.awaiting_plate_clear_archive_id != gate_owner
        ):
            raise StalePlateAnswer("This completion card no longer owns the printer's plate-clear gate")
        archive = await waiting_archive(db, printer_id, include_trashed=manual_gate_owner is not None)
        if archive is not None and archive.deleted_at is not None and manual_gate_owner is not None:
            archive = await locked_print(
                db,
                manual_gate_owner,
                select(PrintArchive)
                .where(
                    PrintArchive.id == manual_gate_owner,
                    PrintArchive.printer_id == printer_id,
                    PrintArchive.deleted_at.is_not(None),
                    PrintArchive.status.in_(("completed", "cancelled", "failed")),
                )
                .with_for_update()
                .execution_options(populate_existing=True),
            )
        if archive is not None and archive.id not in guarded:
            # Another print than the footprint read: never its guard taken late, under the printer row.
            raise StalePlateAnswer("This completion card is no longer current for this printer")
        if archive is not None and archive.deleted_at is None:
            # Held whoever asks: a receipt of the order writes on the print what it takes, and the defects are
            # recorded before that or after it (``print_pieces``).
            archive = await load_active_archive_for_write(db, archive.id)
        if (
            archive is None
            and printer is not None
            and printer.awaiting_plate_clear
            and printer.awaiting_plate_clear_archive_id is not None
        ):
            # The gate's own row is back in the queue (a Retry before the doors refused it):
            # say so instead of "this card is stale", and change nothing (spec plate-gate-owner-requeue C).
            requeued = await requeued_gate_owner(db, printer_id, printer.awaiting_plate_clear_archive_id)
            if requeued is not None:
                raise PlateOwnerRequeued(requeued)
        if expected_archive_id is not None and (archive is None or archive.id != expected_archive_id):
            raise StalePlateAnswer("This completion card is no longer current for this printer")
        if printer is not None and printer.awaiting_plate_clear_archive_id is not None:
            if archive is None or printer.awaiting_plate_clear_archive_id != archive.id:
                raise StalePlateAnswer("This completion card no longer owns the printer's plate-clear gate")
            if expected_gate_token is not None and expected_gate_token != printer.awaiting_plate_clear_token:
                raise StalePlateAnswer("This completion card has expired")
        if archive is None and defects is not None:
            raise StalePlateAnswer("No finished print is waiting on this printer")

        if action == "repeat" and not without_order:
            held_row = await waiting_row(db, printer_id)
            if held_row is not None and (held_row.project_id is not None or held_row.project_line_id is not None):
                if not may_file_future:
                    raise FilingRefused(403, FILING_FORBIDDEN)
                try:
                    await resolve_link(db, held_row.project_id, held_row.project_line_id)
                except HTTPException as refused:
                    raise FilingRefused(refused.status_code, refused.detail) from refused

        defects_result = None
        if defects is not None:
            if archive is None:
                raise StalePlateAnswer("No finished print is waiting on this printer")
            if expected_gate_token is not None:
                await _validate_completion_assessment(db, archive, defects)
            defects_result = await record_defects(db, archive, defects, actor_id=actor_id)

        async with AsyncExitStack() as source_guards:
            item_id = None
            if action == "clear":
                await answer_by_clearing(db, printer_id, expected_archive_id=expected_archive_id, commit=False)
            else:
                row = await answer_by_repeating(
                    db,
                    printer_id,
                    expected_archive_id=expected_archive_id,
                    commit=False,
                    source_guards=source_guards,
                    storage_held=True,
                    held_archives=guarded,
                )
                if row is None:
                    raise StalePlateAnswer("No finished print is waiting on this printer")
                if without_order:
                    row.project_id = None
                    row.project_line_id = None
                item_id = row.id

            receipt = None
            if archive is not None:
                receipt = await db.scalar(
                    select(PrintCompletionReceipt).where(PrintCompletionReceipt.archive_id == archive.id)
                )
                if receipt is None:
                    receipt = PrintCompletionReceipt(archive_id=archive.id)
                    db.add(receipt)
                if defects_result is not None:
                    receipt.assessment = _assessment_payload(defects_result)
                    receipt.assessment_at = datetime.now(timezone.utc)
                    receipt.assessment_actor_id = actor_id
                receipt.plate_action = action
                receipt.plate_action_at = datetime.now(timezone.utc)
                receipt.plate_action_actor_id = actor_id
                receipt.gate_token = printer.awaiting_plate_clear_token if printer is not None else None
                receipt.rearmed_queue_item_id = item_id
                if action == "clear":
                    # Keep provenance with the finished run, in the same commit
                    # as its receipt. Manual answers also work without auth.
                    archive.extra_data = {
                        **(archive.extra_data or {}),
                        "plate_clear_source": "automatic" if automatic else "manual",
                    }

            # Clear exactly the gate that was just answered in the same commit as
            # the receipt and queue mutation.  Legacy ownerless gates remain
            # supported, but never acquire a guessed archive owner.
            if printer is not None:
                printer.awaiting_plate_clear = False
                printer.awaiting_plate_clear_archive_id = None
                printer.awaiting_plate_clear_token = None

            await db.commit()

    # The scheduler may run only after the database says which held row was answered -- and then at once.
    from backend.app.services.print_scheduler import scheduler

    printer_manager.confirm_awaiting_plate_clear_released(printer_id)
    scheduler.wake()
    if action == "repeat" and item_id is not None and not automatic:
        from backend.app.services.queue_add_effects import announce_printer_queue_item

        await announce_printer_queue_item(item_id)
    return PlateAnswerResult(archive=archive, action=action, defects=defects_result, item_id=item_id)
