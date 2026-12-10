"""The spare-parts stock's one writer and its readers («Extended maintenance», stage Б).

Every change of the stock is an act (``SA-0042``) with lines; an act is never edited or deleted
— a mistake is a reversal act, refused once the act's effect has moved on. Parts come in by a
receipt as priced batches; an installable part (a hotend) is one instance per unit. They leave
by acts: written off for a repair (consumables), issued or lost (an installable part by name),
oldest batch first — received date, then id — and never below zero.

Money is the line's ``amount``, the signed change of the stock's value: a receipt adds its
value, a write-off takes each batch's price out, a new instance's price leaves the stock once,
when it is installed, and a used one carries none. The stock's value and a repair's cost are
sums of lines.

Locks: items, then batches, then instances, each ascending, before the first write. The item's
counters (``stock_new``, ``stock_used``) are recomputed from the rows by :func:`_recount`, never
incremented. Every writer flushes; the caller commits.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import and_, exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import printer_scope
from backend.app.models.downtime import DowntimeRecord
from backend.app.models.finished_stock import utcnow
from backend.app.models.printer import Printer
from backend.app.models.spare_parts import SparePartGroup, SparePartItem
from backend.app.models.spare_parts_stock import (
    SparePartAct,
    SparePartActLine,
    SparePartBatch,
    SparePartInstallation,
    SparePartInstance,
)
from backend.app.services.entity_codes import code_for
from backend.app.services.maintenance_reset import Performer
from backend.app.services.spare_parts_catalog import ItemView, list_items

#: Quantities are kept to this many decimals, so 0.1 + 0.2 is 0.3 and a remainder is never -1e-17.
_DECIMALS = 6
#: Kinds a reversal undoes; the others are corrected by a new act or an inventory.
_REVERSIBLE_HERE = {"receipt", "repair", "issue", "loss", "inventory"}
_NOT_REVERSIBLE = {"return", "retire", "before_tracking", "reversal"}


class StockRefusal(Exception):
    """A stock write that was not made. ``status`` is the HTTP status, ``code`` a stable code."""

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


@dataclass(frozen=True)
class LowStock:
    """An item that has just fallen below its minimum — announced once."""

    item_id: int
    name: str
    remaining: float
    min_quantity: float
    unit: str


@dataclass
class ActResult:
    acts: list[SparePartAct]
    low: list[LowStock] = field(default_factory=list)


@dataclass(frozen=True)
class ReceiptLine:
    item_id: int
    quantity: float
    unit_price: float


@dataclass(frozen=True)
class CountLine:
    """One item at an inventory. ``expected`` is what the dialog showed — a stock that has changed
    since refuses the count. A consumable is ``counted``; an installable item names its
    ``missing_instance_ids`` and a ``surplus`` of new ones. A surplus takes ``unit_price``, or the
    item's last receipt price."""

    item_id: int
    expected: float | None = None
    counted: float | None = None
    missing_instance_ids: tuple[int, ...] = ()
    surplus: float = 0
    unit_price: float | None = None


@dataclass(frozen=True)
class OutLine:
    """A consumable by ``quantity`` (oldest batch first), an installable item by its instances."""

    item_id: int
    quantity: float | None = None
    instance_ids: tuple[int, ...] = ()


def _q(value: float) -> float:
    return round(float(value), _DECIMALS)


def _money(value: float) -> float:
    return round(float(value), _DECIMALS)


