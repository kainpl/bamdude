"""The spare-parts catalog («Extended maintenance», spec maintenance-downtime-and-spare-parts §6.5).

Every route answers 404 ``extended_maintenance_off`` while the farm keeps no journal. The catalog
is not a printer's; a printer model only orders the list. Everything that writes goes through
``services/spare_parts_catalog``; this module reads, checks and commits.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._extended_maintenance import require_extended_maintenance
from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.spare_parts import SparePartCharacteristic, SparePartGroup, SparePartItem
from backend.app.models.user import User
from backend.app.schemas.spare_parts import (
    SparePartCharacteristicIn,
    SparePartCharacteristicUpdate,
    SparePartGroupCreate,
    SparePartGroupUpdate,
    SparePartItemCreate,
    SparePartItemUpdate,
)
from backend.app.services import spare_parts_catalog as catalog
from backend.app.services.spare_parts_catalog import UNSET, CatalogRefusal, ItemView

router = APIRouter(prefix="/spare-parts", tags=["spare-parts"], dependencies=[Depends(require_extended_maintenance)])


def _refusal(exc: CatalogRefusal) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


def _sent(data, field: str):
    return getattr(data, field) if field in data.model_fields_set else UNSET


async def _group_out(db: AsyncSession, group: SparePartGroup) -> dict:
    characteristics = (
        (
            await db.execute(
                select(SparePartCharacteristic)
                .where(SparePartCharacteristic.group_id == group.id)
                .order_by(SparePartCharacteristic.position, SparePartCharacteristic.id)
            )
        )
        .scalars()
        .all()
    )
    items = await db.scalar(select(func.count()).select_from(SparePartItem).where(SparePartItem.group_id == group.id))
    return {
        "id": group.id,
        "name": group.name,
        "unit": group.unit,
        "installable": group.installable,
        "is_archived": group.is_archived,
        "kind": group.kind,
        "wear_basis": group.wear_basis,
        "item_count": int(items or 0),
        "characteristics": [_characteristic_out(c) for c in characteristics],
    }


def _characteristic_out(c: SparePartCharacteristic) -> dict:
    return {"id": c.id, "group_id": c.group_id, "name": c.name, "numeric": c.numeric, "position": c.position}


def _item_out(view: ItemView) -> dict:
    item = view.item
    return {
        "id": item.id,
        "group_id": item.group_id,
        "group_name": view.group.name,
        "unit": view.group.unit,
        "installable": view.group.installable,
        "name": view.name,
        "manufacturer": item.manufacturer,
        "values": [
            {"characteristic_id": c.id, "characteristic_name": c.name, "value": value} for c, value in view.values
        ],
        "models": view.models,
        "universal": not view.models,
        "compatible": view.compatible,
        "part_number": item.part_number,
        "purchase_url": item.purchase_url,
        "shelf_location": item.shelf_location,
        "min_quantity": item.min_quantity,
        "note": item.note,
        "is_archived": item.is_archived,
        "kind": view.group.kind,
        "wear_basis": view.group.wear_basis,
        "life_units": item.life_units,
        "depreciate_separately": item.depreciate_separately,
    }


async def _one_item(db: AsyncSession, item: SparePartItem) -> dict:
    return _item_out((await catalog.item_views(db, [item]))[0])


async def _group(db: AsyncSession, group_id: int) -> SparePartGroup:
    group = await db.get(SparePartGroup, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Spare-part group not found")
    return group


async def _characteristic(db: AsyncSession, characteristic_id: int) -> SparePartCharacteristic:
    characteristic = await db.get(SparePartCharacteristic, characteristic_id)
    if characteristic is None:
        raise HTTPException(status_code=404, detail="Characteristic not found")
    return characteristic


# -- groups and characteristics -----------------------------------------------------


@router.get("/groups")
async def list_groups(
    include_archived: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    query = select(SparePartGroup).order_by(SparePartGroup.name_key)
    if not include_archived:
        query = query.where(SparePartGroup.is_archived.is_(False))
    return [await _group_out(db, group) for group in (await db.execute(query)).scalars().all()]


@router.post("/groups", status_code=201)
async def create_group(
    data: SparePartGroupCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    try:
        group = await catalog.create_group(
            db,
            name=data.name,
            unit=data.unit,
            installable=data.installable,
            characteristics=[(c.name, c.numeric) for c in data.characteristics],
            kind=data.kind,
            wear_basis=data.wear_basis,
        )
    except CatalogRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return await _group_out(db, group)


@router.patch("/groups/{group_id}")
async def update_group(
    group_id: int,
    data: SparePartGroupUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    """Rename a group, change its unit or «installed in a printer», archive it. Never deleted."""
    group = await _group(db, group_id)
    try:
        await catalog.edit_group(
            db,
            group,
            name=_sent(data, "name"),
            unit=_sent(data, "unit"),
            installable=_sent(data, "installable"),
            is_archived=_sent(data, "is_archived"),
            kind=_sent(data, "kind"),
            wear_basis=_sent(data, "wear_basis"),
        )
    except CatalogRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return await _group_out(db, group)


@router.post("/groups/{group_id}/characteristics", status_code=201)
async def add_characteristic(
    group_id: int,
    data: SparePartCharacteristicIn,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    group = await _group(db, group_id)
    try:
        characteristic = await catalog.add_characteristic(db, group, data.name, data.numeric)
    except CatalogRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return _characteristic_out(characteristic)


@router.patch("/characteristics/{characteristic_id}")
async def update_characteristic(
    characteristic_id: int,
    data: SparePartCharacteristicUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    """Rename, reorder or make numeric; a change that would merge two items is refused (409)."""
    characteristic = await _characteristic(db, characteristic_id)
    try:
        await catalog.edit_characteristic(
            db,
            characteristic,
            name=_sent(data, "name"),
            numeric=_sent(data, "numeric"),
            position=_sent(data, "position"),
        )
    except CatalogRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return _characteristic_out(characteristic)


@router.delete("/characteristics/{characteristic_id}")
async def remove_characteristic(
    characteristic_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    """Remove a characteristic no item has a value for (409 ``characteristic_in_use``)."""
    characteristic = await _characteristic(db, characteristic_id)
    try:
        await catalog.remove_characteristic(db, characteristic)
    except CatalogRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return {"deleted": 1}


# -- items --------------------------------------------------------------------------


@router.get("/items")
async def list_items(
    group_id: int | None = Query(default=None),
    printer_model: str | None = Query(default=None, max_length=64),
    q: str | None = Query(default=None, max_length=200),
    include_archived: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    """The catalog's items; for a printer model the compatible and universal ones first."""
    views = await catalog.list_items(
        db, group_id=group_id, printer_model=printer_model, q=q, include_archived=include_archived
    )
    return [_item_out(view) for view in views]


