"""Creating a print-queue item — one definition.

Every gate lives here: the queue must exist, the caller must own what they are
queueing, the filename must survive FAT32, the file must actually be sliced, and
a G-code 3MF sliced for one printer model must not be queued to a printer that
cannot run it (#2578). A paused queue is NOT a gate — see the comment below.

Extracted when a second, bulk route needed the same gates. That route is gone —
the file manager now opens the scheduling dialog once per file, so the only
caller is ``POST /queue/`` (the router's prefix is ``/queue``; the module is
named ``print_queue`` and the path is not). The extraction stays anyway: it is
where the gates are, and a caller that re-implemented any of them would drift,
with the drift surfacing as prints that fail at dispatch rather than as an error
somebody sees.

``HTTPException`` is the raised form because the route re-raises it unchanged.
"""

import json
import uuid
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.filament_scope import writer_filament_scope
from backend.app.core.permissions import Permission
from backend.app.models.archive import PrintArchive
from backend.app.models.library import LibraryFile, owner_scope_sees
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer_queue import PrinterQueue
from backend.app.models.queue_source import QueueSource
from backend.app.models.user import User
from backend.app.schemas.calibration_mode import mode_to_bool
from backend.app.schemas.print_queue import PrintQueueItemCreate
from backend.app.services import archive_listing, queue_sources
from backend.app.services.filament_intake import (
    ensure_job_allowed,
    item_descriptor,
    require_source_requirements,
    resolve_source_path,
    routing_detail,
    snapshot_for_copy,
    source_display_filename,
)
from backend.app.services.filament_policy import choices_policy, record_queue_source, serialize_policy
from backend.app.services.filament_requirements import PrintRequirementsCache
from backend.app.services.library_helpers import NOT_SLICED_DETAIL, UNSLICED_PROJECT_DETAIL, sliced_source_refusal
from backend.app.services.order_filing import resolve_line_id, resolve_link
from backend.app.services.printer_manager import printer_manager
from backend.app.services.printer_occupancy import queue_header_holds
from backend.app.services.queue_ops import place_pending_block, queue_scope_lock
from backend.app.services.queue_publication import PublicationReceipt
from backend.app.services.queue_source_capture import (
    StagedSource,
    capture_staged,
    discard_staged,
    plan_capture,
    publish_staged,
    reusing_sources,
    staged_requirements,
    swap_request,
)
from backend.app.services.source_io import SourceUnavailable
from backend.app.utils.filename import InvalidFilenameError, validate_print_filename
from backend.app.utils.model_compatibility import model_compatibility


def _rack_choice_json(data: PrintQueueItemCreate) -> str | None:
    """The rack-position pick as the column stores it (upstream #1784); None = auto."""
    return json.dumps(data.nozzle_rack_choice) if data.nozzle_rack_choice else None


async def _check_captured_model(db: AsyncSession, printer_id: int | None, file_model: str | None) -> None:
    """Decide from the captured file, never stale archive or library metadata."""
    if printer_id is None or not file_model:
        return
    from backend.app.models.printer import Printer

    printer_model = await db.scalar(select(Printer.model).where(Printer.id == printer_id))
    if (
        model_compatibility(file_model, printer_manager.effective_model_for(printer_id, printer_model))
        == "incompatible"
    ):
        raise HTTPException(
            400, f"File was sliced for {file_model} and cannot be dispatched to a {printer_model} printer"
        )


async def _ensure_filaments_allowed(db, authority, current_user, requirements, data) -> None:
    """N52 §6.3: the writer may print every filament the job asks for — 403 in the routing
    refusal shape otherwise. A file that names no filament (raw G-code) has nothing to judge here."""
    if requirements is None:
        return
    scope = await writer_filament_scope(db, authority, current_user)
    ensure_job_allowed(scope, requirements, choices_policy(data.model_dump()))


