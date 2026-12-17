"""Duplicate a waiting AutoQueue job (G02 N11, upstream #3441 / #3440).

The AutoQueue's half of the queue's Clone (``queue_ops.clone_item``): one more copy of a job that
still waits for a printer, at the end of the AutoQueue, printing the same captured bytes with the
same choices. The copy is new work — its author is whoever cloned it, and its filaments are judged
by that person's scope (N52 §6.3) — and a sibling of the job's batch, as a printer-queue clone is.

The bytes gain a second owner, so the copy is written under the storage guard after the blob is
re-read ``ready`` (``reusing_sources``, m173 §9), and its source link comes from the one rule
(``queue_source_link``, G03 B A27): the original it was captured from, proven, or nothing.
"""

from __future__ import annotations

import logging
from copy import deepcopy

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.auto_queue import AutoQueueItem

logger = logging.getLogger(__name__)

# The columns a copy does not take from its job as they are, each with the reason
# (``test_auto_queue_clone`` sets every column and fails on one neither copied nor named here).
NOT_CARRIED = {
    "id": "identity",
    "recovery_identity": "a copy is a new row; an old recovery preview must never name it",
    "created_at": "a new row",
    "created_by_id": "the cloner is the copy's author (WS-13 E13 Q-02), set by the caller",
    "position": "appended to the end of the AutoQueue",
    "status": "a copy starts pending",
    "waiting_reason": "the copy's own routing writes its wait",
    "assigned_to_item_id": "the placement of the job that was routed, not of its copy",
    "assigned_at": "the same placement",
    "cancelled_at": "lifecycle of the job",
    "failed_return_count": "returns of THIS job to the AutoQueue; a copy was never returned",
    "failed_return_proof": "the same returns",
    "unsent_return_count": "the same returns",
    "unsent_return_proof": "the same returns",
    "been_jumped": "shortest-first fairness owed to the job that waited; a copy starts unjumped",
    "rebalanced_at": "the job's rebalance history; the copy keeps the model it was rebalanced to",
    "rebalanced_from_model": "the same history",
    "swap_declaration_identity": "a copy is a new incarnation of the work (swap-source-declaration spec r3 §3)",
    "archive_id": "the source link: the one rule writes it (queue_source_link.apply_link)",
    "library_file_id": "the source link: the one rule writes it",
    "source_snapshot": "written again with the declaration recorded (snapshot_for_copy)",
    "cleanup_library_identity": "a removal is its author's delete, asked at the door (N07); the cloner asked none",
}


class CloneRefused(Exception):
    """The job is not waiting for a printer, so no copy is made of it here (the route says why)."""


def copy_fields(src: AutoQueueItem, position: int) -> AutoQueueItem:
    """The copy's columns from ``src``: every choice of the job, none of its history (``NOT_CARRIED``)."""
    return AutoQueueItem(
        queue_source_id=src.queue_source_id,
        # Replaced by the caller with ``snapshot_for_copy``; carried so the copy is never without one.
        source_snapshot=deepcopy(src.source_snapshot),
        created_by_id=src.created_by_id,
        archive_id=src.archive_id,
        library_file_id=src.library_file_id,
        order_print_options=deepcopy(src.order_print_options),
        slicer_options=deepcopy(src.slicer_options),
        auto_eject=src.auto_eject,
        auto_eject_settings=deepcopy(src.auto_eject_settings),
        project_id=src.project_id,
        project_line_id=src.project_line_id,
        target_model=src.target_model,
        target_location_id=src.target_location_id,
        required_filament_types=src.required_filament_types,
        filament_overrides=src.filament_overrides,
        feed_policy=src.feed_policy,
        force_color_match=src.force_color_match,
        allow_base_material_match=src.allow_base_material_match,
        plate_id=src.plate_id,
        bed_levelling=src.bed_levelling,
        flow_cali=src.flow_cali,
        layer_inspect=src.layer_inspect,
        timelapse=src.timelapse,
        timelapse_storage=src.timelapse_storage,
        use_ams=src.use_ams,
        mesh_mode_fast_check=src.mesh_mode_fast_check,
        gcode_injection=src.gcode_injection,
        execute_swap_macros=src.execute_swap_macros,
        swap_macro_events=src.swap_macro_events,
        selected_macro_ids=src.selected_macro_ids,
        nozzle_mapping=src.nozzle_mapping,
        scheduled_time=src.scheduled_time,
        manual_start=src.manual_start,
        auto_off_after=src.auto_off_after,
        require_previous_success=src.require_previous_success,
        label=src.label,
        print_time_seconds=src.print_time_seconds,
        batch_id=src.batch_id,
        position=position,
        status="pending",
    )


