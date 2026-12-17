"""API routes for the auto-queue layer.

CRUD over ``auto_queue_items`` plus batch and reorder helpers. Items
created here sit in a pre-dispatch staging area; the
AutoQueueScheduler (services/auto_queue_scheduler.py) periodically
picks them up and copies them into a per-printer print_queue when an
eligible idle printer is found.

Permissions reuse ``queue:*`` (per the project's RBAC catalogue):
- read     → QUEUE_READ
- create   → QUEUE_CREATE
- update   → QUEUE_UPDATE_OWN/ALL
- delete   → QUEUE_DELETE_OWN/ALL
- reorder  → QUEUE_REORDER
- batch ops → QUEUE_DELETE_ALL (mirrors print_queue batch endpoints)

See ``temp/auto-queue-adaptation-variants.md`` §12.7 for the full
endpoint contract.
"""

from __future__ import annotations

import json
import logging
from contextlib import suppress
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes._queue_clone_rights import ensure_may_clone
from backend.app.api.routes._workshop_rights import ensure_may_file_future
from backend.app.core.auth import RequestCredentials, RequirePermission, request_credentials
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.i18n.api_errors import refusal_language
from backend.app.i18n.filament_routing import speaking
from backend.app.models.archive import PrintArchive
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.user import User
from backend.app.schemas.auto_queue import (
    AutoQueueBatchActionResponse,
    AutoQueueItemCreate,
    AutoQueueItemResponse,
    AutoQueueItemUpdate,
    AutoQueuePendingSummaryResponse,
    AutoQueueRebalanceRequest,
    AutoQueueReorder,
    AutoQueueStatsResponse,
)
from backend.app.schemas.calibration_mode import derive_mode, mode_to_bool
from backend.app.schemas.filament_routing import PrinterRoutingPreviewRequest, RoutingPreviewRequest
from backend.app.schemas.print_options_preference import PrintOptionsToggles
from backend.app.schemas.project import RebalanceOut
from backend.app.services import queue_rebalance
from backend.app.services.auto_queue_add import add_items_to_auto_queue
from backend.app.services.auto_queue_eligibility import begin_router_write, busy_printer_ids, find_eligible_printer
from backend.app.services.filament_intake import (
    ensure_job_allowed,
    fail_auto_source,
    loaded_descriptor,
    read_item_requirements,
    routing_detail,
    source_display_filename,
)
from backend.app.services.filament_preview import printer_routing_preview, routing_preview
from backend.app.services.queue_counters import lock_auto_rows
from backend.app.services.queue_source_descriptor import source_storage_state
from backend.app.services.queue_times import filaments_for_row
from backend.app.services.source_io import SOURCE_FAILURES, SOURCE_WAITS, SourceUnavailable
from backend.app.services.version_lag import fresh_shares, on_previous_version
from backend.app.utils.model_compatibility import model_compatibility
from backend.app.utils.printer_models import normalize_model_name

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auto-queue", tags=["auto-queue"])


@router.post("/routing-preview")
async def preview_routing(
    data: RoutingPreviewRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_CREATE),
    user: User | None = RequirePermission(Permission.PRINTERS_READ),
    request: Request = None,
    creds: RequestCredentials = Depends(request_credentials),
):
    # N62 (acceptance A03): a model-based job routes over its author's printers, the caller's,
    # so the preview counts those, not the farm.
    from backend.app.core.filament_scope import writer_filament_scope
    from backend.app.core.printer_scope import request_printer_scope

    filament_scope = await writer_filament_scope(db, await creds.capture(), user)
    # Read by the asker alone: in their language, as a refusal at the door will be.
    with speaking(refusal_language()):
        return await routing_preview(
            db,
            data,
            user,
            printer_scope=request_printer_scope(request),
            # N52 §6.5: and judges its filaments by the asker's scope, as the doors will.
            filament_scope=filament_scope,
        )


@router.post("/printer-routing-preview")
async def preview_printer_routing(
    data: PrinterRoutingPreviewRequest,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.PRINTERS_READ),
    creds: RequestCredentials = Depends(request_credentials),
):
    # This is a read, also used while editing an existing job. Source ownership
    # is checked by the service; no queue-create permission or write is needed.
    from backend.app.core.filament_scope import writer_filament_scope

    filament_scope = await writer_filament_scope(db, await creds.capture(), user)
    with speaking(refusal_language()):
        return await printer_routing_preview(db, data, user, filament_scope=filament_scope)


def auto_queue_item_load_options() -> tuple:
    """What ``_to_response`` reads, loaded up front — the auto-queue list and the
    order's queue section (``GET /projects/{id}/queue``) build their rows from the
    same set."""
    return (
        selectinload(AutoQueueItem.archive),
        selectinload(AutoQueueItem.queue_source),
        selectinload(AutoQueueItem.library_file),
        selectinload(AutoQueueItem.created_by),
        selectinload(AutoQueueItem.assigned_to).selectinload(PrintQueueItem.queue).selectinload(PrinterQueue.printer),
    )


