"""The downtime journal («Extended maintenance», spec maintenance-downtime-and-spare-parts).

Every route answers 404 ``extended_maintenance_off`` while the farm keeps no journal; the rows
stay. The records are read under the caller's printer scope (N62): a record of a deleted printer
(``printer_id`` NULL) only without one, as the maintenance history. Everything that writes a
record goes through ``services/downtime_records``; this module reads, checks and commits.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._extended_maintenance import require_extended_maintenance
from backend.app.core.auth import (
    APIKeyValidationFailure,
    RequirePermission,
    acting_user,
    authorize_api_key,
    require_media_permission,
    resolve_api_key_authority,
    selected_api_key,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import allows, request_printer_scope, where_strict
from backend.app.core.timezones import client_timezone
from backend.app.i18n import current_language
from backend.app.models.downtime import (
    DowntimeCause,
    DowntimeEvent,
    DowntimeHmsExclusion,
    DowntimePhoto,
    DowntimeRecord,
    DowntimeRecordPart,
)
from backend.app.models.maintenance import MaintenanceHistory
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.schemas.downtime import (
    DowntimeBulkCause,
    DowntimeCauseCreate,
    DowntimeCauseUpdate,
    DowntimeClose,
    DowntimeHmsExclusionCreate,
    DowntimeNotDowntime,
    DowntimePhotoUpdate,
    DowntimeRecordCreate,
    DowntimeRecordUpdate,
    DowntimeTasks,
)
from backend.app.services import (
    downtime_causes,
    downtime_photos,
    downtime_records,
    downtime_stats,
    printer_reminders,
    spare_parts_catalog,
    spare_parts_stock,
)
from backend.app.services.downtime_hms import catalogue_text, normalise_pattern
from backend.app.services.downtime_records import UNSET, RecordAlreadyOpen, Trigger
from backend.app.services.maintenance_reset import Performer, announce_reset
from backend.app.services.preview_artifacts import disk

logger = logging.getLogger(__name__)

_RECORD_NOT_FOUND = "Downtime record not found"
_CAUSE_NOT_FOUND = "Downtime cause not found"


router = APIRouter(prefix="/downtime", tags=["downtime"], dependencies=[Depends(require_extended_maintenance)])


# -- helpers ------------------------------------------------------------------------


def _utc(at: datetime | None) -> datetime | None:
    """The journal's clock: naive UTC."""
    if at is None:
        return None
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


async def _performer(request: Request, db: AsyncSession, user: User | None) -> Performer:
    # An API key's write is its owner's; no credential is nobody (as the reset route).
    return Performer.of_user(await acting_user(request, db, user))


def _scope_clause(request: Request):
    return where_strict(request_printer_scope(request), DowntimeRecord.printer_id)


def _seen(request: Request, record: DowntimeRecord | None) -> bool:
    scope = request_printer_scope(request)
    if record is None:
        return False
    return scope is None or (record.printer_id is not None and allows(scope, record.printer_id))


async def _visible_record(db: AsyncSession, request: Request, record_id: int) -> DowntimeRecord:
    """The record, or the 404 a record outside the caller's printer scope reads as."""
    record = await db.get(DowntimeRecord, record_id)
    if not _seen(request, record):
        raise HTTPException(status_code=404, detail=_RECORD_NOT_FOUND)
    return record


async def _printers_of(db: AsyncSession, records: list[DowntimeRecord]) -> list[Printer | None]:
    """Each record's printer as it is now; ``None`` for a record whose printer is gone."""
    ids = {record.printer_id for record in records if record.printer_id is not None}
    printers: dict[int, Printer] = {}
    if ids:
        printers = {row.id: row for row in (await db.execute(select(Printer).where(Printer.id.in_(ids)))).scalars()}
    return [printers.get(record.printer_id) if record.printer_id is not None else None for record in records]


