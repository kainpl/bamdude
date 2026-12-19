"""Where an act's money goes (spec equipment-wear §4): the stock writer routes it.

A new instance's first installation takes its price out of the stock once: an item depreciated
on its own commissions itself (once per instance), any other adds its price to its carrier's
value -- the printer, or an accessory with its own depreciation; an accessory without one passes
the price to the printer it stands on. A carrier without life left keeps the price waiting until
it is commissioned or revalued, or a person discards it. A retired instance's remainder goes the
same way, or is written off as a loss. A reversal takes back what its act added -- the residual
of a returning instance as it is now -- and never undoes the act of a receiver that has gone.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from backend.app.models.asset_valuation import AssetValuation
from backend.app.models.pending_carrier_price import PendingCarrierPrice
from backend.app.models.print_wear_row import PrintWearRow
from backend.app.models.settings import Settings
from backend.app.models.spare_parts_stock import (
    SparePartAct,
    SparePartActLine,
    SparePartInstallation,
    SparePartInstance,
)
from backend.app.services import asset_valuations, spare_parts_catalog, spare_parts_stock
from backend.app.services.asset_valuations import Subject
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import BAMDUDE, Destination, OutLine, ReceiptLine, StockRefusal

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
async def _extended_maintenance(db_session):
    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    await db_session.commit()


async def _printer(printer_factory, db, *, residual: float | None = 800):
    printer = await printer_factory()
    printer.runtime_seconds = 0
    printer.print_hours_offset = 0
    await db.commit()
    if residual is not None:
        await _commission_printer(db, printer.id, residual)
    return printer


async def _commission_printer(db, printer_id: int, residual: float):
    await asset_valuations.commission(
        db,
        Subject.printer(printer_id),
        new_price=residual,
        full_life=1000,
        worked=None,
        paid_price=residual,
        note=None,
        performer=NOBODY,
    )
    await db.commit()


async def _item(
    db, name: str, *, kind: str = "part", basis: str | None = None, separately: bool = False, life=None
) -> int:
    group = await spare_parts_catalog.create_group(
        db, name=name, unit="pcs", installable=True, characteristics=[], kind=kind, wear_basis=basis
    )
    item, _ = await spare_parts_catalog.find_or_create_item(db, group.id, manufacturer="Bambu", values={})
    if separately or life is not None:
        await spare_parts_catalog.edit_item(db, item, life_units=life, depreciate_separately=separately)
    await db.commit()
    return item.id


async def _receive(db, item_id: int, price: float, quantity: int = 1) -> None:
    await spare_parts_stock.receive(db, [ReceiptLine(item_id, quantity, price)], performer=NOBODY)
    await db.commit()


async def _install(db, item_id: int, *, printer_id=None, carrier=None, instance_id=None, replace=None, by=NOBODY):
    """An installation; ``by=BAMDUDE`` is the automatic one a printer's module report makes."""
    result = await spare_parts_stock.install(
        db,
        printer_id=printer_id,
        carrier_instance_id=carrier,
        item_id=item_id,
        instance_id=instance_id,
        place=None,
        downtime_record_id=None,
        performer=by,
        replace=replace,
    )
    await db.commit()
    return result.acts[-1]


async def _instance_of(db, item_id: int) -> int:
    return await db.scalar(
        select(SparePartInstance.id).where(SparePartInstance.item_id == item_id).order_by(SparePartInstance.id)
    )


async def _current(db, instance_id: int) -> SparePartInstallation:
    return await db.scalar(
        select(SparePartInstallation)
        .where(SparePartInstallation.instance_id == instance_id, SparePartInstallation.removed_at.is_(None))
        .execution_options(populate_existing=True)
    )


async def _residual(db, subject: Subject) -> float:
    rows = await asset_valuations.valuations(db, subject)
    latest = max(rows, key=lambda row: row.id)
    return round(asset_valuations.standing_at(latest, await asset_valuations.usage_now(db, subject)).residual_now, 6)


async def _line(db, act_id: int, instance_id: int) -> SparePartActLine:
    return await db.scalar(
        select(SparePartActLine)
        .where(SparePartActLine.act_id == act_id, SparePartActLine.instance_id == instance_id)
        .execution_options(populate_existing=True)
    )