def _to_response(item: AutoQueueItem, fresh_shares: frozenset[int] = frozenset()) -> AutoQueueItemResponse:
    """Build an AutoQueueItemResponse from an ORM row, expanding JSON columns.

    ⚠️ A row whose original library file or archive is gone still has to be able to
    name itself (m173, A09): its own captured bytes carry the display name it was
    queued under. Its estimate needs no such rescue — ``print_time_seconds`` is a
    column on this row, written from the captured bytes at add time.
    """
    descriptor = loaded_descriptor(item)
    source = item.queue_source if descriptor is not None else None
    required_types = None
    if item.required_filament_types:
        try:
            required_types = json.loads(item.required_filament_types)
        except (ValueError, TypeError):
            required_types = None

    overrides = None
    if item.filament_overrides:
        try:
            overrides = json.loads(item.filament_overrides)
        except (ValueError, TypeError):
            overrides = None

    forced_colors = {}
    overrides_by_slot = {
        choice["slot_id"]: choice
        for choice in overrides or []
        if isinstance(choice, dict) and type(choice.get("slot_id")) is int
    }
    plate_id = item.plate_id
    if plate_id is None:
        plate_id = descriptor.plate_fallback if descriptor else (item.archive.plate_index if item.archive else None)
    if plate_id and (
        item.force_color_match or any(choice.get("force_color_match") for choice in overrides_by_slot.values())
    ):
        sliced = (
            filaments_for_row(
                archive=item.archive, library_file=item.library_file, plate_id=plate_id, descriptor=descriptor
            )
            or []
        )
        for channel in sliced:
            slot_id = channel.get("slot_id")
            grams = channel.get("used_g", channel.get("used_grams"))
            # The weight reader also carries unused channels. Routing only asks
            # for channels with positive, finite usage on this selected plate.
            if (
                type(slot_id) is not int
                or slot_id <= 0
                or type(grams) not in (int, float)
                or not 0 < grams < float("inf")
            ):
                continue
            choice = overrides_by_slot.get(slot_id, {})
            color = choice.get("color") or channel.get("color")
            if isinstance(color, str) and (item.force_color_match or choice.get("force_color_match")):
                forced_colors[slot_id] = color

    swap_events = None
    if item.swap_macro_events:
        try:
            swap_events = json.loads(item.swap_macro_events)
        except (ValueError, TypeError):
            swap_events = None

    selected_macros = None
    if item.selected_macro_ids:
        try:
            selected_macros = json.loads(item.selected_macro_ids)
        except (ValueError, TypeError):
            selected_macros = None

    response = AutoQueueItemResponse(
        failed_return_count=item.failed_return_count or 0,
        unsent_return_count=item.unsent_return_count or 0,
        unsent_return_printer=getattr(item, "_unsent_return_printer", None),
        return_refusal_code=getattr(item, "_return_refusal_code", None),
        id=item.id,
        archive_id=item.archive_id,
        library_file_id=item.library_file_id,
        project_id=item.project_id,
        project_line_id=item.project_line_id,
        target_model=item.target_model,
        target_location_id=item.target_location_id,
        target_location=item.target_location,
        required_filament_types=required_types,
        filament_overrides=overrides,
        forced_filament_colors=forced_colors,
        force_color_match=item.force_color_match,
        allow_base_material_match=item.allow_base_material_match,
        plate_id=item.plate_id,
        position=item.position,
        scheduled_time=item.scheduled_time,
        manual_start=item.manual_start,
        auto_off_after=item.auto_off_after,
        require_previous_success=item.require_previous_success,
        label=item.label,
        bed_levelling=derive_mode(None, item.bed_levelling),
        flow_cali=derive_mode(None, item.flow_cali),
        layer_inspect=item.layer_inspect,
        timelapse=item.timelapse,
        timelapse_storage=item.timelapse_storage,
        feed_policy=item.feed_policy or "auto",
        use_ams=item.use_ams,
        mesh_mode_fast_check=item.mesh_mode_fast_check,
        execute_swap_macros=item.execute_swap_macros,
        swap_macro_events=swap_events,
        selected_macro_ids=selected_macros,
        status=item.status,
        waiting_reason=item.waiting_reason,
        assigned_to_item_id=item.assigned_to_item_id,
        assigned_at=item.assigned_at,
        cancelled_at=item.cancelled_at,
        print_time_seconds=item.print_time_seconds,
        been_jumped=item.been_jumped,
        batch_id=item.batch_id,
        rebalanced_at=item.rebalanced_at,
        rebalanced_from_model=item.rebalanced_from_model,
        created_at=item.created_at,
        created_by_id=item.created_by_id,
        # m173. As in ``print_queue._enrich_response``: the state comes from the
        # eager-loaded ``queue_sources`` row, and a caller that did not load it may
        # not claim ``ready``. No auto row is ever ``exempt``.
        source_storage=source_storage_state(
            queue_source_id=item.queue_source_id,
            blob_state=source.state if source is not None else None,
        ),
        source_size_bytes=source.size_bytes if source is not None else None,
    )

    # UI-friendly nested data. Both ``PrintArchive`` and ``LibraryFile`` store
    # the bare on-disk filename in a column literally named ``filename`` —
    # the ``original_filename`` accessor used by the original auto-queue feature
    # commit (81ae73f) referred to a column that was never added, so every POST
    # that reached this builder raised ``AttributeError`` and the route returned
    # 500 to the client *after* ``db.commit()`` had already persisted the
    # auto-queue rows. Operators saw rows show up but the dispatch toast read
    # "Internal Server Error", and frontend retries duplicated the items
    # (support bundle 2026-05-04). Mirror ``print_queue._to_response`` here:
    # archives get ``print_name or filename`` (so multi-plate suffix surfaces),
    # library files prefer the parsed ``file_metadata['print_name']`` and fall
    # back to the bare filename.
    if item.archive is not None:
        response.archive_name = item.archive.print_name or item.archive.filename
        response.archive_thumbnail = item.archive.thumbnail_path
    if item.library_file is not None:
        meta = item.library_file.file_metadata if item.library_file.file_metadata else None
        response.library_file_name = (meta.get("print_name") if meta else None) or item.library_file.filename
        response.library_file_thumbnail = item.library_file.thumbnail_path
    if descriptor is not None and not response.archive_name and not response.library_file_name:
        # The job's own name, in the field its provenance would have filled, and
        # never the object's hash — ``source_display_filename`` refuses that (A04).
        with suppress(SourceUnavailable):
            name = source_display_filename(descriptor)
            if descriptor.provenance.get("kind") == "archive":
                response.archive_name = name
            else:
                response.library_file_name = name
    if item.created_by is not None:
        response.created_by_username = item.created_by.username
    if item.assigned_to is not None:
        # We need the printer through queue → printer; populate for UI
        # (the calling endpoint loads this with selectinload chain).
        try:
            queue = item.assigned_to.queue
            if queue and queue.printer is not None:
                response.assigned_printer_id = queue.printer.id
                response.assigned_printer_name = queue.printer.name
        except Exception:
            pass

    # A share file is marked only when the page vouched for its stored hash (services/version_lag).
    response.on_previous_version = on_previous_version(item, fresh_shares)
    return response