async def add_items_to_printer_queue(
    db: AsyncSession,
    data: PrintQueueItemCreate,
    current_user: User | None,
    *,
    publication_receipt: PublicationReceipt | None = None,
    authority=None,
) -> tuple[list[PrintQueueItem], PrinterQueue]:
    """Validate, build and persist ``data.quantity`` queue items.

    Returns the created items (in position order) and the queue they landed in,
    so the caller can build its own response without re-querying for the
    printer's name.

    ``publication_receipt`` (``services/queue_publication.py``) is claimed under the queue's scope lock before any row and
    recorded with the rows' ids in the publication's own transaction; without it nothing changes.
    """
    from backend.app.services.publication_authority import actor_for_writer

    authority = actor_for_writer(current_user, authority=authority, receipt=publication_receipt)
    if data.enqueue_position == "next" and (data.manual_start or data.scheduled_time is not None):
        raise HTTPException(
            422,
            {"code": "next_requires_asap", "message": "Run next is available only for ASAP jobs"},
        )

    sources = sum(bool(value) for value in (data.archive_id, data.library_file_id, data.source_queue_item_id))
    if sources != 1:
        raise HTTPException(400, "Provide exactly one of archive_id, library_file_id, or source_queue_item_id")
    if data.source_queue_item_id:
        if publication_receipt is not None:
            raise ValueError("A publication receipt is not supported for a copy of an existing queue job")
        return await _add_items_from_queue_source(db, data, current_user, authority=authority)

    # Validate queue exists
    result = await db.execute(
        select(PrinterQueue).options(selectinload(PrinterQueue.printer)).where(PrinterQueue.id == data.queue_id)
    )
    queue = result.scalar_one_or_none()
    if not queue:
        raise HTTPException(400, "Queue not found")

    # An ARCHIVED printer takes no new work (m105). Archiving retires a printer
    # from every list the operator can see while its queue row stays for the
    # history — which is why a queue id alone used to be enough to get past
    # here, leaving this the last queue door that still accepted work for a
    # retired machine. 404 and this wording deliberately match the plan's
    # enqueue endpoint (``routes/projects.py``): the printer is not busy or
    # unavailable, it is gone.
    if queue.printer is not None and queue.printer.archived:
        raise HTTPException(404, "Printer not found")

    # ⚠️ A paused queue still ACCEPTS new items — deliberately, since 2026-09-01.
    # Pause stops dispatch, not planning: the item lands visibly at the end of
    # that printer's queue and waits there until somebody resumes it, which is
    # what an operator filling the plan for a printer they parked actually
    # wants. The gate used to live here (409, from the m067 pause feature) and
    # was the only asymmetry between the two dialogs — "Print now" dispatches
    # through ``background_dispatch``, which never asked, so the same file could
    # be pushed at a paused printer while merely QUEUEING it was refused.
    # What pause still means is untouched: ``print_scheduler.check_queue`` skips
    # items in a paused queue and ``auto_queue_eligibility.find_eligible_printer``
    # won't route work here — the AUTOMATIC paths stay closed, only the human's
    # own hand is let in.

    # Validate archive exists (if provided) and get it for filament extraction
    archive = None
    if data.archive_id:
        result = await db.execute(select(PrintArchive).where(PrintArchive.id == data.archive_id))
        archive = result.scalar_one_or_none()
        # A calibration print's row is not an archive entry (``archive_listing``): nothing to print from.
        if not archive_listing.is_listed(archive):
            raise HTTPException(400, "Archive not found")
        ensure_source_visible(current_user, archive=archive)

    # Validate library file exists (if provided) and get it for filament extraction.
    # Trash bin (#1008): a trashed file is refused HERE, before the copy, as the AutoQueue
    # door refuses it -- not by the publication after a walk over the share (G03 D7.4).
    library_file = None
    if data.library_file_id:
        result = await db.execute(LibraryFile.active().where(LibraryFile.id == data.library_file_id))
        library_file = result.scalar_one_or_none()
        if not library_file:
            raise HTTPException(400, "Library file not found")
        ensure_source_visible(current_user, library_file=library_file)

        # Pre-flight: refuse a FAT32-illegal filename at queue time rather than
        # letting the item sit pending only to fail at FTP dispatch (upstream #1540).
        try:
            validate_print_filename(library_file.filename)
        except InvalidFilenameError as e:
            raise HTTPException(400, str(e))

        # Same reason, one step earlier: an STL has nothing to send. The
        # dispatcher refuses it too, but by then the item has been sitting
        # pending and the refusal reaches nobody. Held by the bulk library route
        # until that route was replaced by the Schedule dialog; it belongs here,
        # where every caller passes. A sliced 3MF named ``Foo.3mf`` passes on its
        # contents (upstream #2993) — the file manager offers it Print — and a
        # project saved as ``Foo.gcode.3mf`` is refused on them (upstream #3435).
        refusal = await sliced_source_refusal(
            library_file.filename,
            resolve_source_path(library_file=library_file),
            file_metadata=library_file.file_metadata,
            may_have_changed=bool(library_file.is_external),
        )
        if refusal is not None:
            raise HTTPException(
                400, UNSLICED_PROJECT_DETAIL if refusal == UNSLICED_PROJECT_DETAIL else NOT_SLICED_DETAIL
            )

    # The order and its line, through the one check every door of new work asks
    # (WS-13 E13 O21): the order exists, the line is one of its own (naming only
    # the line names its order), and the order is open. A file does not belong to
    # an order, so there is nothing to fall back on.
    # ⚠️ Asked HERE, before the copy (§5 step 1 lists the order/plate choices
    # among what is checked first) — a bogus id must cost no walk over a share.
    # Which line an unnamed one resolves TO is asked later, inside the
    # publication's transaction, because that answer needs the plate the
    # captured bytes resolved.
    effective_project_id, _ = await resolve_link(db, data.project_id, data.project_line_id)

    # ⚠️ ONE capture for the whole request, however many copies come out of it
    # (spec §5's fan-out rule, A01) — and the request's transaction is released
    # first. The copy can take minutes over a share, and this function committed
    # at the end anyway: the commit here only moves earlier, which is what stops
    # an add holding a read snapshot (on SQLite, the write lock) for the length
    # of a walk over somebody's NAS while nothing else can write.
    #
    # Both answers this function still needs from the QUEUE are read before that
    # commit, as values: everything after it belongs to another transaction, and a
    # relationship reached across the commit would be a lazy load on an async
    # session (a ``MissingGreenlet``) the day somebody builds a session with
    # ``expire_on_commit=True``.
    printer_swap_on = bool(queue.printer and queue.printer.swap_mode_enabled)
    printer_id = queue.printer_id
    plan = plan_capture(archive=archive, library_file=library_file)
    await db.commit()
    staged = await capture_staged(plan)
    try:
        # §5 step 4 — the requirements, the resolved plate and the policy below
        # are built from the CAPTURED bytes. That is also what makes the plate
        # check real: a request naming a plate this file does not have is refused
        # here, with the staged copy still in hand and nothing published.
        requirements = await staged_requirements(
            staged, PrintRequirementsCache(), archive, library_file, data.plate_id, allow_raw_gcode=True
        )
        if requirements is not None:
            used_slots = {filament["slot_id"] for filament in requirements.used_filaments}
            if any(override.slot_id not in used_slots for override in data.filament_overrides or []):
                raise HTTPException(422, routing_detail("override_slot_not_used"))
            data = data.model_copy(update={"plate_id": requirements.resolved_plate_id})
            await _check_captured_model(db, queue.printer_id, requirements.model)
            await _ensure_filaments_allowed(db, authority, current_user, requirements, data)
        created_ids = await _publish_items(
            data,
            staged,
            requirements,
            printer_id,
            printer_swap_on,
            effective_project_id,
            current_user,
            archive,
            library_file,
            publication_receipt=publication_receipt,
            authority=authority,
            queue_identity=queue.recovery_identity,
        )
    except BaseException:
        await discard_staged(staged)
        raise

    # Re-read in the CALLER's session: the rows were written by the publication's
    # own transaction, and the route builds its response through relationships
    # only a live session can load.
    items = list(
        (
            await db.execute(
                select(PrintQueueItem).where(PrintQueueItem.id.in_(created_ids)).order_by(PrintQueueItem.position)
            )
        )
        .scalars()
        .all()
    )
    return items, queue