async def _usable_cause(
    db: AsyncSession, cause_id: int | None, *, printers: list[Printer | None], current: int | None = None
) -> None:
    """A cause a record may be given: one that exists, is not archived and is offered for the record's
    printer (``services.downtime_causes``) — unless the record already has it."""
    if cause_id is None:
        return
    cause = await db.get(DowntimeCause, cause_id)
    if cause is None:
        raise HTTPException(status_code=404, detail=_CAUSE_NOT_FOUND)
    if cause_id == current:
        return
    if cause.is_archived:
        raise HTTPException(status_code=422, detail="This downtime cause is archived")
    if not downtime_causes.fits_all(cause, printers):
        raise HTTPException(status_code=422, detail="This downtime cause is not offered for this printer")


def _cause_out(cause: DowntimeCause, lang: str) -> dict:
    return {
        "id": cause.id,
        "cause_code": cause.cause_code,
        "name": downtime_records.cause_label(cause, lang),
        "category": cause.category,
        "planned": cause.planned,
        "sort_order": cause.sort_order,
        "is_archived": cause.is_archived,
        "printer_models": downtime_causes.models_of(cause),
        "swap_mode_only": cause.swap_mode_only,
    }


def _record_out(record: DowntimeRecord, causes: dict[int, DowntimeCause], kinds: list[str], lang: str) -> dict:
    cause = causes.get(record.cause_id) if record.cause_id is not None else None
    duration = int((record.ended_at - record.started_at).total_seconds()) if record.ended_at is not None else None
    return {
        "id": record.id,
        "printer_id": record.printer_id,
        "printer_name": record.printer_name,
        "state": "open" if record.ended_at is None else "closed",
        "started_at": _iso(record.started_at),
        "ended_at": _iso(record.ended_at),
        "auto_started_at": _iso(record.auto_started_at),
        "auto_ended_at": _iso(record.auto_ended_at),
        "duration_seconds": duration,
        "hours_at_start": record.hours_at_start,
        "hours_at_end": record.hours_at_end,
        "cause_id": record.cause_id,
        "cause_name": downtime_records.cause_label(cause, lang) if cause is not None else None,
        "cause_category": cause.category if cause is not None else None,
        "description": record.description,
        "not_downtime": record.not_downtime,
        "opened_by": record.opened_by,
        "opened_by_user_id": record.opened_by_user_id,
        "handled_by_user_id": record.handled_by_user_id,
        "handled_by_chat_id": record.handled_by_chat_id,
        "handled_by_name": record.handled_by_name,
        "event_kinds": kinds,
        "created_at": _iso(record.created_at),
        "updated_at": _iso(record.updated_at),
    }


async def _records_out(db: AsyncSession, records: list[DowntimeRecord]) -> list[dict]:
    """The journal's items: the causes and the kinds of event (first seen first) read in two queries."""
    lang = current_language()
    cause_ids = {record.cause_id for record in records if record.cause_id is not None}
    causes = {}
    if cause_ids:
        rows = await db.execute(select(DowntimeCause).where(DowntimeCause.id.in_(cause_ids)))
        causes = {cause.id: cause for cause in rows.scalars()}
    kinds: dict[int, list[str]] = {record.id: [] for record in records}
    if records:
        rows = await db.execute(
            select(DowntimeEvent.record_id, DowntimeEvent.kind, func.min(DowntimeEvent.id).label("first"))
            .where(DowntimeEvent.record_id.in_(list(kinds)))
            .group_by(DowntimeEvent.record_id, DowntimeEvent.kind)
            .order_by("first")
        )
        for record_id, kind, _first in rows.all():
            kinds[record_id].append(kind)
    return [_record_out(record, causes, kinds[record.id], lang) for record in records]


