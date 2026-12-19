"""Accessories on the stock: serials, parts inside an accessory, the AMS unit and the nozzle
(spec equipment-wear §2, §3, §8).

A receipt of an accessory gives each unit its serial, normalised and unique among the instances
that are not retired. A new instance with a serial is installed by name, with its own batch's
price (the FIFO exception); one without a serial is still taken oldest first. A part may stand in
an accessory: its printer is the accessory's printer now, and it has no printer hours of its own.
An installation of an AMS may name its unit; any installation on a printer may name its nozzle.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.spare_parts_stock import SparePartActLine, SparePartInstallation, SparePartInstance
from backend.app.services import spare_parts_catalog, spare_parts_stock
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import Destination, OutLine, ReceiptLine, StockRefusal
from backend.app.utils.accessory_serial import normalise_serial

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _item(db, name: str, *, kind: str, basis: str | None = None) -> int:
    group = await spare_parts_catalog.create_group(
        db, name=name, unit="pcs", installable=True, characteristics=[], kind=kind, wear_basis=basis
    )
    item, _ = await spare_parts_catalog.find_or_create_item(db, group.id, manufacturer="Bambu", values={})
    await db.commit()
    return item.id


async def _instances(db, item_id: int) -> list[SparePartInstance]:
    return list(
        (
            await db.execute(
                select(SparePartInstance)
                .where(SparePartInstance.item_id == item_id)
                .order_by(SparePartInstance.id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )


async def _install(db, *, item_id: int, printer_id: int | None = None, **kwargs):
    return await spare_parts_stock.install(
        db,
        printer_id=printer_id,
        item_id=item_id,
        instance_id=kwargs.pop("instance_id", None),
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
        **kwargs,
    )


async def _current(db, instance_id: int) -> SparePartInstallation:
    return await db.scalar(
        select(SparePartInstallation)
        .where(SparePartInstallation.instance_id == instance_id, SparePartInstallation.removed_at.is_(None))
        .execution_options(populate_existing=True)
    )


async def test_normalise_serial():
    assert normalise_serial(" abc1 ") == "ABC1"
    assert normalise_serial("   ") is None
    assert normalise_serial(None) is None


async def test_receipt_creates_serialled_instances(db_session):
    ams = await _item(db_session, "AMS", kind="ams", basis="grams")
    await spare_parts_stock.receive(
        db_session, [ReceiptLine(ams, 2, 300, serials=(" abc1 ", "ABC2"))], performer=NOBODY
    )
    await db_session.commit()
    first, second = await _instances(db_session, ams)
    assert (first.serial, second.serial) == ("ABC1", "ABC2")
    first_id = first.id

    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300, serials=("abc1",))], performer=NOBODY)
    assert (refused.value.status, refused.value.code) == (409, "serial_taken")
    await db_session.rollback()

    await spare_parts_stock.write_off(
        db_session, "loss", [OutLine(ams, instance_ids=(first_id,))], performer=NOBODY, note="broken"
    )
    await db_session.commit()
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 310, serials=("abc1",))], performer=NOBODY)
    await db_session.commit()
    assert [i.serial for i in await _instances(db_session, ams)] == ["ABC1", "ABC2", "ABC1"]


async def test_receipt_serials_are_checked(db_session):
    ams = await _item(db_session, "AMS", kind="ams")
    nozzle = await _item(db_session, "Nozzle", kind="part")
    with pytest.raises(StockRefusal) as twice:
        await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 2, 300, serials=("A", " a"))], performer=NOBODY)
    assert twice.value.code == "serial_taken"
    with pytest.raises(StockRefusal) as too_many:
        await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300, serials=("A", "B"))], performer=NOBODY)
    assert (too_many.value.status, too_many.value.code) == (422, "serials_count")
    with pytest.raises(StockRefusal) as part:
        await spare_parts_stock.receive(db_session, [ReceiptLine(nozzle, 1, 30, serials=("N1",))], performer=NOBODY)
    assert (part.value.status, part.value.code) == (422, "serial_not_accessory")


async def test_new_instance_by_name_when_serialled(db_session, printer_factory):
    printer = await printer_factory()
    ams = await _item(db_session, "AMS", kind="ams")
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300, serials=("OLD",))], performer=NOBODY)
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 320, serials=("NEW",))], performer=NOBODY)
    await db_session.commit()
    _old, newer = await _instances(db_session, ams)

    result = await _install(db_session, item_id=ams, printer_id=printer.id, instance_id=newer.id)
    await db_session.commit()
    assert (await _current(db_session, newer.id)).printer_id == printer.id
    line = await db_session.scalar(select(SparePartActLine).where(SparePartActLine.act_id == result.acts[0].id))
    assert line.amount == -320

    filters = await _item(db_session, "Filter", kind="accessory")
    await spare_parts_stock.receive(db_session, [ReceiptLine(filters, 1, 50)], performer=NOBODY)
    await db_session.commit()
    (unserialled,) = await _instances(db_session, filters)
    with pytest.raises(StockRefusal) as refused:
        await _install(db_session, item_id=filters, printer_id=printer.id, instance_id=unserialled.id)
    assert (refused.value.status, refused.value.code) == (422, "new_by_fifo")


async def test_oldest_first_never_takes_a_serialled_unit(db_session, printer_factory):
    """FIFO is for the units without a serial: «the oldest new» never picks a serialled one,
    else a person who fitted the newer AMS would get the older one on the printer – a phantom
    no report removes – and the report would install the right one and route its price again."""
    from backend.app.models.settings import Settings

    db_session.add(Settings(key="extended_maintenance_enabled", value="true"))
    printer_id = (await printer_factory()).id
    ams = await _item(db_session, "AMS", kind="ams")
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300, serials=("SN-A",))], performer=NOBODY)
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 290)], performer=NOBODY)
    await db_session.commit()
    serialled_id, plain_id = (i.id for i in await _instances(db_session, ams))

    preview = await spare_parts_stock.preview_money(db_session, item_id=ams, printer_id=printer_id)
    assert preview.amount == 290
    await _install(db_session, item_id=ams, printer_id=printer_id)
    await db_session.commit()
    assert (await _current(db_session, plain_id)).printer_id == printer_id
    assert {i.id: i.state for i in await _instances(db_session, ams)}[serialled_id] == "new"

    with pytest.raises(StockRefusal) as refused:
        await _install(db_session, item_id=ams, printer_id=printer_id)
    assert (refused.value.status, refused.value.code) == (409, "new_by_serial")
    await db_session.rollback()
    assert (await spare_parts_stock.preview_money(db_session, item_id=ams, printer_id=printer_id)).route == "none"


async def test_part_on_accessory_moves_with_it(db_session, printer_factory):
    first, second = await printer_factory(), await printer_factory()
    filters = await _item(db_session, "Filter", kind="accessory", basis="prints")
    cassette = await _item(db_session, "Carbon cassette", kind="part", basis="prints")
    await spare_parts_stock.receive(
        db_session, [ReceiptLine(filters, 1, 50), ReceiptLine(cassette, 1, 10)], performer=NOBODY
    )
    await _install(db_session, item_id=filters, printer_id=first.id)
    await db_session.commit()
    (filter_instance,) = await _instances(db_session, filters)
    await _install(db_session, item_id=cassette, carrier_instance_id=filter_instance.id)
    await db_session.commit()
    (cassette_instance,) = await _instances(db_session, cassette)
    inside = await _current(db_session, cassette_instance.id)
    assert (inside.printer_id, inside.carrier_instance_id) == (None, filter_instance.id)
    assert await spare_parts_stock.carrier_printer(db_session, inside) == first.id
    assert (await spare_parts_stock.instance_hours(db_session, [cassette_instance.id]))[cassette_instance.id] == 0

    on_first = await _current(db_session, filter_instance.id)
    await spare_parts_stock.remove(
        db_session, on_first.id, Destination(kind="printer", printer_id=second.id, reason="moved"), performer=NOBODY
    )
    await db_session.commit()
    assert await spare_parts_stock.carrier_printer(db_session, await _current(db_session, cassette_instance.id)) == (
        second.id
    )

    on_second = await _current(db_session, filter_instance.id)
    await spare_parts_stock.remove(
        db_session, on_second.id, Destination(kind="stock", reason="spare"), performer=NOBODY
    )
    await db_session.commit()
    assert await spare_parts_stock.carrier_printer(db_session, await _current(db_session, cassette_instance.id)) is None


async def test_a_carrier_is_a_live_accessory_and_takes_parts(db_session, printer_factory):
    printer = await printer_factory()
    nozzle = await _item(db_session, "Nozzle", kind="part")
    ams = await _item(db_session, "AMS", kind="ams")
    await spare_parts_stock.receive(
        db_session, [ReceiptLine(nozzle, 2, 30), ReceiptLine(ams, 2, 300)], performer=NOBODY
    )
    await db_session.commit()
    holder, _spare = await _instances(db_session, nozzle)
    with pytest.raises(StockRefusal) as part_carrier:
        await _install(db_session, item_id=nozzle, carrier_instance_id=holder.id)
    assert (part_carrier.value.status, part_carrier.value.code) == (422, "carrier_not_accessory")

    carrier, _other = await _instances(db_session, ams)
    with pytest.raises(StockRefusal) as accessory_inside:
        await _install(db_session, item_id=ams, carrier_instance_id=carrier.id)
    assert (accessory_inside.value.status, accessory_inside.value.code) == (422, "carrier_takes_parts")

    with pytest.raises(StockRefusal) as both:
        await _install(db_session, item_id=nozzle, printer_id=printer.id, carrier_instance_id=carrier.id)
    assert both.value.status == 422
    with pytest.raises(StockRefusal) as neither:
        await _install(db_session, item_id=nozzle)
    assert neither.value.status == 422


async def test_a_carrier_outside_the_scope_is_not_found(db_session, printer_factory):
    mine, theirs = await printer_factory(), await printer_factory()
    filters = await _item(db_session, "Filter", kind="accessory")
    cassette = await _item(db_session, "Carbon cassette", kind="part")
    await spare_parts_stock.receive(
        db_session, [ReceiptLine(filters, 1, 50), ReceiptLine(cassette, 1, 10)], performer=NOBODY
    )
    await _install(db_session, item_id=filters, printer_id=theirs.id)
    await db_session.commit()
    (filter_instance,) = await _instances(db_session, filters)
    with pytest.raises(StockRefusal) as refused:
        await _install(db_session, item_id=cassette, carrier_instance_id=filter_instance.id, scope=frozenset({mine.id}))
    assert refused.value.status == 404


async def test_ams_unit_and_nozzle_fields(db_session, printer_factory):
    printer = await printer_factory()
    ams = await _item(db_session, "AMS", kind="ams")
    nozzle = await _item(db_session, "Nozzle", kind="part", basis="hours")
    filters = await _item(db_session, "Filter", kind="accessory")
    await spare_parts_stock.receive(
        db_session,
        [ReceiptLine(ams, 1, 300), ReceiptLine(nozzle, 2, 30), ReceiptLine(filters, 1, 50)],
        performer=NOBODY,
    )
    await _install(db_session, item_id=ams, printer_id=printer.id, ams_unit=1)
    await _install(db_session, item_id=nozzle, printer_id=printer.id, nozzle="extruder:1")
    await db_session.commit()
    (ams_instance,) = await _instances(db_session, ams)
    nozzle_instance, _spare = await _instances(db_session, nozzle)
    assert (await _current(db_session, ams_instance.id)).ams_unit == 1
    assert (await _current(db_session, nozzle_instance.id)).nozzle == "extruder:1"

    with pytest.raises(StockRefusal) as not_ams:
        await _install(db_session, item_id=filters, printer_id=printer.id, ams_unit=0)
    assert (not_ams.value.status, not_ams.value.code) == (422, "ams_unit_not_ams")
    with pytest.raises(StockRefusal) as bad_nozzle:
        await _install(db_session, item_id=nozzle, printer_id=printer.id, nozzle="left")
    assert (bad_nozzle.value.status, bad_nozzle.value.code) == (422, "nozzle_invalid")


async def test_before_tracking_takes_a_serial(db_session, printer_factory):
    printer = await printer_factory()
    ams = await _item(db_session, "AMS", kind="ams")
    await spare_parts_stock.install_before_tracking(
        db_session,
        printer_id=printer.id,
        item_id=ams,
        installed_at=None,
        hours_at_install=None,
        place=None,
        label=None,
        serial=" s1 ",
        performer=NOBODY,
    )
    await db_session.commit()
    (instance,) = await _instances(db_session, ams)
    assert instance.serial == "S1"
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300, serials=("s1",))], performer=NOBODY)
    assert refused.value.code == "serial_taken"


async def test_a_reversal_never_revives_a_taken_serial(db_session):
    ams = await _item(db_session, "AMS", kind="ams")
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300, serials=("X1",))], performer=NOBODY)
    await db_session.commit()
    (lost,) = await _instances(db_session, ams)
    loss = await spare_parts_stock.write_off(
        db_session, "loss", [OutLine(ams, instance_ids=(lost.id,))], performer=NOBODY, note="lost"
    )
    await db_session.commit()
    await spare_parts_stock.receive(db_session, [ReceiptLine(ams, 1, 300, serials=("X1",))], performer=NOBODY)
    await db_session.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db_session, loss.acts[0].id, performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (409, "serial_taken")


async def test_a_groups_kind_holds_while_its_units_stand_or_carry_serials(db_session, printer_factory):
    """A part that became an accessory on a printer, an accessory that became a part with parts in
    it or a serial on it: the kind of a group changes only while none of its units is placed or
    named by a serial."""
    from backend.app.models.spare_parts import SparePartGroup, SparePartItem
    from backend.app.services.spare_parts_catalog import CatalogRefusal

    printer = await printer_factory()
    filters = await _item(db_session, "Filter", kind="accessory", basis="prints")
    await spare_parts_stock.receive(db_session, [ReceiptLine(filters, 1, 50)], performer=NOBODY)
    await _install(db_session, item_id=filters, printer_id=printer.id)
    await db_session.commit()
    group_id = await db_session.scalar(select(SparePartItem.group_id).where(SparePartItem.id == filters))

    async def change(kind: str):
        group = await db_session.get(SparePartGroup, group_id, populate_existing=True)
        return await spare_parts_catalog.edit_group(db_session, group, kind=kind)

    with pytest.raises(CatalogRefusal) as placed:
        await change("part")
    assert placed.value.code == "group_kind_in_use"
    await db_session.rollback()

    (unit,) = await _instances(db_session, filters)
    unit_id = unit.id
    on_printer = await _current(db_session, unit_id)
    await spare_parts_stock.remove(
        db_session, on_printer.id, Destination(kind="stock", reason="spare"), performer=NOBODY
    )
    await spare_parts_stock.set_serial(db_session, unit_id, "FLT-1")
    await db_session.commit()
    with pytest.raises(CatalogRefusal) as named:
        await change("part")
    assert named.value.code == "group_kind_in_use"
    await db_session.rollback()

    await spare_parts_stock.set_serial(db_session, unit_id, None)
    await db_session.commit()
    assert (await change("part")).kind == "part"