@router.post("/", response_model=AutoQueueItemResponse)
async def add_to_auto_queue(
    data: AutoQueueItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.QUEUE_CREATE),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Add one or more items to the auto-queue.

    Behavior:
    - Either ``archive_id`` or ``library_file_id`` is required.
    - When ``target_model`` / ``required_filament_types`` are omitted,
      they're auto-extracted from the source 3MF (slice_info.config).
    - ``quantity > 1`` creates N items sharing a UUID ``batch_id``,
      sequential ``position`` starting at max+1.
    - ``plate_ids`` (multi-plate) creates one item per plate.

    Every gate and the fan-out itself live in
    ``services/auto_queue_add.py::add_items_to_auto_queue`` — the order plan's
    enqueue endpoint is the second caller.

    Two questions are this door's own (WS-13 E13 Q-03): under an order it asks the
    Workshop's filing right (``Fф``), and the source must be one the caller may read,
    as the printer queue's door asks it — the order's own refusals and the visibility of
    the plan's plate files are not asked of the planner's door.
    """
    if data.project_id is not None or data.project_line_id is not None:
        await ensure_may_file_future(creds)
    from backend.app.models.library import LibraryFile
    from backend.app.services.queue_add import ensure_source_visible

    if data.archive_id:
        # Work made from an archive is a reprint of it: the printer queue's door asks the
        # reprint right beside ``queue:create`` (``_ensure_may_queue_archives``), and so
        # does this one — reading the archive is not enough to print from it.
        from backend.app.api.routes.archives import ensure_may_print_from_archive

        await ensure_may_print_from_archive(creds, await db.get(PrintArchive, data.archive_id), current_user)
    ensure_source_visible(
        current_user,
        archive=await db.get(PrintArchive, data.archive_id) if data.archive_id else None,
        library_file=await db.get(LibraryFile, data.library_file_id) if data.library_file_id else None,
    )
    if data.cleanup_library_after_dispatch and data.library_file_id:
        # «Remove from the library once it has started printing» asks the library's delete right (N07).
        from backend.app.services.library_cleanup_rights import ensure_may_remove

        await ensure_may_remove(db, creds, current_user, await db.get(LibraryFile, data.library_file_id))
    items = await add_items_to_auto_queue(db, data, current_user, authority=await creds.capture())

    # Re-load first item with eager relationships for the response
    first = await db.execute(
        select(AutoQueueItem)
        .options(
            selectinload(AutoQueueItem.archive),
            selectinload(AutoQueueItem.queue_source),
            selectinload(AutoQueueItem.library_file),
            selectinload(AutoQueueItem.created_by),
        )
        .where(AutoQueueItem.id == items[0].id)
    )
    return _to_response(first.scalar_one())


def _assigned_printer(item: AutoQueueItem) -> int | None:
    """The printer an Auto Queue row was handed to (its copy's queue), None while it waits."""
    copy = item.assigned_to
    queue = copy.queue if copy is not None else None
    return queue.printer_id if queue is not None else None


@router.get("/", response_model=list[AutoQueueItemResponse])
async def list_auto_queue(
    status_filter: str | None = Query(None, alias="status"),
    batch_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_READ),
    request: Request = None,
):
    """List auto-queue items, optionally filtered by status / batch_id.

    N62 (spec 12.3, acceptance A03): a row still waiting for a printer is seen by queue rights; a
    row handed to a printer is that printer's queue work and is listed only within the caller's
    printers."""
    stmt = select(AutoQueueItem).options(*auto_queue_item_load_options())
    if status_filter:
        stmt = stmt.where(AutoQueueItem.status.in_(status_filter.split(",")))
    if batch_id:
        stmt = stmt.where(AutoQueueItem.batch_id == batch_id)
    stmt = stmt.order_by(AutoQueueItem.position)
    result = await db.execute(stmt)
    from backend.app.core.printer_scope import in_request_scope

    items = [item for item in result.scalars().all() if in_request_scope(request, _assigned_printer(item))]
    from backend.app.services.auto_queue_return_views import describe_returns

    await describe_returns(db, items, auto=True)
    fresh = await fresh_shares(items)
    return [_to_response(item, fresh) for item in items]


@router.get("/summary", response_model=AutoQueuePendingSummaryResponse)
async def auto_queue_pending_summary(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_READ),
):
    """Count unassigned work, and the jobs stopped until Retry, without loading rows or archive-backed history."""
    counts = dict(
        (
            await db.execute(
                select(AutoQueueItem.status, func.count(AutoQueueItem.id))
                .where(AutoQueueItem.status.in_(("pending", "failed")))
                .group_by(AutoQueueItem.status)
            )
        ).all()
    )
    return AutoQueuePendingSummaryResponse(
        pending_count=int(counts.get("pending") or 0), failed_count=int(counts.get("failed") or 0)
    )


