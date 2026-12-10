"""The downtime waits («Extended maintenance», spec downtime-waits §6).

A wait is a pause that is no incident: the printer stood for a person (a runout, an open door, a
slicer pause, the plate). Every route answers 404 ``extended_maintenance_off`` while the farm
keeps no journal; the rows stay. The waits are read under the caller's printer scope (N62): a
wait of a deleted printer (``printer_id`` NULL) only without one. What writes a wait is
``services/downtime_waits``; this module reads, checks and commits.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._extended_maintenance import require_extended_maintenance
from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import allows, request_printer_scope, where_strict
from backend.app.core.timezones import client_timezone
from backend.app.i18n import current_language
from backend.app.models.downtime import DowntimeWait
from backend.app.models.user import User
from backend.app.schemas.downtime import DowntimeWaitUpdate
from backend.app.services import downtime_stats, downtime_waits
from backend.app.services.archive_listing import calibration_archive_ids
from backend.app.services.downtime_records import UNSET

_WAIT_NOT_FOUND = "Downtime wait not found"

router = APIRouter(prefix="/downtime/waits", tags=["downtime"], dependencies=[Depends(require_extended_maintenance)])


def _utc(at: datetime | None) -> datetime | None:
    """The journal's clock: naive UTC."""
    if at is None:
        return None
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def _item(wait: DowntimeWait, unlisted: set[int]) -> dict:
    """The wire shape. A calibration run's print is no archive entry (``unlisted``): its name, no link."""
    return {
        "id": wait.id,
        "printer_id": wait.printer_id,
        "printer_name": wait.printer_name,
        "reason": wait.reason,
        "hms_code": wait.hms_code,
        "hms_text": wait.hms_text,
        "started_at": _iso(wait.started_at),
        "ended_at": _iso(wait.ended_at),
        "duration_seconds": int((wait.ended_at - wait.started_at).total_seconds()) if wait.ended_at else None,
        "start_approximate": wait.start_approximate,
        "end_approximate": wait.end_approximate,
        "not_counted": wait.not_counted,
        "note": wait.note,
        "archive_id": None if wait.archive_id in unlisted else wait.archive_id,
        "print_name": wait.print_name,
    }


async def _visible_wait(db: AsyncSession, request: Request, wait_id: int) -> DowntimeWait:
    """The wait, or the 404 a wait outside the caller's printer scope reads as."""
    wait = await db.get(DowntimeWait, wait_id)
    scope = request_printer_scope(request)
    if wait is None or not (scope is None or (wait.printer_id is not None and allows(scope, wait.printer_id))):
        raise HTTPException(status_code=404, detail=_WAIT_NOT_FOUND)
    return wait


@router.get("")
async def list_waits(
    request: Request,
    printer_id: int | None = Query(default=None),
    reason: Literal[downtime_waits.REASONS] | None = Query(default=None),
    include_not_counted: bool = Query(default=False),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """The waits, newest first. A period takes the waits that overlap it."""
    conditions = []
    clause = where_strict(request_printer_scope(request), DowntimeWait.printer_id)
    if clause is not None:
        conditions.append(clause)
    if printer_id is not None:
        conditions.append(DowntimeWait.printer_id == printer_id)
    if reason is not None:
        conditions.append(DowntimeWait.reason == reason)
    if not include_not_counted:
        conditions.append(DowntimeWait.not_counted.is_(False))
    if since is not None:
        conditions.append(or_(DowntimeWait.ended_at.is_(None), DowntimeWait.ended_at >= _utc(since)))
    if until is not None:
        conditions.append(DowntimeWait.started_at < _utc(until))

    total = await db.scalar(select(func.count()).select_from(DowntimeWait).where(*conditions))
    waits = (
        (
            await db.execute(
                select(DowntimeWait)
                .where(*conditions)
                .order_by(DowntimeWait.started_at.desc(), DowntimeWait.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    unlisted = await calibration_archive_ids(db, [wait.archive_id for wait in waits])
    return {"items": [_item(wait, unlisted) for wait in waits], "total": int(total or 0)}


@router.get("/stats")
async def wait_stats(
    request: Request,
    by: Literal["printer", "model", "reason"] = Query(default="printer"),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """How many waits started in a period (local dates in the browser's timezone), the time they
    cover and how long each printer stood, by printer, model or reason, with the farm's total — in
    the caller's scope (``downtime_stats.collect_waits``)."""
    stats = await downtime_stats.collect_waits(
        db,
        by=by,
        tz=client_timezone(request),
        date_from=date_from,
        date_to=date_to,
        scope=request_printer_scope(request),
        lang=current_language(),
    )
    return {"rows": [asdict(row) for row in stats["rows"]], "total": asdict(stats["total"])}


@router.patch("/{wait_id}")
async def update_wait(
    wait_id: int,
    data: DowntimeWaitUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """A person's marks: «not counted» and the note."""
    wait = await _visible_wait(db, request, wait_id)
    sent = data.model_dump(exclude_unset=True)
    await downtime_waits.edit(db, wait, not_counted=sent.get("not_counted", UNSET), note=sent.get("note", UNSET))
    await db.commit()
    return _item(wait, await calibration_archive_ids(db, [wait.archive_id]))
