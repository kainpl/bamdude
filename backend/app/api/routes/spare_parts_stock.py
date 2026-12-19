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
from backend.app.models.spare_parts_stock import ACT_KINDS, SparePartAct, SparePartInstallation, SparePartInstance
from backend.app.models.user import User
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
    reached every printer they name, so a move names where its part came from."""
    from backend.app.services import life_reminders

    act_ids = [act.id for act in result.acts]
    low = list(result.low)
    waiting = stock.needs_action_noted(db)
    await db.commit()
    await stock.announce_low(low)
    await life_reminders.announce_needs_action(waiting)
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
    group_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """The installable items' service life — the longest-lived first: how many wore out on a printer,
    their mean hours, how many are on printers now. The farm's, as the stock is."""
    rows, total = await stock.life_rows(db, group_id=group_id, q=q, limit=limit, offset=offset)
    return {"items": [{**_item_out(view), **_life_out(life)} for view, life in rows], "total": total}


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
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """Parts on printers (``current``) or their whole history, newest first, inside the scope.
    ``place`` marks the rows at that place (``same_place``) — the install form's «replaced»."""
    views = await stock.installations(
        db,
        scope=_scope(request),
        printer_id=printer_id,
        instance_id=instance_id,
        current=current,
        group_id=group_id,
        place=place,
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
    current_user: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """Let a part's price that waits on a carrier without life go: it stays in the repair costs."""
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
    """The farm's own mark on a part (a sticker, a serial) — no act, the stock does not change."""
    instance = await db.get(SparePartInstance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Spare part not found")
    if "label" in data.model_fields_set:
        try:
            await stock.set_label(db, instance, data.label)
        except StockRefusal as exc:
            raise _refusal(exc) from None
    await db.commit()
    return {
        "id": instance.id,
        "code": code_for("spare_part_instance", instance.id),
        "label": instance.label,
        "state": instance.state,
    }
