"""API routes for printer queue management."""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import in_request_scope, request_printer_scope
from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.user import User
from backend.app.schemas.printer_location import PrinterLocationOut
from backend.app.schemas.printer_queue import (
    AcknowledgeFailureResponse,
    PrinterQueueResponse,
    PrinterQueueUpdate,
    QueueStatusRow,
    QueueStatusSummary,
)
from backend.app.schemas.printer_tag import PrinterTagOut
from backend.app.services import archive_listing, plate_changer
from backend.app.services.previous_print_gate import (
    acknowledge_newest_failure,
    blocking_failure_queue_ids,
    failure_blocks,
)
from backend.app.services.queue_counters import get_queue_terminal_counts
from backend.app.services.queue_status import effective_queue_state

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/queues", tags=["queues"])


def _to_response(
    queue: PrinterQueue, terminal_counts: dict[str, int], *, previous_print_failed: bool = False
) -> PrinterQueueResponse:
    printer = queue.printer
    counts_plates = printer is not None and plate_changer.counts(printer)
    return PrinterQueueResponse(
        id=queue.id,
        printer_id=queue.printer_id,
        printer_name=queue.printer.name if queue.printer else None,
        printer_model=queue.printer.model if queue.printer else None,
        printer_location=(PrinterLocationOut.from_location(queue.printer.location) if queue.printer else None),
        printer_tags=[PrinterTagOut.model_validate(tag) for tag in queue.printer.tags] if queue.printer else [],
        status=queue.status,
        is_paused=queue.is_paused,
        auto_distribute_eligible=queue.auto_distribute_eligible,
        last_activity_at=queue.last_activity_at,
        current_item_id=queue.current_item_id,
        pending_count=queue.pending_count,
        completed_count=terminal_counts.get("completed_count", 0),
        failed_count=terminal_counts.get("failed_count", 0),
        cancelled_count=terminal_counts.get("cancelled_count", 0),
        skipped_count=queue.skipped_count,
        total_count=terminal_counts.get("total_count", 0),
        previous_print_failed=previous_print_failed,
        # The dispatch's own rule, read from the loaded printer row: the queue waits until a person refills it.
        plate_changer_empty=counts_plates and plate_changer.is_empty(printer),
        plate_capacity=printer.plate_capacity if counts_plates else None,
        created_at=queue.created_at,
        updated_at=queue.updated_at,
    )


async def _bulk_terminal_counts(db: AsyncSession, queue_ids: list[int]) -> dict[int, dict[str, int]]:
    """Compute terminal archive counters for every queue in one query.

    Replaces the cached ``completed_count``/``failed_count``/``cancelled_count``/
    ``total_count`` columns dropped in m019 — queue terminal state now lives
    on ``print_archives.queue_id`` and is aggregated at read time. Counts what
    :func:`get_queue_terminal_counts` counts for one queue: no aborted dispatch,
    no calibration print's row (``archive_listing``).
    """
    if not queue_ids:
        return {}

    result = await db.execute(
        select(PrintArchive.queue_id, PrintArchive.status, func.count())
        .where(func.coalesce(PrintArchive.extra_data["dispatch_aborted"].as_boolean(), False).is_(False))
        .where(PrintArchive.queue_id.in_(queue_ids))
        .where(archive_listing.listed_archive_clause())
        .group_by(PrintArchive.queue_id, PrintArchive.status)
    )
    by_queue: dict[int, dict[str, int]] = {qid: {} for qid in queue_ids}
    for qid, status, count in result.all():
        if qid is None:
            continue
        by_queue.setdefault(qid, {})[status] = int(count or 0)

    counts_by_queue: dict[int, dict[str, int]] = {}
    for qid, by_status in by_queue.items():
        completed = by_status.get("completed", 0)
        failed = by_status.get("failed", 0)
        # Treat the whole failure family as "cancelled" for the legacy split;
        # a dedicated failure breakdown still lives under ``failed_count``.
        cancelled = by_status.get("cancelled", 0) + by_status.get("aborted", 0) + by_status.get("stopped", 0)
        total = sum(by_status.values())
        counts_by_queue[qid] = {
            "completed_count": completed,
            "failed_count": failed,
            "cancelled_count": cancelled,
            "total_count": total,
        }
    return counts_by_queue


@router.get("/", response_model=list[PrinterQueueResponse])
async def list_queues(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_READ),
):
    """List all printer queues with status and counters."""
    from sqlalchemy.orm import selectinload

    # Exclude archived printers' queues — an archived printer disappears from
    # the whole app, so its queue card must not linger in the queue view.
    result = await db.execute(
        select(PrinterQueue)
        .join(Printer, Printer.id == PrinterQueue.printer_id)
        .where(Printer.archived.is_(False))
        .options(selectinload(PrinterQueue.printer))
        .order_by(Printer.name, PrinterQueue.id)
    )
    queues = [q for q in result.scalars().all() if in_request_scope(request, q.printer_id)]
    counts_by_queue = await _bulk_terminal_counts(db, [q.id for q in queues])
    # One query for the whole list: which printers' newest finished print is an unacknowledged failure.
    failed_queues = await blocking_failure_queue_ids(db, [q.id for q in queues])
    return [_to_response(q, counts_by_queue.get(q.id, {}), previous_print_failed=q.id in failed_queues) for q in queues]