async def _add_items_from_queue_source(
    db: AsyncSession,
    data: PrintQueueItemCreate,
    current_user: User | None,
    *,
    authority=None,
) -> tuple[list[PrintQueueItem], PrinterQueue]:
    """Append rows backed by an existing job's managed source.

    This is deliberately a separate path from capture.  Once a queue row owns
    a ``QueueSource``, its original archive/library file is only navigation
    metadata: copying the row must neither stat nor reopen it.  The source is
    re-read under ``reusing_sources`` immediately before the insert, which is
    the GC-safe hand-off for adding another owner of immutable bytes.
    """
    result = await db.execute(
        select(PrinterQueue).options(selectinload(PrinterQueue.printer)).where(PrinterQueue.id == data.queue_id)
    )
    queue = result.scalar_one_or_none()
    if queue is None:
        raise HTTPException(400, "Queue not found")
    if queue.printer is not None and queue.printer.archived:
        raise HTTPException(404, "Printer not found")

    source_item = (
        await db.execute(select(PrintQueueItem).where(PrintQueueItem.id == data.source_queue_item_id))
    ).scalar_one_or_none()
    if source_item is None:
        raise HTTPException(404, "Queue item not found")
    if (
        current_user is not None
        and not current_user.has_permission(Permission.QUEUE_READ_ALL.value)
        and (source_item.created_by_id is None or source_item.created_by_id != current_user.id)
    ):
        raise HTTPException(404, "Queue item not found")

    descriptor = await item_descriptor(db, source_item)
    if descriptor is None or descriptor.queue_source_id is None:
        raise HTTPException(422, routing_detail("source_unreadable"))
    try:
        filename = source_display_filename(descriptor)
    except SourceUnavailable:
        raise HTTPException(422, routing_detail("source_unreadable")) from None
    try:
        validate_print_filename(filename)
    except InvalidFilenameError as exc:
        raise HTTPException(422, routing_detail("source_unreadable")) from exc
    # The snapshot keeps the name it was captured under, so a sliced ``Foo.3mf``
    # is judged on the captured bytes, exactly as the job that owns them was.
    if await sliced_source_refusal(filename, descriptor.path) is not None:
        raise HTTPException(422, routing_detail("source_unreadable"))

    # Read only the immutable object, pinned against collection.  The original
    # archive/library rows are intentionally not loaded on this route.
    try:
        async with queue_sources.pin(descriptor.queue_source_id):
            requirements = await require_source_requirements(
                PrintRequirementsCache(),
                plate_id=data.plate_id,
                allow_raw_gcode=True,
                descriptor=descriptor,
            )
    except HTTPException:
        raise
    except (OSError, SourceUnavailable):
        raise HTTPException(422, routing_detail("source_unreadable")) from None

    if requirements is not None:
        used_slots = {filament["slot_id"] for filament in requirements.used_filaments}
        if any(override.slot_id not in used_slots for override in data.filament_overrides or []):
            raise HTTPException(422, routing_detail("override_slot_not_used"))
        data = data.model_copy(update={"plate_id": requirements.resolved_plate_id})
        if requirements.model and queue.printer_id is not None:
            from backend.app.models.printer import Printer

            printer_model = (
                await db.execute(select(Printer.model).where(Printer.id == queue.printer_id))
            ).scalar_one_or_none()
            if (
                model_compatibility(
                    requirements.model, printer_manager.effective_model_for(queue.printer_id, printer_model)
                )
                == "incompatible"
            ):
                raise HTTPException(
                    400,
                    f"File was sliced for {requirements.model} and cannot be dispatched to a {printer_model} printer",
                )
        await _ensure_filaments_allowed(db, authority, current_user, requirements, data)

    effective_project_id, _ = await resolve_link(db, data.project_id, data.project_line_id)

    printer_swap_on = bool(queue.printer and queue.printer.swap_mode_enabled)
    printer_id = queue.printer_id
    batch_id = str(uuid.uuid4()) if data.quantity > 1 else None
    ams_mapping_json = json.dumps(data.ams_mapping) if data.ams_mapping else None
    # The parent's own declaration, never its display name (swap-source-lifecycle spec r4 §8).
    execute_swap_macros, swap_events = swap_request(
        descriptor.swap_fact.value,
        execute=data.execute_swap_macros,
        events=data.swap_macro_events,
        printer_swap_mode=printer_swap_on,
    )
    swap_macro_events_json = json.dumps(swap_events) if swap_events else None
    selected_macro_ids_json = json.dumps(data.selected_macro_ids) if data.selected_macro_ids is not None else None
    routing = (
        serialize_policy(
            choices_policy(data.model_dump(), printer_manager.get_feed_snapshot(printer_id)),
            archive_id=source_item.archive_id,
            library_file_id=source_item.library_file_id,
            requirements=requirements,
            plate_id=data.plate_id,
            printer_id=printer_id,
        )
        if requirements
        else None
    )
    # The copy prints the parent's bytes and records the parent's declaration in its own new dict.
    copied_snapshot = await snapshot_for_copy(db, source_item)
    created_ids: list[int] = []

    # Re-read state under the storage guard and commit the new owner while the
    # guard is held.  Do not put ZIP reads here: this section must stay short.
    try:
        from backend.app.services.publication_authority import queue_item_access

        async with reusing_sources(
            db,
            [descriptor.queue_source_id],
            authority=authority,
            printer_id=queue.printer_id,
            source_access=queue_item_access([source_item]),
        ) as sources:
            source = sources[descriptor.queue_source_id]
            from backend.app.services.publication_authority import current_creator

            creator = await current_creator(db, authority, current_user)
            async with queue_scope_lock(db, data.queue_id):
                if not await queue_header_holds(db, data.queue_id, queue.recovery_identity):
                    raise HTTPException(400, "Queue not found")
                project_line_id = data.project_line_id
                if project_line_id is None and effective_project_id is not None:
                    project_line_id = await resolve_line_id(
                        db,
                        project_id=effective_project_id,
                        library_file_id=source_item.library_file_id,
                        plate_index=data.plate_id,
                    )
                from backend.app.services.order_auto_eject import capture

                eject, eject_settings = await capture(
                    db,
                    project_id=effective_project_id,
                    options=data,
                    inherited=source_item.auto_eject,
                    inherited_settings=source_item.auto_eject_settings,
                    preserve=True,
                )
                stamped_routing = record_queue_source(routing, source)
                rows = [
                    PrintQueueItem(
                        queue_source_id=source.id,
                        source_snapshot=deepcopy(copied_snapshot),
                        auto_eject=eject,
                        auto_eject_settings=eject_settings,
                        queue_id=data.queue_id,
                        archive_id=source_item.archive_id,
                        library_file_id=source_item.library_file_id,
                        scheduled_time=data.scheduled_time,
                        auto_off_after=data.auto_off_after,
                        manual_start=data.manual_start,
                        label=data.label,
                        require_previous_success=data.require_previous_success,
                        ams_mapping=ams_mapping_json,
                        nozzle_rack_choice=_rack_choice_json(data),
                        filament_routing=stamped_routing,
                        plate_id=data.plate_id,
                        bed_levelling=mode_to_bool(data.bed_levelling),
                        bed_levelling_mode=data.bed_levelling,
                        flow_cali=mode_to_bool(data.flow_cali),
                        flow_cali_mode=data.flow_cali,
                        layer_inspect=data.layer_inspect,
                        timelapse=data.timelapse,
                        timelapse_storage=data.timelapse_storage,
                        use_ams=data.use_ams,
                        nozzle_offset_cali=mode_to_bool(data.nozzle_offset_cali),
                        nozzle_offset_cali_mode=data.nozzle_offset_cali,
                        mesh_mode_fast_check=data.mesh_mode_fast_check,
                        execute_swap_macros=execute_swap_macros,
                        swap_macro_events=swap_macro_events_json,
                        selected_macro_ids=selected_macro_ids_json,
                        gcode_injection=data.gcode_injection,
                        preheat_override=data.preheat_override,
                        preheat_chamber_target_override=data.preheat_chamber_target_override,
                        project_id=effective_project_id,
                        project_line_id=project_line_id,
                        position=0,
                        status="pending",
                        batch_id=batch_id,
                        created_by_id=creator.id if creator else None,
                    )
                    for _ in range(data.quantity)
                ]
                await place_pending_block(
                    db,
                    data.queue_id,
                    rows,
                    enqueue_position=data.enqueue_position,
                )
                db.add_all(rows)
                await db.flush()
                created_ids.extend(row.id for row in rows)
                from backend.app.services.queue_counters import update_queue_counters

                await update_queue_counters(db, data.queue_id)
                await db.commit()
    except queue_sources.QueueSourceError as exc:
        await db.rollback()
        raise HTTPException(exc.http_status, routing_detail(exc.reason)) from exc

    items = list(
        (
            await db.execute(
                select(PrintQueueItem).where(PrintQueueItem.id.in_(created_ids)).order_by(PrintQueueItem.position)
            )
        )
        .scalars()
        .all()
    )
    return items, queue