async def _use(db, archive_factory, printer_id: int, instance_id: int, units: float, *, charged: bool) -> None:
    """A print's row for the instance: ``units`` in its group's basis (prints), with money when
    ``charged`` (by its newest valuation), else units only."""
    archive = await archive_factory(printer_id)
    valuation = await db.scalar(
        select(AssetValuation).where(AssetValuation.instance_id == instance_id).order_by(AssetValuation.id.desc())
    )
    db.add(
        PrintWearRow(
            archive_id=archive.id,
            instance_id=instance_id,
            subject_code="SPI-1",
            subject_name="test",
            basis="prints",
            units=units,
            amount=units if charged else None,
            rate=1.0 if charged else None,
            valuation_id=valuation.id if charged and valuation is not None else None,
        )
    )
    await db.commit()


async def test_first_install_adds_price_to_commissioned_printer(db_session, printer_factory):
    first = await _printer(printer_factory, db_session)
    second = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Nozzle")
    await _receive(db_session, nozzle, 12)
    act = await _install(db_session, nozzle, printer_id=first.id)
    instance_id = await _instance_of(db_session, nozzle)

    assert await _residual(db_session, Subject.printer(first.id)) == 812
    line = await _line(db_session, act.id, instance_id)
    assert (line.value_state, line.value_amount, line.value_printer_id) == ("added", 12, first.id)
    assert (await db_session.get(SparePartInstance, instance_id, populate_existing=True)).price_to_carrier

    here = await _current(db_session, instance_id)
    await spare_parts_stock.remove(db_session, here.id, Destination(kind="stock", reason="spare"), performer=NOBODY)
    await db_session.commit()
    await _install(db_session, nozzle, printer_id=first.id, instance_id=instance_id)
    assert await _residual(db_session, Subject.printer(first.id)) == 812

    here = await _current(db_session, instance_id)
    await spare_parts_stock.remove(
        db_session, here.id, Destination(kind="printer", printer_id=second.id, reason="moved"), performer=NOBODY
    )
    await db_session.commit()
    assert await _residual(db_session, Subject.printer(first.id)) == 812
    assert await _residual(db_session, Subject.printer(second.id)) == 800


async def test_price_waits_on_printer_without_life(db_session, printer_factory):
    """An automatic install (a module report) onto a carrier without life leaves the price waiting."""
    waiting = await _printer(printer_factory, db_session, residual=None)
    discarded = await _printer(printer_factory, db_session, residual=None)
    nozzle = await _item(db_session, "Nozzle")
    await _receive(db_session, nozzle, 12, quantity=2)
    act = await _install(db_session, nozzle, printer_id=waiting.id, by=BAMDUDE)
    first_id = await _instance_of(db_session, nozzle)
    line = await _line(db_session, act.id, first_id)
    assert (line.value_state, line.value_amount) == ("pending", 12)
    pending = await db_session.scalar(select(PendingCarrierPrice).where(PendingCarrierPrice.act_line_id == line.id))
    assert (pending.state, pending.amount, pending.printer_id) == ("pending", 12, waiting.id)

    await _commission_printer(db_session, waiting.id, 800)
    assert await _residual(db_session, Subject.printer(waiting.id)) == 812
    await db_session.refresh(pending)
    assert pending.state == "added"
    assert (await _line(db_session, act.id, first_id)).value_state == "added"
    assert (await db_session.get(SparePartInstance, first_id, populate_existing=True)).price_to_carrier

    other_act = await _install(db_session, nozzle, printer_id=discarded.id, by=BAMDUDE)
    other_line = await db_session.scalar(
        select(SparePartActLine).where(SparePartActLine.act_id == other_act.id, SparePartActLine.quantity == -1)
    )
    other = await db_session.scalar(select(PendingCarrierPrice).where(PendingCarrierPrice.act_line_id == other_line.id))
    await spare_parts_stock.discard_pending(db_session, other.id, performer=NOBODY)
    await db_session.commit()
    await _commission_printer(db_session, discarded.id, 800)
    assert await _residual(db_session, Subject.printer(discarded.id)) == 800
    await db_session.refresh(other)
    assert other.state == "discarded"
    with pytest.raises(StockRefusal) as twice:
        await spare_parts_stock.discard_pending(db_session, other.id, performer=NOBODY)
    assert twice.value.status == 409