@router.get("/status-summary", response_model=QueueStatusSummary)
async def queue_status_summary(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_READ),
):
    query = (
        select(PrinterQueue.id, PrinterQueue.printer_id, PrinterQueue.status, PrinterQueue.is_paused)
        .join(Printer, Printer.id == PrinterQueue.printer_id)
        .where(Printer.archived.is_(False))
        .order_by(PrinterQueue.id)
    )
    scope = request_printer_scope(request)
    if scope is not None:
        query = query.where(PrinterQueue.printer_id.in_(scope))
    rows = [
        QueueStatusRow(
            queue_id=qid,
            printer_id=pid,
            status=status,
            is_paused=paused,
            effective_state=effective_queue_state(status, paused),
        )
        for qid, pid, status, paused in (await db.execute(query)).all()
    ]
    states = {row.effective_state for row in rows}
    return QueueStatusSummary(
        queues=rows, attention="error" if "error" in states else "paused" if "paused" in states else "none"
    )


@router.get("/{queue_id}", response_model=PrinterQueueResponse)
async def get_queue(
    queue_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_READ),
):
    """Get a specific printer queue."""
    from sqlalchemy.orm import selectinload

    result = await db.execute(
        select(PrinterQueue).options(selectinload(PrinterQueue.printer)).where(PrinterQueue.id == queue_id)
    )
    queue = result.scalar_one_or_none()
    if not queue:
        raise HTTPException(404, "Queue not found")
    terminal_counts = await get_queue_terminal_counts(db, queue.id)
    return _to_response(queue, terminal_counts, previous_print_failed=await failure_blocks(db, queue.printer_id))


@router.patch("/{queue_id}", response_model=PrinterQueueResponse)
async def update_queue(
    queue_id: int,
    data: PrinterQueueUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_UPDATE_ALL),
):
    """Update queue status (pause/resume/clear error)."""
    from sqlalchemy.orm import selectinload

    result = await db.execute(
        select(PrinterQueue).options(selectinload(PrinterQueue.printer)).where(PrinterQueue.id == queue_id)
    )
    queue = result.scalar_one_or_none()
    if not queue:
        raise HTTPException(404, "Queue not found")

    if data.status is not None:
        if data.status not in ("idle", "paused"):
            raise HTTPException(400, "Can only set status to 'idle' or 'paused'")
        # Don't allow pausing while printing
        if data.status == "paused" and queue.status == "printing":
            raise HTTPException(400, "Cannot pause queue while printing. Stop the print first.")
        queue.status = data.status
        queue.current_item_id = None
        queue.last_activity_at = datetime.now(timezone.utc)

    # is_paused is orthogonal to status: allowed in any state, including
    # while the queue is 'printing'. The running print is untouched — only
    # the next dispatch (and new-item adds) are gated.
    if data.is_paused is not None:
        queue.is_paused = data.is_paused
        queue.last_activity_at = datetime.now(timezone.utc)

    # Orthogonal to everything above: only auto-queue ROUTING consults it, so
    # flipping it mid-print is fine — the running job and manual queueing are
    # untouched. Not an activity either, so last_activity_at stays.
    if data.auto_distribute_eligible is not None:
        queue.auto_distribute_eligible = data.auto_distribute_eligible

    await db.commit()
    await db.refresh(queue)
    terminal_counts = await get_queue_terminal_counts(db, queue.id)
    return _to_response(queue, terminal_counts, previous_print_failed=await failure_blocks(db, queue.printer_id))


@router.post("/{queue_id}/acknowledge-failure", response_model=AcknowledgeFailureResponse)
async def acknowledge_failure(
    queue_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_UPDATE_ALL),
):
    """The operator has dealt with this printer's last failure: "only after a successful previous print" passes again.

    The release for work that waits on ``previous_print_failed`` without a skipped row to unskip — an AutoQueue
    job, which routes around a failed printer instead of being skipped (G03 D4). Marks the newest finished row
    ``gate_acknowledged`` only when it is the failure the gate reads — the same row ``unskip`` acknowledges — and
    answers whether it did. The row stays ``failed``; only its weight in the gate goes. Each call retires the
    failure the gate reads at that moment, under the queue's scope lock (as ``unskip``); when an older failure is
    the newest row after that, the flag stays set and a second acknowledgement is a decision of its own.
    """
    from backend.app.services.queue_ops import queue_scope_lock

    queue_exists = await db.scalar(select(PrinterQueue.id).where(PrinterQueue.id == queue_id))
    if queue_exists is None:
        raise HTTPException(404, "Queue not found")
    async with queue_scope_lock(db, queue_id):
        acknowledged = await acknowledge_newest_failure(db, queue_id)
        await db.commit()
    if acknowledged:
        logger.info("Queue %s: the operator acknowledged the failure gating its next work", queue_id)
    return AcknowledgeFailureResponse(acknowledged=acknowledged)
