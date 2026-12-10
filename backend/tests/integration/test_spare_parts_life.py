"""Service life and repair cost — readers of the spare-parts stock (stage В).

A part's life is the hours of the instances that wore out on a printer: retired from it, not lost,
issued, missing at an inventory or retired from the shelf. Its hours count those before tracking.
A repair's cost is what its installs and write-offs took out of the stock's value: a used part
costs nothing, a reversed act and its reversal count nothing, the period is the act's date, and the
printer scope narrows it. A consumable's last replacement on a printer is its newest repair act
there that stands.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from backend.app.models.printer import Printer
from backend.app.models.spare_parts_stock import SparePartAct, SparePartInstallation, SparePartInstance
from backend.app.services import spare_parts_catalog, spare_parts_stock
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import CountLine, Destination, OutLine, ReceiptLine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _group(db, name: str, *, installable: bool, unit: str = "pcs"):
    group = await spare_parts_catalog.create_group(
        db, name=name, unit=unit, installable=installable, characteristics=[("Size", True)]
    )
    await db.commit()
    return group


async def _item(db, group, manufacturer: str = "Bambu", value: str = "0.4"):
    characteristic = (await spare_parts_catalog._characteristics(db, group.id))[0]
    item, _ = await spare_parts_catalog.find_or_create_item(
        db, group.id, manufacturer=manufacturer, values={characteristic.id: value}
    )
    await db.commit()
    return item


async def _set_hours(db, printer: Printer, hours: float) -> None:
    printer.runtime_seconds = int(hours * 3600)
    printer.print_hours_offset = 0
    await db.commit()


async def _receive(db, item, quantity, price):
    await spare_parts_stock.receive(db, [ReceiptLine(item.id, quantity, price)], performer=NOBODY)
    await db.commit()


async def _install(db, printer, item, **kwargs):
    kwargs.setdefault("instance_id", None)
    result = await spare_parts_stock.install(
        db, printer_id=printer.id, item_id=item.id, place=None, downtime_record_id=None, performer=NOBODY, **kwargs
    )
    await db.commit()
    return result.acts[0]


async def _current(db, printer: Printer) -> SparePartInstallation:
    query = select(SparePartInstallation).where(
        SparePartInstallation.printer_id == printer.id, SparePartInstallation.removed_at.is_(None)
    )
    return (await db.execute(query)).scalar_one()


async def _used_instance(db, item) -> int:
    query = select(SparePartInstance.id).where(SparePartInstance.item_id == item.id, SparePartInstance.state == "used")
    return (await db.execute(query)).scalar_one()


async def _remove(db, printer, destination: Destination):
    installation = await _current(db, printer)
    act = await spare_parts_stock.remove(db, installation.id, destination, performer=NOBODY)
    await db.commit()
    return installation, act


async def _repair(db, item, quantity, printer=None):
    result = await spare_parts_stock.write_off(
        db,
        "repair",
        [OutLine(item.id, quantity=quantity)],
        performer=NOBODY,
        note=None,
        printer_id=printer.id if printer is not None else None,
    )
    await db.commit()
    return result.acts[0]


async def _reverse(db, act):
    result = await spare_parts_stock.reverse(db, act.id, performer=NOBODY, note="typo")
    await db.commit()
    return result.acts[0]


async def test_mean_life_counts_parts_retired_from_a_printer(db_session, printer_factory):
    db = db_session
    nozzle = await _item(db, await _group(db, "Nozzles", installable=True))
    await _receive(db, nozzle, 3, 100.0)
    printers = [await printer_factory(name=name) for name in ("A", "B", "C")]
    for printer in printers:
        await _set_hours(db, printer, 0)
        await _install(db, printer, nozzle)
    for printer, hours in zip(printers, (100, 200, 300), strict=True):
        await _set_hours(db, printer, hours)
    await _remove(db, printers[0], Destination(kind="retired", reason="worn"))
    await _remove(db, printers[1], Destination(kind="retired", reason="clogged"))

    life = (await spare_parts_stock.item_life(db, [nozzle.id]))[nozzle.id]

    assert life == spare_parts_stock.ItemLife(retired=2, mean_hours=150, on_printers=1)


async def test_parts_that_went_without_wearing_out_are_not_counted(db_session, printer_factory):
    db = db_session
    hotend = await _item(db, await _group(db, "Hotends", installable=True))
    await _receive(db, hotend, 4, 450.0)
    query = select(SparePartInstance.id).where(SparePartInstance.item_id == hotend.id)
    instances = sorted((await db.execute(query)).scalars().all())
    printer = await printer_factory(name="A")
    await _set_hours(db, printer, 0)

    # Lost, issued, missing at an inventory — never on a printer.
    await spare_parts_stock.write_off(
        db, "loss", [OutLine(hotend.id, instance_ids=(instances[0],))], performer=NOBODY, note="dropped"
    )
    await spare_parts_stock.write_off(
        db,
        "issue",
        [OutLine(hotend.id, instance_ids=(instances[1],))],
        performer=NOBODY,
        note="lent",
        recipient="Workshop B",
    )
    await spare_parts_stock.inventory(
        db, [CountLine(hotend.id, missing_instance_ids=(instances[2],))], performer=NOBODY, note=None
    )
    await db.commit()
    # Retired from the shelf: it ran on a printer, came back to stock as used, then was lost.
    await _install(db, printer, hotend)  # the last new one, instances[3]
    await _set_hours(db, printer, 80)
    await _remove(db, printer, Destination(kind="stock", reason="spare"))
    await spare_parts_stock.write_off(
        db, "loss", [OutLine(hotend.id, instance_ids=(instances[3],))], performer=NOBODY, note="lost"
    )
    await db.commit()

    life = (await spare_parts_stock.item_life(db, [hotend.id]))[hotend.id]

    assert life == spare_parts_stock.ItemLife(retired=0, mean_hours=None, on_printers=0)


async def test_hours_before_tracking_count_in_the_life(db_session, printer_factory):
    db = db_session
    hotend = await _item(db, await _group(db, "Hotends", installable=True))
    printer = await printer_factory(name="A")
    await _set_hours(db, printer, 500)
    await spare_parts_stock.install_before_tracking(
        db,
        printer_id=printer.id,
        item_id=hotend.id,
        installed_at=datetime(2026, 10, 1),
        hours_at_install=None,
        prior_hours=40,
        place=None,
        label=None,
        performer=NOBODY,
    )
    await db.commit()
    await _set_hours(db, printer, 560)
    await _remove(db, printer, Destination(kind="retired", reason="worn"))

    life = (await spare_parts_stock.item_life(db, [hotend.id]))[hotend.id]

    assert (life.retired, life.mean_hours) == (1, 100)


async def test_life_rows_order_by_mean_life_and_skip_consumables(db_session, printer_factory):
    db = db_session
    hotends = await _group(db, "Hotends", installable=True)
    short = await _item(db, hotends, manufacturer="Alpha")
    long = await _item(db, hotends, manufacturer="Beta")
    unworn = await _item(db, hotends, manufacturer="Gamma")
    grease = await _item(db, await _group(db, "Grease", installable=False, unit="g"))
    await _receive(db, grease, 10, 1.0)
    printer = await printer_factory(name="A")
    for item, hours in ((short, 50), (long, 300)):
        await _receive(db, item, 1, 100.0)
        await _set_hours(db, printer, 0)
        await _install(db, printer, item)
        await _set_hours(db, printer, hours)
        await _remove(db, printer, Destination(kind="retired", reason="worn"))
    await _receive(db, unworn, 1, 100.0)

    rows, total = await spare_parts_stock.life_rows(db, group_id=None, q=None)

    assert total == 3
    assert [(view.item.id, life.mean_hours) for view, life in rows] == [
        (long.id, 300),
        (short.id, 50),
        (unworn.id, None),
    ]
    page, total = await spare_parts_stock.life_rows(db, group_id=hotends.id, q=None, limit=1, offset=1)
    assert total == 3 and [view.item.id for view, _life in page] == [short.id]


async def test_repair_cost_leaves_out_reversed_used_and_outside_the_period(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="A")
    await _set_hours(db, printer, 0)
    hotend = await _item(db, await _group(db, "Hotends", installable=True))
    grease = await _item(db, await _group(db, "Grease", installable=False, unit="g"))
    await _receive(db, hotend, 1, 450.0)
    await _receive(db, grease, 100, 0.5)

    early = await _repair(db, grease, 10, printer)  # 5.0, dated before the period below
    await db.execute(update(SparePartAct).where(SparePartAct.id == early.id).values(occurred_at=datetime(2026, 1, 1)))
    await db.commit()
    await _install(db, printer, hotend)  # a new part: 450.0
    await _remove(db, printer, Destination(kind="stock", reason="spare"))
    await _install(db, printer, hotend, instance_id=await _used_instance(db, hotend))  # used: no amount
    reversed_ = await _repair(db, grease, 4, printer)  # 2.0, reversed
    await _reverse(db, reversed_)
    await _repair(db, grease, 6)  # 3.0, no printer

    costs = await spare_parts_stock.repair_costs(db, since=datetime(2026, 6, 1), until=None, scope=None)

    assert sorted((c.printer_id or 0, c.downtime_record_id, c.amount) for c in costs) == [
        (0, None, 3.0),
        (printer.id, None, 450.0),
    ]
    everything = await spare_parts_stock.repair_costs(db, since=None, until=None, scope=None)
    assert sum(c.amount for c in everything) == 458.0
    nothing = await spare_parts_stock.repair_costs(
        db, since=datetime(2026, 6, 1), until=datetime(2026, 6, 2), scope=None
    )
    assert nothing == []


async def test_repair_cost_follows_the_printer_scope(db_session, printer_factory):
    db = db_session
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    grease = await _item(db, await _group(db, "Grease", installable=False, unit="g"))
    await _receive(db, grease, 100, 1.0)
    await _repair(db, grease, 2, a)
    await _repair(db, grease, 3, b)
    await _repair(db, grease, 4)

    costs = await spare_parts_stock.repair_costs(db, since=None, until=None, scope=frozenset({a.id}))

    assert sorted((c.printer_id or 0, c.amount) for c in costs) == [(0, 4.0), (a.id, 2.0)]


async def test_last_repair_per_consumable_group(db_session, printer_factory):
    db = db_session
    a = await printer_factory(name="A")
    b = await printer_factory(name="B")
    await _set_hours(db, a, 0)
    belts = await _group(db, "Belts", installable=False, unit="pcs")
    ptfe = await _group(db, "PTFE tubes", installable=False, unit="m")
    belt = await _item(db, belts)
    tube = await _item(db, ptfe)
    hotend = await _item(db, await _group(db, "Hotends", installable=True))
    for item in (belt, tube):
        await _receive(db, item, 20, 1.0)
    await _receive(db, hotend, 1, 450.0)

    await _repair(db, belt, 1, a)
    newer_belt = await _repair(db, belt, 2, a)
    older_tube = await _repair(db, tube, 1, a)
    await _reverse(db, await _repair(db, tube, 3, a))
    await _install(db, a, hotend)
    await _repair(db, belt, 5, b)

    repairs = await spare_parts_stock.last_repairs(db, a.id)

    assert [(r.group_id, r.act_id, r.quantity, r.unit) for r in repairs] == [
        (belts.id, newer_belt.id, 2, "pcs"),
        (ptfe.id, older_tube.id, 1, "m"),
    ]
    assert repairs[0].group_name == "Belts" and repairs[0].item_name.startswith("Belts")
    assert repairs[0].act_code.startswith("SA-")
    assert repairs[0].occurred_at - newer_belt.occurred_at < timedelta(seconds=1)
