"""The spare-parts stock («Extended maintenance», stage Б): the stock, its acts, the installations.

Every route answers 404 ``extended_maintenance_off`` while the farm keeps no journal. Everything
that writes goes through ``services/spare_parts_stock`` — the stock's one writer; this module reads,
checks and commits, then announces an item that fell below its minimum.

The printer scope (N62): an act of no printer is the farm's and everybody's; an act or an
installation of a printer belongs to that printer. The gate reads ``printer_id`` and
``downtime_record_id`` anywhere in a body and resolves an act or an installation named in the path;
the readers narrow by ``request_printer_scope``. A downtime record named in a body is the journal's
too: it takes ``maintenance:update`` on top of the stock right.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._extended_maintenance import require_extended_maintenance
from backend.app.api.routes.spare_parts import _item_out
from backend.app.core.auth import (
    APIKeyValidationFailure,
    RequirePermission,
    acting_user,
    authorize_api_key,
    resolve_api_key_authority,
    selected_api_key,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import Scope, request_printer_scope
from backend.app.models.spare_parts import SparePartItem
from backend.app.models.spare_parts_stock import (
    ACT_KINDS,
    SparePartAct,
    SparePartActLine,
    SparePartInstallation,
    SparePartInstance,
)
from backend.app.models.user import User
from backend.app.schemas.instance_valuation import (
    InstanceCommissionRequest,
    InstanceRevaluationRequest,
    InstanceStanding,
    InstanceValuationResponse,
    InstanceValuationRow,
)
from backend.app.schemas.spare_parts_stock import (
    BeforeTrackingIn,
    DestinationIn,
    InstallIn,
    InventoryIn,
    ReceiptIn,
    RemoveIn,
    ReverseIn,
    SparePartInstanceUpdate,
    WriteOffIn,
)
from backend.app.services import spare_parts_catalog, spare_parts_stock as stock
from backend.app.services.entity_codes import code_for, id_from_query
from backend.app.services.maintenance_reset import Performer
from backend.app.services.spare_parts_stock import (
    ActResult,
    CountLine,
    Destination,
    InstallationView,
    OutLine,
    ReceiptLine,
    StockRefusal,
)

router = APIRouter(prefix="/spare-parts", tags=["spare-parts"], dependencies=[Depends(require_extended_maintenance)])

_ACT_NOT_FOUND = "Act not found"


# -- helpers --------------------------------------------------------------------------


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def _refusal(exc: StockRefusal) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


def _scope(request: Request) -> Scope:
    return request_printer_scope(request)


async def _performer(request: Request, db: AsyncSession, user: User | None) -> Performer:
    # An API key's write is its owner's (as the reset and the downtime routes).
    return Performer.of_user(await acting_user(request, db, user))


async def _record_right(request: Request, db: AsyncSession, user: User | None, record_id: int | None) -> None:
    """A downtime record named in the body is the journal's too: ``maintenance:update``."""
    if record_id is None:
        return
    wanted = Permission.MAINTENANCE_UPDATE.value
    credential = selected_api_key(request)
    if credential is None:
        if user is None or not user.has_permission(wanted):
            raise HTTPException(status_code=403, detail=f"Missing required permissions: {wanted}")
        return
    try:
        authority = await resolve_api_key_authority(request, credential)
    except APIKeyValidationFailure:
        raise HTTPException(status_code=403, detail=f"Missing required permissions: {wanted}") from None
    await authorize_api_key(db, authority.key, [wanted], authority=authority)


async def _written(db: AsyncSession, result: ActResult) -> dict:
    """Commit, announce what fell below its minimum, answer the acts written — by the caller, who
    reached every printer they name, so a move names where its part came from. A person's act
    leaves no price waiting (only a printer's module report does), so it announces no «needs
    action»."""
    act_ids = [act.id for act in result.acts]
    low = list(result.low)
    await db.commit()
    await stock.announce_low(low)
    acts = [await db.get(SparePartAct, act_id) for act_id in act_ids]
    return {"acts": await stock.act_dicts(db, acts)}