@router.get("/stats", response_model=AutoQueueStatsResponse)
async def auto_queue_stats(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_READ),
    request: Request = None,
):
    """Archive-backed totals for auto-queue dispatched prints.

    ``auto_queue_items`` holds no history at all — it is a pre-dispatch
    router. A row is deleted once its print finishes, and (since the
    cancel path was made a hard delete) also when it is cancelled before
    ever being routed. The lasting record is
    ``print_archives.from_auto_queue``. Mirrors the per-printer queue
    card footer: ``cancelled`` folds in ``aborted`` / ``stopped``.

    Declared before ``/{item_id}`` so the literal path wins over the
    int path-param.
    """
    # N62: the prints of the printers the caller reaches (history, D1).
    from backend.app.core.printer_scope import request_printer_scope, where as printer_scope_where

    in_scope = printer_scope_where(request_printer_scope(request), PrintArchive.printer_id)
    result = await db.execute(
        select(PrintArchive.status, func.count())
        .where(func.coalesce(PrintArchive.extra_data["dispatch_aborted"].as_boolean(), False).is_(False))
        .where(PrintArchive.from_auto_queue.is_(True))
        .where(*([in_scope] if in_scope is not None else []))
        .group_by(PrintArchive.status)
    )
    by_status = {row[0]: int(row[1] or 0) for row in result.all()}
    cancelled = by_status.get("cancelled", 0) + by_status.get("aborted", 0) + by_status.get("stopped", 0)
    return AutoQueueStatsResponse(
        completed_count=by_status.get("completed", 0),
        failed_count=by_status.get("failed", 0),
        cancelled_count=cancelled,
        total_count=sum(by_status.values()),
    )


@router.get("/{item_id}", response_model=AutoQueueItemResponse)
async def get_auto_queue_item(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_READ),
    request: Request = None,
):
    result = await db.execute(
        select(AutoQueueItem)
        .options(
            selectinload(AutoQueueItem.archive),
            selectinload(AutoQueueItem.queue_source),
            selectinload(AutoQueueItem.library_file),
            selectinload(AutoQueueItem.created_by),
            selectinload(AutoQueueItem.assigned_to)
            .selectinload(PrintQueueItem.queue)
            .selectinload(PrinterQueue.printer),
        )
        .where(AutoQueueItem.id == item_id)
    )
    item = result.scalar_one_or_none()
    from backend.app.core.printer_scope import in_request_scope

    # N62 (acceptance A03): a row handed to another team's printer is not there for this caller.
    if not item or not in_request_scope(request, _assigned_printer(item)):
        raise HTTPException(404, "Auto-queue item not found")
    from backend.app.services.auto_queue_return_views import describe_returns

    await describe_returns(db, [item], auto=True)
    return _to_response(item)


