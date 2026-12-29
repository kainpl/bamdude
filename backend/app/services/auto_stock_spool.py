"""Opt-in stock selection on a witnessed AMS insertion; existing journal/publisher own the rest.

No scheduler or second usage book. SQL row locks arbitrate stock claims on
PostgreSQL; the existing SQLite write-lock helper serialises read/choose/write.
"""

import logging
from datetime import datetime, timezone

from pydantic import ValidationError
from sqlalchemy import func, select

from backend.app.core.database import take_write_lock
from backend.app.models.print_usage_event import PrintUsageEvent
from backend.app.models.printer import Printer
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.schemas.auto_stock_spool import AutoStockSpoolPolicy, StockSpoolGroup
from backend.app.services.ams_slot_presence import spool_present
from backend.app.services.spool_tag_matcher import is_valid_tag
from backend.app.utils.tray_ids import (
    EXTERNAL_AMS_ID,
    EXTERNAL_DEPUTY_ID,
    external_slot_index,
    external_tray_id,
    global_tray_id as stored_global_tray,
)

logger = logging.getLogger(__name__)
NAMESPACE = "auto_stock_spool"


def policy_for(printer) -> AutoStockSpoolPolicy:
    raw = getattr(printer, "ams_policies", None)
    try:
        return AutoStockSpoolPolicy.model_validate(raw.get(NAMESPACE, {}) if isinstance(raw, dict) else {})
    except ValidationError:
        return AutoStockSpoolPolicy()  # unreadable persisted policy never admits a claim


def _external_feed_loaded(state, runout: PrintUsageEvent, printer_model: str | None) -> bool:
    # H2's normalized per-extruder snow distinguishes Ext-R (255) from the
    # legacy tray_now=255 sentinel for an unloaded single-nozzle machine.
    snow = getattr(state, "h2d_extruder_snow", {}) or {}
    global_tray = runout.global_tray_id
    tray_now = getattr(state, "tray_now", None)
    if global_tray in snow.values() or (global_tray == 254 and tray_now == 254):
        return True
    if printer_model != "P2S" or global_tray != 254 or tray_now != 0:
        return False
    # An AMS-less P2S can report tray_now=0 while its sole hotend names the
    # external holder (255, 0) explicitly. A cached UI slot or a command echo
    # cannot prove that the replacement filament was loaded after this runout.
    feed = getattr(state, "feed_telemetry", None)
    if feed is None or not feed.ams_known or feed.ams_present:
        return False
    slot = (getattr(state, "extruder_slots", {}) or {}).get(0)
    if slot is None or not slot.holds(255, 0) or not slot.has_filament or slot.status_observation is None:
        return False
    generation, observed_at = slot.status_observation
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return (
        generation == state.connection_generation
        and observed_at > runout.created_at
        and 0 <= (now - observed_at).total_seconds() <= 30
    )


def available_filters():
    from backend.app.models.print_usage_event import EVENT_RUNOUT

    return [
        Spool.archived_at.is_(None),
        # The ordinary internal create/bulk-create API leaves this optional
        # historical marker NULL. Full stock is still represented by zero
        # actual consumption and no use history below; an explicit False
        # continues to exclude a spool entered as partial.
        Spool.added_full.is_not(False),
        Spool.weight_used == 0,
        Spool.label_weight > 0,
        Spool.filament_diameter == "1.75",
        func.coalesce(Spool.extra_colors, "") == "",
        Spool.last_used.is_(None),
        # Consumption is posted at print completion. A reel exhausted on its
        # first print can otherwise look untouched as soon as it is unbound.
        ~select(PrintUsageEvent.id)
        .where(PrintUsageEvent.spool_id == Spool.id, PrintUsageEvent.event == EVENT_RUNOUT)
        .exists(),
        func.coalesce(Spool.tag_uid, "").in_(["", "0000000000000000"]),
        func.coalesce(Spool.tray_uuid, "").in_(["", "00000000000000000000000000000000"]),
        ~select(SpoolAssignment.id).where(SpoolAssignment.spool_id == Spool.id).exists(),
    ]


def group_columns():
    return {
        "material": Spool.material,
        "rgba": func.upper(Spool.rgba),
        "brand": func.coalesce(Spool.brand, ""),
        "subtype": func.coalesce(Spool.subtype, ""),
        "filament_family_id": func.coalesce(Spool.filament_family_id, ""),
        "label_weight": Spool.label_weight,
    }