async def _publish_items(
    data: PrintQueueItemCreate,
    staged: StagedSource,
    requirements,
    printer_id: int | None,
    printer_swap_on: bool,
    effective_project_id: int | None,
    current_user: User | None,
    archive,
    library_file,
    *,
    publication_receipt: PublicationReceipt | None = None,
    authority=None,
    queue_identity: str | None = None,
) -> list[int]:
    """Publish the captured bytes and write the rows in ONE transaction (§5 step 6).

    Everything that has to be atomic with the blob's row lives in ``attach``: the
    advisory lock, the position, the line the plate resolved to, the items and
    the queue's counters. ``publish`` runs it under the storage-mutation guard
    and commits it — after the file is in its final place, never before.

    The heavy read (the 3MF parse) is deliberately already done by the caller:
    the guard is process-wide, so a ZIP parse under it would serialise every
    other publication behind this one.
    """
    # For quantity > 1, group copies under a shared batch_id
    batch_id = str(uuid.uuid4()) if data.quantity > 1 else None
    ams_mapping_json = json.dumps(data.ams_mapping) if data.ams_mapping else None

    # Swap-macro execution, decided from the declaration the CAPTURE confirmed and
    # the target printer's swap mode (swap-source-lifecycle spec r4 §8): stored
    # state never lies about what fires at dispatch, and an unknown source asked
    # for our macros is refused here, before anything is published.
    execute_swap_macros, swap_events = swap_request(
        staged.receipt.swap_fact.value,
        execute=data.execute_swap_macros,
        events=data.swap_macro_events,
        printer_swap_mode=printer_swap_on,
    )
    swap_macro_events_json = json.dumps(swap_events) if swap_events else None
    # Encoded even when empty: "the operator ticked nothing" and "no selection
    # was ever made" are the same to the trigger, but only the caller can tell
    # them apart, so the caller's answer is stored verbatim.
    selected_macro_ids_json = json.dumps(data.selected_macro_ids) if data.selected_macro_ids is not None else None

    routing = (
        serialize_policy(
            choices_policy(data.model_dump(), printer_manager.get_feed_snapshot(printer_id)),
            archive_id=data.archive_id,
            library_file_id=data.library_file_id,
            requirements=requirements,
            plate_id=data.plate_id,
            printer_id=printer_id,
        )
        if requirements
        else None
    )
    created_ids: list[int] = []

    async def attach(session: AsyncSession, source: QueueSource) -> None:
        from backend.app.services.publication_authority import current_creator

        creator = await current_creator(session, authority, current_user)
        async with queue_scope_lock(session, data.queue_id):
            # The header the validation read, under its lane (G03 B, A25).
            if not await queue_header_holds(session, data.queue_id, queue_identity):
                raise HTTPException(400, "Queue not found")
            if publication_receipt is not None:
                # Under the queue's scope lock, before any row: a refusal here rolls the whole publication back.
                await publication_receipt.claim(session, source)
            project_line_id = data.project_line_id
            if project_line_id is None and effective_project_id is not None:
                # The caller named the order and not the line — file the line
                # ourselves when the plate points at exactly one (spec pass 7,
                # Decision 4a). Without it the row counts nowhere in the order's plan
                # block, which is how "still needed: 5" survived four of them being
                # queued. ``None`` is an ordinary answer: an ambiguous plate is left
                # unfiled, and the plan's implicit branch re-asks the same question on
                # every read. Asked with the plate the captured bytes resolved.
                project_line_id = await resolve_line_id(
                    session,
                    project_id=effective_project_id,
                    library_file_id=data.library_file_id,
                    plate_index=data.plate_id,
                )

            # Hoisted: every copy shares one intent, so the JSON is parsed and
            # re-serialised once rather than per row (review m5).
            from backend.app.services.order_auto_eject import capture

            eject, eject_settings = await capture(session, project_id=effective_project_id, options=data)
            stamped_routing = record_queue_source(routing, source)
            items: list[PrintQueueItem] = []
            for _ in range(data.quantity):
                items.append(
                    PrintQueueItem(
                        queue_source_id=source.id,
                        source_snapshot=queue_sources.snapshot_for(staged.receipt, source),
                        auto_eject=eject,
                        auto_eject_settings=eject_settings,
                        queue_id=data.queue_id,
                        archive_id=data.archive_id,
                        library_file_id=data.library_file_id,
                        scheduled_time=data.scheduled_time,
                        auto_off_after=data.auto_off_after,
                        manual_start=data.manual_start,
                        label=data.label,
                        require_previous_success=data.require_previous_success,
                        ams_mapping=ams_mapping_json,
                        nozzle_rack_choice=_rack_choice_json(data),
                        filament_routing=stamped_routing,
                        plate_id=data.plate_id,
                        bed_levelling=mode_to_bool(data.bed_levelling),
                        bed_levelling_mode=data.bed_levelling,
                        flow_cali=mode_to_bool(data.flow_cali),
                        flow_cali_mode=data.flow_cali,
                        layer_inspect=data.layer_inspect,
                        timelapse=data.timelapse,
                        timelapse_storage=data.timelapse_storage,
                        use_ams=data.use_ams,
                        nozzle_offset_cali=mode_to_bool(data.nozzle_offset_cali),
                        nozzle_offset_cali_mode=data.nozzle_offset_cali,
                        mesh_mode_fast_check=data.mesh_mode_fast_check,
                        execute_swap_macros=execute_swap_macros,
                        swap_macro_events=swap_macro_events_json,
                        selected_macro_ids=selected_macro_ids_json,
                        gcode_injection=data.gcode_injection,
                        preheat_override=data.preheat_override,
                        preheat_chamber_target_override=data.preheat_chamber_target_override,
                        project_id=effective_project_id,
                        project_line_id=project_line_id,
                        position=0,
                        status="pending",
                        batch_id=batch_id,
                        created_by_id=creator.id if creator else None,
                    )
                )
            await place_pending_block(
                session,
                data.queue_id,
                items,
                enqueue_position=data.enqueue_position,
            )
            session.add_all(items)
            await session.flush()
            created_ids.extend(item.id for item in items)

            # Update queue counters (full recount for accuracy) — in the same
            # transaction as the rows they count.
            from backend.app.services.queue_counters import update_queue_counters

            await update_queue_counters(session, data.queue_id)
            if publication_receipt is not None:
                # The exact ids, in the transaction that commits them: a receipt and its jobs, or neither.
                await publication_receipt.record(session, queue_item_ids=list(created_ids), auto_item_ids=[])

    from backend.app.services.publication_authority import original_source_access

    await publish_staged(
        staged,
        attach,
        authority=authority,
        printer_id=printer_id,
        source_access=original_source_access(
            authority, archive_id=data.archive_id, library_file_id=data.library_file_id
        ),
    )
    return created_ids