@router.put("/{item_id}", response_model=AutoQueueItemResponse)
async def update_auto_queue_item(
    item_id: int,
    data: AutoQueueItemUpdate,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.QUEUE_UPDATE_ALL),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Update a pending auto-queue item.

    Once assigned, the per-printer print_queue item is the source of
    truth — edit there via ``PATCH /queue/{id}``.
    """
    # ⚠️ The same eager loads as every other path that ends in ``_to_response``.
    # Without them this route answered ``source_storage: "legacy"`` and a null size
    # for a row whose blob is ``ready`` — the one lie m173 left standing — and the
    # ``item.archive`` read in the builder would be a lazy load inside an async
    # handler. The statement is re-run after the commit rather than
    # ``db.refresh``-ing, because a refresh expires the relationships it would then
    # have to fetch one at a time.
    stmt = (
        select(AutoQueueItem)
        .options(
            selectinload(AutoQueueItem.archive),
            selectinload(AutoQueueItem.queue_source),
            selectinload(AutoQueueItem.library_file),
            selectinload(AutoQueueItem.created_by),
        )
        .where(AutoQueueItem.id == item_id)
    )
    item = (await db.execute(stmt)).scalar_one_or_none()
    if not item:
        raise HTTPException(404, "Auto-queue item not found")
    if item.status != "pending":
        raise HTTPException(400, f"Cannot edit item in status '{item.status}'")

    update_data = data.model_dump(exclude_unset=True)
    source_model = await _validate_model_update(db, item, update_data)
    await _ensure_edit_allowed(db, item, update_data, creds, user)
    # The validation stays outside any lock; the apply locks the row, re-reads it and writes only the row the
    # validation read -- still pending, the same incarnation (G03 B, A20).
    identity = item.recovery_identity
    await begin_router_write(db)
    locked = (await lock_auto_rows(db, [item_id])).get(item_id)
    if locked is None or locked.status != "pending" or locked.recovery_identity != identity:
        raise _router_row_changed()
    _apply_item_update(locked, update_data, source_model=source_model)

    await db.commit()
    return _to_response((await db.execute(stmt)).scalar_one())


def _router_row_changed() -> HTTPException:
    return HTTPException(
        409,
        detail={
            "error": "queue_item_changed",
            "message": "This job changed or started while it was being edited. Nothing was saved; refresh and try again.",
        },
    )


def _apply_item_update(item: AutoQueueItem, update_data: dict, *, source_model: str | None) -> None:
    """Field-by-field update shared by the single-item and batch PUTs."""
    update_data = dict(update_data)
    # A subsequent explicit edit belongs to this job, not its former order.
    # Edit the verified sliced file's entry, never the independently editable
    # routing restriction. Resolve it before changing any row/batch member.
    if item.order_print_options:
        from copy import deepcopy

        from pydantic import ValidationError

        from backend.app.schemas.order_print_options import OrderPrintOptions

        model = normalize_model_name(source_model)
        snapshot = deepcopy(item.order_print_options)
        if model in snapshot:
            changes = {
                key: value
                for key, value in update_data.items()
                if key in snapshot[model] and (value is not None or key == "timelapse_storage")
            }
            snapshot[model].update(changes)
            try:
                item.order_print_options = OrderPrintOptions(overrides=snapshot).model_dump()["overrides"]
            except ValidationError as exc:
                raise HTTPException(422, "Invalid order print options") from exc
    if update_data.get("feed_policy") is None:
        update_data.pop("feed_policy", None)
        if update_data.get("use_ams") is not None:
            update_data["feed_policy"] = "auto" if update_data["use_ams"] else "external_only"
    for key, value in update_data.items():
        if key == "filament_overrides" and value is not None:
            value = json.dumps([o if isinstance(o, dict) else o.model_dump() for o in value])
        elif key == "required_filament_types" and value is not None or key == "swap_macro_events" and value is not None:
            value = json.dumps(value)
        elif key == "selected_macro_ids" and value is not None:
            # Encoded even when empty — an empty tick-list is a real answer.
            value = json.dumps(value)
        elif key in ("bed_levelling", "flow_cali"):
            # No *_mode column on auto-queue — store the bool mirror only.
            value = mode_to_bool(value)
        elif key == "target_model" and value is not None:
            value = normalize_model_name(value)
        setattr(item, key, value)


async def _ensure_edit_allowed(
    db: AsyncSession, item: AutoQueueItem, update_data: dict, creds: RequestCredentials, user: User | None
) -> None:
    """N52 §6.3 (C02a): an edit that changes what the job asks for -- its overrides or its plate --
    is the editor's, and the editor may print every filament the job then asks for (403 in the
    queue's refusal shape; a key is judged by its owner). Rescheduling, retargeting or reordering
    somebody else's job is not judged by the editor: the author's scope goes on judging it."""
    from backend.app.core.filament_scope import writer_filament_scope
    from backend.app.services.filament_policy import asked_overrides, choices_policy, decode

    stored = decode(item.filament_overrides, []) or []
    overrides = stored
    if "filament_overrides" in update_data:
        overrides = [o if isinstance(o, dict) else o.model_dump() for o in update_data["filament_overrides"] or []]
    plate_changed = "plate_id" in update_data and update_data["plate_id"] != item.plate_id
    # As the schema reads them (routing_update asks the same): a legacy row stored without the keys
    # the schema now fills in is not a change of what the job asks for.
    overrides_changed = asked_overrides(overrides) != asked_overrides(stored)
    if not plate_changed and not overrides_changed:
        return
    filament_scope = await writer_filament_scope(db, await creds.capture(), user)
    if filament_scope.unrestricted:
        return
    source_item = (
        SimpleNamespace(
            queue_source_id=item.queue_source_id,
            source_snapshot=item.source_snapshot,
            auto_eject=item.auto_eject,
            auto_eject_settings=item.auto_eject_settings or {},
            archive_id=item.archive_id,
            library_file_id=item.library_file_id,
            plate_id=update_data["plate_id"],
        )
        if plate_changed
        else item
    )
    requirements = await read_item_requirements(db, source_item)
    if requirements.status == "ok":
        ensure_job_allowed(filament_scope, requirements, choices_policy({"filament_overrides": overrides}))


async def _validate_model_update(db: AsyncSession, item: AutoQueueItem, update_data: dict) -> str | None:
    """Validate routing and resolve snapshot edits from the captured file bytes."""
    edits_order_options = item.order_print_options and update_data.keys() & PrintOptionsToggles.model_fields.keys()
    if "target_model" not in update_data and "plate_id" not in update_data and not edits_order_options:
        return None
    if "plate_id" in update_data and update_data["plate_id"] != item.plate_id:
        source_item = SimpleNamespace(
            queue_source_id=item.queue_source_id,
            source_snapshot=item.source_snapshot,
            auto_eject=item.auto_eject,
            auto_eject_settings=item.auto_eject_settings or {},
            archive_id=item.archive_id,
            library_file_id=item.library_file_id,
            plate_id=update_data["plate_id"],
        )
    else:
        source_item = item
    req = await read_item_requirements(db, source_item)
    if req.status != "ok":
        raise HTTPException(422, routing_detail(req.reason))
    target = normalize_model_name(update_data.get("target_model", item.target_model)) or req.model
    if model_compatibility(req.model, target) == "incompatible":
        raise HTTPException(400, f"File was sliced for {req.model} and cannot target a {target} printer")
    return req.model


@router.put("/batch/{batch_id}", response_model=AutoQueueBatchActionResponse)
async def update_auto_queue_batch(
    batch_id: str,
    data: AutoQueueItemUpdate,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.QUEUE_UPDATE_ALL),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Apply one edit to every still-pending copy of a batch.

    The batch is N identical copies by construction; editing the group is the
    common gesture (5 copies = 1 edit, not 5), and a copy already assigned to
    a printer is deliberately left alone — the per-printer item owns it.
    ``position`` is excluded: copies must keep their own positions or the
    group edit would stack the whole batch onto one slot.
    """
    result = await db.execute(
        select(AutoQueueItem).where(AutoQueueItem.batch_id == batch_id, AutoQueueItem.status == "pending")
    )
    items = list(result.scalars().all())
    if not items:
        raise HTTPException(404, "No pending items in this batch")

    update_data = data.model_dump(exclude_unset=True)
    update_data.pop("position", None)
    source_models = [await _validate_model_update(db, item, update_data) for item in items]
    for item in items:
        await _ensure_edit_allowed(db, item, update_data, creds, user)
    # All or none (G03 B, A20): the copies locked ascending and re-read; one that left pending or is another
    # incarnation since the validation refuses the whole edit, nothing written.
    validated = {item.id: (item.recovery_identity, model) for item, model in zip(items, source_models, strict=True)}
    await begin_router_write(db)
    rows = await lock_auto_rows(db, validated)
    if any(
        rows.get(item_id) is None or rows[item_id].status != "pending" or rows[item_id].recovery_identity != identity
        for item_id, (identity, _model) in validated.items()
    ):
        raise _router_row_changed()
    for item_id, (_identity, source_model) in sorted(validated.items()):
        _apply_item_update(rows[item_id], update_data, source_model=source_model)
    await db.commit()
    return AutoQueueBatchActionResponse(batch_id=batch_id, affected=len(items))


