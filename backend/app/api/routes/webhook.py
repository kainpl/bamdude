import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import check_printer_access, check_webhook_permission, get_api_key
from backend.app.core.database import get_db
from backend.app.models.api_key import APIKey
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.schemas.printer import HMSErrorResponse, hms_error_responses
from backend.app.services.print_control import stop_print_by_user
from backend.app.services.printer_manager import printer_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["webhook"])


# Request schemas
class PrinterStatusResponse(BaseModel):
    id: int
    name: str
    # The printer's own serial, so a client can tell printers apart by what they report rather than by our row id
    # (upstream #2919).
    serial_number: str
    connected: bool
    state: str | None
    current_print: str | None
    progress: float | None
    # Minutes, as the printer reports it. Kept for existing clients; remaining_seconds is the same estimate in
    # seconds, the unit the notification pipeline uses.
    remaining_time: int | None
    remaining_seconds: int | None = None
    # The same pair GET /printers/{id}/status shows (layer_projection.resolve_layer_pair): the observed print's own
    # counters, a missing total filled only from the print's file.
    layer_num: int | None = None
    total_layers: int | None = None
    # Bambu's id for the running job: a new value marks a new print, even two prints of one file back to back.
    # None when the job has none -- Bambu reports "0" or "" for a print started on the printer.
    subtask_id: str | None = None
    # Live HMS faults, in the shape GET /printers/{id}/status uses: a filament runout told apart from a user pause.
    hms_errors: list[HMSErrorResponse] = []


def _job_id(subtask_id) -> str | None:
    """The printer's job id as text, or None when the job has none (stored as the printer sent it: maybe a number)."""
    if subtask_id is None:
        return None
    value = str(subtask_id).strip()
    return None if value in ("", "0") else value


class QueueStatusResponse(BaseModel):
    printer_id: int
    printer_name: str
    pending: int
    printing: int
    items: list[dict]


# Webhook endpoints


@router.post("/printer/{printer_id}/start")
async def webhook_start_print(
    printer_id: int,
    api_key: APIKey = Depends(get_api_key),
    db: AsyncSession = Depends(get_db),
):
    """Start the next queued print on a printer.

    Requires 'can_control_printer' permission.

    The call is the operator's "go" for a job waiting on a manual start, and nothing more: a paused
    queue, a plate nobody confirmed as cleared, a job scheduled for later and a staggered start with no
    room hold it exactly as they hold the queue's own start. The answer says whether the print was started.
    """
    await check_webhook_permission(db, api_key, "control_printer")
    await check_printer_access(db, api_key, printer_id)

    # Get printer
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    queue = (await db.execute(select(PrinterQueue).where(PrinterQueue.id == printer_id))).scalar_one_or_none()
    if queue is not None and (queue.is_paused or queue.status in ("paused", "error")):
        raise HTTPException(status_code=409, detail="The printer's queue is paused")

    # Get next pending queue item that is due (a job scheduled for later is not the next one)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    result = await db.execute(
        select(PrintQueueItem)
        .where(
            PrintQueueItem.queue_id == printer_id,
            PrintQueueItem.status == "pending",
            or_(PrintQueueItem.scheduled_time.is_(None), PrintQueueItem.scheduled_time <= now),
        )
        .order_by(PrintQueueItem.position, PrintQueueItem.id)
        .limit(1)
    )
    queue_item = result.scalar_one_or_none()
    if not queue_item:
        raise HTTPException(status_code=404, detail="No pending prints in queue")

    # Check if printer is ready. get_status() returns a PrinterState
    # dataclass, not a dict — use attribute access.
    status = printer_manager.get_status(printer_id)
    if not status or not status.connected:
        raise HTTPException(status_code=503, detail="Printer not connected")

    if status.state not in ("IDLE", "FINISH", "FAILED"):
        raise HTTPException(status_code=409, detail=f"Printer is busy (state: {status.state})")

    if printer_manager.is_awaiting_plate_clear(printer_id):
        raise HTTPException(status_code=409, detail="The plate has not been cleared")

    # Dispatch through the scheduler's start path — the single dispatch
    # layer that uploads the file over FTP, patches the 3MF and issues the
    # MQTT start command. The previous code called printer_manager.start_print
    # with the archive id where a filename was expected and never uploaded
    # the file, so this endpoint could never actually start a print.
    from backend.app.services.print_scheduler import scheduler as print_scheduler

    item_id = queue_item.id
    try:
        started, no_room = await print_scheduler.start_on_request(db, queue_item)
    except Exception as e:
        logger.error("Failed to start print for queue item %s: %s", item_id, e)
        raise HTTPException(status_code=500, detail=str(e))

    if no_room:
        raise HTTPException(status_code=409, detail=f"The print was not started: {no_room}")

    if not started:
        # The start path refused and wrote why on the row (a wait reason, or the failure).
        row = (
            await db.execute(
                select(PrintQueueItem.waiting_reason, PrintQueueItem.error_message)
                .where(PrintQueueItem.id == item_id)
                .execution_options(populate_existing=True)
            )
        ).first()
        reason = next((text for text in (row or ()) if text), None)
        if reason:
            raise HTTPException(status_code=409, detail=f"The print was not started: {reason}")
        raise HTTPException(status_code=409, detail="The print was not started")

    return {"message": "Print started", "queue_item_id": item_id}