async def _record_detail(db: AsyncSession, record: DowntimeRecord) -> dict:
    out = (await _records_out(db, [record]))[0]
    events = (
        (await db.execute(select(DowntimeEvent).where(DowntimeEvent.record_id == record.id).order_by(DowntimeEvent.id)))
        .scalars()
        .all()
    )
    tasks = (
        (
            await db.execute(
                select(MaintenanceHistory)
                .where(MaintenanceHistory.downtime_record_id == record.id)
                .order_by(MaintenanceHistory.id)
            )
        )
        .scalars()
        .all()
    )
    parts = (
        (
            await db.execute(
                select(DowntimeRecordPart)
                .where(DowntimeRecordPart.record_id == record.id)
                .order_by(DowntimeRecordPart.id)
            )
        )
        .scalars()
        .all()
    )
    photos = (
        (await db.execute(select(DowntimePhoto).where(DowntimePhoto.record_id == record.id).order_by(DowntimePhoto.id)))
        .scalars()
        .all()
    )
    model = (
        await db.scalar(select(Printer.model).where(Printer.id == record.printer_id))
        if record.printer_id is not None
        else None
    )
    out["printer_model"] = model
    out["events"] = [
        {
            "id": event.id,
            "kind": event.kind,
            "occurred_at": _iso(event.occurred_at),
            "hms_code": event.hms_code,
            "hms_text": event.hms_text,
            "archive_id": event.archive_id,
            "print_name": event.print_name,
            "detector": event.detector,
            "photo_id": event.photo_id,
        }
        for event in events
    ]
    out["tasks"] = [
        {
            "id": task.id,
            "printer_maintenance_id": task.printer_maintenance_id,
            "maintenance_type_name": task.maintenance_type_name,
            "performed_at": _iso(task.performed_at),
            "hours_at_maintenance": task.hours_at_maintenance,
            "performed_by_name": task.performed_by_name,
            "notes": task.notes,
        }
        for task in tasks
    ]
    # The parts of stage А, before the stock: read-only history, removable to correct it.
    labels = await spare_parts_catalog.item_labels(db, sorted({part.item_id for part in parts}))
    out["parts"] = [
        {
            "id": part.id,
            "item_id": part.item_id,
            "item_name": labels.get(part.item_id, ("", ""))[0],
            "unit": labels.get(part.item_id, ("", ""))[1],
            "quantity": part.quantity,
            "note": part.note,
            "created_at": _iso(part.created_at),
        }
        for part in parts
    ]
    # The stock acts linked to the record, and what its installs and repairs cost (the server's sum).
    out["acts"], out["parts_cost"] = await spare_parts_stock.record_parts(db, record.id)
    out["photos"] = [_photo_out(photo) for photo in photos]
    return out


def _photo_out(photo: DowntimePhoto) -> dict:
    return {
        "id": photo.id,
        "record_id": photo.record_id,
        "original_name": photo.original_name,
        "caption": photo.caption,
        "width": photo.width,
        "height": photo.height,
        "size_bytes": photo.size_bytes,
        "uploaded_by_user_id": photo.uploaded_by_user_id,
        "created_at": _iso(photo.created_at),
    }


# -- records ------------------------------------------------------------------------