@router.delete("/{item_id}", response_model=AutoQueueItemResponse)
async def cancel_auto_queue_item(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_DELETE_ALL),
):
    """Cancel an auto-queue item.

    - never routed (``status='pending'``) → the row is **deleted**. Nothing
      records it: no archive exists yet, no ``print_queue`` item points at
      it, the scheduler reads only ``status='pending'``, every UI query asks
      for ``?status=pending``, and the counters come off
      ``print_archives.from_auto_queue``. Marked ``cancelled`` it was
      therefore invisible *and* permanent — the one delete this table has
      (``queue_counters.detach_print_queue_refs``) starts from a
      ``print_queue`` row, which a pre-dispatch cancel never had, so those
      rows accumulated one per cancel with nothing able to reach them again.
    - already routed → soft-cancel as before. The row stays: it is the
      router-side half of a live per-printer item that points back at it via
      ``PrintQueueItem.source_auto_item_id``, and it is deleted together with
      that item when the item goes. The linked item is cancelled too if it
      hasn't started (printing items use the per-printer stop endpoint).

    The relationships are eager-loaded because the response has to be built
    while the row still exists — and because ``_to_response`` reads them,
    which under an ``AsyncSession`` cannot lazy-load.
    """
    from backend.app.services.queue_cancel_scope import cancellation_scope

    async with cancellation_scope([item_id], auto=True) as db:
        result = await db.execute(
            select(AutoQueueItem)
            .options(
                selectinload(AutoQueueItem.archive),
                selectinload(AutoQueueItem.queue_source),
                selectinload(AutoQueueItem.library_file),
                selectinload(AutoQueueItem.created_by),
                selectinload(AutoQueueItem.assigned_to)
                .selectinload(PrintQueueItem.queue)
                .selectinload(PrinterQueue.printer),
            )
            .where(AutoQueueItem.id == item_id)
        )
        item = result.scalar_one_or_none()
        if not item:
            raise HTTPException(404, "Auto-queue item not found")
        if item.status == "cancelled":
            return _to_response(item)

        now = datetime.now(timezone.utc)

        if item.status in ("pending", "failed") and item.assigned_to_item_id is None:
            # Snapshot before the row stops existing. The client asked for a
            # cancel and gets the item back in the state it asked for; the two
            # fields are the response's alone, never written.
            response = _to_response(item)
            response.status = "cancelled"
            response.cancelled_at = now
            from backend.app.services.queue_counters import detach_auto_queue_refs

            await detach_auto_queue_refs(db, [item.id])
            await db.delete(item)
            await db.commit()
            logger.info("Deleted un-routed auto-queue item %s on cancel", item_id)
            return response

        item.status = "cancelled"
        item.cancelled_at = now

        if item.assigned_to_item_id:
            # The printer row it was handed to, compare-and-set on ``pending`` and dated (G03 E3a):
            # the "previous print succeeded" gate orders by the end time, and on PostgreSQL an undated
            # cancel sorted first and hid every later failure. Its queue's counters follow.
            await _cancel_promoted_rows(db, PrintQueueItem.id == item.assigned_to_item_id, now)

        await db.commit()
        await db.refresh(item)
        return _to_response(item)


async def _cancel_promoted_rows(db: AsyncSession, which, now: datetime) -> int:
    """Cancel the still-pending printer rows ``which`` names: dated, compare-and-set, counters recounted.

    The rows' lanes are the caller's (``cancellation_scope``); a row the scheduler claimed meanwhile is
    ``printing`` and is left alone.
    """
    from sqlalchemy import update

    from backend.app.services.queue_counters import update_queue_counters

    changed = (
        await db.execute(
            update(PrintQueueItem)
            .where(which, PrintQueueItem.status == "pending")
            .values(status="cancelled", completed_at=now, deferred_claim_token=None)  # A16: Core voids the proof
            .returning(PrintQueueItem.queue_id)
        )
    ).all()
    for queue_id in sorted({row.queue_id for row in changed}):
        await update_queue_counters(db, queue_id)
    return len(changed)


@router.post("/reorder")
async def reorder_auto_queue(
    payload: AutoQueueReorder,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_REORDER),
):
    """Persist a new ordering of pending auto items.

    The named rows locked ascending and re-read before the first write (G03 B, A20); a row no longer pending keeps
    its position (as before).
    """
    await begin_router_write(db)
    rows = await lock_auto_rows(db, [entry.id for entry in payload.items])
    for entry in payload.items:
        row: AutoQueueItem | None = rows.get(entry.id)
        if row is not None and row.status == "pending":
            row.position = entry.position
    await db.commit()
    return {"reordered": len(payload.items)}