@router.post("/printer/{printer_id}/stop")
async def webhook_stop_print(
    printer_id: int,
    api_key: APIKey = Depends(get_api_key),
    db: AsyncSession = Depends(get_db),
):
    """Stop the current print on a printer.

    Requires 'can_control_printer' permission.
    """
    await check_webhook_permission(db, api_key, "control_printer")
    await check_printer_access(db, api_key, printer_id)

    status = printer_manager.get_status(printer_id)
    if not status or not status.connected:
        raise HTTPException(status_code=503, detail="Printer not connected")

    if status.state not in ("RUNNING", "PAUSE"):
        raise HTTPException(status_code=409, detail="No print in progress")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection(printer_id):
        raise HTTPException(status_code=503, detail="Can`t re-connect printer MQTT")

    try:
        success = stop_print_by_user(printer_id)
        if not success:
            raise HTTPException(status_code=503, detail="Failed to send stop command")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to stop print: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

    return {"message": "Print stopped"}


@router.post("/printer/{printer_id}/cancel")
async def webhook_cancel_print(
    printer_id: int,
    api_key: APIKey = Depends(get_api_key),
    db: AsyncSession = Depends(get_db),
):
    """Cancel the current print on a printer.

    Requires 'can_control_printer' permission.
    """
    await check_webhook_permission(db, api_key, "control_printer")
    await check_printer_access(db, api_key, printer_id)

    status = printer_manager.get_status(printer_id)
    if not status or not status.connected:
        raise HTTPException(status_code=503, detail="Printer not connected")

    if status.state not in ("RUNNING", "PAUSE"):
        raise HTTPException(status_code=409, detail="No print to cancel")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection(printer_id):
        raise HTTPException(status_code=503, detail="Can`t re-connect printer MQTT")

    try:
        success = stop_print_by_user(printer_id)
        if not success:
            raise HTTPException(status_code=503, detail="Failed to send stop command")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to cancel print: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

    return {"message": "Print cancelled"}


@router.get("/printer/{printer_id}/status", response_model=PrinterStatusResponse)
async def webhook_get_printer_status(
    printer_id: int,
    api_key: APIKey = Depends(get_api_key),
    db: AsyncSession = Depends(get_db),
):
    """Get status of a printer.

    Requires 'can_read_status' permission.
    """
    await check_webhook_permission(db, api_key, "read_status")
    await check_printer_access(db, api_key, printer_id)

    # Get printer
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    status = printer_manager.get_status(printer_id)
    if status is None:
        return PrinterStatusResponse(
            id=printer.id,
            name=printer.name,
            serial_number=printer.serial_number,
            connected=False,
            state=None,
            current_print=None,
            progress=None,
            remaining_time=None,
        )
    from backend.app.services.layer_projection import resolve_layer_pair

    layers = resolve_layer_pair(printer_manager, printer_id, status)
    return PrinterStatusResponse(
        id=printer.id,
        name=printer.name,
        serial_number=printer.serial_number,
        connected=status.connected,
        state=status.state,
        current_print=status.current_print,
        progress=status.progress,
        remaining_time=status.remaining_time,
        remaining_seconds=status.remaining_time * 60 if status.remaining_time is not None else None,
        layer_num=layers.layer_num,
        total_layers=layers.total_layers,
        subtask_id=_job_id(status.subtask_id),
        hms_errors=hms_error_responses(status.hms_errors),
    )


@router.get("/queue", response_model=list[QueueStatusResponse])
async def webhook_get_queue_status(
    printer_id: int | None = None,
    api_key: APIKey = Depends(get_api_key),
    db: AsyncSession = Depends(get_db),
):
    """Get queue status for all printers or a specific printer.

    Requires 'can_read_status' permission.
    """
    await check_webhook_permission(db, api_key, "read_status")

    # Get printers
    if printer_id:
        await check_printer_access(db, api_key, printer_id)
        result = await db.execute(select(Printer).where(Printer.id == printer_id))
        printers = result.scalars().all()
    else:
        # A retired printer is hidden everywhere; naming it by id above still answers.
        result = await db.execute(select(Printer).where(Printer.archived.is_(False)).order_by(Printer.id))
        printers = result.scalars().all()
        # The key's scope: its own list ∩ its owner's (N62 D5).
        from backend.app.core.auth import resolve_apikey_owner
        from backend.app.core.printer_scope import allows, key_scope

        scope = await key_scope(db, api_key, await resolve_apikey_owner(db, api_key))
        printers = [p for p in printers if allows(scope, p.id)]

    response = []
    for printer in printers:
        # Get queue items
        result = await db.execute(
            select(PrintQueueItem)
            .where(
                PrintQueueItem.queue_id == printer.id,
                PrintQueueItem.status.in_(["pending", "printing"]),
            )
            .order_by(PrintQueueItem.position)
        )
        items = result.scalars().all()

        pending_count = sum(1 for i in items if i.status == "pending")
        printing_count = sum(1 for i in items if i.status == "printing")

        response.append(
            QueueStatusResponse(
                printer_id=printer.id,
                printer_name=printer.name,
                pending=pending_count,
                printing=printing_count,
                items=[
                    {
                        "id": item.id,
                        "archive_id": item.archive_id,
                        "position": item.position,
                        "status": item.status,
                    }
                    for item in items
                ],
            )
        )

    return response