@router.get("/records")
async def list_records(
    request: Request,
    printer_id: int | None = Query(default=None),
    state: Literal["open", "closed", "all"] = Query(default="all"),
    without_cause: bool = Query(default=False),
    include_dismissed: bool = Query(default=False),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """The journal, newest first. A period takes the records that overlap it."""
    conditions = []
    clause = _scope_clause(request)
    if clause is not None:
        conditions.append(clause)
    if printer_id is not None:
        conditions.append(DowntimeRecord.printer_id == printer_id)
    if state == "open":
        conditions.append(DowntimeRecord.ended_at.is_(None))
    elif state == "closed":
        conditions.append(DowntimeRecord.ended_at.is_not(None))
    if without_cause:
        conditions.append(DowntimeRecord.cause_id.is_(None))
    if not include_dismissed:
        conditions.append(DowntimeRecord.not_downtime.is_(False))
    if since is not None:
        conditions.append(or_(DowntimeRecord.ended_at.is_(None), DowntimeRecord.ended_at >= _utc(since)))
    if until is not None:
        conditions.append(DowntimeRecord.started_at < _utc(until))

    total = await db.scalar(select(func.count()).select_from(DowntimeRecord).where(*conditions))
    records = (
        (
            await db.execute(
                select(DowntimeRecord)
                .where(*conditions)
                .order_by(DowntimeRecord.started_at.desc(), DowntimeRecord.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return {"items": await _records_out(db, list(records)), "total": int(total or 0)}


@router.get("/summary")
async def downtime_summary(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """The menu's badge: records open now and closed ones still without a cause, in the caller's scope."""
    scope = request_printer_scope(request)
    query = select(func.count()).select_from(DowntimeRecord).where(DowntimeRecord.ended_at.is_(None))
    clause = where_strict(scope, DowntimeRecord.printer_id)
    if clause is not None:
        query = query.where(clause)
    return {
        "open": int(await db.scalar(query) or 0),
        "without_cause": await downtime_records.without_cause_count(db, scope),
    }


async def _may_see_cost(request: Request, db: AsyncSession, user: User | None) -> bool:
    """The repair cost is the stock's money: shown to a caller who also holds ``spare_parts:read``."""
    wanted = Permission.SPARE_PARTS_READ.value
    credential = selected_api_key(request)
    if credential is None:
        return user is not None and user.has_permission(wanted)
    try:
        authority = await resolve_api_key_authority(request, credential)
        await authorize_api_key(db, authority.key, [wanted], authority=authority)
    except APIKeyValidationFailure:
        return False
    except HTTPException as refusal:
        if refusal.status_code != 403:
            raise  # not a missing right: the check itself failed
        return False
    return True


@router.get("/stats")
async def downtime_stats_view(
    request: Request,
    by: Literal["printer", "model", "cause"] = Query(default="printer"),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Failures, downtime, MTTR, print hours, MTBF and repair cost for a period (local dates in the
    browser's timezone), by printer, model or cause, with the farm's total — in the caller's scope."""
    stats = await downtime_stats.collect(
        db,
        by=by,
        tz=client_timezone(request),
        date_from=date_from,
        date_to=date_to,
        scope=request_printer_scope(request),
        with_cost=await _may_see_cost(request, db, current_user),
        lang=current_language(),
    )
    return {"rows": [asdict(row) for row in stats["rows"]], "total": asdict(stats["total"])}


@router.get("/records/{record_id}")
async def get_record(
    record_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    return await _record_detail(db, await _visible_record(db, request, record_id))


@router.post("/records", status_code=201)
async def open_record(
    data: DowntimeRecordCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """A person's record: open now (no end) or backdated. Beside an open one only a closed one fits.

    ``reminder_code`` — opened from the printer's own maintenance reminder, which must be one the
    printer reports now; it becomes the record's first event, or, when the printer has an open record
    already, that record's event — the 409 then names the record it joined.
    """
    await _usable_cause(db, data.cause_id, printers=[await db.get(Printer, data.printer_id)])
    reminder = await _reminder_trigger(db, data) if data.reminder_code else None
    try:
        record = await downtime_records.open_manual(
            db,
            data.printer_id,
            started_at=data.started_at,
            ended_at=data.ended_at,
            cause_id=data.cause_id,
            description=data.description,
            performer=await _performer(request, db, current_user),
            reminder=reminder,
        )
    except RecordAlreadyOpen as exc:
        if reminder is not None:
            await db.commit()  # the reminder joined the open record
        raise HTTPException(
            status_code=409,
            detail={
                "error": "record_already_open",
                "message": "This printer already has an open downtime record",
                "record_id": exc.record_id,
            },
        ) from None
    except LookupError:
        raise HTTPException(status_code=404, detail="Printer not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    await db.commit()
    return await _record_detail(db, record)


async def _reminder_trigger(db: AsyncSession, data: DowntimeRecordCreate) -> Trigger:
    """The printer's reminder ``data.reminder_code`` as a record's event, in the system language
    (as the maintenance page showed it); 422 when the printer does not report it now."""
    from backend.app.api.routes.settings import get_setting

    printer = await db.get(Printer, data.printer_id)
    if printer is None:
        raise HTTPException(status_code=404, detail="Printer not found")
    lang = await get_setting(db, "language") or "en"
    for reminder in printer_reminders.reminders_of(printer, lang):
        if reminder.code == data.reminder_code:
            return Trigger(kind="printer_reminder", at=data.started_at, hms_code=reminder.code, hms_text=reminder.text)
    raise HTTPException(status_code=422, detail="The printer does not ask for this maintenance now")


@router.patch("/records/{record_id}")
async def update_record(
    record_id: int,
    data: DowntimeRecordUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    record = await _visible_record(db, request, record_id)
    sent = data.model_dump(exclude_unset=True)
    if "cause_id" in sent:
        await _usable_cause(db, sent["cause_id"], printers=await _printers_of(db, [record]), current=record.cause_id)
    try:
        await downtime_records.edit(
            db,
            record,
            performer=await _performer(request, db, current_user),
            cause_id=sent.get("cause_id", UNSET),
            description=sent.get("description", UNSET),
            started_at=sent.get("started_at", UNSET),
            ended_at=sent.get("ended_at", UNSET),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    await db.commit()
    return await _record_detail(db, record)


@router.post("/records/{record_id}/close")
async def close_record(
    record_id: int,
    data: DowntimeClose,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """A person closes an open record — now, or at the moment named."""
    record = await _visible_record(db, request, record_id)
    try:
        await downtime_records.close_by_person(
            db, record, at=data.ended_at, performer=await _performer(request, db, current_user)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    await db.commit()
    return await _record_detail(db, record)


@router.post("/records/{record_id}/not-downtime")
async def mark_not_downtime(
    record_id: int,
    data: DowntimeNotDowntime,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """Dismiss a record (or restore it); ``exclude_hms`` puts its first HMS code on the farm's list."""
    record = await _visible_record(db, request, record_id)
    added = await downtime_records.mark_not_downtime(db, record, value=data.value, exclude_hms=data.exclude_hms)
    await db.commit()
    return {"record": await _record_detail(db, record), "excluded_pattern": added}


@router.post("/records/bulk-cause")
async def bulk_cause(
    data: DowntimeBulkCause,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """One cause for the selected records — all of them, or none when one is not the caller's to see."""
    wanted = sorted(set(data.record_ids))
    records = list(
        (await db.execute(select(DowntimeRecord).where(DowntimeRecord.id.in_(wanted)).order_by(DowntimeRecord.id)))
        .scalars()
        .all()
    )
    if len(records) != len(wanted) or not all(_seen(request, record) for record in records):
        raise HTTPException(status_code=404, detail=_RECORD_NOT_FOUND)
    # A record that has the cause already keeps it whatever its printer is now.
    await _usable_cause(
        db,
        data.cause_id,
        printers=await _printers_of(db, [record for record in records if record.cause_id != data.cause_id]),
    )
    await downtime_records.assign_cause(
        db,
        records,
        cause_id=data.cause_id,
        description=data.description,
        performer=await _performer(request, db, current_user),
    )
    await db.commit()
    return {"updated": len(records)}


@router.post("/records/{record_id}/tasks")
async def complete_tasks(
    record_id: int,
    data: DowntimeTasks,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """The maintenance tasks done in the record: each reset through the one reset writer."""
    record = await _visible_record(db, request, record_id)
    try:
        rows = await downtime_records.complete_tasks(
            db, record, data.item_ids, performer=await _performer(request, db, current_user)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    announced = [(row.printer_id, row.printer_name, row.maintenance_type_name) for row in rows]
    await db.commit()
    for printer_id, printer_name, type_name in announced:
        await announce_reset(printer_id, printer_name, type_name)
    return await _record_detail(db, record)


@router.delete("/records/{record_id}/parts/{part_id}")
async def remove_used_part(
    record_id: int,
    part_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE, Permission.SPARE_PARTS_UPDATE),
):
    """Correct the history of stage А: a part noted as used before the stock existed. New parts
    go through the stock's acts (``/spare-parts/acts/write-off``, ``/spare-parts/installations``)."""
    record = await _visible_record(db, request, record_id)
    part = await db.get(DowntimeRecordPart, part_id)
    if part is None or part.record_id != record.id:
        raise HTTPException(status_code=404, detail="Used part not found")
    await downtime_records.remove_used_part(db, part)
    await db.commit()
    return await _record_detail(db, record)


# -- photos -------------------------------------------------------------------------

# A photo never changes and its id is never reused: a browser may keep it, privately.
_CACHE = {"Cache-Control": "private, max-age=3600"}


async def _photo_of(db: AsyncSession, record: DowntimeRecord, photo_id: int) -> DowntimePhoto:
    photo = await downtime_photos.get_photo(db, record.id, photo_id)
    if photo is None:
        raise HTTPException(status_code=404, detail="Photo not found")
    return photo


@router.post("/records/{record_id}/photos", status_code=201)
async def add_photo(
    record_id: int,
    request: Request,
    file: UploadFile = File(...),
    caption: str | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """Attach a photo (PNG, JPEG or WebP) to a record; it is saved again without its metadata."""
    record = await _visible_record(db, request, record_id)
    content = await file.read(downtime_photos.MAX_PHOTO_BYTES + 1)
    author = await acting_user(request, db, current_user)
    photo = await downtime_photos.add_photo(
        db,
        record,
        content,
        original_name=file.filename,
        caption=caption,
        uploader_id=author.id if author else None,
    )
    return _photo_out(photo)


@router.patch("/records/{record_id}/photos/{photo_id}")
async def update_photo(
    record_id: int,
    photo_id: int,
    data: DowntimePhotoUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    record = await _visible_record(db, request, record_id)
    photo = await _photo_of(db, record, photo_id)
    return _photo_out(await downtime_photos.set_caption(db, photo, data.caption))


@router.delete("/records/{record_id}/photos/{photo_id}")
async def delete_photo(
    record_id: int,
    photo_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    record = await _visible_record(db, request, record_id)
    photo = await _photo_of(db, record, photo_id)
    await downtime_photos.delete_photo(db, photo)
    return {"deleted": 1}


async def _serve(db: AsyncSession, request: Request, record_id: int, photo_id: int, *, small: bool):
    record = await _visible_record(db, request, record_id)
    photo = await _photo_of(db, record, photo_id)
    path = downtime_photos.photo_file(photo, small=small)
    if path is None or not await disk(path.is_file):
        raise HTTPException(status_code=404, detail="Photo not found")
    return FileResponse(str(path), media_type=downtime_photos.media_type(photo, small=small), headers=_CACHE)


@router.get("/records/{record_id}/photos/{photo_id}/image")
async def get_photo(
    record_id: int,
    photo_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_media_permission(Permission.MAINTENANCE_READ)),
):
    """A photo, full size — a media token (``<img>``) or the headers, and the record's printer scope."""
    return await _serve(db, request, record_id, photo_id, small=False)


@router.get("/records/{record_id}/photos/{photo_id}/thumbnail")
async def get_photo_thumbnail(
    record_id: int,
    photo_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_media_permission(Permission.MAINTENANCE_READ)),
):
    """A photo's small copy for the record's gallery."""
    return await _serve(db, request, record_id, photo_id, small=True)


@router.delete("/records/{record_id}")
async def delete_record(
    record_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_DELETE),
):
    record = await _visible_record(db, request, record_id)
    await downtime_records.delete_record(db, record)
    await db.commit()
    return {"deleted": 1}


# -- causes -------------------------------------------------------------------------


@router.get("/causes")
async def list_causes(
    request: Request,
    include_archived: bool = Query(default=False),
    printer_id: int | None = Query(default=None),
    record_id: list[int] = Query(default=[]),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """The causes a record may be given, in the system language; the archived ones only on ask.

    ``printer_id`` — only those offered for that printer (a new record's); ``record_id`` (repeated) —
    only those every named record may be given: offered for its printer, or its cause already.
    """
    query = select(DowntimeCause).order_by(DowntimeCause.sort_order, DowntimeCause.id)
    if not include_archived:
        query = query.where(DowntimeCause.is_archived.is_(False))
    causes = list((await db.execute(query)).scalars())
    if printer_id is not None:
        printer = await db.get(Printer, printer_id)
        causes = [cause for cause in causes if downtime_causes.fits(cause, printer)]
    if record_id:
        wanted = sorted(set(record_id))
        records = list((await db.execute(select(DowntimeRecord).where(DowntimeRecord.id.in_(wanted)))).scalars().all())
        if len(records) != len(wanted) or not all(_seen(request, record) for record in records):
            raise HTTPException(status_code=404, detail=_RECORD_NOT_FOUND)
        printers = dict(zip((record.id for record in records), await _printers_of(db, records), strict=True))
        causes = [
            cause
            for cause in causes
            if downtime_causes.fits_all(
                cause, [printers[record.id] for record in records if record.cause_id != cause.id]
            )
        ]
    lang = current_language()
    return [_cause_out(cause, lang) for cause in causes]


@router.post("/causes", status_code=201)
async def create_cause(
    data: DowntimeCauseCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_CREATE),
):
    cause = DowntimeCause(
        name=data.name.strip(),
        category=data.category,
        planned=data.planned,
        sort_order=data.sort_order,
        printer_models=downtime_causes.stored_models(data.printer_models),
        swap_mode_only=data.swap_mode_only,
    )
    db.add(cause)
    await db.commit()
    return _cause_out(cause, current_language())


@router.patch("/causes/{cause_id}")
async def update_cause(
    cause_id: int,
    data: DowntimeCauseUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """Rename, recategorise, reorder, scope or archive a cause. One in use is archived, never deleted."""
    cause = await db.get(DowntimeCause, cause_id)
    if cause is None:
        raise HTTPException(status_code=404, detail=_CAUSE_NOT_FOUND)
    for field, value in data.model_dump(exclude_unset=True).items():
        if field == "name":
            value = value.strip()
        elif field == "printer_models":
            value = downtime_causes.stored_models(value)
        setattr(cause, field, value)
    await db.commit()
    return _cause_out(cause, current_language())


# -- HMS codes that are not a downtime ----------------------------------------------


def _exclusion_out(row: DowntimeHmsExclusion, lang: str) -> dict:
    """``description`` — the HMS catalogue's text of a code the pattern matches (what a seeded row,
    which has no note, shows)."""
    return {
        "id": row.id,
        "pattern": row.pattern,
        "note": row.note,
        "description": catalogue_text(row.pattern, lang),
        "seeded": row.seeded,
        "created_at": _iso(row.created_at),
    }


@router.get("/hms-exclusions")
async def list_hms_exclusions(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    rows = await db.execute(select(DowntimeHmsExclusion).order_by(DowntimeHmsExclusion.pattern))
    lang = current_language()
    return [_exclusion_out(row, lang) for row in rows.scalars()]


@router.post("/hms-exclusions", status_code=201)
async def add_hms_exclusion(
    data: DowntimeHmsExclusionCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """An HMS code (``?`` for any hex digit) that opens no downtime record."""
    try:
        pattern = normalise_pattern(data.pattern)
    except ValueError:
        raise HTTPException(
            status_code=422, detail="An HMS code is 8 or 16 hex digits; ? stands for any digit"
        ) from None
    if await db.scalar(select(DowntimeHmsExclusion.id).where(DowntimeHmsExclusion.pattern == pattern)) is not None:
        raise HTTPException(
            status_code=409, detail={"error": "pattern_exists", "message": "This HMS code is already on the list"}
        )
    row = DowntimeHmsExclusion(pattern=pattern, note=(data.note or "").strip() or None, seeded=False)
    db.add(row)
    await db.commit()
    return _exclusion_out(row, current_language())


@router.delete("/hms-exclusions/{exclusion_id}")
async def remove_hms_exclusion(
    exclusion_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_DELETE),
):
    row = await db.get(DowntimeHmsExclusion, exclusion_id)
    if row is None:
        raise HTTPException(status_code=404, detail="HMS exclusion not found")
    await db.delete(row)
    await db.commit()
    return {"deleted": 1}
