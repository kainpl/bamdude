"""The spare-parts catalog's one writer and its readers («Extended maintenance»).

A group (nozzles, belts, hotends) names its characteristics; an item is the group, its
manufacturer and its values, and that is its identity — decided in one function,
:func:`identity_key`, stored on the item and unique within the group. Two spellings of one part
(``"0,4 "`` and ``"0.4"``, ``"ОРИГІНАЛ"`` and ``"оригінал"``, double spaces) are one item:
:func:`find_or_create_item` finds the item the first spelling made. The compatible printer
models are a property of the item, not of its identity; none means it fits any printer.

A change that would make two items one (an item's values edited onto another's, a
characteristic made numeric) is refused; a characteristic with values is not removed; a group
or an item in use is archived, never deleted. Every writer flushes; the caller commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.spare_parts import (
    SparePartCharacteristic,
    SparePartGroup,
    SparePartItem,
    SparePartItemModel,
    SparePartItemValue,
)
from backend.app.services.list_paging import like_contains
from backend.app.utils.printer_models import normalize_model_name

#: At most this many characteristics in a group — keeps an identity inside its column.
MAX_CHARACTERISTICS = 10
#: What a group is (m318): a part, or an accessory -- one unit per instance, which may carry parts.
GROUP_KINDS = ("part", "accessory", "ams")
#: The kinds that are accessories: an AMS (AMS, AMS 2 Pro, HT, Lite) is an accessory that feeds
#: filament, so its installation may name its unit on the printer (spec equipment-wear §3).
ACCESSORY_KINDS = ("accessory", "ams")
#: What a group's life is counted in (m318); None = no life.
WEAR_BASES = ("hours", "prints", "grams")
_SEPARATOR = "\x1f"


class CatalogRefusal(Exception):
    """A catalog write that was not made. ``status`` is the HTTP status, ``code`` a stable code."""

    def __init__(self, status: int, code: str | None, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra

    @property
    def detail(self):
        if self.code is None:
            return self.message
        return {"error": self.code, "message": self.message, **self.extra}


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


#: An edit argument that was not sent.
UNSET = _Unset()


# -- identity -----------------------------------------------------------------------


def _collapse(text: str | None) -> str:
    """Trimmed, inner whitespace one space — the spelling a person typed, tidied."""
    return " ".join((text or "").split())


def normalise_value(value: str, *, numeric: bool) -> str:
    """One value as the identity sees it: trimmed, spaces collapsed, Unicode case folded.

    On a numeric characteristic the decimal comma is a point and a value that reads as a number
    is the number: ``"0,4 "``, ``"0.4"`` and ``"0.40"`` are all ``"0.4"`` (``"1,0"`` is ``"1"``).
    A numeric value that is not a number (``"0,4 mm"``) is folded as text, its comma a point. A
    text characteristic keeps its comma.
    """
    text = _collapse(value).casefold()
    if not numeric:
        return text
    text = text.replace(",", ".")
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    if not number.is_finite():
        return text
    canonical = format(number.normalize(), "f")
    return "0" if canonical in ("-0", "") else canonical


def identity_key(manufacturer: str, values: dict[int, str], numeric_ids: set[int]) -> str:
    """The item's identity within its group: the manufacturer, then each non-empty value tagged
    with its characteristic's id, ordered by that id (reordering the characteristics on the page
    never moves an identity; a missing value is an empty one)."""
    parts = [normalise_value(manufacturer, numeric=False)]
    for characteristic_id in sorted(values):
        value = normalise_value(values[characteristic_id], numeric=characteristic_id in numeric_ids)
        if value:
            parts.append(f"{characteristic_id}={value}")
    return _SEPARATOR.join(parts)


def name_key(name: str) -> str:
    """A group's or characteristic's name folded for uniqueness."""
    return _collapse(name).casefold()


def _models(models: list[str] | None) -> list[str]:
    """The printer models an item fits, each in its short name, once, in the order given."""
    seen: list[str] = []
    for raw in models or []:
        model = normalize_model_name(_collapse(raw))
        if model and model not in seen:
            seen.append(model)
    return seen


# -- groups and characteristics -----------------------------------------------------


async def _characteristics(db: AsyncSession, group_id: int) -> list[SparePartCharacteristic]:
    rows = await db.execute(
        select(SparePartCharacteristic)
        .where(SparePartCharacteristic.group_id == group_id)
        .order_by(SparePartCharacteristic.position, SparePartCharacteristic.id)
    )
    return list(rows.scalars().all())


async def _refuse_group_name(db: AsyncSession, name: str, *, other_than: int | None = None) -> str:
    tidy = _collapse(name)
    if not tidy:
        raise CatalogRefusal(422, None, "A spare-part group needs a name")
    query = select(SparePartGroup.id).where(SparePartGroup.name_key == name_key(tidy))
    if other_than is not None:
        query = query.where(SparePartGroup.id != other_than)
    if await db.scalar(query) is not None:
        raise CatalogRefusal(409, "group_name_taken", "A spare-part group with this name already exists")
    return tidy


async def _refuse_characteristic_name(
    db: AsyncSession, group_id: int, name: str, *, other_than: int | None = None
) -> str:
    tidy = _collapse(name)
    if not tidy:
        raise CatalogRefusal(422, None, "A characteristic needs a name")
    query = select(SparePartCharacteristic.id).where(
        SparePartCharacteristic.group_id == group_id, SparePartCharacteristic.name_key == name_key(tidy)
    )
    if other_than is not None:
        query = query.where(SparePartCharacteristic.id != other_than)
    if await db.scalar(query) is not None:
        raise CatalogRefusal(409, "characteristic_name_taken", "This group already has a characteristic with this name")
    return tidy


def _kind(kind: str) -> str:
    if kind not in GROUP_KINDS:
        raise CatalogRefusal(422, None, "A spare-part group is a part, an accessory or an AMS")
    return kind


def _basis(basis: str | None) -> str | None:
    if basis is not None and basis not in WEAR_BASES:
        raise CatalogRefusal(422, None, "A group's life is counted in hours, prints or grams")
    return basis


async def create_group(
    db: AsyncSession,
    *,
    name: str,
    unit: str,
    installable: bool,
    characteristics: list[tuple[str, bool]],
    kind: str = "part",
    wear_basis: str | None = None,
) -> SparePartGroup:
    """A group with its characteristics in the order given. An accessory is installable."""
    if len(characteristics) > MAX_CHARACTERISTICS:
        raise CatalogRefusal(422, None, "A spare-part group has at most 10 characteristics")
    kind, wear_basis = _kind(kind), _basis(wear_basis)
    tidy = await _refuse_group_name(db, name)
    keys = [name_key(n) for n, _numeric in characteristics]
    if any(not key for key in keys) or len(set(keys)) != len(keys):
        raise CatalogRefusal(422, None, "Each characteristic needs its own name")
    group = SparePartGroup(
        name=tidy,
        name_key=name_key(tidy),
        unit=_collapse(unit) or "pcs",
        installable=installable or kind in ACCESSORY_KINDS,
        kind=kind,
        wear_basis=wear_basis,
    )
    db.add(group)
    await db.flush()
    for position, (char_name, numeric) in enumerate(characteristics):
        tidy_char = _collapse(char_name)
        db.add(
            SparePartCharacteristic(
                group_id=group.id, name=tidy_char, name_key=name_key(tidy_char), numeric=numeric, position=position
            )
        )
    await db.flush()
    return group


async def edit_group(
    db: AsyncSession,
    group: SparePartGroup,
    *,
    name=UNSET,
    unit=UNSET,
    installable=UNSET,
    is_archived=UNSET,
    kind=UNSET,
    wear_basis=UNSET,
) -> SparePartGroup:
    if kind is not UNSET and _kind(kind) != group.kind:
        await _refuse_kind_in_use(db, group)
        group.kind = _kind(kind)
    if group.kind in ACCESSORY_KINDS:
        # An accessory is one unit per instance, installed on a printer.
        installable = True
    if name is not UNSET:
        tidy = await _refuse_group_name(db, name, other_than=group.id)
        group.name = tidy
        group.name_key = name_key(tidy)
    if unit is not UNSET:
        group.unit = _collapse(unit) or "pcs"
    if installable is not UNSET and bool(installable) != group.installable:
        # A part counted by instances cannot become one counted by quantity, nor the other way.
        # Decided under the stock's lock, so a receipt in flight ends first and its parts keep the
        # kind they came in as: SQLite's write lock, the group's items on PostgreSQL.
        from backend.app.core.database import take_write_lock
        from backend.app.services.spare_parts_stock import group_has_stock

        await take_write_lock(db, SparePartGroup.__table__, group.id)
        await db.execute(
            select(SparePartItem.id)
            .where(SparePartItem.group_id == group.id)
            .order_by(SparePartItem.id)
            .with_for_update()
        )
        if await group_has_stock(db, group.id):
            raise CatalogRefusal(409, "group_has_stock", "This group has parts in the stock; its kind cannot change")
        group.installable = bool(installable)
    if is_archived is not UNSET:
        group.is_archived = bool(is_archived)
    if wear_basis is not UNSET and _basis(wear_basis) != group.wear_basis:
        await _change_basis(db, group, wear_basis)
    await db.flush()
    return group


async def _refuse_kind_in_use(db: AsyncSession, group: SparePartGroup) -> None:
    """A part and an accessory are placed differently (an accessory carries parts and is named by
    a serial): the kind changes only while no unit of the group stands installed, carries a part
    or has a serial. The group's instances are locked first, as the stock's writers lock them."""
    from backend.app.core.database import take_write_lock
    from backend.app.models.spare_parts_stock import SparePartInstallation, SparePartInstance

    await take_write_lock(db, SparePartGroup.__table__, group.id)
    instances = (
        select(SparePartInstance.id)
        .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
        .where(SparePartItem.group_id == group.id)
    )
    await db.execute(instances.order_by(SparePartInstance.id).with_for_update(of=SparePartInstance))
    placed = exists().where(
        SparePartInstallation.removed_at.is_(None),
        or_(
            SparePartInstallation.instance_id.in_(instances),
            SparePartInstallation.carrier_instance_id.in_(instances),
        ),
    )
    named = exists().where(
        SparePartInstance.id.in_(instances),
        SparePartInstance.serial.is_not(None),
        SparePartInstance.state != "retired",
    )
    if await db.scalar(select(or_(placed, named))):
        raise CatalogRefusal(
            409,
            "group_kind_in_use",
            "This group's parts are installed or carry serials; its kind cannot change",
        )


async def _change_basis(db: AsyncSession, group: SparePartGroup, basis: str | None) -> None:
    """Units of different bases never add up: refused while an instance of the group has a valuation
    or units from print rows (a seed alone does not hold it -- a wrong basis is put right before the
    first print). An allowed change seeds every instance again by the new basis. The group's
    instances are locked ascending before the check -- the lock a print's row writer and a
    valuation take on an instance -- so a row in flight is read, not overtaken (PostgreSQL; SQLite's
    write lock already orders them)."""
    from backend.app.core.database import take_write_lock
    from backend.app.models.asset_valuation import AssetValuation
    from backend.app.models.print_wear_row import PrintWearRow
    from backend.app.models.spare_parts_stock import SparePartInstance
    from backend.app.services.spare_parts_stock import seed_group_usage

    await take_write_lock(db, SparePartGroup.__table__, group.id)
    instances = (
        select(SparePartInstance.id)
        .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
        .where(SparePartItem.group_id == group.id)
    )
    await db.execute(
        select(SparePartInstance.id)
        .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
        .where(SparePartItem.group_id == group.id)
        .order_by(SparePartInstance.id)
        .with_for_update(of=SparePartInstance)
    )
    valued = exists().where(AssetValuation.instance_id.in_(instances))
    counted = exists().where(
        PrintWearRow.instance_id.in_(instances), PrintWearRow.units > 0, PrintWearRow.restored.is_(False)
    )
    if await db.scalar(select(or_(valued, counted))):
        raise CatalogRefusal(
            409,
            "wear_basis_in_use",
            "This group's parts already have valuations or counted use; its basis cannot change",
        )
    group.wear_basis = basis
    await db.flush()
    await seed_group_usage(db, group.id, basis)


async def archive_group(db: AsyncSession, group: SparePartGroup, archived: bool = True) -> SparePartGroup:
    return await edit_group(db, group, is_archived=archived)


async def _rekey_group(db: AsyncSession, group_id: int) -> None:
    """Recompute every item's identity of the group after its characteristics changed.

    Two items the change would make one refuse it (409 ``item_identity_taken``); the keys are
    swapped through a private placeholder so the unique index never sees a transient clash.
    """
    numeric_ids = {c.id for c in await _characteristics(db, group_id) if c.numeric}
    items = list(
        (await db.execute(select(SparePartItem).where(SparePartItem.group_id == group_id).order_by(SparePartItem.id)))
        .scalars()
        .all()
    )
    if not items:
        return
    values = await _values_of(db, [item.id for item in items])
    keys: dict[str, int] = {}
    wanted: dict[int, str] = {}
    for item in items:
        key = identity_key(item.manufacturer, values.get(item.id, {}), numeric_ids)
        if key in keys:
            raise CatalogRefusal(
                409,
                "item_identity_taken",
                "This change would make two catalogue items one",
                item_id=keys[key],
            )
        keys[key] = item.id
        wanted[item.id] = key
    changed = [item for item in items if item.identity_key != wanted[item.id]]
    if not changed:
        return
    for item in changed:
        item.identity_key = f"{_SEPARATOR}{_SEPARATOR}{item.id}"
    await db.flush()
    for item in changed:
        item.identity_key = wanted[item.id]
    await db.flush()


async def add_characteristic(
    db: AsyncSession, group: SparePartGroup, name: str, numeric: bool = False
) -> SparePartCharacteristic:
    present = await _characteristics(db, group.id)
    if len(present) >= MAX_CHARACTERISTICS:
        raise CatalogRefusal(422, None, "A spare-part group has at most 10 characteristics")
    tidy = await _refuse_characteristic_name(db, group.id, name)
    characteristic = SparePartCharacteristic(
        group_id=group.id,
        name=tidy,
        name_key=name_key(tidy),
        numeric=numeric,
        position=max((c.position for c in present), default=-1) + 1,
    )
    db.add(characteristic)
    await db.flush()
    await _rekey_group(db, group.id)
    return characteristic


async def edit_characteristic(
    db: AsyncSession, characteristic: SparePartCharacteristic, *, name=UNSET, numeric=UNSET, position=UNSET
) -> SparePartCharacteristic:
    """Rename, reorder or retype a characteristic; a retype that would merge two items is refused."""
    if name is not UNSET:
        tidy = await _refuse_characteristic_name(db, characteristic.group_id, name, other_than=characteristic.id)
        characteristic.name = tidy
        characteristic.name_key = name_key(tidy)
    if position is not UNSET:
        characteristic.position = int(position)
    if numeric is not UNSET and bool(numeric) != characteristic.numeric:
        characteristic.numeric = bool(numeric)
        await db.flush()
        await _rekey_group(db, characteristic.group_id)
    await db.flush()
    return characteristic


async def rename_characteristic(
    db: AsyncSession, characteristic: SparePartCharacteristic, name: str
) -> SparePartCharacteristic:
    return await edit_characteristic(db, characteristic, name=name)


async def remove_characteristic(db: AsyncSession, characteristic: SparePartCharacteristic) -> None:
    """Remove a characteristic no item has a value for (409 ``characteristic_in_use`` otherwise)."""
    in_use = await db.scalar(
        select(SparePartItemValue.item_id).where(SparePartItemValue.characteristic_id == characteristic.id).limit(1)
    )
    if in_use is not None:
        raise CatalogRefusal(409, "characteristic_in_use", "This characteristic has values in the catalogue")
    group_id = characteristic.group_id
    await db.delete(characteristic)
    await db.flush()
    await _rekey_group(db, group_id)


# -- items --------------------------------------------------------------------------


async def _values_of(db: AsyncSession, item_ids: list[int]) -> dict[int, dict[int, str]]:
    if not item_ids:
        return {}
    rows = await db.execute(
        select(SparePartItemValue.item_id, SparePartItemValue.characteristic_id, SparePartItemValue.value).where(
            SparePartItemValue.item_id.in_(item_ids)
        )
    )
    found: dict[int, dict[int, str]] = {}
    for item_id, characteristic_id, value in rows.all():
        found.setdefault(item_id, {})[characteristic_id] = value
    return found


def _tidy_values(values: dict[int, str], characteristics: list[SparePartCharacteristic]) -> dict[int, str]:
    """The values as they are kept: each trimmed, spaces collapsed; empty ones dropped. A value
    for a characteristic of another group is refused."""
    known = {c.id for c in characteristics}
    tidy: dict[int, str] = {}
    for characteristic_id, value in values.items():
        if characteristic_id not in known:
            raise CatalogRefusal(422, None, "A value names a characteristic of another group")
        text = _collapse(value)
        if text:
            tidy[characteristic_id] = text
    return tidy


async def _same_identity(db: AsyncSession, group_id: int, key: str, *, other_than: int | None = None):
    query = select(SparePartItem).where(SparePartItem.group_id == group_id, SparePartItem.identity_key == key)
    if other_than is not None:
        query = query.where(SparePartItem.id != other_than)
    return await db.scalar(query)


async def _set_values(db: AsyncSession, item: SparePartItem, values: dict[int, str]) -> None:
    current = {
        row.characteristic_id: row
        for row in (await db.execute(select(SparePartItemValue).where(SparePartItemValue.item_id == item.id))).scalars()
    }
    for characteristic_id, row in current.items():
        if characteristic_id not in values:
            await db.delete(row)
        elif row.value != values[characteristic_id]:
            row.value = values[characteristic_id]
    for characteristic_id, value in values.items():
        if characteristic_id not in current:
            db.add(SparePartItemValue(item_id=item.id, characteristic_id=characteristic_id, value=value))


async def _set_models(db: AsyncSession, item: SparePartItem, models: list[str]) -> None:
    current = {
        row.printer_model: row
        for row in (await db.execute(select(SparePartItemModel).where(SparePartItemModel.item_id == item.id))).scalars()
    }
    for model, row in current.items():
        if model not in models:
            await db.delete(row)
    for model in models:
        if model not in current:
            db.add(SparePartItemModel(item_id=item.id, printer_model=model))


async def find_or_create_item(
    db: AsyncSession,
    group_id: int,
    *,
    manufacturer: str,
    values: dict[int, str],
    models: list[str] | None = None,
) -> tuple[SparePartItem, bool]:
    """The item these values name — the existing one (``False``, unchanged) or a new one (``True``).

    Two calls of one spelling at once (a double click) end on one item: the unique identity refuses
    the second INSERT, and that call returns the first's row.
    """
    group = await db.get(SparePartGroup, group_id)
    if group is None:
        raise CatalogRefusal(404, None, "Spare-part group not found")
    characteristics = await _characteristics(db, group_id)
    tidy = _tidy_values(values, characteristics)
    key = identity_key(manufacturer, tidy, {c.id for c in characteristics if c.numeric})
    existing = await _same_identity(db, group_id, key)
    if existing is not None:
        return existing, False
    if group.is_archived:
        raise CatalogRefusal(422, None, "This spare-part group is archived")
    item = SparePartItem(group_id=group_id, manufacturer=_collapse(manufacturer), identity_key=key)
    try:
        async with db.begin_nested():
            db.add(item)
            await db.flush()
    except IntegrityError:
        existing = await _same_identity(db, group_id, key)
        if existing is None:
            raise
        return existing, False
    await _set_values(db, item, tidy)
    await _set_models(db, item, _models(models))
    await db.flush()
    return item, True


async def edit_item(
    db: AsyncSession,
    item: SparePartItem,
    *,
    manufacturer=UNSET,
    values=UNSET,
    models=UNSET,
    part_number=UNSET,
    purchase_url=UNSET,
    shelf_location=UNSET,
    min_quantity=UNSET,
    note=UNSET,
    is_archived=UNSET,
    life_units=UNSET,
    depreciate_separately=UNSET,
) -> SparePartItem:
    """Change what was sent. ``values`` replaces the values it names (an empty one removes it);
    an identity onto another item is refused (409 ``item_identity_taken`` with that item's id)."""
    if manufacturer is not UNSET or values is not UNSET:
        characteristics = await _characteristics(db, item.group_id)
        merged = dict((await _values_of(db, [item.id])).get(item.id, {}))
        if values is not UNSET:
            known = {c.id for c in characteristics}
            for characteristic_id in values:
                if characteristic_id not in known:
                    raise CatalogRefusal(422, None, "A value names a characteristic of another group")
            merged.update(values)
        tidy = _tidy_values(merged, characteristics)
        maker = _collapse(manufacturer) if manufacturer is not UNSET else item.manufacturer
        key = identity_key(maker, tidy, {c.id for c in characteristics if c.numeric})
        other = await _same_identity(db, item.group_id, key, other_than=item.id)
        if other is not None:
            raise CatalogRefusal(
                409, "item_identity_taken", "Another catalogue item already has these values", item_id=other.id
            )
        item.manufacturer = maker
        item.identity_key = key
        await _set_values(db, item, tidy)
    if models is not UNSET:
        await _set_models(db, item, _models(models))
    for field, value in (
        ("part_number", part_number),
        ("purchase_url", purchase_url),
        ("shelf_location", shelf_location),
    ):
        if value is not UNSET:
            setattr(item, field, _collapse(value) or None)
    if note is not UNSET:
        item.note = (note or "").strip() or None
    if min_quantity is not UNSET:
        item.min_quantity = min_quantity
    if is_archived is not UNSET:
        item.is_archived = bool(is_archived)
    if life_units is not UNSET:
        if life_units is not None and not life_units > 0:
            raise CatalogRefusal(422, None, "A service life is more than zero")
        item.life_units = life_units
    if depreciate_separately is not UNSET:
        item.depreciate_separately = bool(depreciate_separately)
    await db.flush()
    return item


async def archive_item(db: AsyncSession, item: SparePartItem, archived: bool = True) -> SparePartItem:
    return await edit_item(db, item, is_archived=archived)


# -- readers ------------------------------------------------------------------------


@dataclass(frozen=True)
class ItemView:
    """One item as the catalog shows it."""

    item: SparePartItem
    group: SparePartGroup
    values: list[tuple[SparePartCharacteristic, str]]
    models: list[str]
    compatible: bool | None

    @property
    def name(self) -> str:
        """Group, manufacturer and values in the characteristics' order — never typed in."""
        return " ".join(
            part for part in [self.group.name, self.item.manufacturer, *(v for _c, v in self.values)] if part
        )


async def item_views(db: AsyncSession, items: list[SparePartItem], printer_model: str | None = None) -> list[ItemView]:
    if not items:
        return []
    item_ids = [item.id for item in items]
    group_ids = sorted({item.group_id for item in items})
    groups = {
        group.id: group
        for group in (await db.execute(select(SparePartGroup).where(SparePartGroup.id.in_(group_ids)))).scalars()
    }
    characteristics = {
        c.id: c
        for c in (
            await db.execute(select(SparePartCharacteristic).where(SparePartCharacteristic.group_id.in_(group_ids)))
        ).scalars()
    }
    values = await _values_of(db, item_ids)
    models: dict[int, list[str]] = {}
    for item_id, model in (
        await db.execute(
            select(SparePartItemModel.item_id, SparePartItemModel.printer_model)
            .where(SparePartItemModel.item_id.in_(item_ids))
            .order_by(SparePartItemModel.printer_model)
        )
    ).all():
        models.setdefault(item_id, []).append(model)
    model = normalize_model_name(printer_model) if printer_model else None
    views = []
    for item in items:
        shown = sorted(
            ((characteristics[cid], value) for cid, value in values.get(item.id, {}).items() if cid in characteristics),
            key=lambda pair: (pair[0].position, pair[0].id),
        )
        fits = models.get(item.id, [])
        views.append(
            ItemView(
                item=item,
                group=groups[item.group_id],
                values=shown,
                models=fits,
                compatible=(not fits or model in fits) if model else None,
            )
        )
    return views


async def list_items(
    db: AsyncSession,
    *,
    group_id: int | None = None,
    printer_model: str | None = None,
    q: str | None = None,
    include_archived: bool = False,
) -> list[ItemView]:
    """The catalog's items. For a printer model the compatible and universal ones come first,
    the rest after; within each, by group and name."""
    query = select(SparePartItem).join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
    if group_id is not None:
        query = query.where(SparePartItem.group_id == group_id)
    if not include_archived:
        query = query.where(SparePartItem.is_archived.is_(False), SparePartGroup.is_archived.is_(False))
    needle = _collapse(q)
    if needle:
        pattern = like_contains(needle)
        query = query.where(
            or_(
                SparePartGroup.name.ilike(pattern, escape="\\"),
                SparePartItem.manufacturer.ilike(pattern, escape="\\"),
                SparePartItem.part_number.ilike(pattern, escape="\\"),
                exists(
                    select(SparePartItemValue.item_id).where(
                        SparePartItemValue.item_id == SparePartItem.id,
                        SparePartItemValue.value.ilike(pattern, escape="\\"),
                    )
                ),
            )
        )
    items = list((await db.execute(query.order_by(SparePartItem.id))).scalars().all())
    views = await item_views(db, items, printer_model)
    return sorted(views, key=lambda v: (v.compatible is False, v.group.name_key, v.name.casefold(), v.item.id))


async def value_suggestions(db: AsyncSession, characteristic_id: int, q: str | None, limit: int = 20) -> list[str]:
    """The values already typed for a characteristic, one spelling per value (the commonest)."""
    characteristic = await db.get(SparePartCharacteristic, characteristic_id)
    if characteristic is None:
        return []
    query = (
        select(SparePartItemValue.value, func.count().label("uses"), func.min(SparePartItemValue.item_id))
        .where(SparePartItemValue.characteristic_id == characteristic_id)
        .group_by(SparePartItemValue.value)
    )
    needle = _collapse(q)
    if needle:
        query = query.where(SparePartItemValue.value.ilike(like_contains(needle), escape="\\"))
    return _one_spelling(
        (await db.execute(query)).all(), lambda value: normalise_value(value, numeric=characteristic.numeric), limit
    )


async def manufacturer_suggestions(db: AsyncSession, group_id: int | None, q: str | None, limit: int = 20) -> list[str]:
    """The manufacturers already typed (in a group, or anywhere), one spelling each."""
    query = (
        select(SparePartItem.manufacturer, func.count().label("uses"), func.min(SparePartItem.id))
        .where(SparePartItem.manufacturer != "")
        .group_by(SparePartItem.manufacturer)
    )
    if group_id is not None:
        query = query.where(SparePartItem.group_id == group_id)
    needle = _collapse(q)
    if needle:
        query = query.where(SparePartItem.manufacturer.ilike(like_contains(needle), escape="\\"))
    return _one_spelling((await db.execute(query)).all(), lambda value: normalise_value(value, numeric=False), limit)


def _one_spelling(rows, normalise, limit: int) -> list[str]:
    """One spelling per normalised value — the one typed most often, the earliest on a tie —
    the values used most first."""
    best: dict[str, list] = {}  # key -> [uses of the value, uses of the spelling, its first item, the spelling]
    for value, uses, first in rows:
        key = normalise(value)
        entry = best.get(key)
        if entry is None:
            best[key] = [uses, uses, first, value]
            continue
        entry[0] += uses
        if (uses, -first) > (entry[1], -entry[2]):
            entry[1], entry[2], entry[3] = uses, first, value
    ranked = sorted(best.values(), key=lambda entry: (-entry[0], entry[2]))
    return [entry[3] for entry in ranked[:limit]]


async def item_labels(db: AsyncSession, item_ids: list[int]) -> dict[int, tuple[str, str]]:
    """``{item id: (name, unit)}`` — for the parts used in a downtime record."""
    items = list((await db.execute(select(SparePartItem).where(SparePartItem.id.in_(item_ids)))).scalars().all())
    return {view.item.id: (view.name, view.group.unit) for view in await item_views(db, items)}