@router.post("/items")
async def find_or_create_item(
    data: SparePartItemCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_UPDATE),
):
    """The item these values name: the one already in the catalog (``created`` false), or a new one."""
    try:
        item, created = await catalog.find_or_create_item(
            db, data.group_id, manufacturer=data.manufacturer, values=data.values, models=data.models
        )
    except CatalogRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return {"item": await _one_item(db, item), "created": created}


@router.patch("/items/{item_id}")
async def update_item(
    item_id: int,
    data: SparePartItemUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_MANAGE),
):
    item = await db.get(SparePartItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Spare part not found")
    sent = {field: getattr(data, field) for field in data.model_fields_set}
    # Null for a list means "unchanged": an empty list makes an item universal.
    for field in ("values", "models"):
        if sent.get(field, UNSET) is None:
            sent.pop(field)
    try:
        await catalog.edit_item(db, item, **sent)
    except CatalogRefusal as exc:
        raise _refusal(exc) from None
    await db.commit()
    return await _one_item(db, item)


# -- suggestions --------------------------------------------------------------------


@router.get("/suggestions/values")
async def value_suggestions(
    characteristic_id: int = Query(),
    q: str | None = Query(default=None, max_length=60),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    return await catalog.value_suggestions(db, characteristic_id, q)


@router.get("/suggestions/manufacturers")
async def manufacturer_suggestions(
    group_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=80),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.SPARE_PARTS_READ),
):
    return await catalog.manufacturer_suggestions(db, group_id, q)
