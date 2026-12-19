"""The value of a printer, an accessory or a part, and what a print's hours cost
(spec printer-depreciation; spec equipment-wear-depreciation §4).

A subject -- a printer, or a stock instance depreciated on its own -- is commissioned with the price
of a new one, its full life, what it had already worked and, optionally, what was actually paid;
later it may be revalued, and a part's price (or a retired part's remainder) may be added to the
value of what it stood on, or taken off it again by a reversal. Each is a row of
``asset_valuations``, and this module is that table's ONE writer
(``tests/unit/test_asset_valuations_have_one_writer.py``).

Three rules everything here follows:

* the residual value and the life left are read from the newest row and the subject's usage
  counter -- straight-line over it -- never from the sum of the figures stamped on prints. A
  printer's counter is ``runtime_seconds`` in hours (pauses are not wear); an instance's is its
  usage in its group's basis (``services/asset_usage.py``);
* a row's anchor is that counter at the record, so a person's edit of a printer's hours offset
  moves no residual;
* nothing already stamped is recomputed: every record applies to the usage that comes after it.

A print's charge on a printer (:func:`charge`) walks the counter from the print's start to its
measured end: hours before any valuation, and hours past the life of the valuation in effect, are
charged at the rate without depreciation (``printers.wear_cost_per_hour``); the rest at the
valuation's rate.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import take_write_lock
from backend.app.models.asset_valuation import AssetValuation
from backend.app.models.pending_carrier_price import PendingCarrierPrice
from backend.app.models.print_wear_row import PrintWearRow
from backend.app.models.printer import Printer
from backend.app.models.spare_parts import SparePartGroup, SparePartItem
from backend.app.models.spare_parts_stock import SparePartActLine, SparePartInstallation, SparePartInstance
from backend.app.services.maintenance_reset import Performer
from backend.app.services.wear_cost import PRECISION, _positive

_HOUR = 3600.0
#: Readings closer than this are the same (the form rounds to hundredths).
_SAME = 0.005
#: The kinds a person may delete when newest: a mistaken commission or revaluation.
_DELETABLE = ("commission", "revaluation")


@dataclass(frozen=True)
class Subject:
    """What a valuation is of: a printer, or a stock instance."""

    printer_id: int | None = None
    instance_id: int | None = None

    @classmethod
    def printer(cls, printer_id: int) -> Subject:
        return cls(printer_id=printer_id)

    @classmethod
    def instance(cls, instance_id: int) -> Subject:
        return cls(instance_id=instance_id)

    def where(self):
        if self.printer_id is not None:
            return AssetValuation.printer_id == self.printer_id
        return AssetValuation.instance_id == self.instance_id


@dataclass(frozen=True)
class Standing:
    """Where a valuation stands at a usage reading (in its basis)."""

    valuation_id: int
    rate: float
    residual_now: float
    remaining_now: float
    used_since: float
    fully_depreciated: bool


@dataclass(frozen=True)
class Charge:
    """What a print's counter hours cost: the total, and the part that was depreciation.

    ``depreciation`` / ``depreciation_hours`` are None when no hour of the print fell under a
    valuation; ``flat_rate`` is the rate without depreciation applied, None when no hour was
    charged at it.
    """

    cost: float
    hours: float
    depreciation: float | None
    depreciation_hours: float | None
    flat_rate: float | None


class ValuationRefusal(Exception):
    """A valuation write that is refused: an English sentence, translated at the API boundary."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message