def _new_rows_for_data(
    data: PrintQueueItemCreate,
    *,
    source: QueueSource,
    source_snapshot: dict | None,
    requirements,
    printer_id: int | None,
    swap_columns: tuple[bool, list[str] | None],
    effective_project_id: int | None,
    project_line_id: int | None,
    current_user: User | None,
    archive_id: int | None,
    library_file_id: int | None,
    eject: tuple[bool, dict],
) -> list[PrintQueueItem]:
    """Build one requested plate's rows without assigning their queue position.

    ``eject`` is ``order_auto_eject.capture``'s answer for this plate, asked by the caller in the
    publication's transaction exactly as ``POST /queue`` asks it (G03 D7.1): a "Run next" under an
    auto-eject order, of an auto-eject archive or of an auto-eject job used to land without it.
    """
    auto_eject, auto_eject_settings = eject
    routing = (
        serialize_policy(
            choices_policy(data.model_dump(), printer_manager.get_feed_snapshot(printer_id)),
            archive_id=archive_id,
            library_file_id=library_file_id,
            requirements=requirements,
            plate_id=data.plate_id,
            printer_id=printer_id,
        )
        if requirements
        else None
    )
    # Decided before the publication by ``swap_request`` (swap-source-lifecycle spec r4 §8).
    execute_swap_macros, swap_events = swap_columns
    swap_macro_events_json = json.dumps(swap_events) if swap_events else None
    batch_id = str(uuid.uuid4()) if data.quantity > 1 else None
    return [
        PrintQueueItem(
            queue_source_id=source.id,
            # One dict per job: a quantity of N is N jobs, each owning its payload.
            source_snapshot=deepcopy(source_snapshot),
            auto_eject=auto_eject,
            auto_eject_settings=deepcopy(auto_eject_settings),
            queue_id=data.queue_id,
            archive_id=archive_id,
            library_file_id=library_file_id,
            scheduled_time=data.scheduled_time,
            auto_off_after=data.auto_off_after,
            manual_start=data.manual_start,
            label=data.label,
            require_previous_success=data.require_previous_success,
            ams_mapping=json.dumps(data.ams_mapping) if data.ams_mapping else None,
            nozzle_rack_choice=_rack_choice_json(data),
            filament_routing=record_queue_source(routing, source),
            plate_id=data.plate_id,
            bed_levelling=mode_to_bool(data.bed_levelling),
            bed_levelling_mode=data.bed_levelling,
            flow_cali=mode_to_bool(data.flow_cali),
            flow_cali_mode=data.flow_cali,
            layer_inspect=data.layer_inspect,
            timelapse=data.timelapse,
            timelapse_storage=data.timelapse_storage,
            use_ams=data.use_ams,
            nozzle_offset_cali=mode_to_bool(data.nozzle_offset_cali),
            nozzle_offset_cali_mode=data.nozzle_offset_cali,
            mesh_mode_fast_check=data.mesh_mode_fast_check,
            execute_swap_macros=execute_swap_macros,
            swap_macro_events=swap_macro_events_json,
            selected_macro_ids=json.dumps(data.selected_macro_ids) if data.selected_macro_ids is not None else None,
            gcode_injection=data.gcode_injection,
            preheat_override=data.preheat_override,
            preheat_chamber_target_override=data.preheat_chamber_target_override,
            project_id=effective_project_id,
            project_line_id=project_line_id,
            position=0,
            status="pending",
            batch_id=batch_id,
            created_by_id=current_user.id if current_user else None,
        )
        for _ in range(data.quantity)
    ]