@router.post("/rebalance", response_model=RebalanceOut)
async def rebalance_auto_queue_items(
    payload: AutoQueueRebalanceRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.QUEUE_UPDATE_ALL),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Rebalance the named pending items across printer models (spec 2026-09-10).

    Each id is either moved or listed under ``skipped`` with why — not filed
    under a line, pinned, scheduled, staged, already handed to a printer, and
    the rest of ``queue_rebalance.SKIP_REASONS``. The farm setting and the
    cooldown do not apply to a button.

    It moves orders' line work and creates prints under their lines, so it asks the
    Workshop's filing right too (``Fф``, WS-13 E13 Q-04).
    """
    await ensure_may_file_future(creds)
    result = await queue_rebalance.rebalance(db, item_ids=payload.item_ids, force=True, current_user=current_user)
    await db.commit()
    return result.as_response()


@router.post("/{item_id}/assign-now", response_model=AutoQueueItemResponse)
async def assign_now(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_REORDER),
):
    """Force an immediate assignment attempt for a single item.

    Bypasses ``manual_start`` and ``scheduled_time``. Returns the
    item as-is if no eligible printer is available; otherwise the
    item is assigned via the same ``_assign`` path the scheduler uses.
    """
    from backend.app.services.auto_queue_scheduler import (
        PREFER_LOWEST_SETTING_KEY,
        AutoPlacementConflict,
        _get_bool_setting,
        auto_queue_scheduler,
    )

    result = await db.execute(select(AutoQueueItem).where(AutoQueueItem.id == item_id))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "Auto-queue item not found")
    if item.status != "pending":
        raise HTTPException(400, f"Cannot assign-now item in status '{item.status}'")

    from backend.app.services.auto_queue_eligibility import (
        backfills,
        reason_for_the_reader,
        router_row_view,
        write_router_rows,
    )
    from backend.app.services.filament_requirements import PrintRequirementsCache
    from backend.app.services.printer_occupancy import PrinterOccupancyConflict

    # The revision this request read, before the eligibility (G03 B, A17 step 2, C5a): the placement compares the
    # row under its lock with it, and so do the failure and the waiting write -- an edit in between is a refusal.
    view = router_row_view(item)
    fetched_reason = item.waiting_reason
    changed = HTTPException(
        409,
        detail={
            "error": "queue_item_changed",
            "message": "This job changed or started while it was being edited. Nothing was saved; refresh and try again.",
        },
    )
    busy_printers = await busy_printer_ids(db, datetime.now(timezone.utc))
    prefer_lowest = await _get_bool_setting(db, PREFER_LOWEST_SETTING_KEY, default=True)
    while True:
        # One read of the source for this attempt, shared with the refusal's second look below.
        requirements_cache = PrintRequirementsCache()
        eligible = await find_eligible_printer(
            db, item, busy_printers, prefer_lowest=prefer_lowest, cache=requirements_cache
        )
        printer, reason = eligible
        if printer is None:
            source_reason = getattr(eligible.requirements, "reason", None)
            if source_reason in SOURCE_FAILURES:
                await fail_auto_source(db, view, source_reason)
            else:
                values = backfills(view, item)
                if reason and reason != fetched_reason:
                    values["waiting_reason"] = reason
                await write_router_rows(db, {view.id: (view, values)} if values else {})
            # The row keeps the system language's reason; the person who pressed Assign now reads theirs.
            spoken = await reason_for_the_reader(
                db,
                item,
                busy_printers,
                reason,
                refusal_language(),
                prefer_lowest=prefer_lowest,
                cache=requirements_cache,
            )
            raise HTTPException(409, spoken or "No eligible printer available")

        # A refused placement rolls its transaction back, which expires this Printer too (G03 B, A17): its id is
        # kept as a value for the retry below.
        printer_id = printer.id
        try:
            await auto_queue_scheduler._assign(
                db,
                item,
                printer,
                view=view,
                router_view=False,
                prefer_lowest=prefer_lowest,
                plan=eligible.plan,
                requirements=eligible.requirements,
                snapshot_signature=eligible.snapshot_signature,
                header_identity=eligible.queue_identity,
            )
            break
        except SourceUnavailable as exc:
            if exc.reason in SOURCE_FAILURES:
                await fail_auto_source(db, view, exc.reason)
            raise HTTPException(409, routing_detail(exc.reason)) from exc
        except (PrinterOccupancyConflict, AutoPlacementConflict) as exc:
            if isinstance(exc, AutoPlacementConflict) and exc.code == "item_changed":
                raise changed from exc
            # A refused placement rolled its transaction back: the row is read again for the next candidate.
            item = await db.get(AutoQueueItem, item_id, populate_existing=True)
            if item is None or item.status != "pending" or item.recovery_identity != view.recovery_identity:
                raise changed from exc
            busy_printers.add(printer_id)
    return await get_auto_queue_item(item_id, db, _)


@router.post("/{item_id}/retry", response_model=AutoQueueItemResponse)
async def retry_auto_queue_item(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_REORDER),
):
    """Revalidate a failed source before returning the same job to the router."""
    from sqlalchemy import update

    item = await db.get(AutoQueueItem, item_id)
    if item is None:
        raise HTTPException(404, "Auto-queue item not found")
    if item.status != "failed":
        raise HTTPException(409, routing_detail("source_retry_not_failed"))
    requirements = await read_item_requirements(db, item)
    # A source that is only slow right now is a wait, not a refusal: the job goes back under that reason and the
    # router asks again (source_io: final only once it keeps timing out).
    waiting = requirements.status != "ok" and requirements.reason in SOURCE_WAITS
    if requirements.status != "ok" and not waiting:
        raise HTTPException(409, routing_detail(requirements.reason))
    result = await db.execute(
        update(AutoQueueItem)
        .where(
            AutoQueueItem.id == item_id,
            # The incarnation the revalidation read (G03 B, A20): SQLite gives a deleted row's id to the next one.
            AutoQueueItem.recovery_identity == item.recovery_identity,
            AutoQueueItem.status == "failed",
            AutoQueueItem.cancelled_at.is_(None),
        )
        .values(status="pending", waiting_reason=routing_detail(requirements.reason)["message"] if waiting else None)
    )
    if not result.rowcount:
        raise HTTPException(409, routing_detail("source_retry_not_failed"))
    await db.commit()
    response = await get_auto_queue_item(item_id, db, _)
    from backend.app.services.queue_add_effects import announce_queue_add

    await announce_queue_add(response.library_file_name or response.archive_name or f"Job #{item_id}")
    return response


@router.post("/{item_id}/clone", response_model=AutoQueueItemResponse)
async def clone_auto_queue_item(
    item_id: int,
    keep_order: bool = Query(True, description="Clone under the source's order (the default) or without it"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.QUEUE_CREATE),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Queue one more copy of a waiting AutoQueue job at the end of the AutoQueue (G02 N11, upstream #3441).

    The copy prints the same captured bytes with the same choices; it is new work, so its author is the
    cloner, whose filaments judge it, and it asks the same rights as the printer queue's Clone
    (``_queue_clone_rights``). Only a job still waiting for a printer is copied here: a placed one is its
    printer's row, cloned there.
    """
    from backend.app.services.auto_queue_clone import CloneRefused, clone_auto_item
    from backend.app.services.queue_source_capture import refusal
    from backend.app.services.queue_sources import QueueSourceError

    src = await db.get(AutoQueueItem, item_id)
    if src is None:
        raise HTTPException(404, "Auto-queue item not found")
    await ensure_may_clone(db, creds, current_user, [src], keep_order)
    try:
        clone = await clone_auto_item(db, item_id, keep_order=keep_order, authority=await creds.capture())
    except LookupError:
        raise HTTPException(404, "Auto-queue item not found") from None
    except CloneRefused as exc:
        raise HTTPException(
            409,
            detail={
                "error": "auto_item_not_waiting",
                "message": "Only a job that is still waiting for a printer can be cloned in the AutoQueue.",
            },
        ) from exc
    except QueueSourceError as exc:
        raise refusal(exc) from exc
    response = await get_auto_queue_item(clone.id, db, current_user)
    from backend.app.services.queue_add_effects import announce_queue_add

    await announce_queue_add(response.library_file_name or response.archive_name or f"Job #{clone.id}")
    return response