def _number(value, what: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise StockRefusal(422, None, f"The {what} must be a number") from None
    if not math.isfinite(number):
        raise StockRefusal(422, None, f"The {what} must be a number")
    return number


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    tidy = " ".join(value.split())
    return tidy or None


def _naive(at: datetime | None) -> datetime | None:
    """Naive UTC, as the database keeps it."""
    if at is None or at.tzinfo is None:
        return at
    return at.astimezone(timezone.utc).replace(tzinfo=None)


def _whole(quantity: float) -> bool:
    return abs(quantity - round(quantity)) < 1e-9


# -- locks and counters ---------------------------------------------------------------


async def _locked(db: AsyncSession, model, ids: list[int]) -> dict[int, object]:
    """Rows of ``model`` locked in ascending id order, fresh from the database."""
    if not ids:
        return {}
    rows = await db.execute(
        select(model)
        .where(model.id.in_(ids))
        .order_by(model.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.id: row for row in rows.scalars().all()}


async def _lock(
    db: AsyncSession,
    item_ids: Iterable[int],
    batch_ids: Iterable[int] = (),
    instance_ids: Iterable[int] = (),
) -> tuple[dict[int, SparePartItem], dict[int, SparePartBatch], dict[int, SparePartInstance]]:
    """Items, then batches, then instances, each ascending — the one order of every writer."""
    items = await _locked(db, SparePartItem, sorted(set(item_ids)))
    batches = await _locked(db, SparePartBatch, sorted(set(batch_ids)))
    instances = await _locked(db, SparePartInstance, sorted(set(instance_ids)))
    return items, batches, instances  # type: ignore[return-value]


async def _recount(db: AsyncSession, item_ids: Iterable[int]) -> list[LowStock]:
    """Set each item's counters from its rows; the items that crossed below the minimum."""
    ids = sorted(set(item_ids))
    if not ids:
        return []
    await db.flush()
    new = dict(
        (
            await db.execute(
                select(SparePartBatch.item_id, func.coalesce(func.sum(SparePartBatch.quantity_remaining), 0))
                .where(SparePartBatch.item_id.in_(ids))
                .group_by(SparePartBatch.item_id)
            )
        ).all()
    )
    used = dict(
        (
            await db.execute(
                select(SparePartInstance.item_id, func.count())
                .where(SparePartInstance.item_id.in_(ids), SparePartInstance.state == "used")
                .group_by(SparePartInstance.item_id)
            )
        ).all()
    )
    for item_id in ids:
        item = await db.get(SparePartItem, item_id)
        if item is None:
            continue
        item.stock_new = _q(new.get(item_id, 0) or 0)
        item.stock_used = int(used.get(item_id, 0) or 0)
    await db.flush()
    return []


async def _printer_name(db: AsyncSession, printer_id: int | None) -> str:
    if printer_id is None:
        return ""
    printer = await db.get(Printer, printer_id)
    if printer is None:
        raise StockRefusal(404, None, "Printer not found")
    return printer.name or ""


async def _record_printer(db: AsyncSession, record_id: int | None, printer_id: int | None) -> int | None:
    """The printer an act is for: the one named, or its downtime record's; the two must agree."""
    if record_id is None:
        return printer_id
    record = await db.get(DowntimeRecord, record_id)
    if record is None:
        raise StockRefusal(404, None, "Downtime record not found")
    if printer_id is not None and record.printer_id != printer_id:
        raise StockRefusal(422, "record_of_another_printer", "This downtime record belongs to another printer")
    return record.printer_id if printer_id is None else printer_id


async def _act(
    db: AsyncSession,
    kind: str,
    *,
    performer: Performer,
    occurred_at: datetime | None = None,
    printer_id: int | None = None,
    printer_name: str | None = None,
    downtime_record_id: int | None = None,
    reverses_act_id: int | None = None,
    supplier: str | None = None,
    recipient: str | None = None,
    note: str | None = None,
) -> SparePartAct:
    """A new act, stamped with who wrote it and its printer's name (``printer_name`` keeps a
    name already known, as a reversal keeps its act's)."""
    now = utcnow()
    act = SparePartAct(
        kind=kind,
        occurred_at=occurred_at or now,
        created_at=now,
        printer_id=printer_id,
        printer_name=printer_name if printer_name is not None else await _printer_name(db, printer_id),
        downtime_record_id=downtime_record_id,
        reverses_act_id=reverses_act_id,
        supplier=_text(supplier),
        recipient=_text(recipient),
        note=(note or "").strip() or None,
        created_by_user_id=performer.user_id,
        created_by_name=performer.name,
    )
    db.add(act)
    await db.flush()
    return act


def _line(
    db: AsyncSession,
    act: SparePartAct,
    item_id: int,
    *,
    quantity: float,
    amount: float | None,
    condition: str | None,
    batch_id: int | None = None,
    instance_id: int | None = None,
) -> SparePartActLine:
    line = SparePartActLine(
        act_id=act.id,
        item_id=item_id,
        batch_id=batch_id,
        instance_id=instance_id,
        condition=condition,
        quantity=_q(quantity),
        amount=None if amount is None else _money(amount),
    )
    db.add(line)
    return line


async def _groups_of(db: AsyncSession, items: Iterable[SparePartItem]) -> dict[int, SparePartGroup]:
    group_ids = sorted({item.group_id for item in items})
    if not group_ids:
        return {}
    rows = await db.execute(select(SparePartGroup).where(SparePartGroup.id.in_(group_ids)))
    return {group.id: group for group in rows.scalars().all()}


def _item_or_404(items: dict[int, SparePartItem], item_id: int) -> SparePartItem:
    item = items.get(item_id)
    if item is None:
        raise StockRefusal(404, None, "Spare part not found")
    return item


# -- receipt --------------------------------------------------------------------------


async def receive(
    db: AsyncSession,
    lines: list[ReceiptLine],
    *,
    performer: Performer,
    occurred_at: datetime | None = None,
    supplier: str | None = None,
    note: str | None = None,
) -> ActResult:
    """One receipt act; each line a batch at its unit price, an installable one also its instances."""
    if not lines:
        raise StockRefusal(422, None, "A receipt needs at least one line")
    now = utcnow()
    occurred_at = _naive(occurred_at)
    if occurred_at is not None and occurred_at > now:
        raise StockRefusal(422, "date_in_future", "A receipt cannot be dated in the future")
    checked = []
    for line in lines:
        quantity = _number(line.quantity, "quantity")
        price = _number(line.unit_price, "unit price")
        if quantity <= 0:
            raise StockRefusal(422, None, "A quantity must be more than zero")
        if price < 0:
            raise StockRefusal(422, None, "A unit price cannot be negative")
        checked.append((line.item_id, _q(quantity), _money(price)))

    items, _batches, _instances = await _lock(db, [item_id for item_id, _q_, _p in checked])
    groups = await _groups_of(db, items.values())
    for item_id, quantity, _price in checked:
        item = _item_or_404(items, item_id)
        group = groups[item.group_id]
        if item.is_archived or group.is_archived:
            raise StockRefusal(422, "item_archived", "This spare part is archived")
        if group.installable and not _whole(quantity):
            raise StockRefusal(422, "whole_units", "An installable part is counted in whole units")

    received_at = occurred_at or now
    act = await _act(db, "receipt", performer=performer, occurred_at=received_at, supplier=supplier, note=note)
    for item_id, quantity, price in checked:
        batch = SparePartBatch(
            item_id=item_id,
            act_id=act.id,
            received_at=received_at,
            quantity_received=quantity,
            quantity_remaining=quantity,
            unit_price=price,
        )
        db.add(batch)
        await db.flush()
        if groups[items[item_id].group_id].installable:
            for _ in range(int(round(quantity))):
                db.add(SparePartInstance(item_id=item_id, batch_id=batch.id, state="new", created_at=now))
        _line(db, act, item_id, quantity=quantity, amount=quantity * price, condition="new", batch_id=batch.id)
    low = await _recount(db, items)
    return ActResult([act], low)


# -- write-off ------------------------------------------------------------------------


async def _fifo_batches(db: AsyncSession, item_ids: list[int]) -> list[int]:
    """The ids of the batches of these items that still hold something."""
    if not item_ids:
        return []
    rows = await db.execute(
        select(SparePartBatch.id).where(SparePartBatch.item_id.in_(item_ids), SparePartBatch.quantity_remaining > 0)
    )
    return list(rows.scalars().all())


def _fifo_order(batches: Iterable[SparePartBatch], item_id: int) -> list[SparePartBatch]:
    return sorted(
        (batch for batch in batches if batch.item_id == item_id and batch.quantity_remaining > 0),
        key=lambda batch: (batch.received_at, batch.id),
    )


async def write_off(
    db: AsyncSession,
    kind: Literal["repair", "issue", "loss"],
    lines: list[OutLine],
    *,
    performer: Performer,
    note: str | None,
    recipient: str | None = None,
    printer_id: int | None = None,
    downtime_record_id: int | None = None,
) -> ActResult:
    """Parts out of the stock for a repair (consumables), to someone (issued) or lost."""
    if kind not in ("repair", "issue", "loss"):
        raise StockRefusal(422, None, "Unknown write-off kind")
    if not lines:
        raise StockRefusal(422, None, "A write-off needs at least one line")
    if kind == "issue" and not _text(recipient):
        raise StockRefusal(422, "recipient_required", "Say to whom the parts are issued")
    if kind in ("issue", "loss") and not (note or "").strip():
        raise StockRefusal(422, "note_required", "Say why the parts are written off")
    printer_id = await _record_printer(db, downtime_record_id, printer_id)

    named = [instance_id for line in lines for instance_id in line.instance_ids]
    if len(named) != len(set(named)):
        raise StockRefusal(422, None, "A part is named twice")
    item_ids = [line.item_id for line in lines]
    # Instance batches are found before the locks so the batches can be locked before the instances.
    instance_batches = (
        list(
            (
                await db.execute(
                    select(SparePartInstance.batch_id).where(
                        SparePartInstance.id.in_(named), SparePartInstance.batch_id.is_not(None)
                    )
                )
            ).scalars()
        )
        if named
        else []
    )
    items = await _locked(db, SparePartItem, sorted(set(item_ids)))
    groups = await _groups_of(db, items.values())
    consumables = sorted({i for i in item_ids if i in items and not groups[items[i].group_id].installable})
    batches = await _locked(
        db, SparePartBatch, sorted(set(await _fifo_batches(db, consumables)) | set(instance_batches))
    )
    instances = await _locked(db, SparePartInstance, sorted(set(named)))

    # Plan every line before the first write, so a refusal writes nothing.
    planned: list[tuple[int, float, SparePartBatch | None, SparePartInstance | None]] = []
    taken: dict[int, float] = {}
    for line in lines:
        item = _item_or_404(items, line.item_id)
        group = groups[item.group_id]
        if group.installable:
            if kind == "repair":
                raise StockRefusal(422, "use_install", "An installable part goes on a printer by an installation")
            if line.quantity is not None or not line.instance_ids:
                raise StockRefusal(422, "name_instances", "Name the installable parts to write off")
            for instance_id in line.instance_ids:
                instance = instances.get(instance_id)
                if instance is None or instance.item_id != item.id:
                    raise StockRefusal(422, None, "This part is not of the chosen item")
                if instance.state == "installed":
                    raise StockRefusal(409, "instance_installed", "This part is on a printer; remove it first")
                if instance.state not in ("new", "used"):
                    raise StockRefusal(409, "instance_gone", "This part is no longer in stock")
                batch = batches.get(instance.batch_id) if instance.state == "new" else None
                planned.append((item.id, -1, batch, instance))
            continue
        if line.instance_ids:
            raise StockRefusal(422, None, "A consumable is written off by quantity")
        quantity = _q(_number(line.quantity, "quantity"))
        if quantity <= 0:
            raise StockRefusal(422, None, "A quantity must be more than zero")
        available = _q(sum(b.quantity_remaining for b in _fifo_order(batches.values(), item.id)))
        wanted = _q(taken.get(item.id, 0) + quantity)
        if wanted > available:
            raise StockRefusal(
                409,
                "not_enough_stock",
                "There is not enough of this part in stock",
                item_id=item.id,
                available=available,
                unit=group.unit,
            )
        taken[item.id] = wanted
        planned.append((item.id, quantity, None, None))

    act = await _act(
        db,
        kind,
        performer=performer,
        printer_id=printer_id,
        downtime_record_id=downtime_record_id,
        recipient=recipient if kind == "issue" else None,
        note=note,
    )
    for item_id, quantity, batch, instance in planned:
        if instance is not None:
            if instance.state == "new":
                batch.quantity_remaining = _q(batch.quantity_remaining - 1)
                _line(
                    db,
                    act,
                    item_id,
                    quantity=-1,
                    amount=-batch.unit_price,
                    condition="new",
                    batch_id=batch.id,
                    instance_id=instance.id,
                )
            else:
                _line(db, act, item_id, quantity=-1, amount=None, condition="used", instance_id=instance.id)
            instance.state = "retired"
            continue
        left = quantity
        for fifo in _fifo_order(batches.values(), item_id):
            if left <= 0:
                break
            take = _q(min(fifo.quantity_remaining, left))
            fifo.quantity_remaining = _q(fifo.quantity_remaining - take)
            left = _q(left - take)
            _line(
                db,
                act,
                item_id,
                quantity=-take,
                amount=-take * fifo.unit_price,
                condition="new",
                batch_id=fifo.id,
            )
    low = await _recount(db, items)
    return ActResult([act], low)


# -- inventory ------------------------------------------------------------------------


async def inventory(db: AsyncSession, lines: list[CountLine], *, performer: Performer, note: str | None) -> ActResult:
    """One inventory act: a shortage out oldest batch first, a surplus in as a new batch, a missing
    part retired. Nothing differs — the act is still written, without lines: the farm counted."""
    if not lines:
        raise StockRefusal(422, None, "An inventory needs at least one item")
    item_ids = [line.item_id for line in lines]
    if len(item_ids) != len(set(item_ids)):
        raise StockRefusal(422, None, "An item is counted twice")
    named = [instance_id for line in lines for instance_id in line.missing_instance_ids]
    if len(named) != len(set(named)):
        raise StockRefusal(422, None, "A part is named twice")
    instance_batches = (
        list(
            (
                await db.execute(
                    select(SparePartInstance.batch_id).where(
                        SparePartInstance.id.in_(named), SparePartInstance.batch_id.is_not(None)
                    )
                )
            ).scalars()
        )
        if named
        else []
    )
    items = await _locked(db, SparePartItem, sorted(set(item_ids)))
    for item_id in item_ids:
        _item_or_404(items, item_id)
    groups = await _groups_of(db, items.values())
    consumables = sorted(i for i in item_ids if not groups[items[i].group_id].installable)
    batches = await _locked(
        db, SparePartBatch, sorted(set(await _fifo_batches(db, consumables)) | set(instance_batches))
    )
    instances = await _locked(db, SparePartInstance, sorted(set(named)))

    # What the dialog showed against what is there now — any difference refuses the whole count.
    stale = []
    for line in lines:
        item = items[line.item_id]
        actual = _q((item.stock_new or 0) + (item.stock_used or 0))
        if line.expected is not None and _q(_number(line.expected, "expected quantity")) != actual:
            stale.append({"item_id": item.id, "expected": _q(line.expected), "actual": actual})
    if stale:
        raise StockRefusal(409, "stock_changed", "The stock has changed since it was shown; count again", rows=stale)

    # Plan every line before the first write.
    planned = []  # (item, shortage, surplus, price, missing instances)
    for line in lines:
        item = items[line.item_id]
        group = groups[item.group_id]
        missing: list[SparePartInstance] = []
        if group.installable:
            if line.counted is not None:
                raise StockRefusal(422, None, "An installable part is counted by naming the missing ones")
            surplus = _q(_number(line.surplus or 0, "surplus"))
            if surplus < 0 or not _whole(surplus):
                raise StockRefusal(422, "whole_units", "An installable part is counted in whole units")
            for instance_id in line.missing_instance_ids:
                instance = instances.get(instance_id)
                if instance is None or instance.item_id != item.id:
                    raise StockRefusal(422, None, "This part is not of the chosen item")
                if instance.state == "installed":
                    raise StockRefusal(409, "instance_installed", "This part is on a printer; remove it first")
                if instance.state not in ("new", "used"):
                    raise StockRefusal(409, "instance_gone", "This part is no longer in stock")
                missing.append(instance)
            shortage = 0.0
        else:
            if line.missing_instance_ids or line.surplus:
                raise StockRefusal(422, None, "A consumable is counted by quantity")
            counted = _q(_number(line.counted, "counted quantity"))
            if counted < 0:
                raise StockRefusal(422, None, "A counted quantity cannot be negative")
            now_there = _q(sum(b.quantity_remaining for b in _fifo_order(batches.values(), item.id)))
            shortage = _q(max(0.0, now_there - counted))
            surplus = _q(max(0.0, counted - now_there))
        price = None
        if surplus > 0:
            if line.unit_price is not None:
                price = _money(_number(line.unit_price, "unit price"))
                if price < 0:
                    raise StockRefusal(422, None, "A unit price cannot be negative")
            else:
                price = await last_receipt_price(db, item.id)
                if price is None:
                    raise StockRefusal(422, "price_required", "Give a unit price for what was found", item_id=item.id)
        planned.append((item, shortage, surplus, price, missing))

    act = await _act(db, "inventory", performer=performer, note=note)
    now = utcnow()
    for item, shortage, surplus, price, missing in planned:
        for instance in missing:
            if instance.state == "new":
                batch = batches[instance.batch_id]
                batch.quantity_remaining = _q(batch.quantity_remaining - 1)
                _line(
                    db,
                    act,
                    item.id,
                    quantity=-1,
                    amount=-batch.unit_price,
                    condition="new",
                    batch_id=batch.id,
                    instance_id=instance.id,
                )
            else:
                _line(db, act, item.id, quantity=-1, amount=None, condition="used", instance_id=instance.id)
            instance.state = "retired"
        left = shortage
        for fifo in _fifo_order(batches.values(), item.id):
            if left <= 0:
                break
            take = _q(min(fifo.quantity_remaining, left))
            fifo.quantity_remaining = _q(fifo.quantity_remaining - take)
            left = _q(left - take)
            _line(db, act, item.id, quantity=-take, amount=-take * fifo.unit_price, condition="new", batch_id=fifo.id)
        if surplus > 0:
            batch = SparePartBatch(
                item_id=item.id,
                act_id=act.id,
                received_at=now,
                quantity_received=surplus,
                quantity_remaining=surplus,
                unit_price=price,
            )
            db.add(batch)
            await db.flush()
            if groups[item.group_id].installable:
                for _ in range(int(round(surplus))):
                    db.add(SparePartInstance(item_id=item.id, batch_id=batch.id, state="new", created_at=now))
            _line(db, act, item.id, quantity=surplus, amount=surplus * price, condition="new", batch_id=batch.id)
    low = await _recount(db, items)
    return ActResult([act], low)


# -- reversal -------------------------------------------------------------------------


async def _act_lines(db: AsyncSession, act_id: int) -> list[SparePartActLine]:
    rows = await db.execute(
        select(SparePartActLine).where(SparePartActLine.act_id == act_id).order_by(SparePartActLine.id)
    )
    return list(rows.scalars().all())


async def reverse(db: AsyncSession, act_id: int, *, performer: Performer, note: str | None) -> ActResult:
    """A reversal act mirroring ``act_id``'s lines, while its effect is still there to undo."""
    act = await db.get(SparePartAct, act_id)
    if act is None:
        raise StockRefusal(404, None, "Act not found")
    if act.kind in _NOT_REVERSIBLE or act.kind not in _REVERSIBLE_HERE:
        raise StockRefusal(409, "act_not_reversible", "This act cannot be reversed; correct it with a new act")
    if await db.scalar(select(exists().where(SparePartAct.reverses_act_id == act.id))):
        raise StockRefusal(409, "act_already_reversed", "This act has been reversed already")
    lines = await _act_lines(db, act.id)
    batch_ids = {line.batch_id for line in lines if line.batch_id is not None}
    instance_ids = {line.instance_id for line in lines if line.instance_id is not None}
    # The batches this act brought in (a receipt, an inventory's surplus) go whole, with their instances.
    brought = set((await db.execute(select(SparePartBatch.id).where(SparePartBatch.act_id == act.id))).scalars())
    if brought:
        instance_ids |= set(
            (await db.execute(select(SparePartInstance.id).where(SparePartInstance.batch_id.in_(brought)))).scalars()
        )
    items, batches, instances = await _lock(db, [line.item_id for line in lines], batch_ids, instance_ids)

    for batch_id in sorted(brought):
        batch = batches[batch_id]
        used = _q(batch.quantity_received - batch.quantity_remaining)
        moved = [i for i in instances.values() if i.batch_id == batch.id and i.state != "new"]
        if used > 0 or moved:
            raise StockRefusal(
                409,
                "act_effect_changed",
                "Part of what this act brought in has been used since; correct it with a new act",
                used=used or float(len(moved)),
            )

    try:
        async with db.begin_nested():
            reversal = await _act(
                db,
                "reversal",
                performer=performer,
                printer_id=act.printer_id,
                printer_name=act.printer_name,
                downtime_record_id=act.downtime_record_id,
                reverses_act_id=act.id,
                note=note,
            )
    except IntegrityError:
        raise StockRefusal(409, "act_already_reversed", "This act has been reversed already") from None

    for batch_id in brought:
        batches[batch_id].quantity_remaining = 0
    for instance in instances.values():
        if instance.batch_id in brought:
            instance.state = "retired"
    for line in lines:
        batch = batches.get(line.batch_id) if line.batch_id is not None else None
        instance = instances.get(line.instance_id) if line.instance_id is not None else None
        if line.batch_id not in brought:
            if instance is not None:
                instance.state = line.condition or "new"
                if line.condition == "new" and batch is not None:
                    batch.quantity_remaining = _q(batch.quantity_remaining + 1)
            elif batch is not None:
                batch.quantity_remaining = _q(batch.quantity_remaining - line.quantity)
        _line(
            db,
            reversal,
            line.item_id,
            quantity=-line.quantity,
            amount=None if line.amount is None else -line.amount,
            condition=line.condition,
            batch_id=line.batch_id,
            instance_id=line.instance_id,
        )
    low = await _recount(db, items)
    return ActResult([reversal], low)


# -- readers --------------------------------------------------------------------------

#: An item below its minimum: the Workshop's rule — a minimum above zero and less left than it.
BELOW_MIN = and_(
    SparePartItem.min_quantity > 0,
    (SparePartItem.stock_new + SparePartItem.stock_used) < SparePartItem.min_quantity,
)


def below_min(item: SparePartItem) -> bool:
    minimum = item.min_quantity or 0
    return minimum > 0 and (item.stock_new or 0) + (item.stock_used or 0) < minimum


@dataclass
class StockRow:
    view: ItemView
    new: float
    used: int
    value: float
    below_min: bool


async def _values(db: AsyncSession, item_ids: list[int] | None = None) -> dict[int, float]:
    """The stock's value per item: what is left of each batch at its price."""
    query = select(
        SparePartBatch.item_id, func.sum(SparePartBatch.quantity_remaining * SparePartBatch.unit_price)
    ).group_by(SparePartBatch.item_id)
    if item_ids is not None:
        if not item_ids:
            return {}
        query = query.where(SparePartBatch.item_id.in_(item_ids))
    return {item_id: _money(value or 0) for item_id, value in (await db.execute(query)).all()}


async def stock_rows(
    db: AsyncSession,
    *,
    group_id: int | None = None,
    q: str | None = None,
    below_min_only: bool = False,
    printer_model: str | None = None,
    include_archived: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[StockRow], int]:
    """A page of the stock, the catalog's order (compatible first for a model), and the total."""
    views = await list_items(db, group_id=group_id, printer_model=printer_model, q=q, include_archived=include_archived)
    if below_min_only:
        views = [view for view in views if below_min(view.item)]
    total = len(views)
    page = views[offset : offset + limit]
    values = await _values(db, [view.item.id for view in page])
    rows = [
        StockRow(
            view=view,
            new=_q(view.item.stock_new or 0),
            used=int(view.item.stock_used or 0),
            value=values.get(view.item.id, 0.0),
            below_min=below_min(view.item),
        )
        for view in page
    ]
    return rows, total


async def stock_summary(db: AsyncSession) -> dict:
    """The stock's value, the used parts in stock and how many items are below their minimum."""
    value = _money(sum((await _values(db)).values()))
    used_count = await db.scalar(select(func.count()).where(SparePartInstance.state == "used")) or 0
    below = (
        await db.scalar(
            select(func.count())
            .select_from(SparePartItem)
            .join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
            .where(BELOW_MIN, SparePartItem.is_archived.is_(False), SparePartGroup.is_archived.is_(False))
        )
        or 0
    )
    return {"value": value, "used_count": int(used_count), "below_minimum": int(below)}


async def _current_installations(db: AsyncSession, instance_ids: list[int]) -> dict[int, SparePartInstallation]:
    if not instance_ids:
        return {}
    rows = await db.execute(
        select(SparePartInstallation).where(
            SparePartInstallation.instance_id.in_(instance_ids), SparePartInstallation.removed_at.is_(None)
        )
    )
    return {row.instance_id: row for row in rows.scalars().all()}


async def item_stock(db: AsyncSession, item_id: int, scope: printer_scope.Scope) -> dict:
    """An item's batches and its instances (not the retired ones), as the item page shows them."""
    batch_rows = (
        await db.execute(
            select(SparePartBatch, SparePartAct)
            .join(SparePartAct, SparePartAct.id == SparePartBatch.act_id)
            .where(SparePartBatch.item_id == item_id)
            .order_by(SparePartBatch.received_at, SparePartBatch.id)
        )
    ).all()
    batches = [
        {
            "id": batch.id,
            "received_at": batch.received_at,
            "quantity_received": batch.quantity_received,
            "quantity_remaining": batch.quantity_remaining,
            "unit_price": batch.unit_price,
            "act_id": act.id,
            "act_code": code_for("spare_part_act", act.id),
            "act_kind": act.kind,
            "supplier": act.supplier,
        }
        for batch, act in batch_rows
    ]
    instances = list(
        (
            await db.execute(
                select(SparePartInstance)
                .where(SparePartInstance.item_id == item_id, SparePartInstance.state != "retired")
                .order_by(SparePartInstance.id)
            )
        ).scalars()
    )
    current = await _current_installations(db, [instance.id for instance in instances])
    shown = []
    for instance in instances:
        installation = current.get(instance.id)
        visible = installation is not None and printer_scope.allows(scope, installation.printer_id)
        shown.append(
            {
                "id": instance.id,
                "code": code_for("spare_part_instance", instance.id),
                "label": instance.label,
                "state": instance.state,
                "shelf_location": instance.shelf_location,
                "prior_hours": instance.prior_hours,
                "batch_id": instance.batch_id,
                "installation_id": installation.id if visible else None,
                "printer_id": installation.printer_id if visible else None,
                "printer_name": (installation.printer_name if visible else None),
                "place": installation.place if visible else None,
            }
        )
    return {"batches": batches, "instances": shown}


async def last_receipt_price(db: AsyncSession, item_id: int) -> float | None:
    """The unit price of the item's latest receipt — the inventory's default for a surplus."""
    return await db.scalar(
        select(SparePartBatch.unit_price)
        .join(SparePartAct, SparePartAct.id == SparePartBatch.act_id)
        .where(SparePartBatch.item_id == item_id, SparePartAct.kind == "receipt")
        .order_by(SparePartBatch.received_at.desc(), SparePartBatch.id.desc())
        .limit(1)
    )


async def group_has_stock(db: AsyncSession, group_id: int) -> bool:
    """Has anything of this group ever been in the stock (a batch or an instance)?"""
    items = select(SparePartItem.id).where(SparePartItem.group_id == group_id)
    batch = await db.scalar(select(exists().where(SparePartBatch.item_id.in_(items))))
    if batch:
        return True
    return bool(await db.scalar(select(exists().where(SparePartInstance.item_id.in_(items)))))
