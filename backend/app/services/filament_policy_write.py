"""Validated writes of routing intent shared by all queue producers and edits."""

import json
from dataclasses import asdict
from functools import partial
from types import SimpleNamespace

from fastapi import HTTPException

from backend.app.models.printer import Printer
from backend.app.models.printer_queue import PrinterQueue
from backend.app.services import printer_model_gate
from backend.app.services.filament_intake import (
    enrich_family_filament_types,
    ensure_job_allowed,
    item_descriptor,
    item_source,
    require_source_requirements,
    routing_detail,
)
from backend.app.services.filament_policy import (
    CHOICE_FIELDS,
    asked_overrides,
    choices_policy,
    decode,
    queue_policy,
    serialize_policy,
)
from backend.app.services.filament_requirements import PrintRequirementsCache
from backend.app.services.printer_manager import printer_manager
from backend.app.services.queue_source_capture import staged_requirements
from backend.app.utils.model_compatibility import model_compatibility


async def prepare_routing(
    db,
    *,
    printer_id,
    archive_id=None,
    library_file_id=None,
    options=None,
    cache=None,
    library_file=None,
    staged=None,
    descriptor=None,
    filament_scope,
):
    """Routing intent for one source, read from the bytes the job will print.

    ``filament_scope`` — keyword-only, no default (N52 §6.3): the scope of the person a door
    writes for, and the job is refused 403 when one of its channels is outside it — a direct print
    too, in its claim (``queue_batch.claim_printer_for_direct_print``, by its writer). ``None`` is a
    caller that is no door and says so (a Virtual Printer job sent with the printer's own access
    code, which has no person -- one sent with a person's own code passes theirs, N37; the version
    wizard, whose jobs keep their author).

    Three ways to name those bytes, and they are mutually exclusive:

    * ``staged`` — a ``queue_source_capture.StagedSource``, i.e. an add that has
      just captured its source and is deciding whether to publish it (spec §5
      step 4);
    * ``descriptor`` — the published object of a job that already has one, for an
      EDIT of that job (§7: after a capture nothing re-reads the original, and
      the original row may be gone);
    * neither — a legacy row or a pre-capture preview, read from the original.

    Everything after the read — the policy, the override check, the serialized
    intent — is untouched, because it is the same evidence out of the same bytes.
    """
    options = options or {}
    if descriptor is not None:
        # The rows are provenance only here, and asking for them would be a read
        # that can fail for a reason this job no longer depends on (a trashed
        # library file answers ``None`` through ``LibraryFile.active()``).
        archive, library = None, None
    elif library_file is not None:
        archive, library = None, library_file
    else:
        archive, library = await item_source(
            db, SimpleNamespace(archive_id=archive_id, library_file_id=library_file_id)
        )
    reader = (
        partial(staged_requirements, staged)
        if staged is not None
        else partial(require_source_requirements, descriptor=descriptor)
    )
    req = await reader(
        cache or PrintRequirementsCache(),
        archive,
        library,
        options.get("plate_id"),
        allow_raw_gcode=True,
    )
    if req is None:
        return None, options.get("plate_id")
    req = await enrich_family_filament_types(db, req)
    policy = choices_policy(options, printer_manager.get_feed_snapshot(printer_id))
    used = {f["slot_id"] for f in req.used_filaments}
    if any(o["slot_id"] not in used for o in policy.filament_overrides):
        raise HTTPException(422, routing_detail("override_slot_not_used"))
    if filament_scope is not None:
        ensure_job_allowed(filament_scope, req, policy)
    return serialize_policy(
        policy,
        archive_id=archive_id,
        library_file_id=library_file_id,
        requirements=req,
        # ⚠️ Passed explicitly rather than left to ``serialize_policy`` to take off
        # the requirements, which reads the resolved plate only inside the branch
        # that also records a source revision. A captured source records one now
        # (its hash), so the two agree — but a read that could not identify its
        # source at all still records no revision, and without this line such a job
        # would lose ``resolved_plate_id`` with it and preflight's
        # ``plate_selection_required`` gate would go quiet for it.
        plate_id=req.resolved_plate_id,
        printer_id=printer_id,
        # Provenance: which stored object this intent was written about. ``None``
        # for a staged capture, whose row does not exist until ``publish`` (§5).
        queue_source_id=descriptor.queue_source_id if descriptor is not None else None,
    ), req.resolved_plate_id