async def available_groups(db):
    columns = group_columns()
    rows = (
        await db.execute(
            select(*(c.label(k) for k, c in columns.items()), func.count().label("available_count"))
            .where(*available_filters(), Spool.rgba.is_not(None))
            .group_by(*columns.values())
            .order_by(columns["material"], columns["brand"])
        )
    ).mappings()
    groups = []
    for row in rows:
        try:
            StockSpoolGroup.model_validate(dict(row))
        except ValidationError:
            continue
        groups.append(dict(row))
    return groups


def _stock_query(group):
    columns = group_columns()
    return (
        select(Spool)
        .where(*available_filters(), *(columns[k] == v for k, v in group.items()))
        .order_by(Spool.created_at, Spool.id)
        .limit(1)
    )


async def _take_stock(db, query):
    spool = (await db.execute(query.with_for_update(skip_locked=True))).scalar_one_or_none()
    # Under READ COMMITTED a competing transaction may have committed a binding
    # between the SELECT snapshot and the row lock. Recheck after taking it.
    if spool and not await db.scalar(select(SpoolAssignment.id).where(SpoolAssignment.spool_id == spool.id)):
        return spool
    return None


def _reported_slots(state, layout):
    """Never invent a side on a dual-input machine or override a tag."""
    raw = state.raw_data or {}
    units = raw.get("ams") or []
    if isinstance(units, dict):
        units = units.get("ams") or []
    for unit in units:
        if not isinstance(unit, dict):
            continue
        for tray in unit.get("tray") or []:
            if not isinstance(tray, dict) or spool_present(tray) is not True:
                continue
            try:
                ams, slot = int(unit["id"]), int(tray["id"])
            except (KeyError, ValueError, TypeError):
                continue
            if ams >= 0 and ams not in (EXTERNAL_DEPUTY_ID, EXTERNAL_AMS_ID) and layout.accepts_slot(ams, slot):
                yield ams, slot, tray
    for tray in raw.get("vt_tray") or []:
        if isinstance(tray, dict) and str(tray.get("id")) in ("254", "255"):
            yield 255, external_slot_index(int(tray["id"])), tray


async def stock_choices(db, printer_id, manager, *, claim=None):
    """Preview or conditionally claim the exact offer. The caller holds the slot and journal lanes on writes."""
    from backend.app.models.print_usage_event import EVENT_RUNOUT, EVENT_SPOOL_LOADED
    from backend.app.services import print_state_recovery_preview as previews, slot_unlink_hold
    from backend.app.services.print_usage_journal import active_archive_id, load_events
    from backend.app.services.printer_manager import tray_layout_of

    query = select(Printer).where(Printer.id == printer_id).execution_options(populate_existing=True)
    if claim:
        await take_write_lock(db, Printer.__table__, printer_id)
        query = query.with_for_update()
    printer = await db.scalar(query)
    policy = policy_for(printer)
    if not printer or printer.archived or not printer.is_active or not policy.enabled:
        return []
    bindings = {
        (row.ams_id, row.tray_id): (row, reel)
        for row, reel in await db.execute(
            select(SpoolAssignment, Spool)
            .join(Spool)
            .where(SpoolAssignment.printer_id == printer_id)
            .execution_options(populate_existing=True)
        )
    }
    archive = await active_archive_id(db, printer_id)
    events = await load_events(db, printer_id, archive) if archive else []
    group = policy.group.model_dump()
    stock = _stock_query(group)
    spool = await _take_stock(db, stock.where(Spool.id == claim.spool_id)) if claim else await db.scalar(stock)
    state = manager.get_status(printer_id)
    if not state or not state.connected:
        return []
    if state.state not in (("PAUSE", "RUNNING") if archive else ("IDLE", "FINISH")):
        return []
    layout = tray_layout_of(printer_id, manager, printer.model)
    choices = []
    for ams, slot, tray in _reported_slots(state, layout):
        if claim and (ams, slot) != (claim.ams_id, claim.tray_id):
            continue
        if is_valid_tag(tray.get("tag_uid"), tray.get("tray_uuid")):
            continue
        old, outgoing = bindings.get((ams, slot), (None, None))
        if old and (
            slot_unlink_hold.is_open((printer_id, ams, slot), row_id=old.id)
            or is_valid_tag(outgoing.tag_uid, outgoing.tray_uuid)
        ):
            continue
        last = None
        if archive:
            # An active print needs an open runout of THIS spool on THIS input.
            # A previous pause or a delayed resume does not authorize a new boundary.
            last = next(
                (
                    e
                    for e in reversed(events)
                    if e.global_tray_id == layout.global_tray_id(ams, slot)
                    and e.event in (EVENT_RUNOUT, EVENT_SPOOL_LOADED)
                ),
                None,
            )
            if (
                not old
                or not last
                or last.event != EVENT_RUNOUT
                or last.spool_id != old.spool_id
                or old.created_at > last.created_at
            ):
                continue
        elif old and not outgoing.weight_used and not outgoing.last_used:
            # Includes a fresh claim that beat the phone to this slot.
            continue
        if not spool:
            if claim:
                return []
            choices.append(
                {"ams_id": ams, "tray_id": slot, "group": group, "previous_spool_id": old.spool_id if old else None}
            )
            continue
        proof = previews.digest(
            [
                "next-full",
                printer_id,
                printer.connector_identity,
                ams,
                slot,
                group,
                spool.id,
                [old.id, old.spool_id, old.created_at] if old else None,
                archive,
                last.id if last else None,
                state.connection_generation,
                state.state,
                tray.get("tray_type"),
                tray.get("tray_color"),
            ]
        )
        if not claim:
            choices.append(
                {
                    "ams_id": ams,
                    "tray_id": slot,
                    "group": group,
                    "previous_spool_id": old.spool_id if old else None,
                    "spool_id": spool.id,
                    "preview_token": previews.sign({"next_full": proof}),
                }
            )
            continue
        try:
            if previews.verify(claim.preview_token).get("next_full") != proof:
                return []
        except ValueError:
            return []
        await _bind_stock_spool(db, printer_id, ams, slot, tray, old, spool, last.layer_num if last else 0)
        return [spool.id]
    return choices


