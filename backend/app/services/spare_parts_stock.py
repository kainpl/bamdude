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

Locks: SQLite's write lock first (:func:`_serialise` — SQLite emits no ``FOR UPDATE``, so the
database's one writer is the lock), then the printers whose parts move, then items, then batches,
then instances, each ascending, before the first write. The item's counters (``stock_new``,
``stock_used``) are recomputed from the rows by :func:`_recount`, never incremented. Every writer
flushes; the caller commits.

A printer's hours are its runtime plus an offset a person sets; an edit of the offset moves the
frame of the printer's hours, not the time a part ran, so the hours at install of the parts on it
move with the edit (:func:`follow_hours_edit`, owner 2026-12-10).
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core import printer_scope
from backend.app.core.database import take_write_lock
from backend.app.models.downtime import DowntimeRecord
from backend.app.models.finished_stock import utcnow
from backend.app.models.pending_carrier_price import PendingCarrierPrice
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
from backend.app.services.spare_parts_catalog import ACCESSORY_KINDS, ItemView, item_views, list_items
from backend.app.utils.accessory_serial import normalise_serial

logger = logging.getLogger(__name__)

#: Quantities are kept to this many decimals, so 0.1 + 0.2 is 0.3 and a remainder is never -1e-17.
_DECIMALS = 6
#: Kinds a reversal undoes; the others are corrected by a new act or an inventory.
_REVERSIBLE_HERE = {"receipt", "repair", "issue", "loss", "inventory", "install"}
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
    """One item received. An accessory's line may name ``serials``, one per unit, in the order
    its instances are made; units past the list have none."""

    item_id: int
    quantity: float
    unit_price: float
    serials: tuple[str, ...] = ()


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