async def _write(db: AsyncSession, call) -> dict:
    try:
        result = await call
    except StockRefusal as exc:
        raise _refusal(exc) from None
    return await _written(db, result)


def _destination(data: DestinationIn) -> Destination:
    return Destination(
        kind=data.kind,
        printer_id=data.printer_id,
        place=data.place,
        reason=data.reason,
        shelf_location=data.shelf_location,
        as_loss=data.as_loss,
    )


async def _visible_act(db: AsyncSession, request: Request, act_id: int) -> SparePartAct:
    """The act, or the 404 an act of a printer outside the caller's scope reads as — a deleted
    printer's act included (:func:`stock.act_in_scope`)."""
    act = await db.get(SparePartAct, act_id)
    if act is None or not stock.act_in_scope(_scope(request), act):
        raise HTTPException(status_code=404, detail=_ACT_NOT_FOUND)
    return act


def _installation_out(view: InstallationView) -> dict:
    row = view.installation
    return {
        "id": row.id,
        "instance_id": row.instance_id,
        "instance_code": view.instance_code,
        "label": view.label,
        "item": _item_out(view.item),
        "printer_id": row.printer_id,
        "printer_name": row.printer_name,
        "place": row.place,
        "installed_at": _iso(row.installed_at),
        "hours_at_install": row.hours_at_install,
        "install_act_id": row.install_act_id,
        "downtime_record_id": row.downtime_record_id,
        "removed_at": _iso(row.removed_at),
        "hours_at_removal": row.hours_at_removal,
        "removal_code": row.removal_code,
        "removal_reason": row.removal_reason,
        "hours_here": view.hours_here,
        "hours_total": view.hours_total,
        "same_place": view.same_place,
        "serial": view.serial,
        "carrier_instance_id": row.carrier_instance_id,
        "ams_unit": row.ams_unit,
        "nozzle": row.nozzle,
    }


def _row_out(row) -> dict:
    return {**_item_out(row.view), "new": row.new, "used": row.used, "value": row.value, "below_min": row.below_min}


# -- the stock --------------------------------------------------------------------------