@router.delete("/batch/{batch_id}", response_model=AutoQueueBatchActionResponse)
async def cancel_auto_queue_batch(
    batch_id: str,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_DELETE_ALL),
):
    """Cancel all pending items of a batch (mirrors ``POST /queue/batch/{id}/cancel``).

    Same rule as :func:`cancel_auto_queue_item`: an item that was never routed
    is deleted rather than parked in ``status='cancelled'``, because nothing
    can read such a row back. Items already routed keep their row.
    """
    from backend.app.core import database

    async with database.async_session() as preflight:
        ids = list((await preflight.scalars(select(AutoQueueItem.id).where(AutoQueueItem.batch_id == batch_id))).all())
    from backend.app.services.queue_cancel_scope import cancellation_scope, selection_changed

    async with cancellation_scope(ids, auto=True) as db:
        current_ids = set((await db.scalars(select(AutoQueueItem.id).where(AutoQueueItem.batch_id == batch_id))).all())
        if not current_ids <= set(ids):
            raise selection_changed()
        # Every row of the batch locked ascending, any status (an assigned row's printer copy is what the cancel
        # reaches), then the lanes read again from the locked rows: a placement that committed between the scope's
        # re-read and this lock put a copy in a lane the scope does not hold -- a refusal, nothing written (A20).
        from backend.app.services.queue_cancel_scope import _selection
        from backend.app.services.queue_counters import lock_auto_rows
        from backend.app.services.queue_ops import held_lanes

        await lock_auto_rows(db, current_ids)
        _identities, lanes_now = await _selection(db, sorted(current_ids), True)
        if not lanes_now <= held_lanes(db):
            raise selection_changed()
        pending_result = await db.execute(
            select(AutoQueueItem)
            .where(
                AutoQueueItem.batch_id == batch_id,
                AutoQueueItem.status.in_(["pending", "failed"]),
            )
            .order_by(AutoQueueItem.id)
        )
        pending = list(pending_result.scalars().all())

        now = datetime.now(timezone.utc)
        # The per-printer clean-up runs first, while every row of the batch is
        # still there to be matched against: the ``source_auto_item_id`` lookup
        # below has to see the pending ids too, in case the scheduler routed one
        # of them between our read and this transaction. Each cancelled printer
        # row is dated and its queue recounted (G03 E3a).
        if pending:
            assigned_ids = [it.assigned_to_item_id for it in pending if it.assigned_to_item_id is not None]
            # Pending in this batch shouldn't have assigned_to set, but defensive:
            if assigned_ids:
                await _cancel_promoted_rows(db, PrintQueueItem.id.in_(assigned_ids), now)

        # Also cancel assigned-but-pending items linked via source_auto_item_id
        auto_in_batch_ids_result = await db.execute(select(AutoQueueItem.id).where(AutoQueueItem.batch_id == batch_id))
        auto_ids = [row[0] for row in auto_in_batch_ids_result.all()]
        if auto_ids:
            await _cancel_promoted_rows(db, PrintQueueItem.source_auto_item_id.in_(auto_ids), now)

        # The detach and the deletes in ascending id, each delete flushed in that order (A20).
        for item in pending:
            if item.assigned_to_item_id is None:
                from backend.app.services.queue_counters import detach_auto_queue_refs

                await detach_auto_queue_refs(db, [item.id])
                await db.delete(item)
                await db.flush()
            else:
                item.status = "cancelled"
                item.cancelled_at = now

        await db.commit()
        return AutoQueueBatchActionResponse(affected=len(pending), batch_id=batch_id)


# Avoid unused-import warnings — these are referenced via type hints / FK strings
_ = Printer
_ = or_