async def claim_on_insertion(
    db, *, printer_id: int, event: dict, manager, external_runout: PrintUsageEvent | None = None
) -> dict:
    """One already-deduplicated, locally witnessed insertion; commit with its journal boundary.

    An existing assignment wins unless THIS slot has an open, unambiguous
    runout of THAT spool. Colour/profile matching for dispatch is deliberately
    not consulted: ignoring a colour in a job is not permission to choose a
    different physical stock group.
    """
    from backend.app.api.routes.inventory import _find_tray_in_ams_data
    from backend.app.api.routes.settings import get_setting
    from backend.app.models.print_usage_event import (
        EVENT_RESUME,
        EVENT_RUNOUT,
        EVENT_SPOOL_LOADED,
        KIND_AUTOSWITCH,
        KIND_EXTERNAL,
        KIND_PAUSE,
    )
    from backend.app.services import slot_unlink_hold
    from backend.app.services.print_usage_journal import active_archive_id, load_events
    from backend.app.utils.color_utils import colors_similar

    ams_id, tray_id = event["ams_id"], event["tray_id"]
    state = manager.get_status(printer_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if (
        not state
        or not state.connected
        or state.connection_generation != event["generation"]
        or not 0 <= (now - event["observed_at"]).total_seconds() <= 30
    ):
        return {"reason": "stale_insertion"}
    external = external_runout is not None and ams_id == 255 and tray_id in (0, 1)
    printer_model = event.get("printer_model")

    def loading_tray(current):
        if external:
            return next(
                (
                    t
                    for t in current.raw_data.get("vt_tray", []) or []
                    if isinstance(t, dict)
                    and t.get("id") in (external_tray_id(tray_id), str(external_tray_id(tray_id)))
                ),
                None,
            )
        return _find_tray_in_ams_data(current.raw_data.get("ams", []), ams_id, tray_id)

    tray = loading_tray(state)
    if (
        not tray
        or (
            external
            and (
                state.state != "RUNNING"
                or not _external_feed_loaded(state, external_runout, printer_model)
                or not tray.get("tray_type")
            )
        )
        or (not external and (ams_id in (254, 255) or spool_present(tray) is not True))
    ):
        return {"reason": "presence_unknown"}
    if is_valid_tag(tray.get("tag_uid"), tray.get("tray_uuid")):
        return {"reason": "rfid_priority"}
    await take_write_lock(db, Printer.__table__, printer_id)
    printer = (await db.execute(select(Printer).where(Printer.id == printer_id).with_for_update())).scalar_one_or_none()
    policy = policy_for(printer)
    if not printer or printer.archived or not printer.is_active or not policy.enabled:
        return {"reason": "policy_off"}
    if (await get_setting(db, "spoolman_enabled") or "").lower() == "true":
        return {"reason": "spoolman_enabled"}
    existing = (
        await db.execute(
            select(SpoolAssignment).where(
                SpoolAssignment.printer_id == printer_id,
                SpoolAssignment.ams_id == ams_id,
                SpoolAssignment.tray_id == tray_id,
            )
        )
    ).scalar_one_or_none()
    if external and not existing:
        return {"reason": "assignment_priority"}
    # A row whose idle unlink is only waiting out its window (``slot_unlink_hold``) is on its way
    # out; the reel now in the slot is witnessed once, here. Unless the slot shows the very filament
    # the row was assigned over (the reel is back: a one-push glitch), the row does not outrank it.
    leaving = (
        existing is not None
        and not external
        and slot_unlink_hold.is_open((printer_id, ams_id, tray_id), row_id=existing.id)
        and not (
            (tray.get("tray_type") or "").strip()
            and (tray.get("tray_type") or "").upper() == (existing.fingerprint_type or "").upper()
            and colors_similar(tray.get("tray_color", ""), existing.fingerprint_color or "")
        )
    )
    if existing and not leaving:
        # A deliberate pre-assignment or a manual answer after this signal wins.
        if not existing.fingerprint_type or existing.created_at > event["observed_at"]:
            return {"reason": "assignment_priority"}
        archive_id = await active_archive_id(db, printer_id)
        events = await load_events(db, printer_id, archive_id) if archive_id else []
        global_tray = stored_global_tray(255 if external else ams_id, tray_id)
        last = next(
            (
                e
                for e in reversed(events)
                if e.global_tray_id == global_tray and e.event in (EVENT_RUNOUT, EVENT_SPOOL_LOADED)
            ),
            None,
        )
        if (
            not last
            or last.event != EVENT_RUNOUT
            or last.kind not in ((KIND_EXTERNAL,) if external else (KIND_PAUSE, KIND_AUTOSWITCH))
            or last.spool_id != existing.spool_id
            # Manual re-linking of the same partial reel deliberately leaves
            # the runout open. Its assignment survives deferred fingerprint
            # filling, but a subsequent, independent runout can still replace it.
            or existing.created_at > last.created_at
        ):
            return {"reason": "assignment_priority"}
        if external and (
            last.id != external_runout.id
            or archive_id != event["archive_id"]
            or any(e.event == EVENT_RESUME and e.id > last.id for e in events)
        ):
            return {"reason": "assignment_priority"}
    group = policy.group.model_dump()
    if external:
        outgoing = (await db.execute(select(Spool).where(Spool.id == existing.spool_id))).scalar_one_or_none()
        if outgoing is None or any(
            ((getattr(outgoing, k) or "").upper() if k == "rgba" else (getattr(outgoing, k) or "")) != v
            for k, v in group.items()
        ):
            return {"reason": "assignment_priority"}
    spool = await _take_stock(db, _stock_query(group))
    if spool is None:
        return {"reason": "no_full_stock"}
    # Recheck the live connection immediately before writing; a reconnect while
    # waiting for SQL must not turn its old insertion into a new assignment.
    state = manager.get_status(printer_id)
    if (
        not state
        or not state.connected
        or state.connection_generation != event["generation"]
        or not 0 <= (datetime.now(timezone.utc).replace(tzinfo=None) - event["observed_at"]).total_seconds() <= 30
    ):
        return {"reason": "stale_insertion"}
    tray = loading_tray(state)
    if (
        not tray
        or (
            external
            and (
                state.state != "RUNNING"
                or not _external_feed_loaded(state, external_runout, printer_model)
                or not tray.get("tray_type")
            )
        )
        or (not external and spool_present(tray) is not True)
    ):
        return {"reason": "presence_unknown"}
    if is_valid_tag(tray.get("tag_uid"), tray.get("tray_uuid")):
        return {"reason": "rfid_priority"}
    if external and await active_archive_id(db, printer_id) != event["archive_id"]:
        return {"reason": "no_active_print"}
    await _bind_stock_spool(
        db,
        printer_id,
        ams_id,
        tray_id,
        tray,
        existing,
        spool,
        last.layer_num if external else getattr(state, "layer_num", 0),
        now,
    )
    return {"reason": "assigned", "spool_id": spool.id}


async def _bind_stock_spool(db, printer_id, ams_id, tray_id, tray, existing, spool, layer_num, now=None):
    from backend.app.services.print_usage_journal import ensure_tail_recorded, note_assignment_change

    # An open runout tail on this slot is recorded with the reel going out before the
    # binding names the stock reel, and both commit together (post-rebuild F-R3). The
    # caller holds ``journal_lock`` from before its session: this transaction already
    # holds SQLite's writer (``take_write_lock`` above) and must never wait for it here.
    await ensure_tail_recorded(db, printer_id=printer_id, ams_id=ams_id, tray_id=tray_id, new_spool_id=spool.id)
    if existing:
        await db.delete(existing)
        await db.flush()
    assignment = SpoolAssignment(
        spool_id=spool.id,
        printer_id=printer_id,
        ams_id=ams_id,
        tray_id=tray_id,
        fingerprint_color=tray.get("tray_color", ""),
        # Preserve unknown firmware identity. A blank fingerprint is the
        # existing deferred-configuration marker used by manual pre-assignment:
        # the next material report replays our slot plan instead of unlinking
        # the stock claim on an intermediate default profile.
        fingerprint_type=tray.get("tray_type") or "",
        created_at=now or datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(assignment)
    await db.flush()
    from backend.app.services.usage_tracker import warn_if_low_stock_in_slot

    await warn_if_low_stock_in_slot(db, spool)
    # The existing journal's writer commits the replacement and its boundary
    # together when a runout exists. Failure is NOT swallowed on this auto path.
    await note_assignment_change(
        db,
        printer_id=printer_id,
        ams_id=ams_id,
        tray_id=tray_id,
        spool_id=spool.id,
        layer_num=layer_num,
    )
    await db.commit()
    logger.info("Stock insertion: assigned spool %s to printer %s AMS%s-T%s", spool.id, printer_id, ams_id, tray_id)


async def claim_on_external_resume(db, *, printer_id: int, event: dict, manager) -> dict:
    """Declared new-full replacement after a witnessed resume, not detection of an insertion.

    External holders expose no reel identity/presence edge. The opted-in policy
    treats a confirmed external runout followed by resume as a new full reel.
    The existing journal is the durable one-shot fence, including after restart.
    """
    from backend.app.models.print_usage_event import EVENT_RESUME, EVENT_RUNOUT, EVENT_SPOOL_LOADED, KIND_EXTERNAL
    from backend.app.services.print_usage_journal import active_archive_id, load_events

    archive_id = await active_archive_id(db, printer_id)
    if archive_id is None:
        return {"reason": "no_active_print"}
    events = await load_events(db, printer_id, archive_id)
    last_resume = max((e.id for e in events if e.event == EVENT_RESUME), default=0)
    latest_by_tray = {}
    for row in events:
        if row.global_tray_id in (254, 255) and row.event in (EVENT_RUNOUT, EVENT_SPOOL_LOADED):
            latest_by_tray[row.global_tray_id] = row
    runouts = [
        row
        for row in latest_by_tray.values()
        if row.event == EVENT_RUNOUT and row.kind == KIND_EXTERNAL and row.spool_id and row.id > last_resume
    ]
    if len(runouts) != 1:
        return {"reason": "no_unambiguous_external_runout"}
    runout = runouts[0]
    state = manager.get_status(printer_id)
    # Explicitly loading an AMS after runout does not mean an external reel was
    # replaced. The runout's full code names the holder; never infer its side
    # from the filename, colour, active extruder or a default external index.
    if state is None or not _external_feed_loaded(state, runout, event.get("printer_model")):
        return {"reason": "external_feed_not_confirmed"}
    outcome = await claim_on_insertion(
        db,
        printer_id=printer_id,
        event={**event, "ams_id": 255, "tray_id": external_slot_index(runout.global_tray_id), "archive_id": archive_id},
        manager=manager,
        external_runout=runout,
    )
    return {**outcome, "ams_id": 255, "tray_id": external_slot_index(runout.global_tray_id)}