async def test_a_manual_install_onto_a_carrier_without_life_routes_nothing(db_session, printer_factory):
    """A person may install without valuing the carrier: the form warned, the price reaches no print
    and stays in the repair costs -- nothing waits, nobody is told (spec §4; «потрібна дія» is the
    automatic install's, §2)."""
    printer = await _printer(printer_factory, db_session, residual=None)
    nozzle = await _item(db_session, "Nozzle")
    await _receive(db_session, nozzle, 12)
    act = await spare_parts_stock.install(
        db_session,
        printer_id=printer.id,
        item_id=nozzle,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
    )
    assert spare_parts_stock.needs_action_noted(db_session) == []
    await db_session.commit()
    instance_id = await _instance_of(db_session, nozzle)
    line = await _line(db_session, act.acts[-1].id, instance_id)
    assert (line.value_state, line.value_amount) == (None, None)
    assert await db_session.scalar(select(func.count()).select_from(PendingCarrierPrice)) == 0

    await _commission_printer(db_session, printer.id, 800)
    assert await _residual(db_session, Subject.printer(printer.id)) == 800
    assert not (await db_session.get(SparePartInstance, instance_id, populate_existing=True)).price_to_carrier


async def test_accessory_without_own_depreciation_passes_price(db_session, printer_factory):
    first = await _printer(printer_factory, db_session)
    second = await _printer(printer_factory, db_session)
    filters = await _item(db_session, "Filter", kind="accessory", basis="prints")
    cassette = await _item(db_session, "Carbon cassette")
    await _receive(db_session, filters, 0)
    await _receive(db_session, cassette, 10)
    await _install(db_session, filters, printer_id=first.id)
    filter_id = await _instance_of(db_session, filters)
    act = await _install(db_session, cassette, carrier=filter_id)
    cassette_id = await _instance_of(db_session, cassette)

    assert await _residual(db_session, Subject.printer(first.id)) == 810
    assert (await _line(db_session, act.id, cassette_id)).value_printer_id == first.id

    here = await _current(db_session, filter_id)
    await spare_parts_stock.remove(
        db_session, here.id, Destination(kind="printer", printer_id=second.id, reason="moved"), performer=NOBODY
    )
    await db_session.commit()
    assert await _residual(db_session, Subject.printer(first.id)) == 810
    assert await _residual(db_session, Subject.printer(second.id)) == 800


