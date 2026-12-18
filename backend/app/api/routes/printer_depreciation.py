"""A printer's depreciation: what applies now, commissioning, revaluation, deletion of the latest.

No new permissions: the printer's value is farm configuration, as its wear rate is -- reads ride
``PRINTERS_READ``, writes ``PRINTERS_UPDATE`` (which no API key is granted). The printer is named
in the path, so the permission gate asks the caller's printer scope. Every write goes through
``services/printer_depreciation`` (the valuations' one writer); this module only reads and answers.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._printer_identity import printer_identity_matches
from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.schemas.printer_depreciation import (
    CommissionRequest,
    DepreciationResponse,
    RevaluationRequest,
    StandingResponse,
    ValuationResponse,
)
from backend.app.services import printer_depreciation
from backend.app.services.maintenance_reset import Performer

router = APIRouter(
    prefix="/printers/{printer_id}/depreciation",
    tags=["printers"],
    dependencies=[Depends(printer_identity_matches)],
)

_HOUR = 3600


async def _printer(db: AsyncSession, printer_id: int) -> Printer:
    printer = await db.get(Printer, printer_id)
    if printer is None:
        raise HTTPException(404, "Printer not found")
    return printer


def _refused(refusal: printer_depreciation.DepreciationRefusal) -> HTTPException:
    return HTTPException(refusal.status, detail={"error": refusal.code, "message": refusal.message})


async def _answer(db: AsyncSession, printer_id: int) -> DepreciationResponse:
    printer = await db.get(Printer, printer_id, populate_existing=True)
    runtime = int(printer.runtime_seconds or 0)
    rows = sorted(await printer_depreciation.valuations(db, printer_id), key=lambda row: row.id, reverse=True)
    standing = None
    if rows:
        now = printer_depreciation.standing_at(rows[0], runtime)
        standing = StandingResponse(
            valuation_id=now.valuation_id,
            rate=now.rate,
            residual_now=now.residual_now,
            remaining_hours_now=now.remaining_hours_now,
            hours_since=now.hours_since,
            fully_depreciated=now.fully_depreciated,
        )
    return DepreciationResponse(
        flat_rate=printer.wear_cost_per_hour,
        printer_hours=runtime / _HOUR + float(printer.print_hours_offset or 0.0),
        runtime_hours=runtime / _HOUR,
        standing=standing,
        valuations=[
            ValuationResponse(
                id=row.id,
                kind=row.kind,
                recorded_at=row.recorded_at,
                hours_at=row.hours_at,
                new_price=row.new_price,
                full_life_hours=row.full_life_hours,
                paid_price=row.paid_price,
                residual_value=row.residual_value,
                remaining_hours=row.remaining_hours,
                note=row.note,
                created_by_name=row.created_by_name,
                deletable=index == 0,
            )
            for index, row in enumerate(rows)
        ],
    )


@router.get("", response_model=DepreciationResponse)
async def get_depreciation(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.PRINTERS_READ),
):
    await _printer(db, printer_id)
    return await _answer(db, printer_id)


@router.post("/commission", response_model=DepreciationResponse)
async def commission_printer(
    printer_id: int,
    body: CommissionRequest,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.PRINTERS_UPDATE),
):
    printer = await _printer(db, printer_id)
    try:
        await printer_depreciation.commission(
            db,
            printer,
            new_price=body.new_price,
            full_life_hours=body.full_life_hours,
            worked_hours=body.worked_hours,
            paid_price=body.paid_price,
            note=body.note,
            performer=Performer.of_user(user),
        )
    except printer_depreciation.DepreciationRefusal as refusal:
        raise _refused(refusal) from None
    await db.commit()
    return await _answer(db, printer_id)


@router.post("/revaluations", response_model=DepreciationResponse)
async def revalue_printer(
    printer_id: int,
    body: RevaluationRequest,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.PRINTERS_UPDATE),
):
    printer = await _printer(db, printer_id)
    try:
        await printer_depreciation.revalue(
            db,
            printer,
            residual_value=body.residual_value,
            remaining_hours=body.remaining_hours,
            note=body.note,
            performer=Performer.of_user(user),
        )
    except printer_depreciation.DepreciationRefusal as refusal:
        raise _refused(refusal) from None
    await db.commit()
    return await _answer(db, printer_id)


@router.delete("/valuations/{valuation_id}", response_model=DepreciationResponse)
async def delete_valuation(
    printer_id: int,
    valuation_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.PRINTERS_UPDATE),
):
    printer = await _printer(db, printer_id)
    try:
        await printer_depreciation.delete_latest(db, printer, valuation_id)
    except printer_depreciation.DepreciationRefusal as refusal:
        raise _refused(refusal) from None
    await db.commit()
    return await _answer(db, printer_id)