def _number(value) -> float:
    """A stored figure as a finite number >= 0 (anything else reads as 0)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def commissioning_values(
    *, new_price: float, full_life: float, worked: float, paid_price: float | None
) -> tuple[float, float]:
    """``(residual_value, remaining_life)`` of a subject commissioned with these inputs.

    The life left is the full life less what was worked. The residual is what was paid, when it
    was given, else the new price in proportion to the life left (owner, 2026-12-18). A subject
    with no life left is commissioned fully depreciated: nothing is left to spread a value over.
    """
    full = _number(full_life)
    remaining = max(0.0, full - _number(worked))
    if remaining <= 0 or full <= 0:
        return 0.0, 0.0
    if paid_price is not None:
        return _number(paid_price), remaining
    return _number(new_price) * remaining / full, remaining


def _life_left(valuation, usage_now: float) -> float:
    """The units of life a valuation has left at ``usage_now`` -- units, not money: a valuation
    worth nothing still has its life (spec §4)."""
    return max(0.0, _number(valuation.remaining_life) - max(0.0, usage_now - valuation.anchor))


def standing_at(valuation, usage_now: float) -> Standing:
    """The rate of ``valuation`` and what is left of it at ``usage_now`` (in its basis)."""
    residual = _number(valuation.residual_value)
    remaining = _number(valuation.remaining_life)
    used_since = max(0.0, usage_now - valuation.anchor)
    rate = residual / remaining if remaining > 0 else 0.0
    # A valuation worth nothing (a gift, a price paid of 0) has no value to spread: it reads as
    # fully depreciated, so a printer's rate without depreciation applies, never a silent rate of 0.
    remaining_now = max(0.0, remaining - used_since) if residual > 0 else 0.0
    residual_now = residual * remaining_now / remaining if remaining > 0 else 0.0
    return Standing(
        valuation_id=valuation.id,
        rate=rate,
        residual_now=residual_now,
        remaining_now=remaining_now,
        used_since=used_since,
        fully_depreciated=remaining_now <= 0,
    )


# -- the subject's counter and lock ---------------------------------------------------------


async def _printer_reading(db: AsyncSession, printer_id: int) -> tuple[int, float]:
    row = (
        await db.execute(
            select(Printer.runtime_seconds, Printer.print_hours_offset)
            .where(Printer.id == printer_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise ValuationRefusal(404, "not_found", "Printer not found")
    return int(row.runtime_seconds or 0), float(row.print_hours_offset or 0.0)


async def _instance_group(db: AsyncSession, instance_id: int) -> tuple[SparePartInstance, SparePartGroup]:
    instance = await db.get(SparePartInstance, instance_id)
    if instance is None:
        raise ValuationRefusal(404, "not_found", "Spare part not found")
    group = await db.scalar(
        select(SparePartGroup)
        .join(SparePartItem, SparePartItem.group_id == SparePartGroup.id)
        .where(SparePartItem.id == instance.item_id)
    )
    return instance, group


async def usage_now(db: AsyncSession, subject: Subject) -> float:
    """The subject's counter in its basis: a printer's counter hours, an instance's usage."""
    if subject.printer_id is not None:
        runtime, _offset = await _printer_reading(db, subject.printer_id)
        return runtime / _HOUR
    from backend.app.services.asset_usage import usage_of

    return (await usage_of(db, [subject.instance_id])).get(subject.instance_id, 0.0)


async def standing_printer(db: AsyncSession, instance_id: int) -> int | None:
    """The printer an instance stands on now -- directly or through the accessory it is in."""
    current = await db.scalar(
        select(SparePartInstallation).where(
            SparePartInstallation.instance_id == instance_id, SparePartInstallation.removed_at.is_(None)
        )
    )
    if current is None:
        return None
    if current.carrier_instance_id is not None:
        return await standing_printer(db, current.carrier_instance_id)
    return current.printer_id


async def lock_subject(db: AsyncSession, subject: Subject) -> None:
    """Serialise the subject's valuation writes: the printer row; for an instance, the printer it
    stands on (directly or through its carrier), then its item, then the instance -- the stock's
    order (printers, items, instances), so a seed raised under it takes no lock out of turn."""
    printer_id = subject.printer_id
    if subject.instance_id is not None:
        printer_id = await standing_printer(db, subject.instance_id)
    if printer_id is not None:
        await take_write_lock(db, Printer.__table__, printer_id)
        await db.execute(select(Printer.id).where(Printer.id == printer_id).with_for_update())
    if subject.instance_id is not None:
        item_id = await db.scalar(select(SparePartInstance.item_id).where(SparePartInstance.id == subject.instance_id))
        await take_write_lock(db, SparePartInstance.__table__, subject.instance_id)
        if item_id is not None:
            await db.execute(select(SparePartItem.id).where(SparePartItem.id == item_id).with_for_update())
        await db.execute(
            select(SparePartInstance.id).where(SparePartInstance.id == subject.instance_id).with_for_update()
        )


