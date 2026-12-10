"""Installed spare parts: on a printer, removed, moved, retired, with their hours.

An installable part goes on a printer by an install act: a new one oldest batch first, its price
leaving the stock once; a used one by name, at no cost. A replaced part is removed in the same
transaction and sent where the person chose — back to stock as used, to another printer, or
retired with a reason. Hours add up across installations and the hours a part had before
tracking, and never go negative when a printer's hours are set lower. A printer's deletion
returns its parts as used; a record's deletion keeps its acts.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from backend.app.models.downtime import DowntimeRecord
from backend.app.models.printer import Printer
from backend.app.models.spare_parts_stock import (
    SparePartAct,
    SparePartActLine,
    SparePartBatch,
    SparePartInstallation,
    SparePartInstance,
)
from backend.app.services import downtime_records, spare_parts_catalog, spare_parts_stock
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import Destination, ReceiptLine, StockRefusal

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def _hotend(db, name: str = "Hotends", manufacturer: str = "Bambu"):
    group = await spare_parts_catalog.create_group(
        db, name=name, unit="pcs", installable=True, characteristics=[("Diameter", True)]
    )
    characteristic = (await spare_parts_catalog._characteristics(db, group.id))[0]
    item, _ = await spare_parts_catalog.find_or_create_item(
        db, group.id, manufacturer=manufacturer, values={characteristic.id: "0.4"}
    )
    await db.commit()
    return item


async def _set_hours(db, printer: Printer, hours: float) -> None:
    printer.runtime_seconds = int(hours * 3600)
    printer.print_hours_offset = 0
    await db.commit()


async def _receive(db, item, quantity, price, at=None):
    await spare_parts_stock.receive(db, [ReceiptLine(item.id, quantity, price)], performer=NOBODY, occurred_at=at)
    await db.commit()


async def _install(db, printer, item, **kwargs):
    kwargs.setdefault("instance_id", None)
    kwargs.setdefault("place", None)
    kwargs.setdefault("downtime_record_id", None)
    result = await spare_parts_stock.install(db, printer_id=printer.id, item_id=item.id, performer=NOBODY, **kwargs)
    await db.commit()
    return result


async def _lines(db, act_id: int) -> list[SparePartActLine]:
    rows = await db.execute(
        select(SparePartActLine).where(SparePartActLine.act_id == act_id).order_by(SparePartActLine.id)
    )
    return list(rows.scalars().all())


async def _current(db, printer_id: int | None = None) -> list[SparePartInstallation]:
    query = select(SparePartInstallation).where(SparePartInstallation.removed_at.is_(None))
    if printer_id is not None:
        query = query.where(SparePartInstallation.printer_id == printer_id)
    return list((await db.execute(query.order_by(SparePartInstallation.id))).scalars().all())


async def test_install_takes_the_oldest_new_instance_and_costs_it_once(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    await _set_hours(db, printer, 100)
    item = await _hotend(db)
    await _receive(db, item, 1, 500.0, at=datetime(2026, 12, 2))
    await _receive(db, item, 1, 450.0, at=datetime(2026, 12, 1))
    result = await _install(db, printer, item, place="Left hotend")
    act = result.acts[0]
    assert (act.kind, act.printer_id, act.printer_name) == ("install", printer.id, "X1C")
    [line] = await _lines(db, act.id)
    oldest = (await db.execute(select(SparePartBatch).where(SparePartBatch.unit_price == 450.0))).scalar_one()
    assert (line.condition, line.quantity, line.amount, line.batch_id) == ("new", -1, -450.0, oldest.id)
    [installation] = await _current(db, printer.id)
    assert (installation.place, installation.hours_at_install) == ("Left hotend", 100)
    instance = await db.get(SparePartInstance, installation.instance_id)
    assert (instance.state, instance.batch_id) == ("installed", oldest.id)
    await db.refresh(item)
    assert item.stock_new == 1


async def test_a_used_instance_installs_without_cost(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    first = (await _install(db, printer, item)).acts[0]
    [installation] = await _current(db, printer.id)
    await spare_parts_stock.remove(
        db, installation.id, Destination(kind="stock", reason="spare", shelf_location="B2"), performer=NOBODY
    )
    await db.commit()
    instance = await db.get(SparePartInstance, installation.instance_id)
    await db.refresh(instance)
    assert (instance.state, instance.shelf_location) == ("used", "B2")

    # A new one is never named: it goes by FIFO.
    await _receive(db, item, 1, 450.0)
    new_one = (await db.execute(select(SparePartInstance).where(SparePartInstance.state == "new"))).scalar_one()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.install(
            db,
            printer_id=other.id,
            item_id=item.id,
            instance_id=new_one.id,
            place=None,
            downtime_record_id=None,
            performer=NOBODY,
        )
    assert refused.value.status == 422

    result = await _install(db, other, item, instance_id=instance.id)
    [line] = await _lines(db, result.acts[0].id)
    assert (line.condition, line.quantity, line.amount, line.instance_id) == ("used", -1, None, instance.id)
    assert first.id != result.acts[0].id


async def test_replace_removes_the_same_place_and_sends_it_where_chosen(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    await _set_hours(db, printer, 10)
    await _set_hours(db, other, 50)
    item = await _hotend(db)
    await _receive(db, item, 4, 450.0)
    await _install(db, printer, item, place="Left hotend")

    views = await spare_parts_stock.installations(db, scope=None, printer_id=printer.id, place="left  HOTEND")
    assert [view.same_place for view in views] == [True]

    # To stock, used, with its hours.
    await _set_hours(db, printer, 30)
    [old] = await _current(db, printer.id)
    result = await _install(
        db, printer, item, place="Left hotend", replace=(old.id, Destination(kind="stock", shelf_location="B2"))
    )
    assert [act.kind for act in result.acts] == ["return", "install"]
    await db.refresh(old)
    assert (old.removal_code, old.hours_at_removal, old.removal_act_id) == ("replaced", 30, result.acts[0].id)
    returned = await db.get(SparePartInstance, old.instance_id)
    assert returned.state == "used"
    assert (await spare_parts_stock.instance_hours(db, [returned.id]))[returned.id] == 20

    # To another printer: current there, hours continuing.
    [old] = await _current(db, printer.id)
    await _set_hours(db, printer, 40)
    await _install(
        db, printer, item, place="Left hotend", replace=(old.id, Destination(kind="printer", printer_id=other.id))
    )
    [moved] = await _current(db, other.id)
    assert (moved.instance_id, moved.hours_at_install) == (old.instance_id, 50)
    await _set_hours(db, other, 55)
    assert (await spare_parts_stock.instance_hours(db, [moved.instance_id]))[moved.instance_id] == 15

    # Retired, with the reason.
    [old] = await _current(db, printer.id)
    await _install(
        db, printer, item, place="Left hotend", replace=(old.id, Destination(kind="retired", reason="cracked"))
    )
    await db.refresh(old)
    assert old.removal_reason == "cracked"
    assert (await db.get(SparePartInstance, old.instance_id)).state == "retired"
    retire = await db.get(SparePartAct, old.removal_act_id)
    assert (retire.kind, retire.note) == ("retire", "cracked")


async def test_a_replaced_part_must_be_of_the_same_printer_and_group(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    item = await _hotend(db)
    nozzle = await _hotend(db, name="Nozzles")
    await _receive(db, item, 3, 450.0)
    await _receive(db, nozzle, 1, 50.0)
    await _install(db, other, item)
    await _install(db, printer, nozzle)
    [on_other] = await _current(db, other.id)
    [nozzle_here] = await _current(db, printer.id)
    for installation_id in (on_other.id, nozzle_here.id):
        with pytest.raises(StockRefusal) as refused:
            await spare_parts_stock.install(
                db,
                printer_id=printer.id,
                item_id=item.id,
                instance_id=None,
                place=None,
                downtime_record_id=None,
                performer=NOBODY,
                replace=(installation_id, Destination(kind="stock")),
            )
        assert refused.value.status == 422


async def test_a_destination_is_required(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    await _install(db, printer, item)
    [installation] = await _current(db, printer.id)
    with pytest.raises(TypeError):
        Destination()  # no kind is chosen for a person
    for destination in (
        Destination(kind="retired"),  # retired needs its reason
        Destination(kind="printer"),  # another printer needs the printer
        Destination(kind="printer", printer_id=printer.id),  # …and not this one
        Destination(kind="stock"),  # a removal without a replacement says why
    ):
        with pytest.raises(StockRefusal) as refused:
            await spare_parts_stock.remove(db, installation.id, destination, performer=NOBODY)
        assert refused.value.status == 422
    await spare_parts_stock.remove(db, installation.id, Destination(kind="stock", reason="spare"), performer=NOBODY)
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.remove(db, installation.id, Destination(kind="stock", reason="x"), performer=NOBODY)
    assert (refused.value.status, refused.value.code) == (409, "installation_changed")


async def test_hours_add_up_across_installations_and_prior_hours(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    await _set_hours(db, printer, 0)
    await _set_hours(db, other, 200)
    item = await _hotend(db)
    await spare_parts_stock.install_before_tracking(
        db,
        printer_id=printer.id,
        item_id=item.id,
        installed_at=datetime(2026, 11, 1),
        hours_at_install=None,
        prior_hours=7,
        place="Right hotend",
        label="HE-1",
        performer=NOBODY,
    )
    await db.commit()
    [installation] = await _current(db, printer.id)
    await _set_hours(db, printer, 12)
    await spare_parts_stock.remove(
        db, installation.id, Destination(kind="printer", printer_id=other.id, reason="swap"), performer=NOBODY
    )
    await db.commit()
    await _set_hours(db, other, 203)
    hours = await spare_parts_stock.instance_hours(db, [installation.instance_id])
    assert hours[installation.instance_id] == 7 + 12 + 3
    [view] = await spare_parts_stock.installations(db, scope=None, printer_id=other.id)
    assert (view.hours_here, view.hours_total, view.label) == (3, 22, "HE-1")


async def test_printer_hours_set_lower_never_make_negative_hours(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    await _set_hours(db, printer, 100)
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    await _install(db, printer, item)
    [installation] = await _current(db, printer.id)
    await _set_hours(db, printer, 40)  # the hours editor set them lower
    [view] = await spare_parts_stock.installations(db, scope=None, printer_id=printer.id)
    assert (view.hours_here, view.hours_total) == (0, 0)
    await spare_parts_stock.remove(db, installation.id, Destination(kind="stock", reason="spare"), performer=NOBODY)
    await db.commit()
    assert (await spare_parts_stock.instance_hours(db, [installation.instance_id]))[installation.instance_id] == 0


async def test_before_tracking_has_no_price_and_lives_like_any_instance(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    await _set_hours(db, printer, 300)
    item = await _hotend(db)
    with pytest.raises(StockRefusal):
        await spare_parts_stock.install_before_tracking(
            db,
            printer_id=printer.id,
            item_id=item.id,
            installed_at=datetime.now(timezone.utc) + timedelta(days=2),
            hours_at_install=None,
            place=None,
            label=None,
            performer=NOBODY,
        )
    result = await spare_parts_stock.install_before_tracking(
        db,
        printer_id=printer.id,
        item_id=item.id,
        installed_at=datetime(2026, 10, 1),
        hours_at_install=None,
        place=None,
        label="old",
        performer=NOBODY,
    )
    await db.commit()
    act = result.acts[0]
    assert (act.kind, act.occurred_at) == ("before_tracking", datetime(2026, 10, 1))
    [line] = await _lines(db, act.id)
    assert (line.condition, line.quantity, line.amount) == (None, 0, None)
    [installation] = await _current(db, printer.id)
    assert installation.hours_at_install == 300
    instance = await db.get(SparePartInstance, installation.instance_id)
    assert (instance.batch_id, instance.state, instance.label) == (None, "installed", "old")
    # Removed to stock it is a used part like any other.
    await spare_parts_stock.remove(db, installation.id, Destination(kind="stock", reason="spare"), performer=NOBODY)
    await db.commit()
    await db.refresh(item)
    assert (item.stock_new, item.stock_used) == (0, 1)
    assert (await spare_parts_stock.stock_summary(db))["value"] == 0
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, act.id, performer=NOBODY, note=None)
    assert refused.value.code == "act_not_reversible"


async def test_an_install_reversal_returns_the_instance_and_its_cost(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    act = (await _install(db, printer, item)).acts[0]
    await spare_parts_stock.reverse(db, act.id, performer=NOBODY, note="wrong printer")
    await db.commit()
    assert await _current(db, printer.id) == []
    instance = (await db.execute(select(SparePartInstance))).scalar_one()
    assert instance.state == "new"
    await db.refresh(item)
    assert item.stock_new == 1
    assert (await spare_parts_stock.stock_summary(db))["value"] == 450.0
    [installation] = (await db.execute(select(SparePartInstallation))).scalars().all()
    assert installation.removal_code == "reversed"
    assert (await spare_parts_stock.instance_hours(db, [instance.id]))[instance.id] == 0


async def test_an_install_whose_part_was_removed_is_not_reversible(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    act = (await _install(db, printer, item)).acts[0]
    [installation] = await _current(db, printer.id)
    move = await spare_parts_stock.remove(
        db, installation.id, Destination(kind="printer", printer_id=other.id, reason="swap"), performer=NOBODY
    )
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, act.id, performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (409, "act_effect_changed")
    # The move's own install came from no stock: nothing of the stock to undo.
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, move.acts[0].id, performer=NOBODY, note=None)
    assert refused.value.status == 409


async def test_a_record_of_another_printer_is_refused(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    record = DowntimeRecord(printer_id=other.id, printer_name="P1S", started_at=datetime(2026, 12, 1))
    db.add(record)
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await _install(db, printer, item, downtime_record_id=record.id)
    assert (refused.value.status, refused.value.code) == (422, "record_of_another_printer")
    result = await _install(db, other, item, downtime_record_id=record.id)
    assert result.acts[0].downtime_record_id == record.id


async def test_deleting_a_printer_returns_its_parts_as_used(async_client, db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    keeper = await printer_factory(name="P1S")
    await _set_hours(db, printer, 10)
    item = await _hotend(db)
    await _receive(db, item, 2, 450.0)
    await _install(db, printer, item, place="Left")
    await _install(db, printer, item, place="Right")
    await _set_hours(db, printer, 25)
    printer_id, keeper_id = printer.id, keeper.id

    response = await async_client.delete(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 200

    db.expire_all()
    installations = (await db.execute(select(SparePartInstallation))).scalars().all()
    assert [i.printer_id for i in installations] == [None, None]
    assert {i.printer_name for i in installations} == {"X1C"}
    assert {i.removal_code for i in installations} == {"printer_deleted"}
    assert {i.hours_at_removal for i in installations} == {25}
    returns = (await db.execute(select(SparePartAct).where(SparePartAct.kind == "return"))).scalars().all()
    assert len(returns) == 1 and returns[0].printer_name == "X1C" and returns[0].printer_id is None
    assert {i.removal_act_id for i in installations} == {returns[0].id}
    states = (await db.execute(select(SparePartInstance.state))).scalars().all()
    assert states == ["used", "used"]
    hours = await spare_parts_stock.instance_hours(db, [i.instance_id for i in installations])
    assert set(hours.values()) == {15}
    assert await spare_parts_stock.installations(db, scope=frozenset({keeper_id}), current=False) == []
    assert len(await spare_parts_stock.installations(db, scope=None, current=False)) == 2


async def test_deleting_a_record_keeps_its_acts_and_cost(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    record = DowntimeRecord(printer_id=printer.id, printer_name="X1C", started_at=datetime(2026, 12, 1))
    db.add(record)
    await db.commit()
    act = (await _install(db, printer, item, downtime_record_id=record.id)).acts[0]
    await downtime_records.delete_record(db, record)
    await db.commit()
    await db.refresh(act)
    assert act.downtime_record_id is None
    [line] = await _lines(db, act.id)
    assert line.amount == -450.0
    [installation] = await _current(db, printer.id)
    assert installation.downtime_record_id is None


async def _replace(db, printer, item, destination: Destination, *, place="Left hotend"):
    [old] = await _current(db, printer.id)
    result = await _install(db, printer, item, place=place, replace=(old.id, destination))
    return old, result.acts[-1]


async def test_reversing_an_install_puts_the_replaced_part_back(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    await _set_hours(db, printer, 10)
    await _set_hours(db, other, 70)
    item = await _hotend(db)
    await _receive(db, item, 4, 450.0)
    await _install(db, printer, item, place="Left hotend")
    await _set_hours(db, printer, 30)

    for destination in (
        Destination(kind="stock", shelf_location="B2", reason="worn"),
        Destination(kind="retired", reason="cracked"),
        Destination(kind="printer", printer_id=other.id, place="Spare", reason="swap"),
    ):
        old, install = await _replace(db, printer, item, destination)
        reversal = (await spare_parts_stock.reverse(db, install.id, performer=NOBODY, note="wrong hotend")).acts[0]
        await db.commit()

        [back] = await _current(db, printer.id)
        # The replacement never happened: the old part's own installation is current again, at its
        # place and since its day, and its hours run on without a gap.
        assert (back.id, back.instance_id, back.place, back.hours_at_install) == (
            old.id,
            old.instance_id,
            "Left hotend",
            10,
        )
        assert (back.removed_at, back.hours_at_removal, back.removal_code, back.removal_act_id) == (
            None,
            None,
            None,
            None,
        )
        assert (await db.get(SparePartInstance, old.instance_id)).state == "installed"
        assert await _current(db, other.id) == []
        assert (await spare_parts_stock.instance_hours(db, [old.instance_id]))[old.instance_id] == 20
        lines = await _lines(db, reversal.id)
        assert old.instance_id in {line.instance_id for line in lines}

    await db.refresh(item)
    # The three new hotends went back to the shelf; the first one is on the printer again.
    assert (item.stock_new, item.stock_used) == (3, 0)


async def test_an_install_whose_replaced_part_moved_on_cannot_be_reversed(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    item = await _hotend(db)
    await _receive(db, item, 2, 450.0)
    await _install(db, printer, item, place="Left hotend")
    old, install = await _replace(db, printer, item, Destination(kind="stock", reason="worn"))
    # The replaced part went on another printer since.
    await _install(db, other, item, instance_id=old.instance_id)

    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, install.id, performer=NOBODY, note=None)

    assert (refused.value.status, refused.value.code) == (409, "act_effect_changed")
    await db.rollback()
    assert (await db.scalar(select(func.count()).select_from(SparePartAct).where(SparePartAct.kind == "reversal"))) == 0


async def test_editing_the_printer_hours_leaves_the_parts_hours_alone(async_client, db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    await _set_hours(db, printer, 100)
    item = await _hotend(db)
    await _receive(db, item, 2, 450.0)
    await _install(db, printer, item, place="Left")
    await _set_hours(db, printer, 110)  # it ran 10 hours
    printer_id = printer.id

    # The maintenance page sets the printer's total from its screen; then a printer edit lowers it.
    response = await async_client.patch(f"/api/v1/maintenance/printers/{printer_id}/hours?total_hours=1610")
    assert response.status_code == 200, response.text
    db.expire_all()
    [view] = await spare_parts_stock.installations(db, scope=None, printer_id=printer_id)
    assert view.hours_here == 10

    response = await async_client.patch(f"/api/v1/printers/{printer_id}", json={"print_hours_offset": 0})
    assert response.status_code == 200, response.text
    db.expire_all()
    [view] = await spare_parts_stock.installations(db, scope=None, printer_id=printer_id)
    assert view.hours_here == 10


async def test_forget_printer_reads_the_installations_again_under_the_lock(db_session, printer_factory, monkeypatch):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    await _install(db, printer, item, place="Left")
    [installation] = await _current(db, printer.id)
    instance_id = installation.instance_id

    original = spare_parts_stock._lock

    async def moved_meanwhile(session, *args, **kwargs):
        # Another person moved the part to another printer between the first read and the locks.
        monkeypatch.setattr(spare_parts_stock, "_lock", original)
        await spare_parts_stock.remove(
            session, installation.id, Destination(kind="printer", printer_id=other.id, reason="swap"), performer=NOBODY
        )
        return await original(session, *args, **kwargs)

    monkeypatch.setattr(spare_parts_stock, "_lock", moved_meanwhile)
    await spare_parts_stock.forget_printer(db, printer.id, at=datetime.now(timezone.utc), performer=NOBODY)
    await db.commit()

    assert (await db.get(SparePartInstance, instance_id)).state == "installed"
    [on_other] = await _current(db, other.id)
    assert on_other.instance_id == instance_id
    await db.refresh(installation)
    assert installation.removal_code is None


async def test_a_used_part_keeps_its_shelf_place_through_an_install_and_its_reversal(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    await _install(db, printer, item)
    [installation] = await _current(db, printer.id)
    await spare_parts_stock.remove(
        db, installation.id, Destination(kind="stock", reason="spare", shelf_location="B2"), performer=NOBODY
    )
    await db.commit()
    act = (await _install(db, printer, item, instance_id=installation.instance_id)).acts[0]

    await spare_parts_stock.reverse(db, act.id, performer=NOBODY, note="not this one")
    await db.commit()

    instance = await db.get(SparePartInstance, installation.instance_id)
    assert (instance.state, instance.shelf_location) == ("used", "B2")


async def test_a_part_installed_before_tracking_today_takes_the_servers_now(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    item = await _hotend(db)

    act = (
        await spare_parts_stock.install_before_tracking(
            db,
            printer_id=printer.id,
            item_id=item.id,
            installed_at=None,
            hours_at_install=None,
            place=None,
            label=None,
            performer=NOBODY,
        )
    ).acts[0]
    await db.commit()

    assert abs((datetime.now(timezone.utc).replace(tzinfo=None) - act.occurred_at).total_seconds()) < 60


async def test_a_move_reads_as_an_installation_from_the_other_printer(db_session, printer_factory):
    db = db_session
    printer = await printer_factory(name="X1C")
    other = await printer_factory(name="P1S")
    item = await _hotend(db)
    await _receive(db, item, 1, 450.0)
    install = (await _install(db, printer, item)).acts[0]
    [installation] = await _current(db, printer.id)
    move = (
        await spare_parts_stock.remove(
            db, installation.id, Destination(kind="printer", printer_id=other.id, reason="swap"), performer=NOBODY
        )
    ).acts[0]
    await db.commit()

    moved = await spare_parts_stock.act_detail(db, move)
    installed = await spare_parts_stock.act_detail(db, install)

    assert (moved["moved_from"], moved["reversible"]) == ("X1C", False)
    assert (installed["moved_from"], installed["reversible"]) == (None, False)  # its part moved on