async def _effective_project_ids(db: AsyncSession, data_items: list[PrintQueueItemCreate]) -> list[int | None]:
    """Validate project references for all plates before touching their source."""
    return [(await resolve_link(db, data.project_id, data.project_line_id))[0] for data in data_items]


def ensure_source_visible(
    current_user: User | None, *, archive: PrintArchive | None = None, library_file: LibraryFile | None = None
) -> None:
    """The source a caller queues must be one they may read (security #2) — 404, not 403,
    so an id that exists but is out of reach reads like one that does not. ``archives:read_all``
    or the caller's own archive; ``library:read_all`` or the caller's own file. The printer
    queue's door asked this all along; the auto-queue's asks it too (WS-13 E13 Q-03)."""
    if current_user is None:
        return
    if (
        archive is not None
        and not current_user.has_permission(Permission.ARCHIVES_READ_ALL.value)
        and archive.created_by_id != current_user.id
    ):
        raise HTTPException(404, "Archive not found")
    if (
        library_file is not None
        and not current_user.has_permission(Permission.LIBRARY_READ_ALL.value)
        and not owner_scope_sees(library_file, current_user.id)
    ):
        raise HTTPException(404, "Library file not found")


async def add_next_block_to_printer_queue(
    db: AsyncSession,
    data_items: list[PrintQueueItemCreate],
    current_user: User | None,
    *,
    authority=None,
    after_item_ids: list[int] | None = None,
) -> tuple[list[PrintQueueItem], PrinterQueue]:
    """Capture one source and put its requested plates before pending work atomically.

    ``after_item_ids``: rows an earlier block of the same run created — see
    ``queue_ops.place_pending_block``.

    The modal sends one call per target printer. All parsing/copying happens
    before the queue lock; the final insert, reindex and counter update share a
    transaction so no concurrent append or scheduler claim can split the block.
    """
    from backend.app.services.publication_authority import actor_for_writer

    authority = actor_for_writer(current_user, authority=authority)
    if not data_items:
        raise HTTPException(422, "At least one queue item is required")
    first = data_items[0]
    source_fields = (first.archive_id, first.library_file_id, first.source_queue_item_id)
    if (
        any(item.queue_id != first.queue_id for item in data_items)
        or any(
            (item.archive_id, item.library_file_id, item.source_queue_item_id) != source_fields for item in data_items
        )
        or any(
            item.enqueue_position != "next" or item.manual_start or item.scheduled_time is not None
            for item in data_items
        )
    ):
        raise HTTPException(422, "Invalid next queue block")
    if sum(bool(value) for value in source_fields) != 1:
        raise HTTPException(400, "Provide exactly one of archive_id, library_file_id, or source_queue_item_id")

    result = await db.execute(
        select(PrinterQueue).options(selectinload(PrinterQueue.printer)).where(PrinterQueue.id == first.queue_id)
    )
    queue = result.scalar_one_or_none()
    if queue is None:
        raise HTTPException(400, "Queue not found")
    if queue.printer is not None and queue.printer.archived:
        raise HTTPException(404, "Printer not found")

    if first.source_queue_item_id:
        return await _add_next_block_from_queue_source(
            db, queue, data_items, current_user, authority=authority, after_item_ids=after_item_ids
        )

    archive = None
    library_file = None
    if first.archive_id:
        archive = (
            await db.execute(select(PrintArchive).where(PrintArchive.id == first.archive_id))
        ).scalar_one_or_none()
        if not archive_listing.is_listed(archive):
            raise HTTPException(400, "Archive not found")
        if (
            current_user is not None
            and not current_user.has_permission(Permission.ARCHIVES_READ_ALL.value)
            and archive.created_by_id != current_user.id
        ):
            raise HTTPException(404, "Archive not found")
    else:
        # Trashed is refused before the copy, as the other doors refuse it (G03 D7.4).
        library_file = (
            await db.execute(LibraryFile.active().where(LibraryFile.id == first.library_file_id))
        ).scalar_one_or_none()
        if library_file is None:
            raise HTTPException(400, "Library file not found")
        if (
            current_user is not None
            and not current_user.has_permission(Permission.LIBRARY_READ_ALL.value)
            and not owner_scope_sees(library_file, current_user.id)
        ):
            raise HTTPException(404, "Library file not found")
        try:
            validate_print_filename(library_file.filename)
        except InvalidFilenameError as exc:
            raise HTTPException(400, str(exc)) from exc
        refusal = await sliced_source_refusal(
            library_file.filename,
            resolve_source_path(library_file=library_file),
            file_metadata=library_file.file_metadata,
            may_have_changed=bool(library_file.is_external),
        )
        if refusal is not None:
            raise HTTPException(
                400, UNSLICED_PROJECT_DETAIL if refusal == UNSLICED_PROJECT_DETAIL else NOT_SLICED_DETAIL
            )

    effective_project_ids = await _effective_project_ids(db, data_items)
    printer_id = queue.printer_id
    printer_swap_on = bool(queue.printer and queue.printer.swap_mode_enabled)
    await db.commit()
    staged = await capture_staged(plan_capture(archive=archive, library_file=library_file))
    try:
        resolved: list[tuple[PrintQueueItemCreate, object, int | None, tuple[bool, list[str] | None]]] = []
        for data, effective_project_id in zip(data_items, effective_project_ids, strict=True):
            requirements = await staged_requirements(
                staged, PrintRequirementsCache(), archive, library_file, data.plate_id, allow_raw_gcode=True
            )
            if requirements is not None:
                used_slots = {filament["slot_id"] for filament in requirements.used_filaments}
                if any(override.slot_id not in used_slots for override in data.filament_overrides or []):
                    raise HTTPException(422, routing_detail("override_slot_not_used"))
                data = data.model_copy(update={"plate_id": requirements.resolved_plate_id})
                await _check_captured_model(db, queue.printer_id, requirements.model)
                await _ensure_filaments_allowed(db, authority, current_user, requirements, data)
            swap_columns = swap_request(
                staged.receipt.swap_fact.value,
                execute=data.execute_swap_macros,
                events=data.swap_macro_events,
                printer_swap_mode=printer_swap_on,
            )
            resolved.append((data, requirements, effective_project_id, swap_columns))

        created_ids: list[int] = []

        async def attach(session: AsyncSession, source: QueueSource) -> None:
            from backend.app.services.publication_authority import current_creator

            creator = await current_creator(session, authority, current_user)
            async with queue_scope_lock(session, first.queue_id):
                if not await queue_header_holds(session, first.queue_id, queue.recovery_identity):
                    raise HTTPException(400, "Queue not found")
                rows: list[PrintQueueItem] = []
                from backend.app.services.order_auto_eject import capture

                for data, requirements, effective_project_id, swap_columns in resolved:
                    project_line_id = data.project_line_id
                    if project_line_id is None and effective_project_id is not None:
                        project_line_id = await resolve_line_id(
                            session,
                            project_id=effective_project_id,
                            library_file_id=data.library_file_id,
                            plate_index=data.plate_id,
                        )
                    eject = await capture(session, project_id=effective_project_id, options=data)
                    rows.extend(
                        _new_rows_for_data(
                            data,
                            source=source,
                            source_snapshot=queue_sources.snapshot_for(staged.receipt, source),
                            requirements=requirements,
                            printer_id=printer_id,
                            swap_columns=swap_columns,
                            effective_project_id=effective_project_id,
                            project_line_id=project_line_id,
                            current_user=creator,
                            archive_id=data.archive_id,
                            library_file_id=data.library_file_id,
                            eject=eject,
                        )
                    )
                await place_pending_block(
                    session, first.queue_id, rows, enqueue_position="next", after_item_ids=after_item_ids or ()
                )
                session.add_all(rows)
                await session.flush()
                created_ids.extend(row.id for row in rows)
                from backend.app.services.queue_counters import update_queue_counters

                await update_queue_counters(session, first.queue_id)

        from backend.app.services.publication_authority import original_source_access

        await publish_staged(
            staged,
            attach,
            authority=authority,
            printer_id=queue.printer_id,
            source_access=original_source_access(
                authority, archive_id=first.archive_id, library_file_id=first.library_file_id
            ),
        )
    except BaseException:
        await discard_staged(staged)
        raise

    items = list(
        (
            await db.execute(
                select(PrintQueueItem)
                .where(PrintQueueItem.id.in_(created_ids))
                .order_by(PrintQueueItem.position, PrintQueueItem.id)
            )
        )
        .scalars()
        .all()
    )
    return items, queue