# -- readers ------------------------------------------------------------------------------


async def valuations(db: AsyncSession, subject: Subject) -> list[AssetValuation]:
    """The subject's valuations, oldest anchor first (the order :func:`charge` reads them in)."""
    return list(
        (
            await db.execute(
                select(AssetValuation).where(subject.where()).order_by(AssetValuation.anchor, AssetValuation.id)
            )
        ).scalars()
    )


async def _latest(db: AsyncSession, subject: Subject) -> AssetValuation | None:
    return await db.scalar(
        select(AssetValuation)
        .where(subject.where())
        .order_by(AssetValuation.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def has_life(db: AsyncSession, subject: Subject) -> bool:
    """Whether the subject's newest valuation has units of life left (a carrier a price can go to)."""
    latest = await _latest(db, subject)
    if latest is None:
        return False
    return _life_left(latest, await usage_now(db, subject)) > _SAME


# -- writers --------------------------------------------------------------------------------


def _row(subject: Subject, kind: str, basis: str, anchor: float, performer: Performer, **values) -> AssetValuation:
    return AssetValuation(
        printer_id=subject.printer_id,
        instance_id=subject.instance_id,
        kind=kind,
        recorded_at=datetime.now(timezone.utc).replace(tzinfo=None),
        basis=basis,
        anchor=anchor,
        created_by_user_id=performer.user_id,
        created_by_name=performer.name,
        **values,
    )


async def _basis(db: AsyncSession, subject: Subject) -> str:
    if subject.printer_id is not None:
        return "hours"
    _instance, group = await _instance_group(db, subject.instance_id)
    if group.wear_basis is None:
        raise ValuationRefusal(422, "no_wear_basis", "This part's group counts no life, so it cannot be valued.")
    return group.wear_basis


async def _hours_at(db: AsyncSession, subject: Subject) -> float | None:
    """A printer's total hours (counter + offset) at the record, for display."""
    if subject.printer_id is None:
        return None
    runtime, offset = await _printer_reading(db, subject.printer_id)
    return round(runtime / _HOUR + offset, 2)


async def _own_pending(db: AsyncSession, instance_id: int) -> list[PendingCarrierPrice]:
    """The instance's own price, waiting on a carrier without life."""
    return list(
        (
            await db.execute(
                select(PendingCarrierPrice)
                .join(SparePartActLine, SparePartActLine.id == PendingCarrierPrice.act_line_id)
                .where(SparePartActLine.instance_id == instance_id, PendingCarrierPrice.state == "pending")
                .order_by(PendingCarrierPrice.id)
                .with_for_update()
            )
        ).scalars()
    )


async def _carried_pending(db: AsyncSession, subject: Subject) -> list[PendingCarrierPrice]:
    """Part prices waiting on this subject as their carrier."""
    if subject.printer_id is not None:
        on_it = (PendingCarrierPrice.printer_id == subject.printer_id) & PendingCarrierPrice.carrier_instance_id.is_(
            None
        )
    else:
        on_it = PendingCarrierPrice.carrier_instance_id == subject.instance_id
    return list(
        (
            await db.execute(
                select(PendingCarrierPrice)
                .where(on_it, PendingCarrierPrice.state == "pending")
                .order_by(PendingCarrierPrice.id)
                .with_for_update()
            )
        ).scalars()
    )


async def _take_carried_pending(db: AsyncSession, subject: Subject, performer: Performer) -> None:
    """A carrier that now has life takes the part prices that waited on it, as additions -- only
    while «Extended maintenance» is on (money is routed only then); with it off they keep waiting
    for the carrier's next valuation or a person's «leave in the repair costs»."""
    from backend.app.services import downtime_records
    from backend.app.services.spare_parts_stock import resolve_pending

    if not await downtime_records.is_enabled(db) or not await has_life(db, subject):
        return

    for price in await _carried_pending(db, subject):
        await _add(db, subject, amount=price.amount, act_line_id=price.act_line_id, performer=performer)
        await resolve_pending(db, price, "added", performer=performer)


def _refuse_retired(instance: SparePartInstance) -> None:
    """A retired instance is out of the farm: it is valued no more (its last valuation stays)."""
    if instance.state == "retired":
        raise ValuationRefusal(409, "instance_retired", "This part is retired; it is not valued any more.")


async def _refuse_instance_money(db: AsyncSession, instance_id: int, *, discard_pending: bool, performer) -> None:
    """An instance whose price went to its carrier never gets money of its own; one whose price
    waits on a carrier is valued only by discarding that price, in the same transaction; a retired
    one is valued no more."""
    instance, _group = await _instance_group(db, instance_id)
    _refuse_retired(instance)
    if instance.price_to_carrier:
        raise ValuationRefusal(
            409,
            "price_went_to_carrier",
            "This part's price already went to what it was installed on; it has no value of its own.",
        )
    waiting = await _own_pending(db, instance_id)
    if waiting and not discard_pending:
        raise ValuationRefusal(
            409,
            "price_pending_on_carrier",
            "This part's price is waiting to be added to what it is installed on. Discard it to value the part.",
        )
    from backend.app.services.spare_parts_stock import resolve_pending

    for price in waiting:
        await resolve_pending(db, price, "discarded", performer=performer)


async def commission(
    db: AsyncSession,
    subject: Subject,
    *,
    new_price: float,
    full_life: float,
    worked: float | None,
    paid_price: float | None,
    note: str | None,
    performer: Performer,
    discard_pending: bool = False,
    act_line_id: int | None = None,
) -> AssetValuation:
    """Commission ``subject``. ``worked`` None = its counter now; less than the counter is refused.
    A printer's larger figure sets its hours (through ``printer_hours``, the offset's one writer);
    an instance's raises its counter's seed (through the stock writer). ``act_line_id``: the
    stock's first installation that commissioned the instance by itself (its reversal may take
    the commission back). Flushes; the caller commits."""
    await lock_subject(db, subject)
    basis = await _basis(db, subject)
    if await _latest(db, subject) is not None:
        raise ValuationRefusal(409, "already_commissioned", "This is already commissioned. Revalue it instead.")
    if subject.instance_id is not None:
        await _refuse_instance_money(db, subject.instance_id, discard_pending=discard_pending, performer=performer)
    hours_at = None
    if subject.printer_id is not None:
        runtime, offset = await _printer_reading(db, subject.printer_id)
        counter = runtime / _HOUR
        total = counter + offset
        done = total if worked is None else float(worked)
        if done < counter - _SAME:
            raise ValuationRefusal(
                422,
                "worked_below_counter",
                "The hours already worked cannot be fewer than the hours BamDude has counted for this printer.",
            )
        if abs(done - total) > _SAME:
            from backend.app.services import printer_hours

            printer = await db.get(Printer, subject.printer_id)
            # The offset from the counter read under the lock, not the caller's possibly older copy.
            await printer_hours.set_offset(db, printer, max(0.0, done - counter))
        anchor, hours_at = counter, round(done, 2)
    else:
        counter = await usage_now(db, subject)
        done = counter if worked is None else float(worked)
        if done < counter - _SAME:
            raise ValuationRefusal(
                422,
                "worked_below_counter",
                "What it has worked cannot be less than what BamDude has counted for it.",
            )
        if done - counter > _SAME:
            from backend.app.services.spare_parts_stock import raise_seed

            await raise_seed(db, subject.instance_id, done - counter)
            counter = await usage_now(db, subject)
        anchor = counter
    residual, remaining = commissioning_values(
        new_price=new_price, full_life=full_life, worked=done, paid_price=paid_price
    )
    row = _row(
        subject,
        "commission",
        basis,
        anchor,
        performer,
        hours_at=hours_at,
        new_price=float(new_price),
        full_life=float(full_life),
        worked=round(done, 2),
        paid_price=None if paid_price is None else float(paid_price),
        residual_value=residual,
        remaining_life=remaining,
        note=note,
        act_line_id=act_line_id,
    )
    db.add(row)
    await db.flush()
    await _take_carried_pending(db, subject, performer)
    return row


async def drop_automatic_commission(db: AsyncSession, instance_id: int, act_line_id: int) -> bool:
    """The reversal of the installation that commissioned an instance by itself takes that
    commission back -- only while it is the instance's one valuation and no print's row has
    charged by it; otherwise it stays and the next installation continues it (spec §4). Whether
    it went. Flushes."""
    subject = Subject.instance(instance_id)
    await lock_subject(db, subject)
    rows = await valuations(db, subject)
    if len(rows) != 1 or rows[0].kind != "commission" or rows[0].act_line_id != act_line_id:
        return False
    charged = await db.scalar(select(PrintWearRow.id).where(PrintWearRow.valuation_id == rows[0].id).limit(1))
    if charged is not None:
        return False
    await db.execute(delete(AssetValuation).where(AssetValuation.id == rows[0].id))
    await db.flush()
    return True


async def residual_now(db: AsyncSession, subject: Subject) -> float | None:
    """The subject's residual at its counter now; None when it has no valuation."""
    latest = await _latest(db, subject)
    if latest is None:
        return None
    return standing_at(latest, await usage_now(db, subject)).residual_now


async def revalue(
    db: AsyncSession,
    subject: Subject,
    *,
    residual_value: float,
    remaining_life: float,
    note: str | None,
    performer: Performer,
) -> AssetValuation:
    """A new valuation of a commissioned ``subject`` from now on. Flushes; the caller commits."""
    await lock_subject(db, subject)
    basis = await _basis(db, subject)
    if await _latest(db, subject) is None:
        raise ValuationRefusal(409, "not_commissioned", "This has not been commissioned yet.")
    if subject.instance_id is not None:
        _refuse_retired((await _instance_group(db, subject.instance_id))[0])
    residual, remaining = _number(residual_value), _number(remaining_life)
    if residual > 0 and remaining <= 0:
        raise ValuationRefusal(422, "residual_without_life", "A residual value needs life left to be spread over.")
    row = _row(
        subject,
        "revaluation",
        basis,
        await usage_now(db, subject),
        performer,
        hours_at=await _hours_at(db, subject),
        residual_value=residual,
        remaining_life=remaining,
        note=note,
    )
    db.add(row)
    await db.flush()
    await _take_carried_pending(db, subject, performer)
    return row


async def _add(
    db: AsyncSession, subject: Subject, *, amount: float, act_line_id: int | None, performer: Performer
) -> AssetValuation:
    latest = await _latest(db, subject)
    if latest is None:
        raise ValuationRefusal(409, "not_commissioned", "This has not been commissioned yet.")
    usage = await usage_now(db, subject)
    life = _life_left(latest, usage)
    if life <= _SAME:
        raise ValuationRefusal(422, "residual_without_life", "A residual value needs life left to be spread over.")
    standing = standing_at(latest, usage)
    row = _row(
        subject,
        "addition",
        latest.basis,
        usage,
        performer,
        hours_at=await _hours_at(db, subject),
        residual_value=round(standing.residual_now + _number(amount), 6),
        remaining_life=life,
        amount=_number(amount),
        act_line_id=act_line_id,
    )
    db.add(row)
    await db.flush()
    return row


async def add_value(
    db: AsyncSession, subject: Subject, *, amount: float, act_line_id: int | None, performer: Performer
) -> AssetValuation:
    """Add ``amount`` to the subject's value from now on; its life left stays. Flushes."""
    await lock_subject(db, subject)
    return await _add(db, subject, amount=amount, act_line_id=act_line_id, performer=performer)


async def remove_value(
    db: AsyncSession, subject: Subject, *, amount: float, act_line_id: int | None, performer: Performer
) -> float:
    """Take ``amount`` off the subject's value from now on, never below zero; what was actually
    taken (0 when it has no valuation). Flushes."""
    await lock_subject(db, subject)
    latest = await _latest(db, subject)
    if latest is None:
        return 0.0
    usage = await usage_now(db, subject)
    standing = standing_at(latest, usage)
    taken = round(min(_number(amount), standing.residual_now), 6)
    row = _row(
        subject,
        "removal",
        latest.basis,
        usage,
        performer,
        hours_at=await _hours_at(db, subject),
        residual_value=round(standing.residual_now - taken, 6),
        remaining_life=_life_left(latest, usage),
        amount=taken,
        act_line_id=act_line_id,
    )
    db.add(row)
    await db.flush()
    return taken


async def delete_latest(db: AsyncSession, subject: Subject, valuation_id: int) -> None:
    """Delete the subject's newest commission or revaluation (a mistaken one); the one before it
    applies again. An addition or a removal is the stock's, never deleted here. A printer's hours
    stay as they are (owner, 2026-12-18) and no stamped print changes."""
    await lock_subject(db, subject)
    target = await db.scalar(select(AssetValuation).where(subject.where(), AssetValuation.id == valuation_id))
    if target is not None and target.kind not in _DELETABLE:
        raise ValuationRefusal(
            409, "not_deletable_kind", "A value added or taken by a stock act goes only with that act's reversal."
        )
    latest = await _latest(db, subject)
    if target is None or latest is None or latest.id != valuation_id:
        raise ValuationRefusal(409, "not_latest_valuation", "Only the latest valuation can be deleted.")
    await db.execute(delete(AssetValuation).where(AssetValuation.id == latest.id))
    await db.flush()


async def forget_printer(db: AsyncSession, printer_id: int) -> None:
    """A deleted printer's valuations go with it (SQLite keeps foreign keys off)."""
    await db.execute(delete(AssetValuation).where(AssetValuation.printer_id == printer_id))


def charge(valuations: Sequence, *, runtime_start: int, runtime_end: int, flat_rate) -> Charge | None:
    """What a printer's counter hours from ``runtime_start`` to ``runtime_end`` (seconds) cost.

    ``valuations`` sorted by ``anchor`` (counter hours). The interval is split at every anchor
    inside it; each piece is charged by the valuation in effect at its start, up to that
    valuation's life left, and the rest at ``flat_rate``. None when the interval has no positive
    length, or when nothing could be charged (no valuation in effect and the flat rate is off) --
    never a zero that would read as "no wear".
    """
    if runtime_end <= runtime_start:
        return None
    start_hours, end_hours = runtime_start / _HOUR, runtime_end / _HOUR
    current = None
    bounds = []
    for valuation in valuations:
        if valuation.anchor <= start_hours:
            current = valuation
        elif valuation.anchor < end_hours:
            bounds.append(valuation)
    segments = []
    cursor = start_hours
    for valuation in bounds:
        segments.append((cursor, valuation.anchor, current))
        cursor, current = valuation.anchor, valuation
    segments.append((cursor, end_hours, current))

    flat_hours = 0.0
    depreciation = depreciation_hours = None
    for start, end, valuation in segments:
        hours = end - start
        if valuation is None:
            flat_hours += hours
            continue
        standing = standing_at(valuation, start)
        charged = min(hours, standing.remaining_now)
        if charged > 0:
            depreciation = (depreciation or 0.0) + charged * standing.rate
            depreciation_hours = (depreciation_hours or 0.0) + charged
        flat_hours += hours - charged

    rate = _positive(flat_rate)
    flat_cost = flat_hours * rate if rate is not None and flat_hours > 0 else 0.0
    if not depreciation and not flat_cost:
        # Nothing charged: no valuation, or one whose life was spent, and no flat rate.
        return None
    return Charge(
        cost=round((depreciation or 0.0) + flat_cost, PRECISION),
        hours=round((runtime_end - runtime_start) / _HOUR, PRECISION),
        depreciation=None if depreciation is None else round(depreciation, PRECISION),
        depreciation_hours=None if depreciation_hours is None else round(depreciation_hours, PRECISION),
        flat_rate=rate if flat_cost else None,
    )