@router.get("/stock")
async def list_stock(
    group_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    below_min: bool = Query(default=False),
    printer_model: str | None = Query(default=None, max_length=64),
    include_archived: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """The stock, a page of the catalog's items with what is in stock, its value and the minimum mark."""
    rows, total = await stock.stock_rows(
        db,
        group_id=group_id,
        q=q,
        below_min_only=below_min,
        printer_model=printer_model,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )
    return {"items": [_row_out(row) for row in rows], "total": total}


@router.get("/stock/summary")
async def stock_summary(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """The menu's badge: the stock's value, the used parts in it, the items below their minimum."""
    return await stock.stock_summary(db)


@router.get("/items/{item_id}/stock")
async def item_stock(
    item_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """An item's page: its batches, its instances with their hours (the printer only inside the scope)."""
    item = await db.get(SparePartItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Spare part not found")
    view = (await spare_parts_catalog.item_views(db, [item]))[0]
    life = (await stock.item_life(db, [item.id]))[item.id]
    return {"item": _item_out(view), **await stock.item_stock(db, item, _scope(request)), "life": _life_out(life)}


def _life_out(life: stock.ItemLife) -> dict:
    return {"retired": life.retired, "mean_hours": life.mean_hours, "on_printers": life.on_printers}


@router.get("/life")
async def list_life(
    request: Request,
    group_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """The installable items' service life — the longest-lived first: how many wore out on a printer,
    their mean hours, how many are on printers now. The farm's, as the stock is. ``subjects``: every
    printer, accessory and part against its own life, on the caller's printers (and the shelf)."""
    from backend.app.services import life_reminders

    rows, total = await stock.life_rows(db, group_id=group_id, q=q, limit=limit, offset=offset)
    subjects = await life_reminders.rows(db, _scope(request))
    return {
        "items": [{**_item_out(view), **_life_out(life)} for view, life in rows],
        "total": total,
        "subjects": [_life_row_out(row) for row in subjects],
    }


def _life_row_out(row) -> dict:
    """A printer's, an accessory's or a part's standing against its life (``life_reminders``)."""
    subject = (
        {"kind": "printer", "id": row.subject.printer_id}
        if row.subject.printer_id is not None
        else {"kind": "instance", "id": row.subject.instance_id}
    )
    return {
        "subject": subject,
        "label": row.label,
        "printer_id": row.printer_id,
        "basis": row.basis,
        "used": row.used,
        "life": row.life,
        "left": row.left,
        "level": row.level,
        "needs_action": row.needs_action,
        "pending_amount": row.pending_amount,
        "pending_ids": list(row.pending_ids),
    }


@router.get("/last-repairs")
async def last_repairs(
    printer_id: int = Query(),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """Each consumable's last replacement on the printer (the gate reads ``printer_id``)."""
    repairs = await stock.last_repairs(db, printer_id)
    return {
        "items": [
            {
                "group_id": repair.group_id,
                "group_name": repair.group_name,
                "item_id": repair.item_id,
                "item_name": repair.item_name,
                "occurred_at": _iso(repair.occurred_at),
                "act_id": repair.act_id,
                "act_code": repair.act_code,
                "quantity": repair.quantity,
                "unit": repair.unit,
            }
            for repair in repairs
        ]
    }


# -- acts -----------------------------------------------------------------------------


@router.get("/acts")
async def list_acts(
    request: Request,
    kind: str | None = Query(default=None, max_length=16),
    item_id: int | None = Query(default=None),
    printer_id: int | None = Query(default=None),
    downtime_record_id: int | None = Query(default=None),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    q: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """The act journal, newest first; ``q`` finds an act by its code (``SA-0042``, ``sa42``, ``42``)."""
    if kind is not None and kind not in ACT_KINDS:
        raise HTTPException(status_code=422, detail="Unknown act kind")
    act_id = None
    if q is not None and q.strip():
        act_id = id_from_query("spare_part_act", q)
        if act_id is None:
            return {"items": [], "total": 0}
    items, total = await stock.act_rows(
        db,
        scope=_scope(request),
        kind=kind,
        item_id=item_id,
        printer_id=printer_id,
        downtime_record_id=downtime_record_id,
        act_id=act_id,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "total": total}


@router.get("/acts/{act_id}")
async def get_act(
    act_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    return await stock.act_detail(db, await _visible_act(db, request, act_id), _scope(request))


@router.post("/acts/receipt")
async def receive(
    data: ReceiptIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """Parts in: one act, each line a batch at its unit price."""
    return await _write(
        db,
        stock.receive(
            db,
            [ReceiptLine(line.item_id, line.quantity, line.unit_price, tuple(line.serials)) for line in data.lines],
            performer=await _performer(request, db, current_user),
            occurred_at=data.occurred_at,
            supplier=data.supplier,
            note=data.note,
        ),
    )


@router.post("/acts/write-off")
async def write_off(
    data: WriteOffIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """Parts out for a repair (consumables), issued to someone, or lost — oldest batch first."""
    await _record_right(request, db, current_user, data.downtime_record_id)
    return await _write(
        db,
        stock.write_off(
            db,
            data.kind,
            [OutLine(line.item_id, line.quantity, tuple(line.instance_ids)) for line in data.lines],
            performer=await _performer(request, db, current_user),
            note=data.note,
            recipient=data.recipient,
            printer_id=data.printer_id,
            downtime_record_id=data.downtime_record_id,
        ),
    )


@router.post("/acts/inventory")
async def inventory(
    data: InventoryIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """A count of the stock; a stock changed since the dialog read it refuses the whole act (409)."""
    lines = [
        CountLine(
            item_id=line.item_id,
            expected=line.expected,
            counted=line.counted,
            missing_instance_ids=tuple(line.missing_instance_ids),
            surplus=line.surplus,
            unit_price=line.unit_price,
        )
        for line in data.lines
    ]
    return await _write(
        db, stock.inventory(db, lines, performer=await _performer(request, db, current_user), note=data.note)
    )


@router.post("/acts/{act_id}/reverse")
async def reverse(
    act_id: int,
    data: ReverseIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    """A reversal act undoing ``act_id`` while its effect is still there (409 once it has moved on).
    An act of a downtime record changes the record's parts and cost: ``maintenance:update`` too."""
    act = await _visible_act(db, request, act_id)
    await _record_right(request, db, current_user, act.downtime_record_id)
    return await _write(
        db,
        stock.reverse(
            db, act.id, performer=await _performer(request, db, current_user), note=data.note, scope=_scope(request)
        ),
    )


# -- installations ----------------------------------------------------------------------


@router.get("/installations")
async def list_installations(
    request: Request,
    printer_id: int | None = Query(default=None),
    instance_id: int | None = Query(default=None),
    current: bool = Query(default=True),
    group_id: int | None = Query(default=None),
    place: str | None = Query(default=None, max_length=120),
    carrier_instance_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """Parts on printers (``current``) or their whole history, newest first, inside the scope.
    ``place`` marks the rows at that place (``same_place``) — the install form's «replaced».
    ``carrier_instance_id``: the parts in that accessory, which has no printer column of its
    own — asked of the accessory's printer as an instance is."""
    scope = _scope(request)
    if carrier_instance_id is not None:
        await _visible_instance(db, request, carrier_instance_id)
        scope = None
    views = await stock.installations(
        db,
        scope=scope,
        printer_id=printer_id,
        instance_id=instance_id,
        current=current,
        group_id=group_id,
        place=place,
        carrier_instance_id=carrier_instance_id,
    )
    return [_installation_out(view) for view in views]


@router.get("/installations/places")
async def place_suggestions(
    request: Request,
    printer_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """The places already typed, this printer's first."""
    return await stock.place_suggestions(db, scope=_scope(request), printer_id=printer_id, q=q)


@router.post("/installations")
async def install(
    data: InstallIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """A part onto a printer; ``replace`` takes the part it replaces off in the same act set."""
    await _record_right(request, db, current_user, data.downtime_record_id)
    replace = (
        (data.replace.installation_id, _destination(data.replace.destination)) if data.replace is not None else None
    )
    return await _write(
        db,
        stock.install(
            db,
            printer_id=data.printer_id,
            item_id=data.item_id,
            instance_id=data.instance_id,
            place=data.place,
            downtime_record_id=data.downtime_record_id,
            performer=await _performer(request, db, current_user),
            replace=replace,
            carrier_instance_id=data.carrier_instance_id,
            ams_unit=data.ams_unit,
            nozzle=data.nozzle,
            scope=_scope(request),
        ),
    )


@router.get("/installations/preview")
async def preview_installation(
    request: Request,
    item_id: int = Query(),
    printer_id: int | None = Query(default=None),
    carrier_instance_id: int | None = Query(default=None),
    instance_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """What installing ``item_id`` here would do with its price -- from the functions the act uses
    (``spare_parts_stock.preview_money``). The gate asks ``printer_id``; a carrier's printer is
    asked here."""
    if carrier_instance_id is not None:
        await _visible_instance(db, request, carrier_instance_id)
    try:
        money = await stock.preview_money(
            db,
            item_id=item_id,
            printer_id=printer_id,
            carrier_instance_id=carrier_instance_id,
            instance_id=instance_id,
        )
    except StockRefusal as exc:
        raise _refusal(exc) from None
    carrier = None
    if money.receiver is not None:
        if money.receiver.printer_id is not None:
            from backend.app.models.printer import Printer

            name = await db.scalar(select(Printer.name).where(Printer.id == money.receiver.printer_id))
            carrier = {"kind": "printer", "id": money.receiver.printer_id, "label": name or ""}
        else:
            carrier = {
                "kind": "instance",
                "id": money.receiver.instance_id,
                "label": code_for("spare_part_instance", money.receiver.instance_id),
            }
    return {"route": money.route, "carrier": carrier, "amount": money.amount}


@router.post("/installations/before-tracking")
async def install_before_tracking(
    data: BeforeTrackingIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """A part that was on the printer before BamDude tracked it: no batch, no price."""
    return await _write(
        db,
        stock.install_before_tracking(
            db,
            printer_id=data.printer_id,
            item_id=data.item_id,
            installed_at=data.installed_at,
            hours_at_install=data.hours_at_install,
            prior_hours=data.prior_hours,
            place=data.place,
            label=data.label,
            performer=await _performer(request, db, current_user),
            serial=data.serial,
        ),
    )


@router.post("/installations/{installation_id}/remove")
async def remove(
    installation_id: int,
    data: RemoveIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """Take a part off its printer and send it where the person chose."""
    await _record_right(request, db, current_user, data.downtime_record_id)
    installation = await db.get(SparePartInstallation, installation_id)
    scope = _scope(request)
    # A deleted printer's installation is seen only without a scope (``where_strict``); a part in
    # an accessory by the printer the accessory stands on.
    printer_id = None if installation is None else await stock.carrier_printer(db, installation)
    if installation is None or (scope is not None and (printer_id is None or printer_id not in scope)):
        raise HTTPException(status_code=404, detail="Installation not found")
    return await _write(
        db,
        stock.remove(
            db,
            installation_id,
            _destination(data.destination),
            performer=await _performer(request, db, current_user),
            downtime_record_id=data.downtime_record_id,
        ),
    )


@router.post("/pending-prices/{pending_id}/discard")
async def discard_pending_price(
    pending_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    """Let a part's price that waits on a carrier without life go: it stays in the repair costs.
    A decision about money, as a reversal is: the manage right."""
    found, printer_id = await stock.pending_printer(db, pending_id)
    scope = _scope(request)
    if not found or (scope is not None and (printer_id is None or printer_id not in scope)):
        raise HTTPException(status_code=404, detail="Waiting price not found")
    try:
        await stock.discard_pending(db, pending_id, performer=await _performer(request, db, current_user))
    except StockRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return {"ok": True}


@router.patch("/instances/{instance_id}")
async def update_instance(
    instance_id: int,
    data: SparePartInstanceUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """The farm's own mark on a part (a sticker) and an accessory's serial — no act, the stock does
    not change."""
    instance = await db.get(SparePartInstance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Spare part not found")
    try:
        if "serial" in data.model_fields_set:
            instance = await stock.set_serial(db, instance_id, data.serial)
        if "label" in data.model_fields_set:
            await stock.set_label(db, instance, data.label)
    except StockRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return {
        "id": instance.id,
        "code": code_for("spare_part_instance", instance.id),
        "label": instance.label,
        "serial": instance.serial,
        "state": instance.state,
    }


# -- an accessory's or a part's valuation (spec equipment-wear §4) ------------------------------


async def _visible_instance(db: AsyncSession, request: Request, instance_id: int) -> SparePartInstance:
    """The instance, or the 404 one standing on a printer outside the caller's scope reads as;
    one on the shelf is the farm's."""
    instance = await db.get(SparePartInstance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Spare part not found")
    scope = _scope(request)
    if scope is not None:
        from backend.app.services.asset_valuations import standing_printer

        printer_id = await standing_printer(db, instance_id)
        if printer_id is not None and printer_id not in scope:
            raise HTTPException(status_code=404, detail="Spare part not found")
    return instance


def _valuation_refused(refusal) -> HTTPException:
    return HTTPException(refusal.status, detail={"error": refusal.code, "message": refusal.message})


async def _instance_valuation(db: AsyncSession, instance_id: int) -> InstanceValuationResponse:
    from backend.app.models.pending_carrier_price import PendingCarrierPrice
    from backend.app.models.spare_parts import SparePartGroup
    from backend.app.services import asset_valuations
    from backend.app.services.asset_valuations import Subject

    instance = await db.get(SparePartInstance, instance_id, populate_existing=True)
    group = await db.scalar(
        select(SparePartGroup)
        .join(SparePartItem, SparePartItem.group_id == SparePartGroup.id)
        .where(SparePartItem.id == instance.item_id)
    )
    subject = Subject.instance(instance_id)
    usage = await asset_valuations.usage_now(db, subject)
    rows = sorted(await asset_valuations.valuations(db, subject), key=lambda row: row.id, reverse=True)
    standing = None
    if rows:
        now = asset_valuations.standing_at(rows[0], usage)
        standing = InstanceStanding(
            valuation_id=now.valuation_id,
            rate=now.rate,
            residual_now=now.residual_now,
            remaining_now=now.remaining_now,
            used_since=now.used_since,
            fully_depreciated=now.fully_depreciated,
        )
    pending = await db.scalar(
        select(func.sum(PendingCarrierPrice.amount))
        .join(SparePartActLine, SparePartActLine.id == PendingCarrierPrice.act_line_id)
        .where(SparePartActLine.instance_id == instance_id, PendingCarrierPrice.state == "pending")
    )
    return InstanceValuationResponse(
        instance_id=instance_id,
        code=code_for("spare_part_instance", instance_id),
        basis=group.wear_basis,
        usage=usage,
        price_to_carrier=bool(instance.price_to_carrier),
        pending_amount=None if pending is None else float(pending),
        standing=standing,
        valuations=[
            InstanceValuationRow(
                id=row.id,
                kind=row.kind,
                recorded_at=row.recorded_at,
                anchor=row.anchor,
                new_price=row.new_price,
                full_life=row.full_life,
                worked=row.worked,
                paid_price=row.paid_price,
                residual_value=row.residual_value,
                remaining_life=row.remaining_life,
                amount=row.amount,
                note=row.note,
                created_by_name=row.created_by_name,
                deletable=index == 0 and row.kind in ("commission", "revaluation"),
            )
            for index, row in enumerate(rows)
        ],
    )


@router.get("/instances/{instance_id}/valuation", response_model=InstanceValuationResponse)
async def get_instance_valuation(
    instance_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    """The instance's valuations and what applies now -- money, so the manage right."""
    await _visible_instance(db, request, instance_id)
    return await _instance_valuation(db, instance_id)


@router.post("/instances/{instance_id}/valuation/commission", response_model=InstanceValuationResponse)
async def commission_instance(
    instance_id: int,
    body: InstanceCommissionRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    from backend.app.services import asset_valuations
    from backend.app.services.asset_valuations import Subject

    await _visible_instance(db, request, instance_id)
    try:
        await asset_valuations.commission(
            db,
            Subject.instance(instance_id),
            new_price=body.new_price,
            full_life=body.full_life,
            worked=body.worked,
            paid_price=body.paid_price,
            note=body.note,
            performer=await _performer(request, db, current_user),
            discard_pending=body.discard_pending,
        )
    except asset_valuations.ValuationRefusal as refusal:
        raise _valuation_refused(refusal) from None
    await db.commit()
    return await _instance_valuation(db, instance_id)


@router.post("/instances/{instance_id}/valuation/revaluations", response_model=InstanceValuationResponse)
async def revalue_instance(
    instance_id: int,
    body: InstanceRevaluationRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    from backend.app.services import asset_valuations
    from backend.app.services.asset_valuations import Subject

    await _visible_instance(db, request, instance_id)
    try:
        await asset_valuations.revalue(
            db,
            Subject.instance(instance_id),
            residual_value=body.residual_value,
            remaining_life=body.remaining_life,
            note=body.note,
            performer=await _performer(request, db, current_user),
        )
    except asset_valuations.ValuationRefusal as refusal:
        raise _valuation_refused(refusal) from None
    await db.commit()
    return await _instance_valuation(db, instance_id)


@router.delete("/instances/{instance_id}/valuation/valuations/{valuation_id}", response_model=InstanceValuationResponse)
async def delete_instance_valuation(
    instance_id: int,
    valuation_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    from backend.app.services import asset_valuations
    from backend.app.services.asset_valuations import Subject

    await _visible_instance(db, request, instance_id)
    try:
        await asset_valuations.delete_latest(db, Subject.instance(instance_id), valuation_id)
    except asset_valuations.ValuationRefusal as refusal:
        raise _valuation_refused(refusal) from None
    await db.commit()
    return await _instance_valuation(db, instance_id)