async def _add_next_block_from_queue_source(
    db: AsyncSession,
    queue: PrinterQueue,
    data_items: list[PrintQueueItemCreate],
    current_user: User | None,
    *,
    authority=None,
    after_item_ids: list[int] | None = None,
) -> tuple[list[PrintQueueItem], PrinterQueue]:
    """The same atomic placement for a saved queue-source copy."""
    first = data_items[0]
    source_item = (
        await db.execute(select(PrintQueueItem).where(PrintQueueItem.id == first.source_queue_item_id))
    ).scalar_one_or_none()
    if source_item is None:
        raise HTTPException(404, "Queue item not found")
    if (
        current_user is not None
        and not current_user.has_permission(Permission.QUEUE_READ_ALL.value)
        and (source_item.created_by_id is None or source_item.created_by_id != current_user.id)
    ):
        raise HTTPException(404, "Queue item not found")
    descriptor = await item_descriptor(db, source_item)
    if descriptor is None or descriptor.queue_source_id is None:
        raise HTTPException(422, routing_detail("source_unreadable"))
    try:
        filename = source_display_filename(descriptor)
        validate_print_filename(filename)
    except (SourceUnavailable, InvalidFilenameError) as exc:
        raise HTTPException(422, routing_detail("source_unreadable")) from exc
    if await sliced_source_refusal(filename, descriptor.path) is not None:
        raise HTTPException(422, routing_detail("source_unreadable"))

    effective_project_ids = await _effective_project_ids(db, data_items)
    resolved: list[tuple[PrintQueueItemCreate, object, int | None]] = []
    try:
        async with queue_sources.pin(descriptor.queue_source_id):
            for data, effective_project_id in zip(data_items, effective_project_ids, strict=True):
                requirements = await require_source_requirements(
                    PrintRequirementsCache(), plate_id=data.plate_id, allow_raw_gcode=True, descriptor=descriptor
                )
                if requirements is not None:
                    used_slots = {filament["slot_id"] for filament in requirements.used_filaments}
                    if any(override.slot_id not in used_slots for override in data.filament_overrides or []):
                        raise HTTPException(422, routing_detail("override_slot_not_used"))
                    data = data.model_copy(update={"plate_id": requirements.resolved_plate_id})
                    if requirements.model and queue.printer_id is not None:
                        from backend.app.models.printer import Printer

                        printer_model = (
                            await db.execute(select(Printer.model).where(Printer.id == queue.printer_id))
                        ).scalar_one_or_none()
                        if (
                            model_compatibility(
                                requirements.model, printer_manager.effective_model_for(queue.printer_id, printer_model)
                            )
                            == "incompatible"
                        ):
                            raise HTTPException(
                                400,
                                f"File was sliced for {requirements.model} and cannot be dispatched to a {printer_model} printer",
                            )
                    await _ensure_filaments_allowed(db, authority, current_user, requirements, data)
                resolved.append((data, requirements, effective_project_id))
    except HTTPException:
        raise
    except (OSError, SourceUnavailable) as exc:
        raise HTTPException(422, routing_detail("source_unreadable")) from exc

    copied_snapshot = await snapshot_for_copy(db, source_item)
    # The parent's own declaration decides each requested plate's swap fields, before anything is written.
    swap_columns_for = [
        swap_request(
            descriptor.swap_fact.value,
            execute=data.execute_swap_macros,
            events=data.swap_macro_events,
            printer_swap_mode=bool(queue.printer and queue.printer.swap_mode_enabled),
        )
        for data, _requirements, _project in resolved
    ]
    created_ids: list[int] = []
    try:
        from backend.app.services.publication_authority import queue_item_access

        async with reusing_sources(
            db,
            [descriptor.queue_source_id],
            authority=authority,
            printer_id=queue.printer_id,
            source_access=queue_item_access([source_item]),
        ) as sources:
            source = sources[descriptor.queue_source_id]
            from backend.app.services.publication_authority import current_creator

            creator = await current_creator(db, authority, current_user)
            async with queue_scope_lock(db, first.queue_id):
                if not await queue_header_holds(db, first.queue_id, queue.recovery_identity):
                    raise HTTPException(400, "Queue not found")
                from backend.app.services.order_auto_eject import capture

                rows: list[PrintQueueItem] = []
                for (data, requirements, effective_project_id), swap_columns in zip(
                    resolved, swap_columns_for, strict=True
                ):
                    project_line_id = data.project_line_id
                    if project_line_id is None and effective_project_id is not None:
                        project_line_id = await resolve_line_id(
                            db,
                            project_id=effective_project_id,
                            library_file_id=source_item.library_file_id,
                            plate_index=data.plate_id,
                        )
                    # A copy inherits the parent job's auto-eject, as ``POST /queue``'s copy does.
                    eject = await capture(
                        db,
                        project_id=effective_project_id,
                        options=data,
                        inherited=source_item.auto_eject,
                        inherited_settings=source_item.auto_eject_settings,
                        preserve=True,
                    )
                    rows.extend(
                        _new_rows_for_data(
                            data,
                            source=source,
                            source_snapshot=copied_snapshot,
                            requirements=requirements,
                            printer_id=queue.printer_id,
                            swap_columns=swap_columns,
                            effective_project_id=effective_project_id,
                            project_line_id=project_line_id,
                            current_user=creator,
                            archive_id=source_item.archive_id,
                            library_file_id=source_item.library_file_id,
                            eject=eject,
                        )
                    )
                await place_pending_block(
                    db, first.queue_id, rows, enqueue_position="next", after_item_ids=after_item_ids or ()
                )
                db.add_all(rows)
                await db.flush()
                created_ids.extend(row.id for row in rows)
                from backend.app.services.queue_counters import update_queue_counters

                await update_queue_counters(db, first.queue_id)
                await db.commit()
    except queue_sources.QueueSourceError as exc:
        await db.rollback()
        raise HTTPException(exc.http_status, routing_detail(exc.reason)) from exc

    items = list(
        (
            await db.execute(
                select(PrintQueueItem)
                .where(PrintQueueItem.id.in_(created_ids))
                .order_by(PrintQueueItem.position, PrintQueueItem.id)
            )
        )
        .scalars()
        .all()
    )
    return items, queue
