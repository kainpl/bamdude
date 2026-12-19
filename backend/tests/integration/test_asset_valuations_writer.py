"""One valuation model for a printer, an accessory and a part (spec equipment-wear §4).

A commission, a revaluation, an addition to the value and a removal from it are rows of
``asset_valuations``, written by ``services/asset_valuations.py`` alone. A printer's figures are
what they were before the move; an addition keeps the life left and raises the residual; a removal
never takes the residual below zero; only the newest commission or revaluation may be deleted. A
carrier's waiting part prices are added when it is commissioned. An instance whose price already
went to its carrier never gets money of its own, and one whose price waits on a carrier is
commissioned only by discarding that price in the same transaction.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.asset_valuation import AssetValuation
from backend.app.models.pending_carrier_price import PendingCarrierPrice
from backend.app.models.printer import Printer
from backend.app.models.spare_parts_stock import (
    SparePartAct,
    SparePartActLine,
    SparePartInstallation,
    SparePartInstance,
)
from backend.app.services import asset_usage, asset_valuations, spare_parts_catalog, spare_parts_stock
from backend.app.services.asset_valuations import Charge, Subject, ValuationRefusal
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import ReceiptLine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

HOUR = 3600


async def _printer(printer_factory, db, hours: float = 0) -> Printer:
    printer = await printer_factory()
    printer.runtime_seconds = int(hours * HOUR)
    printer.print_hours_offset = 0
    await db.commit()
    return printer


async def _run(db, printer: Printer, hours: float) -> None:
    printer.runtime_seconds = int(hours * HOUR)
    await db.commit()


async def _installed_instance(db, printer: Printer, *, basis: str | None = "prints") -> tuple[int, int]:
    """An accessory installed on ``printer``: its instance id and its install act line."""
    group = await spare_parts_catalog.create_group(
        db, name=f"AMS {basis}", unit="pcs", installable=True, characteristics=[], kind="accessory", wear_basis=basis
    )
    item, _ = await spare_parts_catalog.find_or_create_item(db, group.id, manufacturer="Bambu", values={})
    await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, 300)], performer=NOBODY)
    await spare_parts_stock.install(
        db,
        printer_id=printer.id,
        item_id=item.id,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
    )
    await db.commit()
    instance_id = await db.scalar(
        select(SparePartInstallation.instance_id).where(SparePartInstallation.printer_id == printer.id)
    )
    line_id = await db.scalar(
        select(SparePartActLine.id)
        .join(SparePartAct, SparePartAct.id == SparePartActLine.act_id)
        .where(SparePartAct.kind == "install", SparePartActLine.instance_id == instance_id)
    )
    return instance_id, line_id


async def _standing(db, subject: Subject):
    latest = (await asset_valuations.valuations(db, subject))[-1]
    return asset_valuations.standing_at(latest, await asset_valuations.usage_now(db, subject))


async def test_printer_figures_unchanged(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    subject = Subject.printer(printer.id)
    await asset_valuations.commission(
        db_session,
        subject,
        new_price=7200,
        full_life=1000,
        worked=None,
        paid_price=None,
        note=None,
        performer=NOBODY,
    )
    await db_session.commit()
    rows = await asset_valuations.valuations(db_session, subject)
    # 7.2 per hour: a thousand seconds is 2.0, as it was before the move.
    assert asset_valuations.charge(rows, runtime_start=0, runtime_end=1000, flat_rate=None) == Charge(
        cost=2.0, hours=0.278, depreciation=2.0, depreciation_hours=0.278, flat_rate=None
    )
    await _run(db_session, printer, 10)
    await asset_valuations.revalue(
        db_session, subject, residual_value=2000, remaining_life=1000, note=None, performer=NOBODY
    )
    await db_session.commit()
    rows = await asset_valuations.valuations(db_session, subject)
    # 7.2 per hour before the revaluation at hour 10, 2.0 after; nine to eleven hours.
    assert asset_valuations.charge(rows, runtime_start=9 * HOUR, runtime_end=11 * HOUR, flat_rate=None) == Charge(
        cost=9.2, hours=2.0, depreciation=9.2, depreciation_hours=2.0, flat_rate=None
    )


async def test_addition_keeps_life_and_adds_value(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    subject = Subject.printer(printer.id)
    await asset_valuations.commission(
        db_session, subject, new_price=1000, full_life=5000, worked=None, paid_price=800, note=None, performer=NOBODY
    )
    await db_session.commit()
    await asset_valuations.revalue(
        db_session, subject, residual_value=800, remaining_life=4000, note=None, performer=NOBODY
    )
    await _run(db_session, printer, 1000)
    row = await asset_valuations.add_value(db_session, subject, amount=60, act_line_id=None, performer=NOBODY)
    await db_session.commit()

    assert (row.kind, row.amount) == ("addition", 60)
    standing = await _standing(db_session, subject)
    assert standing.residual_now == pytest.approx(660)
    assert standing.remaining_now == pytest.approx(3000)
    assert standing.rate == pytest.approx(0.22)


async def test_removal_never_below_zero(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    subject = Subject.printer(printer.id)
    await asset_valuations.commission(
        db_session, subject, new_price=10, full_life=100, worked=None, paid_price=None, note=None, performer=NOBODY
    )
    taken = await asset_valuations.remove_value(db_session, subject, amount=25, act_line_id=None, performer=NOBODY)
    await db_session.commit()

    assert taken == 10.0
    standing = await _standing(db_session, subject)
    assert standing.residual_now == 0


async def test_only_latest_commission_or_revaluation_deletes(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    subject = Subject.printer(printer.id)
    await asset_valuations.commission(
        db_session, subject, new_price=100, full_life=100, worked=None, paid_price=None, note=None, performer=NOBODY
    )
    revaluation = await asset_valuations.revalue(
        db_session, subject, residual_value=50, remaining_life=50, note=None, performer=NOBODY
    )
    addition = await asset_valuations.add_value(db_session, subject, amount=5, act_line_id=None, performer=NOBODY)
    await db_session.commit()

    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.delete_latest(db_session, subject, revaluation.id)
    assert (refused.value.status, refused.value.code) == (409, "not_latest_valuation")
    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.delete_latest(db_session, subject, addition.id)
    assert (refused.value.status, refused.value.code) == (409, "not_deletable_kind")


async def test_commission_takes_pending_prices(db_session, printer_factory):
    from backend.app.models.settings import Settings

    printer = await _printer(printer_factory, db_session)
    _instance_id, line_id = await _installed_instance(db_session, printer)
    # Prices wait, and are taken, only while «Extended maintenance» is on.
    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    db_session.add(PendingCarrierPrice(act_line_id=line_id, printer_id=printer.id, amount=40, state="pending"))
    await db_session.commit()
    subject = Subject.printer(printer.id)

    await asset_valuations.commission(
        db_session, subject, new_price=1000, full_life=1000, worked=None, paid_price=None, note=None, performer=NOBODY
    )
    await db_session.commit()

    rows = await asset_valuations.valuations(db_session, subject)
    assert [(row.kind, row.amount, row.act_line_id) for row in rows] == [
        ("commission", None, None),
        ("addition", 40, line_id),
    ]
    assert rows[-1].residual_value == pytest.approx(1040)
    pending = (await db_session.execute(select(PendingCarrierPrice))).scalar_one()
    assert pending.state == "added" and pending.resolved_at is not None


async def test_a_commission_with_no_life_leaves_the_price_waiting(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    _instance_id, line_id = await _installed_instance(db_session, printer)
    db_session.add(PendingCarrierPrice(act_line_id=line_id, printer_id=printer.id, amount=40, state="pending"))
    await db_session.commit()

    await asset_valuations.commission(
        db_session,
        Subject.printer(printer.id),
        new_price=1000,
        full_life=1000,
        worked=2000,
        paid_price=None,
        note=None,
        performer=NOBODY,
    )
    await db_session.commit()

    pending = (await db_session.execute(select(PendingCarrierPrice))).scalar_one()
    assert pending.state == "pending"
    assert not await asset_valuations.has_life(db_session, Subject.printer(printer.id))


async def test_instance_price_went_to_carrier_refuses_money(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    instance_id, _line = await _installed_instance(db_session, printer)
    instance = await db_session.get(SparePartInstance, instance_id)
    instance.price_to_carrier = True
    await db_session.commit()

    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.commission(
            db_session,
            Subject.instance(instance_id),
            new_price=300,
            full_life=1000,
            worked=None,
            paid_price=None,
            note=None,
            performer=NOBODY,
        )
    assert (refused.value.status, refused.value.code) == (409, "price_went_to_carrier")


async def test_instance_pending_price_needs_discard(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    instance_id, line_id = await _installed_instance(db_session, printer)
    db_session.add(PendingCarrierPrice(act_line_id=line_id, printer_id=printer.id, amount=300, state="pending"))
    await db_session.commit()
    subject = Subject.instance(instance_id)
    values = {"new_price": 300, "full_life": 1000, "worked": None, "paid_price": None, "note": None}

    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.commission(db_session, subject, performer=NOBODY, **values)
    assert (refused.value.status, refused.value.code) == (409, "price_pending_on_carrier")

    row = await asset_valuations.commission(db_session, subject, performer=NOBODY, discard_pending=True, **values)
    pending = (await db_session.execute(select(PendingCarrierPrice))).scalar_one()
    assert (row.instance_id, row.basis, row.residual_value) == (instance_id, "prints", 300)
    assert pending.state == "discarded"
    await db_session.commit()


async def test_instance_worked_raises_seed(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    instance_id, _line = await _installed_instance(db_session, printer)
    await spare_parts_stock.raise_seed(db_session, instance_id, 120)
    await db_session.commit()
    subject = Subject.instance(instance_id)
    values = {"new_price": 300, "full_life": 1000, "paid_price": None, "note": None, "performer": NOBODY}

    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.commission(db_session, subject, worked=100, **values)
    assert (refused.value.status, refused.value.code) == (422, "worked_below_counter")

    row = await asset_valuations.commission(db_session, subject, worked=150, **values)
    await db_session.commit()
    assert await asset_usage.usage_of(db_session, [instance_id]) == {instance_id: 150}
    assert (row.anchor, row.worked, row.remaining_life) == (150, 150, 850)
    assert row.residual_value == pytest.approx(255)


async def test_an_instance_without_basis_is_not_valued(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    instance_id, _line = await _installed_instance(db_session, printer, basis=None)
    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.commission(
            db_session,
            Subject.instance(instance_id),
            new_price=300,
            full_life=1000,
            worked=None,
            paid_price=None,
            note=None,
            performer=NOBODY,
        )
    assert (refused.value.status, refused.value.code) == (422, "no_wear_basis")
    assert (await db_session.execute(select(AssetValuation))).first() is None


async def test_a_retired_instance_is_not_valued(db_session, printer_factory):
    """A part that wore out is out of the farm: no commission and no revaluation give it money."""
    from backend.app.services.spare_parts_stock import Destination

    printer = await _printer(printer_factory, db_session)
    instance_id, _line = await _installed_instance(db_session, printer)
    installation = await db_session.scalar(
        select(SparePartInstallation.id).where(SparePartInstallation.instance_id == instance_id)
    )
    await spare_parts_stock.remove(
        db_session, installation, Destination(kind="retired", reason="worn out"), performer=NOBODY
    )
    await db_session.commit()
    values = {"new_price": 300, "full_life": 1000, "worked": None, "paid_price": None, "note": None}

    with pytest.raises(ValuationRefusal) as refused:
        await asset_valuations.commission(db_session, Subject.instance(instance_id), performer=NOBODY, **values)
    assert (refused.value.status, refused.value.code) == (409, "instance_retired")