async def _ensure_clone_allowed(db: AsyncSession, src: AutoQueueItem, authority) -> None:
    """N52 §6.3: the cloner becomes the copy's author, so the copy's filaments are judged by the
    cloner's scope — 403 in the routing refusal shape."""
    from backend.app.core.filament_scope import writer_filament_scope
    from backend.app.services.filament_intake import ensure_job_allowed, read_item_requirements
    from backend.app.services.filament_policy import auto_policy

    scope = await writer_filament_scope(db, authority)
    if scope.unrestricted:
        return
    requirements = await read_item_requirements(db, src)
    if requirements.status == "ok":
        ensure_job_allowed(scope, requirements, auto_policy(src))


async def clone_auto_item(db: AsyncSession, item_id: int, *, keep_order: bool = True, authority=None) -> AutoQueueItem:
    """Insert a copy of the waiting AutoQueue job ``item_id`` at the end of the AutoQueue and commit.

    Refuses (``CloneRefused``) a job that is not waiting — one placed, failed or cancelled is a
    printer's row or the operator's to retry — and a job that changed while it was read
    (``SourceUnreadable``, the queue's "clone source changed").
    """
    from backend.app.services import queue_source_link
    from backend.app.services.filament_intake import snapshot_for_copy
    from backend.app.services.publication_authority import current_creator, queue_item_access
    from backend.app.services.queue_source_capture import reusing_sources
    from backend.app.services.queue_sources import SourceUnreadable

    src = await db.get(AutoQueueItem, item_id)
    if src is None:
        raise LookupError(item_id)
    if src.status != "pending":
        raise CloneRefused(item_id)
    await _ensure_clone_allowed(db, src, authority)
    pin = (src.recovery_identity, src.queue_source_id, src.batch_id)
    link_plan = queue_source_link.plan_link(src, insert=True)

    async with reusing_sources(
        db,
        [src.queue_source_id],
        authority=authority,
        source_access=queue_item_access([src], model=AutoQueueItem),
    ):
        await queue_source_link.lock_plans(db, [link_plan])
        src = await db.scalar(
            select(AutoQueueItem).where(AutoQueueItem.id == item_id).execution_options(populate_existing=True)
        )
        if src is None or src.status != "pending" or (src.recovery_identity, src.queue_source_id, src.batch_id) != pin:
            raise SourceUnreadable("clone source changed")
        creator = await current_creator(db, authority)
        position = (
            await db.scalar(
                select(func.coalesce(func.max(AutoQueueItem.position), 0)).where(AutoQueueItem.status == "pending")
            )
        ) or 0
        clone = copy_fields(src, position + 1)
        if not queue_source_link.apply_link(clone, link_plan, source=src):
            raise SourceUnreadable("clone source changed")
        clone.source_snapshot = await snapshot_for_copy(db, src)
        clone.created_by_id = creator.id if creator is not None else None
        if not keep_order:
            clone.project_id = None
            clone.project_line_id = None
        db.add(clone)
        await db.commit()
        await db.refresh(clone)
    logger.info("Cloned AutoQueue job %s -> %s", item_id, clone.id)
    return clone
