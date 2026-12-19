"""An accessory's or a part's usage counter, its seed and the item's learned life (spec equipment-wear §1, §4).

The counter of an instance of a group with a basis is the seed (when it was seeded in that basis)
plus the units of its print rows in that basis; a row a Git restore brought back is history and
counts nothing. A group's basis changes only while nothing is counted in it (no valuation, no row
with units); the change seeds again by the new basis -- hours from the instance's hours, without the
hours of prints whose rows are still to come; prints and grams from zero. An item's learned life is
the mean usage of at least three of its instances that wore out on a carrier, never a loss.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select, update

from backend.app.models.asset_valuation import AssetValuation
from backend.app.models.print_wear_row import PrintWearRow
from backend.app.models.printer import Printer
from backend.app.models.spare_parts_stock import SparePartActLine, SparePartInstallation, SparePartInstance
from backend.app.services import asset_usage, spare_parts_catalog, spare_parts_stock
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_catalog import CatalogRefusal
from backend.app.services.spare_parts_stock import Destination, ReceiptLine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

HOUR = 3600


async def _hours(db, printer: Printer, hours: float) -> None:
    printer.runtime_seconds = int(hours * HOUR)
    printer.print_hours_offset = 0
    await db.commit()


async def _item(db, *, name: str = "AMS", basis: str | None = None):
    group = await spare_parts_catalog.create_group(
        db, name=name, unit="pcs", installable=True, characteristics=[("Model", False)], wear_basis=basis
    )
    characteristic = (await spare_parts_catalog._characteristics(db, group.id))[0]
    item, _ = await spare_parts_catalog.find_or_create_item(
        db, group.id, manufacturer="Bambu", values={characteristic.id: name}
    )
    await db.commit()
    return group, item


async def _installed(db, printer: Printer, item) -> int:
    await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, 100)], performer=NOBODY)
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
    return await db.scalar(
        select(SparePartInstallation.instance_id).where(
            SparePartInstallation.printer_id == printer.id, SparePartInstallation.removed_at.is_(None)
        )
    )


async def _row(db, archive_id: int, instance_id: int, units: float, *, basis="hours", restored=False) -> None:
    db.add(
        PrintWearRow(
            archive_id=archive_id,
            instance_id=instance_id,
            subject_code="SI-0001",
            subject_name="AMS",
            basis=basis,
            units=units,
            restored=restored,
        )
    )
    await db.commit()


async def _instance(db, instance_id: int) -> SparePartInstance:
    return (
        await db.execute(
            select(SparePartInstance)
            .where(SparePartInstance.id == instance_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def test_counter_is_rows_plus_seed(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    group, item = await _item(db_session, basis="hours")
    instance_id = await _installed(db_session, printer, item)
    instance = await _instance(db_session, instance_id)
    instance.usage_seed, instance.usage_basis = 10, "hours"
    await db_session.commit()
    archives = [await archive_factory(printer.id) for _ in range(5)]
    await _row(db_session, archives[0].id, instance_id, 2.5)
    await _row(db_session, archives[1].id, instance_id, 1.5)
    await _row(db_session, archives[2].id, instance_id, 5, restored=True)  # history, not usage
    await _row(db_session, archives[3].id, instance_id, 7, basis="grams")  # another basis

    assert await asset_usage.usage_of(db_session, [instance_id]) == {instance_id: 14}

    # A seed of another basis counts nothing; a group without basis has no counter.
    instance.usage_basis = "prints"
    await db_session.commit()
    assert await asset_usage.usage_of(db_session, [instance_id]) == {instance_id: 4}
    group.wear_basis = None
    await db_session.commit()
    assert await asset_usage.usage_of(db_session, [instance_id]) == {}


async def test_basis_change_reseeds(db_session, printer_factory):
    printer = await printer_factory()
    await _hours(db_session, printer, 10)
    group, item = await _item(db_session)
    instance_id = await _installed(db_session, printer, item)
    await _hours(db_session, printer, 40)  # thirty hours on the printer

    await spare_parts_catalog.edit_group(db_session, group, wear_basis="hours")
    await db_session.commit()
    instance = await _instance(db_session, instance_id)
    assert (instance.usage_seed, instance.usage_basis) == (30, "hours")

    await spare_parts_catalog.edit_group(db_session, group, wear_basis="prints")
    await db_session.commit()
    instance = await _instance(db_session, instance_id)
    assert (instance.usage_seed, instance.usage_basis) == (0, "prints")

    await spare_parts_catalog.edit_group(db_session, group, wear_basis="hours")
    await db_session.commit()
    instance = await _instance(db_session, instance_id)
    assert (instance.usage_seed, instance.usage_basis) == (30, "hours")
    assert await asset_usage.usage_of(db_session, [instance_id]) == {instance_id: 30}

    await spare_parts_catalog.edit_group(db_session, group, wear_basis=None)
    await db_session.commit()
    instance = await _instance(db_session, instance_id)
    assert (instance.usage_seed, instance.usage_basis) == (None, None)


async def test_basis_change_refused_in_use(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    group, item = await _item(db_session, basis="hours")
    instance_id = await _installed(db_session, printer, item)
    instance = await _instance(db_session, instance_id)
    instance.usage_seed, instance.usage_basis = 5, "hours"
    await db_session.commit()

    # A seed alone is no use: a wrong basis is put right before the first print.
    await spare_parts_catalog.edit_group(db_session, group, wear_basis="grams")
    await spare_parts_catalog.edit_group(db_session, group, wear_basis="hours")
    await db_session.commit()

    archive = await archive_factory(printer.id)
    await _row(db_session, archive.id, instance_id, 0)
    await spare_parts_catalog.edit_group(db_session, group, wear_basis="prints")  # a row of 0 units counts nothing
    await spare_parts_catalog.edit_group(db_session, group, wear_basis="hours")
    await db_session.commit()

    await db_session.execute(update(PrintWearRow).values(units=1))
    await db_session.commit()
    with pytest.raises(CatalogRefusal) as refused:
        await spare_parts_catalog.edit_group(db_session, group, wear_basis="prints")
    assert (refused.value.status, refused.value.code) == (409, "wear_basis_in_use")

    await db_session.execute(update(PrintWearRow).values(units=0))
    db_session.add(
        AssetValuation(
            instance_id=instance_id,
            kind="commission",
            recorded_at=datetime(2026, 1, 1),
            basis="hours",
            anchor=0,
            residual_value=100,
            remaining_life=100,
        )
    )
    await db_session.commit()
    with pytest.raises(CatalogRefusal) as refused:
        await spare_parts_catalog.edit_group(db_session, group, wear_basis="prints")
    assert (refused.value.status, refused.value.code) == (409, "wear_basis_in_use")


async def test_seed_leaves_out_unwritten_prints(db_session, printer_factory, archive_factory):
    printer = await printer_factory()
    await _hours(db_session, printer, 100)
    group, item = await _item(db_session)
    instance_id = await _installed(db_session, printer, item)
    installed_at = await db_session.scalar(
        select(SparePartInstallation.installed_at).where(SparePartInstallation.instance_id == instance_id)
    )
    # Ten hours on the printer since: a print still running moved the counter two of them, and a
    # print the printer stamp ended (one hour) has no rows yet -- their rows bring them.
    await archive_factory(
        printer.id,
        status="printing",
        started_at=installed_at,
        wear_runtime_start=108 * HOUR,
    )
    await archive_factory(
        printer.id,
        status="completed",
        started_at=installed_at,
        wear_runtime_start=105 * HOUR,
        wear_hours=1,
        wear_stamped=True,
        wear_rows_done=False,
    )
    # A print whose rows are written counts in the seed as it is.
    await archive_factory(
        printer.id, status="completed", started_at=installed_at, wear_hours=4, wear_stamped=True, wear_rows_done=True
    )
    await _hours(db_session, printer, 110)

    await spare_parts_catalog.edit_group(db_session, group, wear_basis="hours")
    await db_session.commit()

    instance = await _instance(db_session, instance_id)
    assert instance.usage_seed == pytest.approx(7)


async def test_before_tracking_hours_seed_the_counter(db_session, printer_factory):
    printer = await printer_factory()
    _group, item = await _item(db_session, basis="hours")
    await spare_parts_stock.install_before_tracking(
        db_session,
        printer_id=printer.id,
        item_id=item.id,
        installed_at=None,
        hours_at_install=None,
        prior_hours=250,
        place=None,
        label=None,
        performer=NOBODY,
    )
    await db_session.commit()
    instance_id = await db_session.scalar(select(SparePartInstance.id).where(SparePartInstance.item_id == item.id))
    assert await asset_usage.usage_of(db_session, [instance_id]) == {instance_id: 250}


async def test_raise_seed_adds_in_the_groups_basis(db_session, printer_factory):
    printer = await printer_factory()
    _group, item = await _item(db_session, basis="grams")
    instance_id = await _installed(db_session, printer, item)

    await spare_parts_stock.raise_seed(db_session, instance_id, 1500)
    await db_session.commit()

    instance = await _instance(db_session, instance_id)
    assert (instance.usage_seed, instance.usage_basis) == (1500, "grams")
    assert await asset_usage.usage_of(db_session, [instance_id]) == {instance_id: 1500}


async def _retire(db, printer: Printer, usage: float, *, loss: bool = False) -> None:
    installation = (
        await db.execute(
            select(SparePartInstallation).where(
                SparePartInstallation.printer_id == printer.id, SparePartInstallation.removed_at.is_(None)
            )
        )
    ).scalar_one()
    act = await spare_parts_stock.remove(
        db, installation.id, Destination(kind="retired", reason="worn out"), performer=NOBODY
    )
    await db.execute(
        update(SparePartActLine)
        .where(SparePartActLine.act_id == act.acts[0].id)
        .values(usage_at=usage, value_state="loss" if loss else None)
    )
    await db.commit()


async def test_learned_life_needs_three_and_skips_loss(db_session, printer_factory):
    printer = await printer_factory()
    _group, item = await _item(db_session, basis="hours")
    for usage in (100, 140):
        await _installed(db_session, printer, item)
        await _retire(db_session, printer, usage)
    assert await asset_usage.learned_life(db_session, [item.id]) == {item.id: None}

    await _installed(db_session, printer, item)
    await _retire(db_session, printer, 120)
    assert await asset_usage.learned_life(db_session, [item.id]) == {item.id: 120}

    await _installed(db_session, printer, item)
    await _retire(db_session, printer, 10, loss=True)
    assert await asset_usage.learned_life(db_session, [item.id]) == {item.id: 120}

    # The person's life wins; the learned one is still there to show.
    assert await asset_usage.life_of(db_session, item) == 120
    item.life_units = 500
    await db_session.commit()
    assert await asset_usage.life_of(db_session, item) == 500


async def test_a_reversed_retirement_leaves_the_learned_life(db_session, printer_factory):
    """A unit brought back by reversing its retirement did not wear out: its line leaves the mean."""
    from sqlalchemy import func

    from backend.app.models.spare_parts_stock import SparePartAct

    printer = await printer_factory()
    _group, item = await _item(db_session, basis="hours")
    item_id = item.id
    for usage in (100, 140):
        await _installed(db_session, printer, item)
        await _retire(db_session, printer, usage)
    # The third wears out as a new one replaces it...
    await _installed(db_session, printer, item)
    standing = await db_session.scalar(
        select(SparePartInstallation.id).where(
            SparePartInstallation.printer_id == printer.id, SparePartInstallation.removed_at.is_(None)
        )
    )
    await spare_parts_stock.receive(db_session, [ReceiptLine(item_id, 1, 10)], performer=NOBODY)
    replaced = await spare_parts_stock.install(
        db_session,
        printer_id=printer.id,
        item_id=item_id,
        instance_id=None,
        place=None,
        downtime_record_id=None,
        performer=NOBODY,
        replace=(standing, Destination(kind="retired", reason="worn out")),
    )
    await db_session.commit()
    install_id = next(act.id for act in replaced.acts if act.kind == "install")
    latest_retire = await db_session.scalar(select(func.max(SparePartAct.id)).where(SparePartAct.kind == "retire"))
    await db_session.execute(
        update(SparePartActLine).where(SparePartActLine.act_id == latest_retire).values(usage_at=120)
    )
    await db_session.commit()
    assert await asset_usage.learned_life(db_session, [item_id]) == {item_id: 120}

    # ...and the install is reversed: the old one is back on the printer, it did not wear out.
    await spare_parts_stock.reverse(db_session, install_id, performer=NOBODY, note=None)
    await db_session.commit()

    assert await asset_usage.learned_life(db_session, [item_id]) == {item_id: None}


async def test_reseeding_hours_carries_the_worn_out_ones_into_the_learned_life(db_session, printer_factory):
    printer = await printer_factory()
    group, item = await _item(db_session)
    for hours in (100, 200, 300):
        await _hours(db_session, printer, 0)
        await _installed(db_session, printer, item)
        await _hours(db_session, printer, hours)
        await _retire(db_session, printer, 0)
    await db_session.execute(update(SparePartActLine).values(usage_at=None))
    await db_session.commit()

    await spare_parts_catalog.edit_group(db_session, group, wear_basis="hours")
    await db_session.commit()
    assert await asset_usage.learned_life(db_session, [item.id]) == {item.id: 200}

    # Their prints or grams are unknown: they leave the mean.
    await spare_parts_catalog.edit_group(db_session, group, wear_basis="grams")
    await db_session.commit()
    assert await asset_usage.learned_life(db_session, [item.id]) == {item.id: None}


async def test_an_accessory_is_installable(db_session):
    group = await spare_parts_catalog.create_group(
        db_session, name="Filter", unit="pcs", installable=False, characteristics=[], kind="accessory"
    )
    assert (group.kind, group.installable) == ("accessory", True)
    part = await spare_parts_catalog.create_group(
        db_session, name="Nozzle", unit="pcs", installable=False, characteristics=[]
    )
    await spare_parts_catalog.edit_group(db_session, part, kind="accessory")
    assert (part.kind, part.installable) == ("accessory", True)