async def routing_update(db, item, changes, cache=None, *, snapshot=None, filament_scope):
    """Return model columns; a schedule-only edit leaves semantic auto intent intact.

    ``snapshot`` (``queue_edit_apply.CheckedFacts``): the target's header and printer as the edit's checks read
    them -- taken from there instead of a later read (G03 B, A6).

    ``filament_scope`` — keyword-only, no default (N52 §6.3): the editing person's. It judges only
    an edit that changes what the job asks for -- its overrides or its plate (C02) -- and refuses
    403 when a channel is outside it; moving, rescheduling or re-pinning somebody else's job is not
    judged by the editor (the author's scope goes on judging it in the background). ``None``: no
    person (the Virtual Printer re-stamping the slicer's late options, which never change what the
    job asks for)."""
    changes = dict(changes)
    relevant = CHOICE_FIELDS | {"ams_mapping", "use_ams", "queue_id", "plate_id"}
    if not relevant.intersection(changes):
        return changes
    cache = cache or PrintRequirementsCache()
    previous = queue_policy(item)
    scope_changed = any(k in changes and changes[k] != getattr(item, k) for k in ("queue_id", "plate_id"))
    remapped = changes.get("remap_filament", False) or (
        "ams_mapping" in changes and decode(changes["ams_mapping"]) != decode(item.ams_mapping)
    )
    choices = {**asdict(previous), "plate_id": item.plate_id, "use_ams": item.use_ams}
    # Absence of a physical mapping is deliberate for semantic auto jobs.
    # ⚠️ The stored MODE is what an edit inherits, never the mapping column: an
    # auto job carries one too (the dialog echoes back the routing it displayed),
    # so re-sending it must not convert the job. A hand pin survives every edit
    # that does not speak about it, and is released only by an explicit
    # ``manual_mapping: False`` (or the older explicit mapping-clear API).
    if previous.mode == "pinned":
        choices["ams_mapping"] = decode(item.ams_mapping)
        choices["manual_mapping"] = True
    choices.update(changes)
    # Backward-compatible explicit clear. Absence is NOT a clear; nor can null
    # overrule a caller that explicitly said this is still a physical selection.
    if "ams_mapping" in changes and changes["ams_mapping"] is None and "manual_mapping" not in changes:
        choices["manual_mapping"] = False
    de_pinned = previous.mode == "pinned" and not choices.get("manual_mapping")
    if previous.mode == "pinned" and scope_changed and not (de_pinned or (remapped and "ams_mapping" in changes)):
        raise HTTPException(422, routing_detail("mapping_review_required"))
    if changes.get("use_ams") is not None and "feed_policy" not in changes and previous.mode == "auto":
        choices["feed_policy"] = "auto" if changes["use_ams"] else "external_only"
    queue_id = changes.get("queue_id") or item.queue_id
    queue = snapshot.queue(queue_id) if snapshot is not None else await db.get(PrinterQueue, queue_id)
    descriptor = await item_descriptor(db, item)
    asks_changed = ("plate_id" in changes and changes["plate_id"] != item.plate_id) or (
        "filament_overrides" in changes
        and asked_overrides(choices_policy(choices).filament_overrides) != asked_overrides(previous.filament_overrides)
    )
    routing, plate = await prepare_routing(
        db,
        printer_id=queue.printer_id,
        archive_id=item.archive_id,
        library_file_id=item.library_file_id,
        options=choices,
        cache=cache,
        # An edit re-reads the source, and for a job with a snapshot that source
        # is the captured copy — never the original, which is the whole point of
        # having captured it: moving such a job to another plate or printer used
        # to be impossible once its library row had been trashed.
        descriptor=descriptor,
        filament_scope=filament_scope if asks_changed else None,
    )
    if routing:
        stored = json.loads(routing)
        if scope_changed:
            if descriptor is not None:
                archive, library = None, None
            else:
                archive, library = await item_source(db, item)
            requirements = await require_source_requirements(
                cache, archive, library, plate, allow_raw_gcode=True, descriptor=descriptor
            )
            target = snapshot.printer(queue_id) if snapshot is not None and snapshot.queue(queue_id) else None
            if target is None:
                target = await db.get(Printer, queue.printer_id) if queue.printer_id is not None else None
            file_model = requirements.model if requirements else None
            if target is not None:
                # A backstop: the edit routes ask first (``_check_item_model_for_queue``),
                # with the same bytes, plate and printer; this answers only if one stops.
                printer_model_gate.check(file_model, queue.printer_id, target.model)
            effective = printer_manager.effective_model_for(queue.printer_id, target.model) if target else None
            stored["exact_model"] = model_compatibility(file_model, effective) == "exact"
        else:
            previous_snapshot = decode(item.filament_routing, {})
            if isinstance(previous_snapshot, dict):
                stored["exact_model"] = previous_snapshot.get("exact_model", item.source_auto_item_id is not None)
        routing = json.dumps(stored)
    # Pins are evidence captured when the operator chose, so an edit that says
    # nothing about the mapping keeps THAT record rather than re-reading today's
    # trays. An edit that released the pin is the one case where carrying it
    # over would reinstate what the operator just cleared.
    if routing and not remapped and not scope_changed and not de_pinned:
        stored = json.loads(routing)
        stored["physical_pins"] = previous.physical_pins
        stored["review_required"] = previous.review_required
        routing = json.dumps(stored)
    for key in CHOICE_FIELDS:
        changes.pop(key, None)
    changes.update(
        filament_routing=routing,
        plate_id=plate,
        waiting_reason=None,
        waiting_reason_code=None,
        waiting_reason_checked_at=None,
    )
    return changes