def _number(value) -> float:
    """A finite number — a JSON body may carry NaN or Infinity, which no stock can hold."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise StockRefusal(422, None, "Quantities, prices and hours must be numbers") from None
    if not math.isfinite(number):
        raise StockRefusal(422, None, "Quantities, prices and hours must be numbers")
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


async def _serialise(db: AsyncSession) -> None:
    """SQLite: the first statement of every writer takes the database's write lock.

    SQLite emits no ``FOR UPDATE`` and pysqlite opens a transaction only at the first write, so two
    writers each read the stock before either wrote: two write-offs of the last unit both passed,
    one part was issued twice, the last new part was installed twice. A no-op UPDATE takes SQLite's
    single write lock here — the second writer waits at this line, then reads what the first
    committed. It also puts a later SAVEPOINT inside the transaction: taken outside one, SQLite
    commits it on RELEASE. PostgreSQL: nothing; the row locks of :func:`_lock` are the lock."""
    await take_write_lock(db, SparePartItem.__table__, 0)


async def _lock_printers(db: AsyncSession, printer_ids: Iterable[int | None]) -> None:
    """The printers whose parts move, ascending, before the items: an edit of a printer's hours
    and a part put on or taken off it come one after the other (:func:`follow_hours_edit`)."""
    ids = sorted({printer_id for printer_id in printer_ids if printer_id is not None})
    if ids:
        await db.execute(select(Printer.id).where(Printer.id.in_(ids)).order_by(Printer.id).with_for_update())


async def _locked(db: AsyncSession, model, ids: list[int]) -> dict[int, object]:
    """Rows of ``model`` locked in ascending id order, fresh from the database (on SQLite the
    write lock :func:`_serialise` took is the lock)."""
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
    """Set each item's counters from its rows; the items that have just fallen below their minimum.

    One notice per fall: ``low_notified`` is set with it and cleared when the item is back at or
    above the minimum, so the next fall announces again. An archived item is never announced."""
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
    crossed: list[SparePartItem] = []
    for item_id in ids:
        item = await db.get(SparePartItem, item_id)
        if item is None:
            continue
        item.stock_new = _q(new.get(item_id, 0) or 0)
        item.stock_used = int(used.get(item_id, 0) or 0)
        if not below_min(item):
            item.low_notified = False
        elif not item.low_notified and not item.is_archived:
            item.low_notified = True
            crossed.append(item)
    await db.flush()
    if not crossed:
        return []
    views = {view.item.id: view for view in await item_views(db, crossed)}
    low = []
    for item in crossed:
        view = views[item.id]
        if view.group.is_archived:
            continue
        low.append(
            LowStock(
                item_id=item.id,
                name=view.name,
                remaining=_q(item.stock_new + item.stock_used),
                min_quantity=float(item.min_quantity),
                unit=view.group.unit,
            )
        )
    return low


async def announce_low(low: list[LowStock]) -> None:
    """``spare_parts_low`` for each item that fell below its minimum — after the caller's commit,
    in a session of its own. Never raises: the stock change is already made."""
    if not low:
        return
    try:
        from backend.app.core import database
        from backend.app.services.notification_service import notification_service

        async with database.async_session() as db:
            for entry in low:
                await notification_service.on_spare_parts_low(
                    entry.name, entry.remaining, entry.min_quantity, entry.unit, db
                )
    except Exception:  # noqa: BLE001 -- the stock is already written
        logger.warning("The spare-parts minimum notice was not sent", exc_info=True)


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
    rows = await db.execute(
        select(SparePartGroup).where(SparePartGroup.id.in_(group_ids)).execution_options(populate_existing=True)
    )
    return {group.id: group for group in rows.scalars().all()}


def _item_or_404(items: dict[int, SparePartItem], item_id: int) -> SparePartItem:
    item = items.get(item_id)
    if item is None:
        raise StockRefusal(404, None, "Spare part not found")
    return item


# -- receipt --------------------------------------------------------------------------


async def resolve_pending(
    db: AsyncSession,
    price: PendingCarrierPrice,
    state: Literal["added", "discarded", "reversed"],
    *,
    performer: Performer,
) -> None:
    """A part's price that waited on a carrier without life is settled: added to the carrier's
    value (by the valuation writer, in the carrier's commission or revaluation), discarded by a
    person (it stays in the repair costs), or reversed with its act. Flushes; the caller commits."""
    price.state = state
    price.resolved_at = utcnow()
    price.resolved_by_name = performer.name
    line = await db.get(SparePartActLine, price.act_line_id)
    if line is not None and state in ("added", "discarded"):
        line.value_state = "added" if state == "added" else None
        if state == "added" and line.condition == "new" and line.instance_id is not None:
            # A new part's price reached its carrier: it has no money of its own from now on.
            instance = await db.get(SparePartInstance, line.instance_id)
            instance.price_to_carrier = True
    await db.flush()


async def discard_pending(db: AsyncSession, pending_id: int, *, performer: Performer) -> None:
    """A person lets a waiting part price go: it reaches no print and stays in the repair costs."""
    await _serialise(db)
    price = await db.scalar(
        select(PendingCarrierPrice)
        .where(PendingCarrierPrice.id == pending_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if price is None:
        raise StockRefusal(404, None, "Waiting price not found")
    if price.state != "pending":
        raise StockRefusal(409, "pending_settled", "This price is no longer waiting")
    await resolve_pending(db, price, "discarded", performer=performer)


async def pending_printer(db: AsyncSession, pending_id: int) -> tuple[bool, int | None]:
    """Whether a waiting price exists, and the printer it is about: its carrier printer, or the
    printer its accessory carrier stands on (None on the shelf) -- the route's scope question."""
    price = await db.get(PendingCarrierPrice, pending_id)
    if price is None:
        return False, None
    if price.carrier_instance_id is None:
        return True, price.printer_id
    current = await db.scalar(
        select(SparePartInstallation).where(
            SparePartInstallation.instance_id == price.carrier_instance_id, SparePartInstallation.removed_at.is_(None)
        )
    )
    return True, None if current is None else await carrier_printer(db, current)


# -- where an act's money goes (spec equipment-wear §4) ----------------------------------


async def _routing_on(db: AsyncSession) -> bool:
    """Money is routed only while «Extended maintenance» is on; what was written stays."""
    from backend.app.services.downtime_records import is_enabled

    return await is_enabled(db)


async def _item_group(db: AsyncSession, item_id: int) -> tuple[SparePartItem, SparePartGroup]:
    item = await db.get(SparePartItem, item_id)
    return item, await db.get(SparePartGroup, item.group_id)


def _separate(item: SparePartItem, group: SparePartGroup) -> bool:
    """An item depreciated on its own: «окремо», in a group that counts a life."""
    return bool(item.depreciate_separately) and group.wear_basis is not None


async def value_receiver(db: AsyncSession, installation: SparePartInstallation):
    """Who a part's price, or a retired part's remainder, goes to from ``installation``: its
    printer; an accessory with its own depreciation; an accessory without one passes it to the
    printer it stands on now (None on the shelf, or when the accessory is retired)."""
    from backend.app.services.asset_valuations import Subject

    if installation.carrier_instance_id is None:
        return None if installation.printer_id is None else Subject.printer(installation.printer_id)
    carrier = await db.get(SparePartInstance, installation.carrier_instance_id)
    if carrier is None or carrier.state == "retired":
        return None
    item, group = await _item_group(db, carrier.item_id)
    if _separate(item, group):
        return Subject.instance(carrier.id)
    printer_id = await carrier_printer(db, installation)
    return None if printer_id is None else Subject.printer(printer_id)


#: ``db.info`` key: the act lines of this transaction whose money waits for a person (spec equipment-wear §2).
_NEEDS_ACTION = "equipment_needs_action_lines"


def _note_needs_action(db: AsyncSession, line_id: int) -> None:
    db.info.setdefault(_NEEDS_ACTION, []).append(line_id)


def needs_action_noted(db: AsyncSession) -> list[int]:
    """The act lines this transaction left waiting for a person -- a price waiting on a carrier, a
    separate item installed new without a life; taken once. The caller takes them before its commit
    and hands them to ``life_reminders.announce_needs_action`` after it."""
    return list(db.info.pop(_NEEDS_ACTION, []))


async def set_life_notice(db: AsyncSession, instance_id: int, level: str | None) -> None:
    """The end-of-life level last announced for an instance (``life_reminders`` decides it)."""
    await db.execute(
        update(SparePartInstance)
        .where(SparePartInstance.id == instance_id)
        .values(life_notice=level)
        .execution_options(synchronize_session=False)
    )


def _automatic(performer: Performer) -> bool:
    """An act BamDude makes from a printer's module report, not a person's."""
    return performer is BAMDUDE


async def _route(
    db: AsyncSession, line: SparePartActLine, receiver, amount: float, performer: Performer, *, departure: bool = False
) -> None:
    """``amount`` out of the stock onto ``receiver``'s value: added while it has life left. A receiver
    without life: an automatic act leaves the price waiting on it for a person (decision 5, §2); a
    person was warned by the form and installed anyway (§4), so the price reaches no print -- an
    install's stays in the repair costs, a departure's remainder is a loss. Nothing for no receiver
    or no money."""
    from backend.app.services import asset_valuations

    if receiver is None or amount <= 0:
        return
    await db.flush()  # the line has its id before anything names it
    if await asset_valuations.has_life(db, receiver):
        line.value_amount = _money(amount)
        line.value_printer_id = receiver.printer_id
        line.value_instance_id = receiver.instance_id
        await asset_valuations.add_value(
            db, receiver, amount=line.value_amount, act_line_id=line.id, performer=performer
        )
        line.value_state = "added"
        return
    if not _automatic(performer):
        if departure:
            line.value_state, line.value_amount = "loss", _money(amount)
        return
    line.value_amount = _money(amount)
    line.value_printer_id = receiver.printer_id
    line.value_instance_id = receiver.instance_id
    db.add(
        PendingCarrierPrice(
            act_line_id=line.id,
            printer_id=receiver.printer_id,
            carrier_instance_id=receiver.instance_id,
            amount=line.value_amount,
            state="pending",
            created_at=utcnow(),
        )
    )
    line.value_state = "pending"
    await db.flush()
    _note_needs_action(db, line.id)


async def _route_first_install(
    db: AsyncSession,
    line: SparePartActLine,
    instance: SparePartInstance,
    installation: SparePartInstallation,
    price: float,
    performer: Performer,
) -> None:
    """A new instance's price leaves the stock on its first installation, once: an item
    depreciated on its own commissions the instance (when it knows a life), any other adds the
    price to its carrier."""
    from backend.app.services import asset_usage, asset_valuations
    from backend.app.services.asset_valuations import Subject

    if price <= 0 or not await _routing_on(db):
        return
    if await asset_valuations.valuations(db, Subject.instance(instance.id)):
        return  # commissioned before (a reversed install kept a charged commission): it continues
    item, group = await _item_group(db, instance.item_id)
    if _separate(item, group):
        life = await asset_usage.life_of(db, item)
        if life:
            await db.flush()
            await asset_valuations.commission(
                db,
                Subject.instance(instance.id),
                new_price=price,
                full_life=life,
                worked=None,
                paid_price=None,
                note=None,
                performer=performer,
                act_line_id=line.id,
            )
        elif _automatic(performer):
            # Without a life the price waits for one: never onto the carrier (the same money twice).
            # A person was asked for the life by the form (§4): their install routes nothing.
            await db.flush()
            _note_needs_action(db, line.id)
        return
    await _route(db, line, await value_receiver(db, installation), price, performer)
    if line.value_state == "added":
        instance.price_to_carrier = True


async def _route_departure(
    db: AsyncSession,
    line: SparePartActLine,
    instance: SparePartInstance,
    *,
    installation: SparePartInstallation | None,
    as_loss: bool,
    performer: Performer,
) -> None:
    """An instance leaves for good (retired from its carrier, or written off from the shelf, lost,
    issued): its counter goes on the line; its own valuation's remainder goes to the receiver of
    ``installation`` -- or is a loss: by the person's choice, or with no carrier to take it."""
    from backend.app.services import asset_usage, asset_valuations
    from backend.app.services.asset_valuations import Subject

    usage = (await asset_usage.usage_of(db, [instance.id])).get(instance.id)
    if installation is not None:
        line.usage_at = usage
    if not await _routing_on(db):
        return
    remainder = await asset_valuations.residual_now(db, Subject.instance(instance.id))
    if as_loss:
        line.value_state = "loss"
        line.value_amount = None if remainder is None else _money(remainder)
        return
    if remainder is None or remainder <= 0:
        return
    receiver = None if installation is None else await value_receiver(db, installation)
    if receiver is None:
        line.value_state, line.value_amount = "loss", _money(remainder)
        return
    await _route(db, line, receiver, remainder, performer, departure=True)


async def _reverse_value(
    db: AsyncSession,
    original: SparePartActLine,
    mirror: SparePartActLine,
    instance: SparePartInstance | None,
    *,
    returning: bool,
    performer: Performer,
) -> None:
    """What ``original`` did with money, undone on its reversal line ``mirror``: an addition is
    taken back from whoever received it (a returning instance's -- one the reversal brings back
    to life -- only its residual now, never more than was added), a waiting price is reversed, an
    automatic commission no print charged by goes, a loss shrinks by the returning residual."""
    from backend.app.services import asset_valuations
    from backend.app.services.asset_valuations import Subject

    returning_residual = None
    if returning and instance is not None:
        returning_residual = await asset_valuations.residual_now(db, Subject.instance(instance.id))
    if original.value_state == "added":
        amount = _number(original.value_amount)
        if returning_residual is not None:
            amount = min(amount, returning_residual)
        receiver = (
            Subject.printer(original.value_printer_id)
            if original.value_printer_id is not None
            else Subject.instance(original.value_instance_id)
            if original.value_instance_id is not None
            else None
        )
        await db.flush()
        taken = 0.0
        if receiver is not None:
            taken = await asset_valuations.remove_value(
                db, receiver, amount=amount, act_line_id=mirror.id, performer=performer
            )
        mirror.value_state = "removed"
        mirror.value_amount = -_money(taken)
        mirror.value_printer_id = original.value_printer_id
        mirror.value_instance_id = original.value_instance_id
        if instance is not None and original.condition == "new":
            instance.price_to_carrier = False
    elif original.value_state == "pending":
        price = await db.scalar(
            select(PendingCarrierPrice)
            .where(PendingCarrierPrice.act_line_id == original.id, PendingCarrierPrice.state == "pending")
            .with_for_update()
        )
        if price is not None:
            await resolve_pending(db, price, "reversed", performer=performer)
    elif original.value_state == "loss":
        if original.value_amount is not None:
            back = min(_number(original.value_amount), returning_residual or 0.0)
            mirror.value_state = "loss"
            mirror.value_amount = -_money(back)
    elif instance is not None and original.condition == "new" and original.quantity < 0:
        await asset_valuations.drop_automatic_commission(db, instance.id, original.id)


async def _refuse_gone_receiver(lines: Iterable[SparePartActLine | None], db: AsyncSession) -> None:
    """An act whose money went to an accessory that has since retired is not reversed: that
    accessory passed its remainder on or wrote it off (spec §4)."""
    for line in lines:
        if line is None or line.value_state != "added" or line.value_instance_id is None:
            continue
        receiver = await db.get(SparePartInstance, line.value_instance_id)
        if receiver is None or receiver.state == "retired":
            raise StockRefusal(
                409,
                "act_effect_changed",
                "What received this part's price has been retired since; correct it with a new act",
            )


async def _refuse_taken_serials(db: AsyncSession, serials: list[str], *, except_ids: Iterable[int] = ()) -> None:
    """A serial names one instance that is not retired: twice in ``serials``, or already on a live
    instance other than ``except_ids``, is refused (a retired one frees it -- a warranty repair may
    bring the same unit back)."""
    if not serials:
        return
    if len(set(serials)) != len(serials):
        raise StockRefusal(409, "serial_taken", "This serial is already on another part")
    taken = await db.scalar(
        select(
            exists().where(
                SparePartInstance.serial.in_(serials),
                SparePartInstance.state != "retired",
                SparePartInstance.id.notin_(list(except_ids)),
            )
        )
    )
    if taken:
        raise StockRefusal(409, "serial_taken", "This serial is already on another part")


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
        quantity = _number(line.quantity)
        price = _number(line.unit_price)
        if quantity <= 0:
            raise StockRefusal(422, None, "A quantity must be more than zero")
        if price < 0:
            raise StockRefusal(422, None, "A unit price cannot be negative")
        serials = [normalise_serial(serial) for serial in line.serials]
        if len(serials) > quantity:
            raise StockRefusal(422, "serials_count", "A receipt line names more serials than units")
        checked.append((line.item_id, _q(quantity), _money(price), [s for s in serials if s is not None]))

    await _serialise(db)
    items, _batches, _instances = await _lock(db, [item_id for item_id, _q_, _p, _s in checked])
    groups = await _groups_of(db, items.values())
    for item_id, quantity, _price, serials in checked:
        item = _item_or_404(items, item_id)
        group = groups[item.group_id]
        if item.is_archived or group.is_archived:
            raise StockRefusal(422, "item_archived", "This spare part is archived")
        if group.installable and not _whole(quantity):
            raise StockRefusal(422, "whole_units", "An installable part is counted in whole units")
        if serials and group.kind not in ACCESSORY_KINDS:
            raise StockRefusal(422, "serial_not_accessory", "Only an accessory carries a serial")
    await _refuse_taken_serials(db, [serial for *_rest, serials in checked for serial in serials])

    received_at = occurred_at or now
    act = await _act(db, "receipt", performer=performer, occurred_at=received_at, supplier=supplier, note=note)
    for item_id, quantity, price, serials in checked:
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
            names = iter(serials)
            for _ in range(int(round(quantity))):
                db.add(
                    SparePartInstance(
                        item_id=item_id, batch_id=batch.id, state="new", serial=next(names, None), created_at=now
                    )
                )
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
    await _serialise(db)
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
        quantity = _q(_number(line.quantity))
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
                line = _line(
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
                line = _line(db, act, item_id, quantity=-1, amount=None, condition="used", instance_id=instance.id)
            instance.state = "retired"
            # Off the shelf, lost or issued: no carrier takes its remainder -- a loss.
            await _route_departure(db, line, instance, installation=None, as_loss=False, performer=performer)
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
    await _serialise(db)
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
        if line.expected is not None and _q(_number(line.expected)) != actual:
            stale.append({"kind": "spare_part", "id": item.id, "expected": _q(line.expected), "current": actual})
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
            surplus = _q(_number(line.surplus or 0))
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
            counted = _q(_number(line.counted))
            if counted < 0:
                raise StockRefusal(422, None, "A counted quantity cannot be negative")
            now_there = _q(sum(b.quantity_remaining for b in _fifo_order(batches.values(), item.id)))
            shortage = _q(max(0.0, now_there - counted))
            surplus = _q(max(0.0, counted - now_there))
        price = None
        if surplus > 0:
            if line.unit_price is not None:
                price = _money(_number(line.unit_price))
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
                line = _line(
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
                line = _line(db, act, item.id, quantity=-1, amount=None, condition="used", instance_id=instance.id)
            instance.state = "retired"
            await _route_departure(db, line, instance, installation=None, as_loss=False, performer=performer)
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


@dataclass
class _ReversalPlan:
    """What a reversal of an act would undo, read from the rows as they are now."""

    lines: list[SparePartActLine]
    #: The batches the act brought in (a receipt, an inventory's surplus): they go whole.
    brought: set[int]
    batch_ids: set[int]
    instance_ids: set[int]
    item_ids: set[int]
    printer_ids: set[int]
    #: An install: the part's installation the act made.
    installation: SparePartInstallation | None = None
    #: The installation that install took the place of, its removal line, and where the replaced
    #: part went if onto another printer — a reversal puts it back.
    replaced: SparePartInstallation | None = None
    replaced_line: SparePartActLine | None = None
    moved_to: SparePartInstallation | None = None


async def _refuse_revived_serials(db: AsyncSession, instance_ids: Iterable[int | None]) -> None:
    """A reversal that brings a retired instance back is refused while its serial is on another
    live instance (a new receipt took it since)."""
    ids = [instance_id for instance_id in instance_ids if instance_id is not None]
    if not ids:
        return
    revived = (
        await db.execute(
            select(SparePartInstance.id, SparePartInstance.serial).where(
                SparePartInstance.id.in_(ids),
                SparePartInstance.state == "retired",
                SparePartInstance.serial.is_not(None),
            )
        )
    ).all()
    for instance_id, serial in revived:
        await _refuse_taken_serials(db, [serial], except_ids=[instance_id])


async def _with_receivers(db: AsyncSession, plan: _ReversalPlan, lines: Iterable[SparePartActLine]) -> None:
    """Whoever received an act line's money is locked with the reversal's rows, in the stock's
    order: a receiving printer with the printers, an accessory with the items and instances."""
    for line in lines:
        if line.value_state != "added":
            continue
        if line.value_printer_id is not None:
            plan.printer_ids.add(line.value_printer_id)
        if line.value_instance_id is not None:
            receiver = await db.get(SparePartInstance, line.value_instance_id)
            plan.instance_ids.add(receiver.id)
            plan.item_ids.add(receiver.item_id)
            current = await db.scalar(
                select(SparePartInstallation).where(
                    SparePartInstallation.instance_id == receiver.id, SparePartInstallation.removed_at.is_(None)
                )
            )
            printer_id = None if current is None else await carrier_printer(db, current)
            if printer_id is not None:
                plan.printer_ids.add(printer_id)


async def _reversal_plan(db: AsyncSession, act: SparePartAct) -> _ReversalPlan:
    """The act's reversal, or the refusal it meets: the one rule :func:`reverse` writes by and
    :func:`act_detail` shows (``reversible``)."""
    if act.kind in _NOT_REVERSIBLE or act.kind not in _REVERSIBLE_HERE:
        raise StockRefusal(409, "act_not_reversible", "This act cannot be reversed; correct it with a new act")
    if await db.scalar(select(exists().where(SparePartAct.reverses_act_id == act.id))):
        raise StockRefusal(409, "act_already_reversed", "This act has been reversed already")
    lines = await _act_lines(db, act.id)
    if not lines:
        # An inventory that found the stock as it was: it moved nothing to undo.
        raise StockRefusal(409, "act_not_reversible", "This act cannot be reversed; correct it with a new act")
    batch_ids = {line.batch_id for line in lines if line.batch_id is not None}
    instance_ids = {line.instance_id for line in lines if line.instance_id is not None}
    item_ids = {line.item_id for line in lines}
    brought = set((await db.execute(select(SparePartBatch.id).where(SparePartBatch.act_id == act.id))).scalars())
    fresh = {"populate_existing": True}
    brought_batches = (
        list(
            (
                await db.execute(
                    select(SparePartBatch).where(SparePartBatch.id.in_(brought)).execution_options(**fresh)
                )
            ).scalars()
        )
        if brought
        else []
    )
    brought_instances = (
        list(
            (
                await db.execute(
                    select(SparePartInstance).where(SparePartInstance.batch_id.in_(brought)).execution_options(**fresh)
                )
            ).scalars()
        )
        if brought
        else []
    )
    instance_ids |= {instance.id for instance in brought_instances}
    for batch in brought_batches:
        used = _q(batch.quantity_received - batch.quantity_remaining)
        moved = [i for i in brought_instances if i.batch_id == batch.id and i.state != "new"]
        if used > 0 or moved:
            raise StockRefusal(
                409,
                "act_effect_changed",
                "Part of what this act brought in has been used since; correct it with a new act",
                used=used or float(len(moved)),
            )
    await _refuse_revived_serials(db, [line.instance_id for line in lines if line.batch_id not in brought])
    await _refuse_gone_receiver(lines, db)
    plan = _ReversalPlan(
        lines=lines,
        brought=brought,
        batch_ids=batch_ids,
        instance_ids=instance_ids,
        item_ids=item_ids,
        printer_ids={act.printer_id} if act.printer_id is not None else set(),
    )
    await _with_receivers(db, plan, lines)
    if act.kind != "install":
        return plan

    # Undone only while the part is still where this act put it, and it came from the stock.
    installation = await db.scalar(
        select(SparePartInstallation).where(SparePartInstallation.install_act_id == act.id).execution_options(**fresh)
    )
    if installation is None or installation.removed_at is not None or any(line.condition is None for line in lines):
        raise StockRefusal(
            409,
            "act_effect_changed",
            "This part has been moved since, or came from no stock; correct it with a new act",
        )
    plan.installation = installation
    if installation.replaced_installation_id is None:
        return plan

    # The part it replaced goes back where it stood — while nothing was done with it since.
    replaced = await db.get(SparePartInstallation, installation.replaced_installation_id, populate_existing=True)
    replaced_line = (
        await db.scalar(
            select(SparePartActLine).where(
                SparePartActLine.act_id == replaced.removal_act_id,
                SparePartActLine.instance_id == replaced.instance_id,
            )
        )
        if replaced is not None and replaced.removal_act_id is not None
        else None
    )
    later = replaced_line is not None and await db.scalar(
        select(
            exists().where(
                SparePartActLine.instance_id == replaced.instance_id,
                SparePartActLine.act_id > replaced.removal_act_id,
            )
        )
    )
    moved_to = (
        await db.scalar(
            select(SparePartInstallation)
            .where(
                SparePartInstallation.install_act_id == replaced.removal_act_id,
                SparePartInstallation.instance_id == replaced.instance_id,
            )
            .execution_options(**fresh)
        )
        if replaced_line is not None
        else None
    )
    if replaced_line is None or later or (moved_to is not None and moved_to.removed_at is not None):
        raise StockRefusal(
            409,
            "act_effect_changed",
            "The part this installation replaced has been moved since; correct it with a new act",
        )
    if moved_to is not None and moved_to.printer_id is not None:
        plan.printer_ids.add(moved_to.printer_id)
    await _refuse_revived_serials(db, [replaced.instance_id])
    await _refuse_gone_receiver([replaced_line], db)
    await _with_receivers(db, plan, [replaced_line])
    plan.replaced = replaced
    plan.replaced_line = replaced_line
    plan.moved_to = moved_to
    plan.instance_ids.add(replaced.instance_id)
    plan.item_ids.add(replaced_line.item_id)
    return plan


async def reversible(db: AsyncSession, act: SparePartAct, scope: printer_scope.Scope = None) -> bool:
    """Can ``act`` be reversed now, by a caller of ``scope``? The rule of :func:`reverse`, without
    writing."""
    try:
        _within(scope, await _reversal_plan(db, act))
    except StockRefusal:
        return False
    return True


def _within(scope: printer_scope.Scope, plan: _ReversalPlan) -> None:
    """A reversal reaches every printer its plan names — the part it replaced may have gone onto
    another one: each must be the caller's, or the act reads as not found."""
    if scope is not None and not plan.printer_ids <= scope:
        raise StockRefusal(404, None, "Act not found")


async def reverse(
    db: AsyncSession,
    act_id: int,
    *,
    performer: Performer,
    note: str | None,
    scope: printer_scope.Scope = None,
) -> ActResult:
    """A reversal act mirroring ``act_id``'s lines, while its effect is still there to undo. An
    install that replaced a part puts that part back where it stood, as if never removed. Every
    printer the reversal reaches is inside ``scope`` (None: everyone's)."""
    await _serialise(db)
    act = await db.get(SparePartAct, act_id)
    if act is None:
        raise StockRefusal(404, None, "Act not found")
    plan = await _reversal_plan(db, act)
    _within(scope, plan)
    await _lock_printers(db, plan.printer_ids)
    items, batches, instances = await _lock(db, plan.item_ids, plan.batch_ids, plan.instance_ids)
    plan = await _reversal_plan(db, act)  # decided again under the locks
    _within(scope, plan)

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

    now = utcnow()
    for undone in (plan.installation, plan.moved_to):
        if undone is not None:
            # Closed, not deleted: the history keeps the undone installation, with no hours.
            undone.removed_at = now
            undone.hours_at_removal = undone.hours_at_install
            undone.removal_code = "reversed"
            undone.removal_act_id = reversal.id
    if plan.replaced is not None:
        await db.flush()  # the undone installations are closed before the replaced one is current again
        replaced = plan.replaced
        replaced.removed_at = None
        replaced.hours_at_removal = None
        replaced.removal_code = None
        replaced.removal_reason = None
        replaced.removal_act_id = None
        instances[replaced.instance_id].state = "installed"
        mirror = _line(
            db,
            reversal,
            plan.replaced_line.item_id,
            quantity=-plan.replaced_line.quantity,
            amount=None,
            condition=plan.replaced_line.condition,
            instance_id=replaced.instance_id,
        )
        await _reverse_value(
            db,
            plan.replaced_line,
            mirror,
            instances[replaced.instance_id],
            returning=True,
            performer=performer,
        )
    for batch_id in plan.brought:
        batches[batch_id].quantity_remaining = 0
    for instance in instances.values():
        if instance.batch_id in plan.brought:
            instance.state = "retired"
    for line in plan.lines:
        batch = batches.get(line.batch_id) if line.batch_id is not None else None
        instance = instances.get(line.instance_id) if line.instance_id is not None else None
        returning = False
        if line.batch_id not in plan.brought:
            if instance is not None:
                returning = instance.state == "retired"
                instance.state = line.condition or "new"
                if line.condition == "new" and batch is not None:
                    batch.quantity_remaining = _q(batch.quantity_remaining + 1)
            elif batch is not None:
                batch.quantity_remaining = _q(batch.quantity_remaining - line.quantity)
        mirror = _line(
            db,
            reversal,
            line.item_id,
            quantity=-line.quantity,
            amount=None if line.amount is None else -line.amount,
            condition=line.condition,
            batch_id=line.batch_id,
            instance_id=line.instance_id,
        )
        await _reverse_value(db, line, mirror, instance, returning=returning, performer=performer)
    low = await _recount(db, items)
    return ActResult([reversal], low)


# -- installations --------------------------------------------------------------------


@dataclass(frozen=True)
class Destination:
    """Where a removed part goes — chosen by the person, never assumed: back to stock as used (a
    shelf place), onto another printer (a place there), or retired (a reason)."""

    kind: Literal["stock", "printer", "retired"]
    printer_id: int | None = None
    place: str | None = None
    reason: str | None = None
    shelf_location: str | None = None
    #: A retired part's remainder written off as a loss: it reaches no print (decision 5).
    as_loss: bool = False


async def _hours(db: AsyncSession, printer_id: int | None) -> float | None:
    if printer_id is None:
        return None
    from backend.app.api.routes.maintenance import get_printer_total_hours

    return await get_printer_total_hours(db, printer_id)


def _place(value: str | None) -> str | None:
    tidy = _text(value)
    return tidy[:120] if tidy else None


async def _current_of(db: AsyncSession, installation_id: int) -> SparePartInstallation:
    installation = await db.get(SparePartInstallation, installation_id, populate_existing=True)
    if installation is None:
        raise StockRefusal(404, None, "Installation not found")
    if installation.removed_at is not None:
        raise StockRefusal(409, "installation_changed", "This part has been removed already")
    return installation


async def _check_destination(db: AsyncSession, destination: Destination, installation: SparePartInstallation) -> None:
    if destination.kind not in ("stock", "printer", "retired"):
        raise StockRefusal(422, None, "Choose where the removed part goes")
    if destination.kind == "retired" and not _text(destination.reason):
        raise StockRefusal(422, "reason_required", "Say why the part is retired")
    if destination.kind == "printer":
        if destination.printer_id is None or destination.printer_id == installation.printer_id:
            raise StockRefusal(422, None, "Choose another printer for the part")
        if await db.get(Printer, destination.printer_id) is None:
            raise StockRefusal(404, None, "Printer not found")


async def _remove_locked(
    db: AsyncSession,
    installation: SparePartInstallation,
    instance: SparePartInstance,
    destination: Destination,
    *,
    performer: Performer,
    downtime_record_id: int | None,
    removal_code: str | None,
    at: datetime | None = None,
) -> SparePartAct:
    """The removal itself, its rows already locked and checked: one act by the destination."""
    now = at or utcnow()
    installation.removed_at = now
    installation.hours_at_removal = await _hours(db, installation.printer_id)
    installation.removal_code = removal_code
    installation.removal_reason = _text(destination.reason)
    if destination.kind == "stock":
        act = await _act(
            db,
            "return",
            performer=performer,
            printer_id=installation.printer_id,
            printer_name=installation.printer_name,
            downtime_record_id=downtime_record_id,
            note=destination.reason,
        )
        instance.state = "used"
        instance.shelf_location = _text(destination.shelf_location)
        _line(db, act, instance.item_id, quantity=1, amount=None, condition="used", instance_id=instance.id)
    elif destination.kind == "retired":
        act = await _act(
            db,
            "retire",
            performer=performer,
            printer_id=installation.printer_id,
            printer_name=installation.printer_name,
            downtime_record_id=downtime_record_id,
            note=destination.reason,
        )
        instance.state = "retired"
        line = _line(db, act, instance.item_id, quantity=0, amount=None, condition=None, instance_id=instance.id)
        await _route_departure(
            db, line, instance, installation=installation, as_loss=destination.as_loss, performer=performer
        )
    else:
        act = await _act(db, "install", performer=performer, printer_id=destination.printer_id, note=destination.reason)
        _line(db, act, instance.item_id, quantity=0, amount=None, condition=None, instance_id=instance.id)
        await db.flush()
        installation.removal_act_id = act.id
        await db.flush()  # the old installation is closed before the new one is current
        db.add(
            SparePartInstallation(
                instance_id=instance.id,
                printer_id=destination.printer_id,
                printer_name=act.printer_name,
                place=_place(destination.place),
                installed_at=now,
                hours_at_install=await _hours(db, destination.printer_id),
                install_act_id=act.id,
            )
        )
    installation.removal_act_id = act.id
    await db.flush()
    return act


async def remove(
    db: AsyncSession,
    installation_id: int,
    destination: Destination,
    *,
    performer: Performer,
    downtime_record_id: int | None = None,
    removal_code: str | None = None,
) -> ActResult:
    """Take a part off its printer and send it where the person chose."""
    await _serialise(db)
    installation = await _current_of(db, installation_id)
    if removal_code is None and not _text(destination.reason):
        raise StockRefusal(422, "reason_required", "Say why the part is removed")
    await _check_destination(db, destination, installation)
    await _record_printer(db, downtime_record_id, installation.printer_id)
    instance = await db.get(SparePartInstance, installation.instance_id)
    # A part in an accessory: the accessory (a receiver of its remainder) and its printer are
    # locked in the stock's order with the rest.
    carrier = (
        await db.get(SparePartInstance, installation.carrier_instance_id)
        if installation.carrier_instance_id is not None
        else None
    )
    await _lock_printers(
        db,
        [
            installation.printer_id,
            await carrier_printer(db, installation) if carrier is not None else None,
            destination.printer_id if destination.kind == "printer" else None,
        ],
    )
    items, _batches, instances = await _lock(
        db,
        [instance.item_id] + ([carrier.item_id] if carrier is not None else []),
        (),
        [instance.id] + ([carrier.id] if carrier is not None else []),
    )
    installation = await _current_of(db, installation_id)  # read again under the locks
    act = await _remove_locked(
        db,
        installation,
        instances[instance.id],
        destination,
        performer=performer,
        downtime_record_id=downtime_record_id,
        removal_code=removal_code,
    )
    low = await _recount(db, items)
    return ActResult([act], low)


async def _oldest_new_instance(db: AsyncSession, item_id: int) -> SparePartInstance | None:
    """The oldest new part without a serial: FIFO is for those alone. A serialled one is installed
    by name, or a person who fitted the newer AMS would get the older one on the printer."""
    return (
        await db.execute(
            select(SparePartInstance)
            .join(SparePartBatch, SparePartBatch.id == SparePartInstance.batch_id)
            .where(
                SparePartInstance.item_id == item_id,
                SparePartInstance.state == "new",
                SparePartInstance.serial.is_(None),
            )
            .order_by(SparePartBatch.received_at, SparePartBatch.id, SparePartInstance.id)
            .limit(1)
        )
    ).scalar_one_or_none()


async def _has_new_serialled(db: AsyncSession, item_id: int) -> bool:
    return (
        await db.scalar(
            select(SparePartInstance.id)
            .where(
                SparePartInstance.item_id == item_id,
                SparePartInstance.state == "new",
                SparePartInstance.serial.is_not(None),
            )
            .limit(1)
        )
        is not None
    )


_NOZZLE = re.compile(r"(extruder|rack):\d{1,3}")


def _nozzle(value: str | None) -> str | None:
    """A nozzle named as ``extruder:<n>`` (a side) or ``rack:<n>`` (a rack position)."""
    tidy = _text(value)
    if tidy is None:
        return None
    if not _NOZZLE.fullmatch(tidy):
        raise StockRefusal(422, "nozzle_invalid", "Name the nozzle as a side or a rack position")
    return tidy


async def carrier_printer(db: AsyncSession, installation: SparePartInstallation) -> int | None:
    """The printer an installation stands on now: its own, or for a part in an accessory, the
    printer that accessory stands on (None while the accessory is on the shelf)."""
    if installation.carrier_instance_id is None:
        return installation.printer_id
    carrier = await db.scalar(
        select(SparePartInstallation).where(
            SparePartInstallation.instance_id == installation.carrier_instance_id,
            SparePartInstallation.removed_at.is_(None),
        )
    )
    return None if carrier is None else await carrier_printer(db, carrier)


async def _carrier(
    db: AsyncSession, carrier_instance_id: int, scope: printer_scope.Scope
) -> tuple[SparePartInstance, int | None]:
    """The accessory a part goes into, and the printer it stands on now."""
    carrier = await db.get(SparePartInstance, carrier_instance_id)
    if carrier is None:
        raise StockRefusal(404, None, "Spare part not found")
    group = await db.scalar(
        select(SparePartGroup)
        .join(SparePartItem, SparePartItem.group_id == SparePartGroup.id)
        .where(SparePartItem.id == carrier.item_id)
    )
    if group.kind not in ACCESSORY_KINDS:
        raise StockRefusal(422, "carrier_not_accessory", "A part goes into an accessory, not into another part")
    current = await db.scalar(
        select(SparePartInstallation).where(
            SparePartInstallation.instance_id == carrier.id, SparePartInstallation.removed_at.is_(None)
        )
    )
    printer_id = None if current is None else await carrier_printer(db, current)
    if not printer_scope.allows(scope, printer_id):
        raise StockRefusal(404, None, "Spare part not found")
    return carrier, printer_id


@dataclass(frozen=True)
class MoneyPreview:
    """What an installation will do with the price it takes out of the stock: add it to a carrier
    with life left (``carrier``), let the part depreciate on its own (``own``), reach no print --
    a carrier with no life, or a separate item with none (``no_life``: the form warns, a person's
    install routes nothing) -- or nothing (``none``: no new part, no price, no receiver, routing
    off). ``receiver`` names the carrier."""

    route: Literal["carrier", "own", "no_life", "none"]
    receiver: object | None
    amount: float | None


async def preview_money(
    db: AsyncSession,
    *,
    item_id: int,
    printer_id: int | None,
    carrier_instance_id: int | None = None,
    instance_id: int | None = None,
) -> MoneyPreview:
    """The money of an installation not made yet, by the functions the install uses: the part it
    would take (``instance_id``, else the oldest new one), its batch's price, :func:`value_receiver`
    and the receiver's life. Reads only."""
    from backend.app.services import asset_usage, asset_valuations
    from backend.app.services.asset_valuations import Subject

    item = await db.get(SparePartItem, item_id)
    if item is None:
        raise StockRefusal(404, None, "Spare part not found")
    group = await db.get(SparePartGroup, item.group_id)
    chosen = (
        await _oldest_new_instance(db, item_id) if instance_id is None else await db.get(SparePartInstance, instance_id)
    )
    if chosen is None or chosen.item_id != item_id or chosen.state != "new" or chosen.batch_id is None:
        return MoneyPreview("none", None, None)
    price = float((await db.get(SparePartBatch, chosen.batch_id)).unit_price or 0)
    if price <= 0 or not await _routing_on(db):
        return MoneyPreview("none", None, None)
    if await asset_valuations.valuations(db, Subject.instance(chosen.id)):
        return MoneyPreview("own", None, price)  # a reversed install kept its commission: it continues
    if _separate(item, group):
        return MoneyPreview("own" if await asset_usage.life_of(db, item) else "no_life", None, price)
    receiver = await value_receiver(
        db, SparePartInstallation(printer_id=printer_id, carrier_instance_id=carrier_instance_id)
    )
    if receiver is None:
        return MoneyPreview("none", None, None)
    if await asset_valuations.has_life(db, receiver):
        return MoneyPreview("carrier", receiver, price)
    return MoneyPreview("no_life", receiver, price)


async def install(
    db: AsyncSession,
    *,
    printer_id: int | None,
    item_id: int,
    instance_id: int | None,
    place: str | None,
    downtime_record_id: int | None,
    performer: Performer,
    replace: tuple[int, Destination] | None = None,
    carrier_instance_id: int | None = None,
    ams_unit: int | None = None,
    nozzle: str | None = None,
    scope: printer_scope.Scope = None,
) -> ActResult:
    """An installable part onto a printer, or a part into an accessory (``carrier_instance_id``,
    whose printer it then follows): a new one oldest batch first (its price leaves the stock now,
    once), a new accessory with a serial by name, with its own batch's price, or a used one by
    name (no cost). ``replace`` removes a part of the same group at the same carrier in the same
    transaction and sends it to its destination; the new installation names the one it replaced,
    so a reversal of the install puts that part back. An AMS may name its ``ams_unit`` on the
    printer, a part on a printer its ``nozzle``. ``scope``: the caller's printers, asked of the
    accessory's printer (None: everyone's)."""
    if (printer_id is None) == (carrier_instance_id is None):
        raise StockRefusal(422, "install_target", "Install the part on a printer or into an accessory")
    await _serialise(db)
    carrier_printer_id = None
    if carrier_instance_id is not None:
        carrier_row, carrier_printer_id = await _carrier(db, carrier_instance_id, scope)
        if nozzle is not None:
            raise StockRefusal(422, "nozzle_invalid", "A nozzle is named only for a part on a printer")
    else:
        if await db.get(Printer, printer_id) is None:
            raise StockRefusal(404, None, "Printer not found")
    nozzle = _nozzle(nozzle)
    act_printer_id = printer_id if printer_id is not None else carrier_printer_id
    await _record_printer(db, downtime_record_id, act_printer_id)
    item = await db.get(SparePartItem, item_id)
    if item is None:
        raise StockRefusal(404, None, "Spare part not found")
    group = await db.get(SparePartGroup, item.group_id)
    if not group.installable:
        raise StockRefusal(422, "not_installable", "This part is not installed on a printer; write it off")
    if carrier_instance_id is not None and group.kind != "part":
        raise StockRefusal(422, "carrier_takes_parts", "Only a part goes into an accessory")
    if ams_unit is not None and group.kind != "ams":
        raise StockRefusal(422, "ams_unit_not_ams", "Only an AMS has a unit number")

    replaced: SparePartInstallation | None = None
    replaced_instance: SparePartInstance | None = None
    if replace is not None:
        replaced = await _current_of(db, replace[0])
        replaced_instance = await db.get(SparePartInstance, replaced.instance_id)
        replaced_item = await db.get(SparePartItem, replaced_instance.item_id)
        same_place = (replaced.printer_id, replaced.carrier_instance_id) == (printer_id, carrier_instance_id)
        if not same_place or replaced_item.group_id != item.group_id:
            raise StockRefusal(422, "replace_mismatch", "Only a part of the same kind on this printer can be replaced")
        await _check_destination(db, replace[1], replaced)

    # The printers, then items; the item lock holds every other writer of it, so the oldest new
    # part read under it stays the oldest. Then the batch, then the instances (the carrier among them).
    moved_to = replace[1].printer_id if replace is not None and replace[1].kind == "printer" else None
    await _lock_printers(db, [act_printer_id, moved_to])
    item_ids = [item_id] + ([replaced_instance.item_id] if replaced_instance is not None else [])
    if carrier_instance_id is not None:
        item_ids.append(carrier_row.item_id)
    items = await _locked(db, SparePartItem, sorted(set(item_ids)))
    if instance_id is None:
        chosen = await _oldest_new_instance(db, item_id)
        if chosen is None and await _has_new_serialled(db, item_id):
            raise StockRefusal(409, "new_by_serial", "Choose the new part by its serial number", item_id=item_id)
        if chosen is None:
            raise StockRefusal(
                409,
                "not_enough_stock",
                "There is no new part of this kind in stock",
                item_id=item_id,
                available=0,
                unit=group.unit,
            )
        instance_id = chosen.id
    else:
        chosen = await db.get(SparePartInstance, instance_id)
        if chosen is None or chosen.item_id != item_id:
            raise StockRefusal(422, None, "This part is not of the chosen item")
        if chosen.state == "new" and chosen.serial is None:
            # The FIFO exception (spec equipment-wear §8): a unit with a serial is the one named.
            raise StockRefusal(422, "new_by_fifo", "A new part is taken oldest first; do not name it")
    batches = await _locked(db, SparePartBatch, [chosen.batch_id] if chosen.batch_id is not None else [])
    instance_ids = [instance_id] + ([replaced_instance.id] if replaced_instance is not None else [])
    if carrier_instance_id is not None:
        instance_ids.append(carrier_instance_id)
    instances = await _locked(db, SparePartInstance, sorted(set(instance_ids)))
    chosen = instances[instance_id]
    if chosen.state == "installed":
        raise StockRefusal(409, "instance_installed", "This part is on a printer; remove it first")
    if chosen.state not in ("new", "used"):
        raise StockRefusal(409, "instance_gone", "This part is no longer in stock")
    if carrier_instance_id is not None:
        if carrier_instance_id == instance_id:
            raise StockRefusal(422, "carrier_takes_parts", "Only a part goes into an accessory")
        if instances[carrier_instance_id].state == "retired":
            raise StockRefusal(409, "instance_gone", "This part is no longer in stock")

    acts = []
    if replaced is not None:
        replaced = await _current_of(db, replaced.id)
        acts.append(
            await _remove_locked(
                db,
                replaced,
                instances[replaced_instance.id],
                replace[1],
                performer=performer,
                downtime_record_id=downtime_record_id,
                removal_code="replaced",
            )
        )
    act = await _act(
        db, "install", performer=performer, printer_id=act_printer_id, downtime_record_id=downtime_record_id
    )
    first_price = None
    if chosen.state == "new":
        batch = batches[chosen.batch_id]
        batch.quantity_remaining = _q(batch.quantity_remaining - 1)
        line = _line(
            db,
            act,
            item_id,
            quantity=-1,
            amount=-batch.unit_price,
            condition="new",
            batch_id=batch.id,
            instance_id=chosen.id,
        )
        first_price = batch.unit_price
    else:
        line = _line(db, act, item_id, quantity=-1, amount=None, condition="used", instance_id=chosen.id)
    # The shelf place stays: a used part that comes back (a removal, a reversal) is found there.
    chosen.state = "installed"
    installation = SparePartInstallation(
        instance_id=chosen.id,
        printer_id=printer_id,
        printer_name=act.printer_name if printer_id is not None else "",
        place=_place(place),
        installed_at=act.occurred_at,
        # A part in an accessory has no printer hours of its own: its counter is its rows.
        hours_at_install=await _hours(db, printer_id),
        install_act_id=act.id,
        downtime_record_id=downtime_record_id,
        replaced_installation_id=replaced.id if replaced is not None else None,
        carrier_instance_id=carrier_instance_id,
        ams_unit=ams_unit,
        nozzle=nozzle,
    )
    db.add(installation)
    await db.flush()
    if first_price is not None:
        await _route_first_install(db, line, chosen, installation, first_price, performer)
    acts.append(act)
    low = await _recount(db, items)
    return ActResult(acts, low)


async def install_before_tracking(
    db: AsyncSession,
    *,
    printer_id: int,
    item_id: int,
    installed_at: datetime | None,
    hours_at_install: float | None,
    prior_hours: float = 0,
    place: str | None,
    label: str | None,
    performer: Performer,
    serial: str | None = None,
) -> ActResult:
    """A part that was on the printer before BamDude tracked it: no batch, no price. No moment
    (``installed_at`` None) is today — the server's now, so a client clock ahead is no refusal.
    An accessory may name its ``serial``."""
    serial = normalise_serial(serial)
    await _serialise(db)
    printer = await db.get(Printer, printer_id)
    if printer is None:
        raise StockRefusal(404, None, "Printer not found")
    await _lock_printers(db, [printer_id])
    items = await _locked(db, SparePartItem, [item_id])
    item = _item_or_404(items, item_id)
    group = await db.get(SparePartGroup, item.group_id)
    if not group.installable:
        raise StockRefusal(422, "not_installable", "This part is not installed on a printer; write it off")
    if serial is not None:
        if group.kind not in ACCESSORY_KINDS:
            raise StockRefusal(422, "serial_not_accessory", "Only an accessory carries a serial")
        await _refuse_taken_serials(db, [serial])
    now = utcnow()
    installed_at = _naive(installed_at) or now
    if installed_at > now:
        raise StockRefusal(422, "date_in_future", "The installation date cannot be in the future")
    prior = _number(prior_hours or 0)
    if prior < 0:
        raise StockRefusal(422, None, "Hours cannot be negative")
    hours = await _hours(db, printer_id) if hours_at_install is None else _number(hours_at_install)
    if hours is not None and hours < 0:
        raise StockRefusal(422, None, "Hours cannot be negative")
    act = await _act(db, "before_tracking", performer=performer, printer_id=printer_id, occurred_at=installed_at)
    instance = SparePartInstance(
        item_id=item_id,
        batch_id=None,
        state="installed",
        label=_label(label),
        serial=serial,
        prior_hours=prior,
        created_at=now,
    )
    db.add(instance)
    await db.flush()
    if group.wear_basis == "hours" and prior > 0:
        # Its hours before tracking are its counter's start; the prints from now on add to it (m318).
        instance.usage_seed, instance.usage_basis = prior, "hours"
    _line(db, act, item_id, quantity=0, amount=None, condition=None, instance_id=instance.id)
    db.add(
        SparePartInstallation(
            instance_id=instance.id,
            printer_id=printer_id,
            printer_name=act.printer_name,
            place=_place(place),
            installed_at=installed_at,
            hours_at_install=hours,
            install_act_id=act.id,
        )
    )
    await db.flush()
    low = await _recount(db, items)
    return ActResult([act], low)


def _label(label: str | None) -> str | None:
    tidy = _text(label)
    if tidy and len(tidy) > 64:
        raise StockRefusal(422, None, "A label is at most 64 characters")
    return tidy


async def set_label(db: AsyncSession, instance: SparePartInstance, label: str | None) -> None:
    """The farm's own mark on a part (a sticker, a serial) — not a stock change, so no act."""
    instance.label = _label(label)
    await db.flush()


async def set_serial(db: AsyncSession, instance_id: int, serial: str | None) -> SparePartInstance:
    """A unit's serial set or corrected by a person (a unit received without one, a typo) -- not a
    stock change, so no act. Normalised as a report reads it, only on an accessory, never one a live
    unit already has; a changed serial is no longer one a report named, here or anywhere."""
    serial = normalise_serial(serial)
    await _serialise(db)
    _items, _batches, instances = await _lock(db, [], [], [instance_id])
    instance = instances.get(instance_id)
    if instance is None:
        raise StockRefusal(404, None, "Spare part not found")
    if serial == instance.serial:
        return instance
    if serial is not None:
        _item, group = await _item_group(db, instance.item_id)
        if group.kind not in ACCESSORY_KINDS:
            raise StockRefusal(422, "serial_not_accessory", "Only an accessory carries a serial")
        await _refuse_taken_serials(db, [serial], except_ids=[instance_id])
    instance.serial = serial
    instance.serial_reported = False
    await db.execute(
        update(SparePartInstallation)
        .where(SparePartInstallation.instance_id == instance_id, SparePartInstallation.removed_at.is_(None))
        .values(reported_here=False)
        .execution_options(synchronize_session=False)
    )
    await db.flush()
    return instance


async def forget_printer(db: AsyncSession, printer_id: int, *, at: datetime, performer: Performer) -> None:
    """A printer about to be deleted: its parts come back to stock as used with their hours, by
    one return act; every act and installation keeps the printer's name and loses its id."""

    async def on_the_printer() -> list[SparePartInstallation]:
        rows = await db.execute(
            select(SparePartInstallation)
            .where(SparePartInstallation.printer_id == printer_id, SparePartInstallation.removed_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return list(rows.scalars())

    await _serialise(db)
    await _lock_printers(db, [printer_id])
    current = await on_the_printer()
    if current:
        instance_rows = list(
            (
                await db.execute(
                    select(SparePartInstance).where(SparePartInstance.id.in_([i.instance_id for i in current]))
                )
            ).scalars()
        )
        items, _batches, instances = await _lock(
            db, [i.item_id for i in instance_rows], (), [i.id for i in instance_rows]
        )
        # Read again under the locks: a part moved off the printer meanwhile is not ours to return.
        current = [installation for installation in await on_the_printer() if installation.instance_id in instances]
    if current:
        hours = await _hours(db, printer_id)
        when = _naive(at) or utcnow()
        act = await _act(
            db,
            "return",
            performer=performer,
            printer_id=printer_id,
            occurred_at=when,
            note=None,
        )
        for installation in sorted(current, key=lambda row: row.id):
            instance = instances[installation.instance_id]
            installation.removed_at = when
            installation.hours_at_removal = hours
            installation.removal_code = "printer_deleted"
            installation.removal_act_id = act.id
            instance.state = "used"
            _line(db, act, instance.item_id, quantity=1, amount=None, condition="used", instance_id=instance.id)
        await _recount(db, items)
    # A price waiting on the printer reaches no print now: discarded, it stays in the repair costs.
    for price in (
        await db.execute(
            select(PendingCarrierPrice)
            .where(PendingCarrierPrice.printer_id == printer_id, PendingCarrierPrice.state == "pending")
            .order_by(PendingCarrierPrice.id)
            .with_for_update()
        )
    ).scalars():
        await resolve_pending(db, price, "discarded", performer=performer)
    await db.execute(update(SparePartAct).where(SparePartAct.printer_id == printer_id).values(printer_id=None))
    await db.execute(
        update(SparePartInstallation).where(SparePartInstallation.printer_id == printer_id).values(printer_id=None)
    )
    # Where a line's money went, and a part's price waiting on the printer (m318), keep their story.
    await db.execute(
        update(SparePartActLine).where(SparePartActLine.value_printer_id == printer_id).values(value_printer_id=None)
    )
    await db.execute(
        update(PendingCarrierPrice).where(PendingCarrierPrice.printer_id == printer_id).values(printer_id=None)
    )
    await db.flush()


async def forget_record(db: AsyncSession, record_id: int) -> None:
    """A downtime record about to be deleted: its acts and installations stay, the link goes."""
    await db.execute(
        update(SparePartAct).where(SparePartAct.downtime_record_id == record_id).values(downtime_record_id=None)
    )
    await db.execute(
        update(SparePartInstallation)
        .where(SparePartInstallation.downtime_record_id == record_id)
        .values(downtime_record_id=None)
    )
    await db.flush()


async def follow_hours_edit(db: AsyncSession, printer_id: int, offset: float) -> None:
    """A person is setting ``printer_id``'s hours offset to ``offset``: the parts on it keep the
    hours they ran. Their hours at install move by the same amount as the printer's total, so a
    part's hours here stay what they were; a part already removed keeps its own ends. Called by
    :mod:`backend.app.services.printer_hours` before it writes the offset."""
    await _serialise(db)
    await _lock_printers(db, [printer_id])
    old = await db.scalar(select(Printer.print_hours_offset).where(Printer.id == printer_id))
    delta = float(offset) - float(old or 0)
    if not delta:
        return
    current = await db.execute(
        select(SparePartInstallation)
        .where(
            SparePartInstallation.printer_id == printer_id,
            SparePartInstallation.removed_at.is_(None),
            SparePartInstallation.hours_at_install.is_not(None),
        )
        .execution_options(populate_existing=True)
    )
    for installation in current.scalars():
        installation.hours_at_install = installation.hours_at_install + delta
    await db.flush()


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


async def item_stock(db: AsyncSession, item: SparePartItem, scope: printer_scope.Scope) -> dict:
    """An item's page: what is in stock and its value, the last receipt price, the batches and the
    instances (not the retired ones) with their hours — the printer one is on only inside the scope."""
    item_id = item.id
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
            "received_at": _iso(batch.received_at),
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
    # A part in an accessory stands where its accessory stands: its own installation names no printer.
    carriers = await _current_installations(
        db, sorted({row.carrier_instance_id for row in current.values() if row.carrier_instance_id is not None})
    )
    shown = []
    for instance in instances:
        installation = current.get(instance.id)
        carrier_id = installation.carrier_instance_id if installation is not None else None
        placed = carriers.get(carrier_id) if carrier_id is not None else installation
        visible = placed is not None and printer_scope.allows(scope, placed.printer_id)
        shown.append(
            {
                "id": instance.id,
                "code": code_for("spare_part_instance", instance.id),
                "label": instance.label,
                "state": instance.state,
                "shelf_location": instance.shelf_location,
                "prior_hours": instance.prior_hours,
                "batch_id": instance.batch_id,
                "serial": instance.serial,
                # Its price went to what it was installed on: it never takes a valuation of its own.
                "price_to_carrier": bool(instance.price_to_carrier),
                "installation_id": installation.id if visible else None,
                "printer_id": placed.printer_id if visible else None,
                "printer_name": (placed.printer_name if visible else None),
                "place": installation.place if visible else None,
                "carrier_code": code_for("spare_part_instance", carrier_id) if visible and carrier_id else None,
            }
        )
    hours = await instance_hours(db, [instance["id"] for instance in shown])
    for instance in shown:
        instance["hours"] = hours.get(instance["id"], 0.0)
    return {
        "new": _q(item.stock_new or 0),
        "used": int(item.stock_used or 0),
        "value": (await _values(db, [item_id])).get(item_id, 0.0),
        "below_min": below_min(item),
        "last_receipt_price": await last_receipt_price(db, item_id),
        "batches": batches,
        "instances": shown,
    }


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


async def _printer_hours(db: AsyncSession, printer_ids: Iterable[int | None]) -> dict[int, float]:
    hours = {}
    for printer_id in sorted({p for p in printer_ids if p is not None}):
        hours[printer_id] = await _hours(db, printer_id) or 0.0
    return hours


def _span(installation: SparePartInstallation, printer_hours: dict[int, float]) -> float:
    """The hours of one installation — never negative (a printer's hours may be set lower), an
    unknown end or start counting nothing."""
    start = installation.hours_at_install
    if installation.removed_at is None:
        end = printer_hours.get(installation.printer_id) if installation.printer_id is not None else None
    else:
        end = installation.hours_at_removal
    if start is None or end is None:
        return 0.0
    return max(0.0, end - start)


async def instance_hours(db: AsyncSession, instance_ids: list[int]) -> dict[int, float]:
    """Each instance's hours: what it had before tracking plus every installation's span."""
    if not instance_ids:
        return {}
    prior = dict(
        (
            await db.execute(
                select(SparePartInstance.id, SparePartInstance.prior_hours).where(
                    SparePartInstance.id.in_(instance_ids)
                )
            )
        ).all()
    )
    rows = list(
        (
            await db.execute(select(SparePartInstallation).where(SparePartInstallation.instance_id.in_(instance_ids)))
        ).scalars()
    )
    printer_hours = await _printer_hours(db, (row.printer_id for row in rows if row.removed_at is None))
    hours = {instance_id: float(prior.get(instance_id) or 0) for instance_id in instance_ids if instance_id in prior}
    for row in rows:
        hours[row.instance_id] = hours.get(row.instance_id, 0.0) + _span(row, printer_hours)
    return {instance_id: round(value, 2) for instance_id, value in hours.items()}


# -- the usage counter's seed (spec equipment-wear §1) ----------------------------------


async def _unwritten_hours(
    db: AsyncSession, installations: list[SparePartInstallation], counters: dict[int, int]
) -> dict[int, float]:
    """Per instance, the counter hours of prints on its printers, while it stood there, whose rows
    are still to come: a print running now, and a print the printer stamp ended whose rows are not
    written. Those rows bring the hours; a seed that held them too would count them twice."""
    from backend.app.models.archive import PrintArchive
    from backend.app.services.printer_counters import FINISHED_STATUSES

    printer_ids = sorted({row.printer_id for row in installations if row.printer_id is not None})
    if not printer_ids:
        return {}
    archives = (
        await db.execute(
            select(
                PrintArchive.printer_id,
                PrintArchive.started_at,
                PrintArchive.status,
                PrintArchive.wear_runtime_start,
                PrintArchive.wear_hours,
                PrintArchive.wear_stamped,
            ).where(
                PrintArchive.printer_id.in_(printer_ids),
                PrintArchive.wear_rows_done.is_(False),
                or_(
                    and_(PrintArchive.wear_stamped.is_(True)),
                    and_(
                        PrintArchive.wear_stamped.is_(False),
                        PrintArchive.wear_runtime_start.is_not(None),
                        PrintArchive.status.not_in(FINISHED_STATUSES),
                    ),
                ),
            )
        )
    ).all()
    hours: dict[int, float] = {}
    for printer_id, started_at, _status, runtime_start, wear_hours, stamped in archives:
        if stamped:
            charged = float(wear_hours or 0)
        else:
            charged = max(0.0, (counters.get(printer_id, 0) - runtime_start) / 3600)
        for row in installations:
            if row.printer_id != printer_id:
                continue
            if started_at is not None and (
                started_at < row.installed_at or (row.removed_at is not None and started_at > row.removed_at)
            ):
                continue
            hours[row.instance_id] = hours.get(row.instance_id, 0.0) + charged
    return hours


async def seed_group_usage(db: AsyncSession, group_id: int, basis: str | None) -> None:
    """Seed every instance of the group by its new basis (the catalog calls it when the basis
    changes, in the same transaction): hours -- the instance's hours on printers and before tracking,
    without the prints whose rows are still to come; prints and grams -- zero; no basis -- none.

    The retirement usage the learned life reads follows the basis too: in hours an instance that
    wore out before keeps its hours; its prints or grams are unknown, so it leaves the mean."""
    await _serialise(db)
    rows = (
        await db.execute(
            select(SparePartInstance.id, SparePartInstance.item_id)
            .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
            .where(SparePartItem.group_id == group_id)
        )
    ).all()
    item_ids = sorted(
        {item_id for _id, item_id in rows}
        | set((await db.execute(select(SparePartItem.id).where(SparePartItem.group_id == group_id))).scalars())
    )
    instance_ids = sorted(instance_id for instance_id, _item in rows)
    installations = list(
        (
            await db.execute(select(SparePartInstallation).where(SparePartInstallation.instance_id.in_(instance_ids)))
        ).scalars()
    )
    await _lock_printers(db, (row.printer_id for row in installations))
    _items, _batches, instances = await _lock(db, item_ids, (), instance_ids)
    hours: dict[int, float] = {}
    unwritten: dict[int, float] = {}
    if basis == "hours":
        hours = await instance_hours(db, instance_ids)
        counters = dict(
            (
                await db.execute(
                    select(Printer.id, Printer.runtime_seconds).where(
                        Printer.id.in_({row.printer_id for row in installations if row.printer_id is not None})
                    )
                )
            ).all()
        )
        unwritten = await _unwritten_hours(db, installations, {k: int(v or 0) for k, v in counters.items()})
    for instance_id, instance in instances.items():
        if basis is None:
            instance.usage_seed, instance.usage_basis = None, None
        elif basis == "hours":
            seed = max(0.0, hours.get(instance_id, 0.0) - unwritten.get(instance_id, 0.0))
            instance.usage_seed, instance.usage_basis = round(seed, 2), basis
        else:
            instance.usage_seed, instance.usage_basis = 0.0, basis
    retirements = list(
        (
            await db.execute(
                select(SparePartActLine)
                .join(SparePartAct, SparePartAct.id == SparePartActLine.act_id)
                .where(
                    SparePartAct.kind == "retire",
                    SparePartActLine.item_id.in_(item_ids),
                    SparePartActLine.instance_id.is_not(None),
                )
            )
        ).scalars()
    )
    for line in retirements:
        line.usage_at = hours.get(line.instance_id) if basis == "hours" else None
    await db.flush()


async def raise_seed(db: AsyncSession, instance_id: int, by: float) -> None:
    """Add ``by`` to the instance's counter in its group's basis: a commission said the part had
    been used more than its counter shows. Nothing for a group without basis."""
    await _serialise(db)
    instance = await db.get(SparePartInstance, instance_id)
    if instance is None:
        raise StockRefusal(404, None, "Spare part not found")
    item = await db.get(SparePartItem, instance.item_id)
    group = await db.get(SparePartGroup, item.group_id)
    if group.wear_basis is None:
        return
    _items, _batches, instances = await _lock(db, [item.id], (), [instance_id])
    instance = instances[instance_id]
    current = float(instance.usage_seed or 0) if instance.usage_basis == group.wear_basis else 0.0
    instance.usage_seed = round(current + _number(by), _DECIMALS)
    instance.usage_basis = group.wear_basis
    await db.flush()


# -- service life and repair cost (stage В: readers only) ------------------------------


@dataclass(frozen=True)
class ItemLife:
    """An item's service life: how many of its parts wore out on a printer, their mean hours, and
    how many are on printers now."""

    retired: int
    mean_hours: float | None
    on_printers: int


_NO_LIFE = ItemLife(retired=0, mean_hours=None, on_printers=0)


async def item_life(db: AsyncSession, item_ids: list[int]) -> dict[int, ItemLife]:
    """Each item's :class:`ItemLife`. A part wore out when it was retired from a printer — its last
    installation closed by a ``retire`` act; one lost, issued, missing at an inventory or retired
    from the shelf went without wearing out and is not counted. Its hours count those before
    tracking (:func:`instance_hours`)."""
    if not item_ids:
        return {}
    ids = sorted(set(item_ids))
    installed = dict(
        (
            await db.execute(
                select(SparePartInstance.item_id, func.count())
                .where(SparePartInstance.item_id.in_(ids), SparePartInstance.state == "installed")
                .group_by(SparePartInstance.item_id)
            )
        ).all()
    )
    last = (
        select(SparePartInstallation.instance_id, func.max(SparePartInstallation.id).label("last_id"))
        .join(SparePartInstance, SparePartInstance.id == SparePartInstallation.instance_id)
        .where(SparePartInstance.item_id.in_(ids), SparePartInstance.state == "retired")
        .group_by(SparePartInstallation.instance_id)
        .subquery()
    )
    worn = (
        await db.execute(
            select(SparePartInstance.id, SparePartInstance.item_id)
            .join(last, last.c.instance_id == SparePartInstance.id)
            .join(SparePartInstallation, SparePartInstallation.id == last.c.last_id)
            .join(SparePartAct, SparePartAct.id == SparePartInstallation.removal_act_id)
            .where(SparePartAct.kind == "retire")
        )
    ).all()
    hours = await instance_hours(db, [instance_id for instance_id, _item_id in worn])
    by_item: dict[int, list[float]] = {}
    for instance_id, item_id in worn:
        by_item.setdefault(item_id, []).append(hours.get(instance_id, 0.0))
    lives = {}
    for item_id in ids:
        spans = by_item.get(item_id, [])
        lives[item_id] = ItemLife(
            retired=len(spans),
            mean_hours=round(sum(spans) / len(spans), 2) if spans else None,
            on_printers=int(installed.get(item_id, 0)),
        )
    return lives


async def life_rows(
    db: AsyncSession, *, group_id: int | None, q: str | None, limit: int = 50, offset: int = 0
) -> tuple[list[tuple[ItemView, ItemLife]], int]:
    """A page of the installable items with their life — the longest-lived first, the items none of
    which wore out yet last, then by name — and the total. The farm's, as the stock is."""
    views = [view for view in await list_items(db, group_id=group_id, q=q) if view.group.installable]
    lives = await item_life(db, [view.item.id for view in views])

    def order(view: ItemView):
        mean = lives.get(view.item.id, _NO_LIFE).mean_hours
        return (mean is None, -(mean or 0.0), view.name.casefold(), view.item.id)

    views.sort(key=order)
    page = views[offset : offset + limit]
    return [(view, lives.get(view.item.id, _NO_LIFE)) for view in page], len(views)


def _standing_acts():
    """The acts that stand: not reversed by another act. A reversal itself is never a repair's cost."""
    reversed_ids = select(SparePartAct.reverses_act_id).where(SparePartAct.reverses_act_id.is_not(None))
    return SparePartAct.id.not_in(reversed_ids)


@dataclass(frozen=True)
class RepairCost:
    """What repairs took out of the stock's value, for one printer and downtime record."""

    printer_id: int | None
    downtime_record_id: int | None
    amount: float


async def repair_costs(
    db: AsyncSession, *, since: datetime | None, until: datetime | None, scope: printer_scope.Scope
) -> list[RepairCost]:
    """The cost of repairs by ``(printer, downtime record)``: −Σ ``amount`` of the install and repair
    lines that carry one (a used part, a move cost nothing), of the acts dated ``since <= at <
    until`` inside the scope; an act that was reversed and every reversal are left out."""
    query = (
        select(SparePartAct.printer_id, SparePartAct.downtime_record_id, func.sum(SparePartActLine.amount))
        .join(SparePartActLine, SparePartActLine.act_id == SparePartAct.id)
        .where(SparePartAct.kind.in_(("install", "repair")), SparePartActLine.amount.is_not(None), _standing_acts())
        .group_by(SparePartAct.printer_id, SparePartAct.downtime_record_id)
    )
    if since is not None:
        query = query.where(SparePartAct.occurred_at >= _naive(since))
    if until is not None:
        query = query.where(SparePartAct.occurred_at < _naive(until))
    clause = act_scope_clause(scope)
    if clause is not None:
        query = query.where(clause)
    return [
        RepairCost(printer_id=printer_id, downtime_record_id=record_id, amount=_money(-(total or 0)) + 0.0)
        for printer_id, record_id, total in (await db.execute(query)).all()
    ]


@dataclass(frozen=True)
class LastRepair:
    """A consumable's last replacement on a printer: the newest standing repair act with its group."""

    group_id: int
    group_name: str
    item_id: int
    item_name: str
    occurred_at: datetime
    act_id: int
    act_code: str
    quantity: float
    unit: str


async def last_repairs(db: AsyncSession, printer_id: int) -> list[LastRepair]:
    """For each consumable group, the newest repair act on ``printer_id`` (date, then id) with a line
    of it — a reversed act and a reversal never count; how much of the group it took and the item
    of its first such line. By group name. Reads only the lines of each group's newest act."""
    # Each line ranked by its act among the group's acts: rank 1 is every line of the newest act.
    ranked = (
        select(
            SparePartActLine.id.label("line_id"),
            func.dense_rank()
            .over(
                partition_by=SparePartItem.group_id,
                order_by=(SparePartAct.occurred_at.desc(), SparePartAct.id.desc()),
            )
            .label("act_rank"),
        )
        .select_from(SparePartAct)
        .join(SparePartActLine, SparePartActLine.act_id == SparePartAct.id)
        .join(SparePartItem, SparePartItem.id == SparePartActLine.item_id)
        .join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
        .where(
            SparePartAct.kind == "repair",
            SparePartAct.printer_id == printer_id,
            SparePartGroup.installable.is_(False),
            _standing_acts(),
        )
        .subquery()
    )
    rows = (
        await db.execute(
            select(SparePartAct, SparePartActLine, SparePartGroup)
            .join(SparePartActLine, SparePartActLine.act_id == SparePartAct.id)
            .join(ranked, ranked.c.line_id == SparePartActLine.id)
            .join(SparePartItem, SparePartItem.id == SparePartActLine.item_id)
            .join(SparePartGroup, SparePartGroup.id == SparePartItem.group_id)
            .where(ranked.c.act_rank == 1)
            .order_by(SparePartAct.occurred_at.desc(), SparePartAct.id.desc(), SparePartActLine.id)
        )
    ).all()
    newest: dict[int, tuple[SparePartAct, SparePartGroup, list[SparePartActLine]]] = {}
    for act, line, group in rows:
        chosen = newest.setdefault(group.id, (act, group, []))
        if chosen[0].id == act.id:
            chosen[2].append(line)
    labels = await _labels(db, (lines[0].item_id for _act, _group, lines in newest.values()))
    repairs = [
        LastRepair(
            group_id=group.id,
            group_name=group.name,
            item_id=lines[0].item_id,
            item_name=labels.get(lines[0].item_id, ("", ""))[0],
            occurred_at=act.occurred_at,
            act_id=act.id,
            act_code=code_for("spare_part_act", act.id),
            quantity=_q(-sum(line.quantity for line in lines)) + 0.0,
            unit=group.unit,
        )
        for act, group, lines in newest.values()
    ]
    repairs.sort(key=lambda repair: (repair.group_name.casefold(), repair.group_id))
    return repairs


@dataclass
class InstallationView:
    installation: SparePartInstallation
    instance_code: str
    label: str | None
    item: ItemView
    hours_here: float
    hours_total: float
    #: the place matches the one asked about — the install form's «replaced» mark
    same_place: bool
    #: an accessory's serial (m318)
    serial: str | None = None


def _place_key(value: str | None) -> str:
    from backend.app.services.spare_parts_catalog import normalise_value

    return normalise_value(value or "", numeric=False)


# -- a printer's module report (spec equipment-wear §2) ------------------------------------------

#: Who the stock's automatic acts are by: a printer's module report moves an accessory, not a person.
BAMDUDE = Performer(user_id=None, chat_id=None, name="BamDude")


@dataclass(frozen=True)
class ReportOutcome:
    """What a module report did: ``applied`` False when it could not (the switch off, the printer
    record gone); the serials it named that no live instance has -- retired or never received;
    ``absent``: the serials standing here that it did not name (the next report judges them)."""

    applied: bool
    unaccounted: tuple[str, ...] = ()
    absent: frozenset[str] = frozenset()


def _kept_by_a_module_without_serial(installation: SparePartInstallation, unnamed_units: set) -> bool:
    """A module named without a serial at the instance's place removes nothing: an AMS by its unit,
    any other accessory by any module named so."""
    if not unnamed_units:
        return False
    return installation.ams_unit is None or installation.ams_unit in unnamed_units


async def report_apply(
    db: AsyncSession,
    *,
    printer_id: int,
    report,
    record_holds,
    contested: frozenset[str] = frozenset(),
    absent_before: frozenset[str] = frozenset(),
) -> ReportOutcome:
    """The accessories a printer's module report names, applied to the stock (spec equipment-wear §2).

    ``report`` is the answer to a ``get_version`` BamDude asked in this connection
    (``bambu_mqtt.ModuleReport``) -- nothing else is proof. For each live instance whose serial it
    names: standing elsewhere (another printer, the shelf) → removed there and installed here, by
    name, an act by BamDude whose price is routed as a person's install routes it; standing here →
    its AMS unit follows the report without an act. An instance standing here that this printer
    named while it stood here and that the report no longer names goes back to stock as used,
    unless a module at its place was named without a serial -- and only when the previous report
    did not name it either (``absent_before``): one answer may come before a unit is up, and an
    incomplete answer changes nothing (§2). ``contested``: serials another
    printer's current report names too -- they move nothing. ``record_holds``: the printer record's
    life, asked after the locks and right before the first write. Nothing with extended maintenance
    off. The caller commits."""
    from backend.app.services import downtime_records

    if not await downtime_records.is_enabled(db):
        return ReportOutcome(applied=False)
    await _serialise(db)
    reported: dict[str, object] = {}
    unnamed_units: set = set()
    for module in report.modules:
        serial = normalise_serial(module.serial)
        if serial is None:
            unnamed_units.add(module.ams_unit)
        else:
            reported.setdefault(serial, module)
    named = {serial: module for serial, module in reported.items() if serial not in contested}

    def live_instances():
        return select(SparePartInstance).where(
            SparePartInstance.serial.in_(list(named)), SparePartInstance.state != "retired"
        )

    def standing_here():
        return (
            select(SparePartInstallation)
            .where(
                SparePartInstallation.printer_id == printer_id,
                SparePartInstallation.removed_at.is_(None),
                SparePartInstallation.carrier_instance_id.is_(None),
                SparePartInstallation.reported_here.is_(True),
            )
            .order_by(SparePartInstallation.id)
        )

    instances = list((await db.execute(live_instances())).scalars()) if named else []
    here = list((await db.execute(standing_here())).scalars())
    current = {
        row.instance_id: row
        for row in (
            await db.execute(
                select(SparePartInstallation).where(
                    SparePartInstallation.instance_id.in_([instance.id for instance in instances]),
                    SparePartInstallation.removed_at.is_(None),
                )
            )
        ).scalars()
    }
    here_instances = list(
        (
            await db.execute(
                select(SparePartInstance).where(SparePartInstance.id.in_([row.instance_id for row in here]))
            )
        ).scalars()
    )
    # The printers whose accessories move, then their items, batches and instances -- the stock's order.
    await _lock_printers(db, [printer_id, *(row.printer_id for row in current.values())])
    await _lock(
        db,
        sorted({instance.item_id for instance in [*instances, *here_instances]}),
        sorted({instance.batch_id for instance in instances if instance.batch_id is not None}),
        sorted({instance.id for instance in [*instances, *here_instances]}),
    )
    # Read again under the locks.
    instances = list((await db.execute(live_instances().execution_options(populate_existing=True))).scalars())
    here = list((await db.execute(standing_here().execution_options(populate_existing=True))).scalars())
    by_serial = {instance.serial: instance for instance in instances}
    unaccounted = tuple(sorted(serial for serial in named if serial not in by_serial))
    if not record_holds():
        return ReportOutcome(applied=False)

    absent: set[str] = set()
    for installation in here:
        instance = await db.get(SparePartInstance, installation.instance_id)
        if instance.serial in reported or _kept_by_a_module_without_serial(installation, unnamed_units):
            continue
        absent.add(instance.serial)
        if instance.serial not in absent_before:
            continue  # missing once: the next report decides
        await remove(db, installation.id, Destination(kind="stock"), performer=BAMDUDE, removal_code="not_reported")

    for serial in sorted(by_serial):
        instance, module = by_serial[serial], named[serial]
        instance.serial_reported = True
        item, group = await _item_group(db, instance.item_id)
        unit = module.ams_unit if group.kind == "ams" else None
        installation = await db.scalar(
            select(SparePartInstallation)
            .where(SparePartInstallation.instance_id == instance.id, SparePartInstallation.removed_at.is_(None))
            .execution_options(populate_existing=True)
        )
        if installation is not None and installation.printer_id == printer_id:
            # Here already: its unit follows the report, without an act (a hub port changes no money).
            if unit is not None and installation.ams_unit != unit:
                installation.ams_unit = unit
            installation.reported_here = True
            continue
        if installation is not None:
            await remove(
                db, installation.id, Destination(kind="stock"), performer=BAMDUDE, removal_code="reported_elsewhere"
            )
        await install(
            db,
            printer_id=printer_id,
            item_id=item.id,
            instance_id=instance.id,
            place=None,
            downtime_record_id=None,
            performer=BAMDUDE,
            ams_unit=unit,
        )
        await db.execute(
            update(SparePartInstallation)
            .where(SparePartInstallation.instance_id == instance.id, SparePartInstallation.removed_at.is_(None))
            .values(reported_here=True)
            .execution_options(synchronize_session=False)
        )
    await db.flush()
    return ReportOutcome(applied=True, unaccounted=unaccounted, absent=frozenset(absent))


async def installations(
    db: AsyncSession,
    *,
    scope: printer_scope.Scope,
    printer_id: int | None = None,
    instance_id: int | None = None,
    current: bool = True,
    group_id: int | None = None,
    place: str | None = None,
    carrier_instance_id: int | None = None,
) -> list[InstallationView]:
    """Installations inside the scope (a deleted printer's only without one), newest first;
    ``carrier_instance_id``: the parts in that accessory."""
    query = select(SparePartInstallation)
    if carrier_instance_id is not None:
        query = query.where(SparePartInstallation.carrier_instance_id == carrier_instance_id)
    narrowed = printer_scope.where_strict(scope, SparePartInstallation.printer_id)
    if narrowed is not None:
        query = query.where(narrowed)
    if printer_id is not None:
        query = query.where(SparePartInstallation.printer_id == printer_id)
    if instance_id is not None:
        query = query.where(SparePartInstallation.instance_id == instance_id)
    if current:
        query = query.where(SparePartInstallation.removed_at.is_(None))
    if group_id is not None:
        query = query.where(
            SparePartInstallation.instance_id.in_(
                select(SparePartInstance.id)
                .join(SparePartItem, SparePartItem.id == SparePartInstance.item_id)
                .where(SparePartItem.group_id == group_id)
            )
        )
    rows = list(
        (
            await db.execute(query.order_by(SparePartInstallation.installed_at.desc(), SparePartInstallation.id.desc()))
        ).scalars()
    )
    if not rows:
        return []
    instances = {
        row.id: row
        for row in (
            await db.execute(
                select(SparePartInstance).where(SparePartInstance.id.in_({row.instance_id for row in rows}))
            )
        ).scalars()
    }
    items = list(
        (
            await db.execute(select(SparePartItem).where(SparePartItem.id.in_({i.item_id for i in instances.values()})))
        ).scalars()
    )
    views = {view.item.id: view for view in await item_views(db, items)}
    totals = await instance_hours(db, list(instances))
    printer_hours = await _printer_hours(db, (row.printer_id for row in rows if row.removed_at is None))
    wanted = _place_key(place)
    return [
        InstallationView(
            installation=row,
            instance_code=code_for("spare_part_instance", row.instance_id),
            label=instances[row.instance_id].label,
            item=views[instances[row.instance_id].item_id],
            hours_here=round(_span(row, printer_hours), 2),
            hours_total=totals.get(row.instance_id, 0.0),
            same_place=bool(wanted) and _place_key(row.place) == wanted,
            serial=instances[row.instance_id].serial,
        )
        for row in rows
    ]


async def place_suggestions(
    db: AsyncSession, *, scope: printer_scope.Scope, printer_id: int | None, q: str | None, limit: int = 20
) -> list[str]:
    """The places already typed (on this printer first), one spelling each."""
    query = select(SparePartInstallation.place, SparePartInstallation.printer_id).where(
        SparePartInstallation.place.is_not(None)
    )
    narrowed = printer_scope.where_strict(scope, SparePartInstallation.printer_id)
    if narrowed is not None:
        query = query.where(narrowed)
    needle = _place_key(q)
    seen: dict[str, list] = {}
    for value, row_printer in (await db.execute(query)).all():
        key = _place_key(value)
        if not key or (needle and needle not in key):
            continue
        entry = seen.setdefault(key, [0, 0, value])
        entry[0] += 1
        if printer_id is not None and row_printer == printer_id:
            entry[1] += 1
    ranked = sorted(seen.values(), key=lambda entry: (-entry[1], -entry[0], entry[2].casefold()))
    return [entry[2] for entry in ranked[:limit]]


# -- the act journal ------------------------------------------------------------------


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def _sum_amounts(amounts: Iterable[float | None]) -> float | None:
    """The money a set of lines moved; None when none of them carries any."""
    known = [amount for amount in amounts if amount is not None]
    return _money(sum(known)) if known else None


async def _moved_from(db: AsyncSession, acts: list[SparePartAct], scope: printer_scope.Scope) -> dict[int, str | None]:
    """The moves among ``acts`` and the printer each part came from. A move is an install act of a
    part from another printer — its line takes nothing from the stock — and the part came from its
    installation before the one the act made. A printer outside ``scope`` (a deleted one included)
    is not named: the move reads as one, from a printer outside the caller's."""
    install_ids = [act.id for act in acts if act.kind == "install"]
    if not install_ids:
        return {}
    made = (
        await db.execute(
            select(SparePartInstallation.install_act_id, SparePartInstallation.instance_id, SparePartInstallation.id)
            .join(
                SparePartActLine,
                and_(
                    SparePartActLine.act_id == SparePartInstallation.install_act_id,
                    SparePartActLine.instance_id == SparePartInstallation.instance_id,
                ),
            )
            .where(SparePartInstallation.install_act_id.in_(install_ids), SparePartActLine.condition.is_(None))
        )
    ).all()
    found: dict[int, str | None] = {}
    for act_id, instance_id, installation_id in made:
        before = (
            await db.execute(
                select(SparePartInstallation.printer_id, SparePartInstallation.printer_name)
                .where(SparePartInstallation.instance_id == instance_id, SparePartInstallation.id < installation_id)
                .order_by(SparePartInstallation.id.desc())
                .limit(1)
            )
        ).first()
        if before is not None:
            printer_id, name = before
            seen = scope is None or (printer_id is not None and printer_id in scope)
            found[act_id] = name if seen else None
    return found


async def act_dicts(db: AsyncSession, acts: list[SparePartAct], scope: printer_scope.Scope = None) -> list[dict]:
    """The journal's rows: each act with its code, its money, its items, its reversal pair and
    whether it is a move (``moved``), with the printer the part came from when that printer is
    inside ``scope`` (``moved_from``)."""
    if not acts:
        return []
    ids = [act.id for act in acts]
    lines = list((await db.execute(select(SparePartActLine).where(SparePartActLine.act_id.in_(ids)))).scalars())
    labels = await _labels(db, {line.item_id for line in lines})
    reversed_by = dict(
        (
            await db.execute(
                select(SparePartAct.reverses_act_id, SparePartAct.id).where(SparePartAct.reverses_act_id.in_(ids))
            )
        ).all()
    )
    moved_from = await _moved_from(db, acts, scope)
    by_act: dict[int, list[SparePartActLine]] = {act_id: [] for act_id in ids}
    for line in lines:
        by_act[line.act_id].append(line)
    out = []
    for act in acts:
        own = sorted(by_act[act.id], key=lambda line: line.id)
        names = list(dict.fromkeys(labels.get(line.item_id, ("", ""))[0] for line in own))
        reverser = reversed_by.get(act.id)
        out.append(
            {
                "id": act.id,
                "code": code_for("spare_part_act", act.id),
                "kind": act.kind,
                "occurred_at": _iso(act.occurred_at),
                "created_at": _iso(act.created_at),
                "printer_id": act.printer_id,
                "printer_name": act.printer_name,
                "downtime_record_id": act.downtime_record_id,
                "reverses_act_id": act.reverses_act_id,
                "reverses_code": (
                    code_for("spare_part_act", act.reverses_act_id) if act.reverses_act_id is not None else None
                ),
                "reversed_by_id": reverser,
                "reversed_by_code": code_for("spare_part_act", reverser) if reverser is not None else None,
                "supplier": act.supplier,
                "recipient": act.recipient,
                "note": act.note,
                "created_by_user_id": act.created_by_user_id,
                "created_by_name": act.created_by_name,
                "amount": _sum_amounts(line.amount for line in own),
                "item_names": names,
                "moved": act.id in moved_from,
                "moved_from": moved_from.get(act.id),
            }
        )
    return out


async def _labels(db: AsyncSession, item_ids: Iterable[int]) -> dict[int, tuple[str, str]]:
    from backend.app.services.spare_parts_catalog import item_labels

    wanted = sorted(set(item_ids))
    return await item_labels(db, wanted) if wanted else {}


def act_scope_clause(scope: printer_scope.Scope):
    """The acts a scope sees: those of its printers, and the farm's — an act of no printer and no
    printer's name (a receipt, an inventory). An act of a printer since deleted keeps the printer's
    name and loses its id: it stays that printer's, never the farm's. None: nothing to narrow."""
    if scope is None:
        return None
    return SparePartAct.printer_id.in_(scope) | (SparePartAct.printer_id.is_(None) & (SparePartAct.printer_name == ""))


def act_in_scope(scope: printer_scope.Scope, act: SparePartAct) -> bool:
    """:func:`act_scope_clause` for one act."""
    if scope is None:
        return True
    if act.printer_id is None:
        return not act.printer_name
    return act.printer_id in scope


async def act_rows(
    db: AsyncSession,
    *,
    scope: printer_scope.Scope,
    kind: str | None = None,
    item_id: int | None = None,
    printer_id: int | None = None,
    downtime_record_id: int | None = None,
    act_id: int | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """A page of the journal, newest first, and the total. An act with no printer is the farm's
    and everybody's; one of a printer only inside the scope (:func:`act_scope_clause`)."""
    conditions = []
    narrowed = act_scope_clause(scope)
    if narrowed is not None:
        conditions.append(narrowed)
    if kind is not None:
        conditions.append(SparePartAct.kind == kind)
    if item_id is not None:
        conditions.append(
            SparePartAct.id.in_(select(SparePartActLine.act_id).where(SparePartActLine.item_id == item_id))
        )
    if printer_id is not None:
        conditions.append(SparePartAct.printer_id == printer_id)
    if downtime_record_id is not None:
        conditions.append(SparePartAct.downtime_record_id == downtime_record_id)
    if act_id is not None:
        conditions.append(SparePartAct.id == act_id)
    if since is not None:
        conditions.append(SparePartAct.occurred_at >= _naive(since))
    if until is not None:
        conditions.append(SparePartAct.occurred_at < _naive(until))
    total = await db.scalar(select(func.count()).select_from(SparePartAct).where(*conditions))
    acts = list(
        (
            await db.execute(
                select(SparePartAct)
                .where(*conditions)
                .order_by(SparePartAct.occurred_at.desc(), SparePartAct.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )
    return await act_dicts(db, acts, scope), int(total or 0)


async def _line_dicts(db: AsyncSession, lines: list[SparePartActLine]) -> list[dict]:
    labels = await _labels(db, {line.item_id for line in lines})
    batch_ids = sorted({line.batch_id for line in lines if line.batch_id is not None})
    received = (
        dict(
            (
                await db.execute(
                    select(SparePartBatch.id, SparePartBatch.received_at).where(SparePartBatch.id.in_(batch_ids))
                )
            ).all()
        )
        if batch_ids
        else {}
    )
    return [
        {
            "id": line.id,
            "item_id": line.item_id,
            "item_name": labels.get(line.item_id, ("", ""))[0],
            "unit": labels.get(line.item_id, ("", ""))[1],
            "batch_id": line.batch_id,
            "batch_received_at": _iso(received.get(line.batch_id)),
            "instance_id": line.instance_id,
            "instance_code": (
                code_for("spare_part_instance", line.instance_id) if line.instance_id is not None else None
            ),
            "condition": line.condition,
            "quantity": line.quantity,
            "amount": line.amount,
        }
        for line in lines
    ]


async def act_detail(db: AsyncSession, act: SparePartAct, scope: printer_scope.Scope = None) -> dict:
    """One act with its lines (item names, instance codes, the batches' dates) and whether it can
    be reversed now — the rule :func:`reverse` writes by."""
    out = (await act_dicts(db, [act], scope))[0]
    out["lines"] = await _line_dicts(db, await _act_lines(db, act.id))
    out["reversible"] = await reversible(db, act, scope)
    return out


async def record_parts(db: AsyncSession, record_id: int) -> tuple[list[dict], float]:
    """A downtime record's parts: the lines of the acts linked to it, and their cost — what its
    installs and repairs took out of the stock, a reversed act counting nothing."""
    acts = {
        act.id: act
        for act in (
            await db.execute(select(SparePartAct).where(SparePartAct.downtime_record_id == record_id))
        ).scalars()
    }
    if not acts:
        return [], 0.0
    reversed_ids = set(
        (
            await db.execute(select(SparePartAct.reverses_act_id).where(SparePartAct.reverses_act_id.in_(list(acts))))
        ).scalars()
    )
    lines = sorted(
        (await db.execute(select(SparePartActLine).where(SparePartActLine.act_id.in_(list(acts))))).scalars(),
        key=lambda line: (acts[line.act_id].occurred_at, line.act_id, line.id),
    )
    out = []
    for line, view in zip(lines, await _line_dicts(db, lines), strict=True):
        act = acts[line.act_id]
        view.update(
            act_id=act.id,
            act_code=code_for("spare_part_act", act.id),
            act_kind=act.kind,
            occurred_at=_iso(act.occurred_at),
            reversed=act.id in reversed_ids,
        )
        out.append(view)
    cost = -sum(
        line.amount
        for line in lines
        if line.amount is not None
        and acts[line.act_id].kind in ("install", "repair")
        and line.act_id not in reversed_ids
    )
    return out, _money(cost) + 0.0