async def test_accessory_with_own_depreciation_takes_the_price(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    filters = await _item(db_session, "Filter", kind="accessory", basis="prints", separately=True, life=100)
    cassette = await _item(db_session, "Carbon cassette")
    await _receive(db_session, filters, 50)
    await _receive(db_session, cassette, 10)
    await _install(db_session, filters, printer_id=printer.id)
    filter_id = await _instance_of(db_session, filters)
    await _install(db_session, cassette, carrier=filter_id)

    assert await _residual(db_session, Subject.instance(filter_id)) == 60
    assert await _residual(db_session, Subject.printer(printer.id)) == 800


async def test_separate_item_commissions_itself_once(db_session, printer_factory, archive_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Hotend", basis="hours", separately=True, life=500)
    await _receive(db_session, nozzle, 40)
    act = await _install(db_session, nozzle, printer_id=printer.id)
    instance_id = await _instance_of(db_session, nozzle)

    (valuation,) = await asset_valuations.valuations(db_session, Subject.instance(instance_id))
    assert (valuation.kind, valuation.residual_value, valuation.remaining_life) == ("commission", 40, 500)
    assert (await _line(db_session, act.id, instance_id)).value_state is None
    assert await _residual(db_session, Subject.printer(printer.id)) == 800

    await spare_parts_stock.reverse(db_session, act.id, performer=NOBODY, note=None)
    await db_session.commit()
    assert await asset_valuations.valuations(db_session, Subject.instance(instance_id)) == []

    again = await _install(db_session, nozzle, printer_id=printer.id)
    (kept,) = await asset_valuations.valuations(db_session, Subject.instance(instance_id))
    db_session.add(
        PrintWearRow(
            archive_id=(await archive_factory(printer.id)).id,
            instance_id=instance_id,
            subject_code="SPI-1",
            subject_name="test",
            basis="hours",
            units=1,
            amount=0.08,
            rate=0.08,
            valuation_id=kept.id,
        )
    )
    await db_session.commit()
    await spare_parts_stock.reverse(db_session, again.id, performer=NOBODY, note=None)
    await db_session.commit()
    assert [v.id for v in await asset_valuations.valuations(db_session, Subject.instance(instance_id))] == [kept.id]

    await _install(db_session, nozzle, printer_id=printer.id)
    assert (
        await db_session.scalar(
            select(func.count()).select_from(AssetValuation).where(AssetValuation.instance_id == instance_id)
        )
        == 1
    )


async def test_separate_item_without_life_routes_nothing(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Hotend", basis="hours", separately=True)
    await _receive(db_session, nozzle, 40)
    act = await _install(db_session, nozzle, printer_id=printer.id)
    instance_id = await _instance_of(db_session, nozzle)
    assert await asset_valuations.valuations(db_session, Subject.instance(instance_id)) == []
    assert (await _line(db_session, act.id, instance_id)).value_state is None
    assert await _residual(db_session, Subject.printer(printer.id)) == 800


async def _worn(db, archive_factory, printer, item_id: int, *, used: float) -> tuple[int, SparePartAct]:
    """A new instance of ``item_id`` (price 40, life 40 prints) on ``printer``, worn ``used`` prints."""
    act = await _install(db, item_id, printer_id=printer.id)
    instance_id = await db.scalar(
        select(SparePartActLine.instance_id).where(SparePartActLine.act_id == act.id, SparePartActLine.quantity == -1)
    )
    await _use(db, archive_factory, printer.id, instance_id, used, charged=True)
    return instance_id, act


async def test_retire_remainder_default_and_as_loss(db_session, printer_factory, archive_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Nozzle", basis="prints", separately=True, life=40)
    await _receive(db_session, nozzle, 40, quantity=2)

    passed, _ = await _worn(db_session, archive_factory, printer, nozzle, used=10)
    assert await _residual(db_session, Subject.instance(passed)) == 30
    here = await _current(db_session, passed)
    retire = (
        await spare_parts_stock.remove(
            db_session, here.id, Destination(kind="retired", reason="worn out"), performer=NOBODY
        )
    ).acts[0]
    await db_session.commit()
    assert await _residual(db_session, Subject.printer(printer.id)) == 830
    line = await _line(db_session, retire.id, passed)
    assert (line.value_state, line.value_amount, line.usage_at) == ("added", 30, 10)

    lost, _ = await _worn(db_session, archive_factory, printer, nozzle, used=10)
    here = await _current(db_session, lost)
    loss = (
        await spare_parts_stock.remove(
            db_session, here.id, Destination(kind="retired", reason="bad batch", as_loss=True), performer=NOBODY
        )
    ).acts[0]
    await db_session.commit()
    assert await _residual(db_session, Subject.printer(printer.id)) == 830
    line = await _line(db_session, loss.id, lost)
    assert (line.value_state, line.value_amount) == ("loss", 30)


async def test_a_manual_retire_onto_a_carrier_without_life_is_a_loss(db_session, printer_factory, archive_factory):
    """A person retires a valued part from a printer with no life: its remainder reaches no print --
    a loss on the line, never a price waiting (the manual rule of §4, as an install's)."""
    printer = await _printer(printer_factory, db_session, residual=None)
    nozzle = await _item(db_session, "Nozzle", basis="prints", separately=True, life=40)
    await _receive(db_session, nozzle, 40)
    worn, _ = await _worn(db_session, archive_factory, printer, nozzle, used=10)
    here = await _current(db_session, worn)
    retire = (
        await spare_parts_stock.remove(
            db_session, here.id, Destination(kind="retired", reason="worn out"), performer=NOBODY
        )
    ).acts[0]
    assert spare_parts_stock.needs_action_noted(db_session) == []
    await db_session.commit()
    line = await _line(db_session, retire.id, worn)
    assert (line.value_state, line.value_amount) == ("loss", 30)
    assert await db_session.scalar(select(func.count()).select_from(PendingCarrierPrice)) == 0


async def test_shelf_write_off_of_a_valued_instance_is_a_loss(db_session, printer_factory, archive_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Nozzle", basis="prints", separately=True, life=40)
    await _receive(db_session, nozzle, 40)
    instance_id, _ = await _worn(db_session, archive_factory, printer, nozzle, used=10)
    here = await _current(db_session, instance_id)
    await spare_parts_stock.remove(db_session, here.id, Destination(kind="stock", reason="spare"), performer=NOBODY)
    await db_session.commit()
    act = (
        await spare_parts_stock.write_off(
            db_session, "loss", [OutLine(nozzle, instance_ids=(instance_id,))], performer=NOBODY, note="dropped"
        )
    ).acts[0]
    await db_session.commit()
    line = await _line(db_session, act.id, instance_id)
    assert (line.value_state, line.value_amount) == ("loss", 30)
    assert await _residual(db_session, Subject.printer(printer.id)) == 800


async def _replace_retired(db, printer, item_id: int, old: int, *, as_loss: bool = False) -> SparePartAct:
    here = await _current(db, old)
    return await _install(
        db,
        item_id,
        printer_id=printer.id,
        replace=(here.id, Destination(kind="retired", reason="worn out", as_loss=as_loss)),
    )


async def test_reversal_takes_residual_now(db_session, printer_factory, archive_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Nozzle", basis="prints", separately=True, life=40)
    await _receive(db_session, nozzle, 40, quantity=2)
    old, _ = await _worn(db_session, archive_factory, printer, nozzle, used=10)
    replacing = await _replace_retired(db_session, printer, nozzle, old)
    assert await _residual(db_session, Subject.printer(printer.id)) == 830
    await _use(db_session, archive_factory, printer.id, old, 10, charged=False)

    reversal = (await spare_parts_stock.reverse(db_session, replacing.id, performer=NOBODY, note=None)).acts[0]
    await db_session.commit()
    assert await _residual(db_session, Subject.printer(printer.id)) == 810
    assert (await _current(db_session, old)).printer_id == printer.id
    assert (await db_session.get(SparePartInstance, old, populate_existing=True)).state == "installed"
    assert await _residual(db_session, Subject.instance(old)) == 20
    line = await _line(db_session, reversal.id, old)
    assert (line.value_state, line.value_amount, line.value_printer_id) == ("removed", -20, printer.id)


async def test_reversal_reduces_loss(db_session, printer_factory, archive_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Nozzle", basis="prints", separately=True, life=40)
    await _receive(db_session, nozzle, 40, quantity=2)
    old, _ = await _worn(db_session, archive_factory, printer, nozzle, used=10)
    replacing = await _replace_retired(db_session, printer, nozzle, old, as_loss=True)
    await _use(db_session, archive_factory, printer.id, old, 10, charged=False)

    await spare_parts_stock.reverse(db_session, replacing.id, performer=NOBODY, note=None)
    await db_session.commit()
    total = await db_session.scalar(
        select(func.sum(SparePartActLine.value_amount)).where(
            SparePartActLine.instance_id == old, SparePartActLine.value_state == "loss"
        )
    )
    assert total == 10
    assert await _residual(db_session, Subject.printer(printer.id)) == 800


async def test_direct_reversal_of_a_loss_reduces_it(db_session, printer_factory, archive_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Nozzle", basis="prints", separately=True, life=40)
    await _receive(db_session, nozzle, 40)
    instance_id, _ = await _worn(db_session, archive_factory, printer, nozzle, used=10)
    here = await _current(db_session, instance_id)
    await spare_parts_stock.remove(db_session, here.id, Destination(kind="stock", reason="spare"), performer=NOBODY)
    await db_session.commit()
    loss = (
        await spare_parts_stock.write_off(
            db_session, "loss", [OutLine(nozzle, instance_ids=(instance_id,))], performer=NOBODY, note="lost"
        )
    ).acts[0]
    await db_session.commit()
    await spare_parts_stock.reverse(db_session, loss.id, performer=NOBODY, note=None)
    await db_session.commit()
    total = await db_session.scalar(
        select(func.sum(SparePartActLine.value_amount)).where(
            SparePartActLine.instance_id == instance_id, SparePartActLine.value_state == "loss"
        )
    )
    assert total == 0


async def test_reversal_takes_back_an_addition(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    nozzle = await _item(db_session, "Nozzle")
    await _receive(db_session, nozzle, 12)
    act = await _install(db_session, nozzle, printer_id=printer.id)
    instance_id = await _instance_of(db_session, nozzle)
    reversal = (await spare_parts_stock.reverse(db_session, act.id, performer=NOBODY, note=None)).acts[0]
    await db_session.commit()
    assert await _residual(db_session, Subject.printer(printer.id)) == 800
    assert not (await db_session.get(SparePartInstance, instance_id, populate_existing=True)).price_to_carrier
    line = await _line(db_session, reversal.id, instance_id)
    assert (line.value_state, line.value_amount) == ("removed", -12)


async def test_reversal_of_a_waiting_price_reverses_it(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session, residual=None)
    nozzle = await _item(db_session, "Nozzle")
    await _receive(db_session, nozzle, 12)
    act = await _install(db_session, nozzle, printer_id=printer.id, by=BAMDUDE)
    await spare_parts_stock.reverse(db_session, act.id, performer=NOBODY, note=None)
    await db_session.commit()
    pending = await db_session.scalar(select(PendingCarrierPrice))
    assert pending.state == "reversed"
    await _commission_printer(db_session, printer.id, 800)
    assert await _residual(db_session, Subject.printer(printer.id)) == 800


async def test_receiver_gone_refuses_reversal(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    filters = await _item(db_session, "Filter", kind="accessory", basis="prints", separately=True, life=100)
    cassette = await _item(db_session, "Carbon cassette")
    await _receive(db_session, filters, 50)
    await _receive(db_session, cassette, 10)
    await _install(db_session, filters, printer_id=printer.id)
    filter_id = await _instance_of(db_session, filters)
    act = await _install(db_session, cassette, carrier=filter_id)

    here = await _current(db_session, filter_id)
    await spare_parts_stock.remove(db_session, here.id, Destination(kind="retired", reason="broken"), performer=NOBODY)
    await db_session.commit()
    assert await _residual(db_session, Subject.printer(printer.id)) == 860
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db_session, act.id, performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (409, "act_effect_changed")


async def test_deleted_printer_discards_pending(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session, residual=None)
    nozzle = await _item(db_session, "Nozzle")
    ams = await _item(db_session, "AMS", kind="ams")
    await _receive(db_session, nozzle, 12)
    await _receive(db_session, ams, 300)
    await _install(db_session, nozzle, printer_id=printer.id, by=BAMDUDE)
    await _install(db_session, ams, printer_id=printer.id, by=BAMDUDE)
    ams_id = await _instance_of(db_session, ams)

    from datetime import datetime, timezone

    await spare_parts_stock.forget_printer(db_session, printer.id, at=datetime.now(timezone.utc), performer=NOBODY)
    await db_session.commit()
    rows = list((await db_session.execute(select(PendingCarrierPrice))).scalars())
    assert [(row.state, row.printer_id) for row in rows] == [("discarded", None), ("discarded", None)]
    assert (await db_session.get(SparePartInstance, ams_id, populate_existing=True)).state == "used"
    assert (
        await db_session.scalar(
            select(func.count()).select_from(SparePartActLine).where(SparePartActLine.value_printer_id == printer.id)
        )
        == 0
    )


async def test_switched_off_routes_no_money(db_session, printer_factory):
    printer = await _printer(printer_factory, db_session)
    setting = await db_session.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    setting.value = "false"
    await db_session.commit()
    nozzle = await _item(db_session, "Nozzle")
    await _receive(db_session, nozzle, 12)
    act = await _install(db_session, nozzle, printer_id=printer.id)
    assert await _residual(db_session, Subject.printer(printer.id)) == 800
    assert (await _line(db_session, act.id, await _instance_of(db_session, nozzle))).value_state is None


async def test_a_commission_with_the_switch_off_takes_no_waiting_price(db_session, printer_factory):
    """Money is routed only while «Extended maintenance» is on: a printer valued with it off leaves
    the prices that wait on it waiting, for when it is back on."""
    printer = await _printer(printer_factory, db_session, residual=None)
    printer_id = printer.id
    nozzle = await _item(db_session, "Nozzle")
    await _receive(db_session, nozzle, 12)
    await _install(db_session, nozzle, printer_id=printer_id, by=BAMDUDE)
    setting = await db_session.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    setting.value = "false"
    await db_session.commit()

    await _commission_printer(db_session, printer_id, 800)

    assert await _residual(db_session, Subject.printer(printer_id)) == 800
    pending = await db_session.scalar(select(PendingCarrierPrice))
    assert pending.state == "pending"
