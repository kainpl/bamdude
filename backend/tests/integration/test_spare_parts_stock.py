"""The spare-parts stock has one writer: ``services/spare_parts_stock.py``.

Parts come in by receipt acts as priced batches (an installable part as one instance per unit)
and leave by acts — written off for a repair, issued, lost — oldest batch first and never below
zero. A mistake is a reversal act, refused when the act's effect has moved on or when it was
reversed already. The stock's value counts consumables and new instances, not used ones. Every
writer flushes; the caller commits.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from backend.app.models.spare_parts import SparePartItem
from backend.app.models.spare_parts_stock import (
    SparePartAct,
    SparePartActLine,
    SparePartBatch,
    SparePartInstance,
)
from backend.app.services import spare_parts_catalog, spare_parts_stock
from backend.app.services.maintenance_reset import NOBODY
from backend.app.services.spare_parts_stock import CountLine, OutLine, ReceiptLine, StockRefusal

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

DAY1 = datetime(2026, 12, 1, 10, 0)
DAY2 = datetime(2026, 12, 2, 10, 0)


async def _item(db, *, installable: bool, name: str = "Hotends", unit: str = "pcs", min_quantity=None):
    group = await spare_parts_catalog.create_group(
        db, name=name, unit=unit, installable=installable, characteristics=[("Diameter", True)]
    )
    characteristic = (await spare_parts_catalog._characteristics(db, group.id))[0]
    item, _ = await spare_parts_catalog.find_or_create_item(
        db, group.id, manufacturer="Bambu", values={characteristic.id: "0.4"}
    )
    item.min_quantity = min_quantity
    await db.commit()
    return item


async def _receive(db, item, quantity, price, *, at=None, supplier=None):
    result = await spare_parts_stock.receive(
        db, [ReceiptLine(item.id, quantity, price)], performer=NOBODY, occurred_at=at, supplier=supplier
    )
    await db.commit()
    return result.acts[0]


async def _lines(db, act_id: int) -> list[SparePartActLine]:
    rows = await db.execute(
        select(SparePartActLine).where(SparePartActLine.act_id == act_id).order_by(SparePartActLine.id)
    )
    return list(rows.scalars().all())


async def _instances(db, item_id: int) -> list[SparePartInstance]:
    rows = await db.execute(
        select(SparePartInstance).where(SparePartInstance.item_id == item_id).order_by(SparePartInstance.id)
    )
    return list(rows.scalars().all())


async def _fresh(db, item) -> SparePartItem:
    await db.refresh(item)
    return item


async def test_a_receipt_makes_a_batch_and_instances(db_session):
    db = db_session
    item = await _item(db, installable=True)
    act = await _receive(db, item, 3, 450.0, supplier="Bambu store")
    assert act.kind == "receipt" and act.supplier == "Bambu store"
    batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.item_id == item.id))).scalar_one()
    assert (batch.quantity_received, batch.quantity_remaining, batch.unit_price) == (3, 3, 450.0)
    instances = await _instances(db, item.id)
    assert [i.state for i in instances] == ["new", "new", "new"]
    assert {i.batch_id for i in instances} == {batch.id}
    assert (await _fresh(db, item)).stock_new == 3
    [line] = await _lines(db, act.id)
    assert (line.condition, line.quantity, line.amount, line.batch_id) == ("new", 3, 1350.0, batch.id)


async def test_a_free_receipt_is_allowed_and_a_negative_price_is_not(db_session):
    db = db_session
    item = await _item(db, installable=False, name="Screws")
    act = await _receive(db, item, 10, 0)
    assert [line.amount for line in await _lines(db, act.id)] == [0]
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, -1)], performer=NOBODY)
    assert refused.value.status == 422
    for quantity in (0, -2):
        with pytest.raises(StockRefusal):
            await spare_parts_stock.receive(db, [ReceiptLine(item.id, quantity, 1)], performer=NOBODY)
    with pytest.raises(StockRefusal):
        await spare_parts_stock.receive(db, [], performer=NOBODY)
    with pytest.raises(StockRefusal):
        await spare_parts_stock.receive(
            db,
            [ReceiptLine(item.id, 1, 1)],
            performer=NOBODY,
            occurred_at=datetime.now(timezone.utc) + timedelta(days=1),
        )


async def test_an_archived_item_takes_no_receipt(db_session):
    db = db_session
    item = await _item(db, installable=False, name="Screws")
    item.is_archived = True
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.receive(db, [ReceiptLine(item.id, 1, 1)], performer=NOBODY)
    assert refused.value.status == 422


async def test_fractional_installable_quantity_is_refused(db_session):
    db = db_session
    item = await _item(db, installable=True)
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.receive(db, [ReceiptLine(item.id, 2.5, 100)], performer=NOBODY)
    assert refused.value.status == 422
    assert refused.value.code == "whole_units"
    assert await db.scalar(select(func.count()).select_from(SparePartAct)) == 0


async def test_fifo_takes_the_oldest_batch_by_date_then_id(db_session):
    db = db_session
    item = await _item(db, installable=False, name="PTFE tube", unit="m")
    # Created first, received later: the earlier date goes first.
    later = await _receive(db, item, 2, 30.0, at=DAY2)
    earlier = await _receive(db, item, 2, 10.0, at=DAY1)
    result = await spare_parts_stock.write_off(
        db, "repair", [OutLine(item.id, quantity=1.5)], performer=NOBODY, note="clog"
    )
    await db.commit()
    [line] = await _lines(db, result.acts[0].id)
    earlier_batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.act_id == earlier.id))).scalar_one()
    assert (line.batch_id, line.quantity, line.amount) == (earlier_batch.id, -1.5, -15.0)

    # A write-off spanning both batches: two lines, each at its own price.
    result = await spare_parts_stock.write_off(
        db, "loss", [OutLine(item.id, quantity=1.5)], performer=NOBODY, note="cut"
    )
    await db.commit()
    lines = await _lines(db, result.acts[0].id)
    later_batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.act_id == later.id))).scalar_one()
    assert [(line.batch_id, line.quantity, line.amount) for line in lines] == [
        (earlier_batch.id, -0.5, -5.0),
        (later_batch.id, -1.0, -30.0),
    ]
    assert (await _fresh(db, item)).stock_new == 1

    # Equal dates: the lower id first.
    other = await _item(db, installable=False, name="Grease", unit="g")
    first = await _receive(db, other, 1, 1.0, at=DAY1)
    await _receive(db, other, 1, 2.0, at=DAY1)
    result = await spare_parts_stock.write_off(db, "loss", [OutLine(other.id, quantity=1)], performer=NOBODY, note="x")
    [line] = await _lines(db, result.acts[0].id)
    first_batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.act_id == first.id))).scalar_one()
    assert line.batch_id == first_batch.id


async def test_a_write_off_beyond_the_remainder_is_refused_with_what_there_is(db_session):
    db = db_session
    item = await _item(db, installable=False, name="PTFE tube", unit="m")
    await _receive(db, item, 2, 10.0)
    acts_before = await db.scalar(select(func.count()).select_from(SparePartAct))
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.write_off(db, "repair", [OutLine(item.id, quantity=2.5)], performer=NOBODY, note="x")
    assert refused.value.status == 409
    assert refused.value.detail == {
        "error": "not_enough_stock",
        "message": refused.value.message,
        "item_id": item.id,
        "available": 2,
        "unit": "m",
    }
    item_id = item.id
    await db.rollback()
    assert await db.scalar(select(func.count()).select_from(SparePartAct)) == acts_before
    batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.item_id == item_id))).scalar_one()
    assert batch.quantity_remaining == 2


async def test_two_lines_of_one_item_add_up_against_the_remainder(db_session):
    db = db_session
    item = await _item(db, installable=False, name="PTFE tube", unit="m")
    await _receive(db, item, 2, 10.0)
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.write_off(
            db, "repair", [OutLine(item.id, quantity=1.5), OutLine(item.id, quantity=1)], performer=NOBODY, note="x"
        )
    assert refused.value.code == "not_enough_stock"


async def test_the_writer_locks_items_then_batches_then_instances_ascending(db_session, monkeypatch):
    db = db_session
    consumable = await _item(db, installable=False, name="PTFE tube", unit="m")
    installable = await _item(db, installable=True)
    assert consumable.id < installable.id
    await _receive(db, installable, 2, 100.0)
    await _receive(db, consumable, 3, 10.0)
    await _receive(db, consumable, 3, 11.0)
    taken: list[tuple[str, list[int]]] = []
    original = spare_parts_stock._locked

    async def recording(session, model, ids):
        taken.append((model.__tablename__, list(ids)))
        return await original(session, model, ids)

    monkeypatch.setattr(spare_parts_stock, "_locked", recording)
    instances = await _instances(db, installable.id)
    await spare_parts_stock.write_off(
        db,
        "loss",
        [OutLine(installable.id, instance_ids=(instances[1].id, instances[0].id)), OutLine(consumable.id, quantity=4)],
        performer=NOBODY,
        note="dropped",
    )
    tables = [table for table, _ids in taken if _ids]
    assert tables == ["spare_part_items", "spare_part_batches", "spare_part_instances"]
    for _table, ids in taken:
        assert ids == sorted(ids)
    assert taken[0][1] == [consumable.id, installable.id]


async def test_issue_and_loss_name_instances_and_retire_them(db_session):
    db = db_session
    item = await _item(db, installable=True)
    await _receive(db, item, 2, 450.0)
    first, second = await _instances(db, item.id)
    second.state = "used"  # as a returned part would be (Task 4's writer), here by hand
    batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.item_id == item.id))).scalar_one()
    batch.quantity_remaining = 1
    await spare_parts_stock._recount(db, [item.id])
    await db.commit()

    result = await spare_parts_stock.write_off(
        db,
        "issue",
        [OutLine(item.id, instance_ids=(first.id, second.id))],
        performer=NOBODY,
        recipient="Lab 2",
        note="loan",
    )
    await db.commit()
    lines = await _lines(db, result.acts[0].id)
    assert [(line.instance_id, line.condition, line.quantity, line.amount) for line in lines] == [
        (first.id, "new", -1, -450.0),
        (second.id, "used", -1, None),
    ]
    assert result.acts[0].recipient == "Lab 2"
    assert [i.state for i in await _instances(db, item.id)] == ["retired", "retired"]
    item = await _fresh(db, item)
    assert (item.stock_new, item.stock_used) == (0, 0)


async def test_an_issue_needs_a_recipient_and_a_reason_and_a_loss_its_reason(db_session):
    db = db_session
    item = await _item(db, installable=False, name="Screws")
    await _receive(db, item, 5, 1.0)
    line = [OutLine(item.id, quantity=1)]
    for kwargs in ({"note": "loan"}, {"recipient": "Lab 2", "note": None}, {"recipient": " ", "note": "x"}):
        with pytest.raises(StockRefusal) as refused:
            await spare_parts_stock.write_off(db, "issue", line, performer=NOBODY, **kwargs)
        assert refused.value.status == 422
    with pytest.raises(StockRefusal):
        await spare_parts_stock.write_off(db, "loss", line, performer=NOBODY, note="  ")


async def test_an_installed_instance_cannot_be_issued(db_session):
    db = db_session
    item = await _item(db, installable=True)
    await _receive(db, item, 1, 450.0)
    [instance] = await _instances(db, item.id)
    instance.state = "installed"
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.write_off(
            db, "loss", [OutLine(item.id, instance_ids=(instance.id,))], performer=NOBODY, note="x"
        )
    assert (refused.value.status, refused.value.code) == (409, "instance_installed")


async def test_repair_takes_consumables_only(db_session):
    db = db_session
    item = await _item(db, installable=True)
    await _receive(db, item, 1, 450.0)
    [instance] = await _instances(db, item.id)
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.write_off(
            db, "repair", [OutLine(item.id, instance_ids=(instance.id,))], performer=NOBODY, note="x"
        )
    assert (refused.value.status, refused.value.code) == (422, "use_install")
    with pytest.raises(StockRefusal):
        # An installable item is named by its instances, never by a quantity.
        await spare_parts_stock.write_off(db, "loss", [OutLine(item.id, quantity=1)], performer=NOBODY, note="x")


async def test_reversing_a_write_off_restores_batches_and_instances(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m")
    hotend = await _item(db, installable=True)
    await _receive(db, tube, 2, 10.0, at=DAY1)
    await _receive(db, tube, 2, 30.0, at=DAY2)
    await _receive(db, hotend, 1, 450.0)
    [instance] = await _instances(db, hotend.id)
    written = await spare_parts_stock.write_off(
        db,
        "loss",
        [OutLine(tube.id, quantity=3), OutLine(hotend.id, instance_ids=(instance.id,))],
        performer=NOBODY,
        note="flood",
    )
    await db.commit()
    reversal = await spare_parts_stock.reverse(db, written.acts[0].id, performer=NOBODY, note="counted wrong")
    await db.commit()
    act = reversal.acts[0]
    assert (act.kind, act.reverses_act_id) == ("reversal", written.acts[0].id)
    original = await _lines(db, written.acts[0].id)
    mirrored = await _lines(db, act.id)
    assert [(m.batch_id, m.instance_id, m.condition, m.quantity, m.amount) for m in mirrored] == [
        (o.batch_id, o.instance_id, o.condition, -o.quantity, -o.amount) for o in original
    ]
    batches = (await db.execute(select(SparePartBatch).order_by(SparePartBatch.id))).scalars().all()
    assert [b.quantity_remaining for b in batches] == [2, 2, 1]
    assert [i.state for i in await _instances(db, hotend.id)] == ["new"]
    assert (await _fresh(db, tube)).stock_new == 4
    assert (await _fresh(db, hotend)).stock_new == 1


async def test_a_receipt_partly_used_cannot_be_reversed(db_session):
    db = db_session
    item = await _item(db, installable=False, name="PTFE tube", unit="m")
    act = await _receive(db, item, 2, 10.0)
    await spare_parts_stock.write_off(db, "repair", [OutLine(item.id, quantity=0.5)], performer=NOBODY, note="x")
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, act.id, performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (409, "act_effect_changed")
    assert refused.value.extra["used"] == 0.5

    untouched = await _receive(db, item, 1, 10.0)
    await spare_parts_stock.reverse(db, untouched.id, performer=NOBODY, note="typo")
    await db.commit()
    assert (await _fresh(db, item)).stock_new == 1.5


async def test_a_receipt_of_instances_one_of_them_used_cannot_be_reversed(db_session):
    db = db_session
    item = await _item(db, installable=True)
    act = await _receive(db, item, 2, 450.0)
    instance = (await _instances(db, item.id))[0]
    await spare_parts_stock.write_off(
        db, "loss", [OutLine(item.id, instance_ids=(instance.id,))], performer=NOBODY, note="x"
    )
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, act.id, performer=NOBODY, note=None)
    assert refused.value.code == "act_effect_changed"


async def test_an_act_is_reversed_once(db_session):
    db = db_session
    item = await _item(db, installable=False, name="Screws")
    await _receive(db, item, 5, 1.0)
    written = await spare_parts_stock.write_off(db, "loss", [OutLine(item.id, quantity=1)], performer=NOBODY, note="x")
    await db.commit()
    reversal = await spare_parts_stock.reverse(db, written.acts[0].id, performer=NOBODY, note=None)
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, written.acts[0].id, performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (409, "act_already_reversed")
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, reversal.acts[0].id, performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (409, "act_not_reversible")


async def test_stock_value_counts_new_and_consumables_not_used(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m", min_quantity=5)
    hotend = await _item(db, installable=True)
    await _receive(db, tube, 2, 10.0)
    await _receive(db, hotend, 2, 450.0)
    used = (await _instances(db, hotend.id))[1]
    used.state = "used"  # as Task 4's return would leave it
    batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.item_id == hotend.id))).scalar_one()
    batch.quantity_remaining = 1
    await spare_parts_stock._recount(db, [hotend.id])
    await db.commit()

    summary = await spare_parts_stock.stock_summary(db)
    assert summary == {"value": 470.0, "used_count": 1, "below_minimum": 1}
    rows, total = await spare_parts_stock.stock_rows(db)
    assert total == 2
    by_id = {row.view.item.id: row for row in rows}
    assert (by_id[hotend.id].new, by_id[hotend.id].used, by_id[hotend.id].value) == (1, 1, 450.0)
    assert (by_id[tube.id].new, by_id[tube.id].value, by_id[tube.id].below_min) == (2, 20.0, True)
    below, total = await spare_parts_stock.stock_rows(db, below_min_only=True)
    assert (total, [row.view.item.id for row in below]) == (1, [tube.id])
    assert await spare_parts_stock.last_receipt_price(db, tube.id) == 10.0
    assert await spare_parts_stock.group_has_stock(db, hotend.group_id) is True


# -- inventory (Task 3) ---------------------------------------------------------------


async def test_inventory_writes_off_a_shortage_fifo_and_receives_a_surplus(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m")
    screws = await _item(db, installable=False, name="Screws")
    first = await _receive(db, tube, 2, 10.0, at=DAY1)
    await _receive(db, tube, 1, 30.0, at=DAY2)
    await _receive(db, screws, 10, 0.4)
    result = await spare_parts_stock.inventory(
        db,
        [CountLine(tube.id, expected=3, counted=1.5), CountLine(screws.id, expected=10, counted=12, unit_price=0.5)],
        performer=NOBODY,
        note="December count",
    )
    await db.commit()
    act = result.acts[0]
    assert act.kind == "inventory" and act.note == "December count"
    lines = await _lines(db, act.id)
    first_batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.act_id == first.id))).scalar_one()
    surplus = (await db.execute(select(SparePartBatch).where(SparePartBatch.act_id == act.id))).scalar_one()
    assert [(line.item_id, line.batch_id, line.quantity, line.amount) for line in lines] == [
        (tube.id, first_batch.id, -1.5, -15.0),
        (screws.id, surplus.id, 2, 1.0),
    ]
    assert (surplus.quantity_received, surplus.unit_price) == (2, 0.5)
    assert (await _fresh(db, tube)).stock_new == 1.5
    assert (await _fresh(db, screws)).stock_new == 12


async def test_a_surplus_without_a_price_or_a_last_receipt_is_refused(db_session):
    db = db_session
    found = await _item(db, installable=False, name="Belts")
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.inventory(db, [CountLine(found.id, expected=0, counted=2)], performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (422, "price_required")
    assert refused.value.extra["item_id"] == found.id

    # With a receipt on record its price is the default.
    screws = await _item(db, installable=False, name="Screws")
    await _receive(db, screws, 1, 0.4)
    result = await spare_parts_stock.inventory(db, [CountLine(screws.id, counted=3)], performer=NOBODY, note=None)
    [line] = await _lines(db, result.acts[0].id)
    assert (line.quantity, line.amount) == (2, 0.8)


async def test_inventory_names_the_missing_instances(db_session):
    db = db_session
    item = await _item(db, installable=True)
    await _receive(db, item, 3, 450.0)
    missing = (await _instances(db, item.id))[1]
    result = await spare_parts_stock.inventory(
        db,
        [CountLine(item.id, expected=3, missing_instance_ids=(missing.id,), surplus=2, unit_price=400.0)],
        performer=NOBODY,
        note=None,
    )
    await db.commit()
    lines = await _lines(db, result.acts[0].id)
    assert [(line.instance_id, line.condition, line.quantity, line.amount) for line in lines] == [
        (missing.id, "new", -1, -450.0),
        (None, "new", 2, 800.0),
    ]
    states = [i.state for i in await _instances(db, item.id)]
    assert states == ["new", "retired", "new", "new", "new"]
    assert (await _fresh(db, item)).stock_new == 4
    with pytest.raises(StockRefusal):
        await spare_parts_stock.inventory(
            db, [CountLine(item.id, surplus=1.5, unit_price=1)], performer=NOBODY, note=None
        )


async def test_a_count_against_a_changed_stock_is_refused_whole(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m")
    screws = await _item(db, installable=False, name="Screws")
    await _receive(db, tube, 2, 10.0)
    await _receive(db, screws, 10, 0.4)
    acts_before = await db.scalar(select(func.count()).select_from(SparePartAct))
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.inventory(
            db,
            [CountLine(tube.id, expected=2, counted=1), CountLine(screws.id, expected=9, counted=8)],
            performer=NOBODY,
            note=None,
        )
    assert (refused.value.status, refused.value.code) == (409, "stock_changed")
    # The shape the frontend reads for every ``stock_changed`` (``ApiError.stockRows``).
    assert refused.value.extra["rows"] == [{"kind": "spare_part", "id": screws.id, "expected": 9, "current": 10}]
    screws_id, tube_id = screws.id, tube.id
    await db.rollback()
    assert await db.scalar(select(func.count()).select_from(SparePartAct)) == acts_before
    remaining = dict((await db.execute(select(SparePartBatch.item_id, SparePartBatch.quantity_remaining))).all())
    assert remaining == {tube_id: 2, screws_id: 10}


async def test_an_inventory_with_no_difference_is_an_act_without_lines(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m")
    await _receive(db, tube, 2, 10.0)
    result = await spare_parts_stock.inventory(
        db, [CountLine(tube.id, expected=2, counted=2)], performer=NOBODY, note=None
    )
    await db.commit()
    assert result.acts[0].kind == "inventory"
    assert await _lines(db, result.acts[0].id) == []


async def test_reversing_an_inventory(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m")
    screws = await _item(db, installable=False, name="Screws")
    await _receive(db, tube, 2, 10.0)
    await _receive(db, screws, 10, 0.4)
    counted = await spare_parts_stock.inventory(
        db, [CountLine(tube.id, counted=1), CountLine(screws.id, counted=12)], performer=NOBODY, note=None
    )
    await db.commit()
    await spare_parts_stock.reverse(db, counted.acts[0].id, performer=NOBODY, note="miscounted")
    await db.commit()
    assert (await _fresh(db, tube)).stock_new == 2
    assert (await _fresh(db, screws)).stock_new == 10

    # The surplus has been used since: the count stands.
    again = await spare_parts_stock.inventory(db, [CountLine(screws.id, counted=12)], performer=NOBODY, note=None)
    await db.commit()
    await spare_parts_stock.write_off(db, "repair", [OutLine(screws.id, quantity=11)], performer=NOBODY, note="x")
    await db.commit()
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, again.acts[0].id, performer=NOBODY, note=None)
    assert refused.value.code == "act_effect_changed"


# -- the minimum (Task 5) -------------------------------------------------------------


async def test_a_crossing_below_the_minimum_is_announced_once(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m", min_quantity=3)
    result = await spare_parts_stock.receive(db, [ReceiptLine(tube.id, 5, 10.0)], performer=NOBODY)
    assert result.low == []
    first = await spare_parts_stock.write_off(
        db, "repair", [OutLine(tube.id, quantity=2.5)], performer=NOBODY, note="x"
    )
    assert [(low.item_id, low.remaining, low.min_quantity, low.unit) for low in first.low] == [(tube.id, 2.5, 3, "m")]
    assert first.low[0].name.startswith("PTFE tube")
    second = await spare_parts_stock.write_off(db, "repair", [OutLine(tube.id, quantity=1)], performer=NOBODY, note="x")
    assert second.low == []
    assert (await _fresh(db, tube)).low_notified is True


async def test_coming_back_above_rearms_the_notice(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m", min_quantity=3)
    await spare_parts_stock.receive(db, [ReceiptLine(tube.id, 2, 10.0)], performer=NOBODY)
    await db.commit()
    assert (await _fresh(db, tube)).low_notified is True
    refill = await spare_parts_stock.receive(db, [ReceiptLine(tube.id, 5, 10.0)], performer=NOBODY)
    assert refill.low == []
    assert (await _fresh(db, tube)).low_notified is False
    again = await spare_parts_stock.write_off(db, "loss", [OutLine(tube.id, quantity=5)], performer=NOBODY, note="x")
    assert [low.item_id for low in again.low] == [tube.id]


async def test_installable_minimum_counts_new_and_used(db_session):
    db = db_session
    hotend = await _item(db, installable=True, min_quantity=2)
    await _receive(db, hotend, 2, 450.0)
    first, second = await _instances(db, hotend.id)
    second.state = "used"  # as a return would leave it
    batch = (await db.execute(select(SparePartBatch).where(SparePartBatch.item_id == hotend.id))).scalar_one()
    batch.quantity_remaining = 1
    low = await spare_parts_stock._recount(db, [hotend.id])
    assert low == []  # one new + one used is the minimum, not below it
    result = await spare_parts_stock.write_off(
        db, "loss", [OutLine(hotend.id, instance_ids=(second.id,))], performer=NOBODY, note="cracked"
    )
    assert [(low.remaining, low.min_quantity) for low in result.low] == [(1, 2)]


async def test_an_archived_item_is_not_announced(db_session):
    db = db_session
    tube = await _item(db, installable=False, name="PTFE tube", unit="m", min_quantity=3)
    await _receive(db, tube, 5, 10.0)
    tube.is_archived = True
    await db.commit()
    result = await spare_parts_stock.write_off(db, "loss", [OutLine(tube.id, quantity=4)], performer=NOBODY, note="x")
    assert result.low == []


async def test_announce_low_sends_the_event(monkeypatch):
    from unittest.mock import AsyncMock

    from backend.app.services.notification_service import notification_service

    sent = AsyncMock()
    monkeypatch.setattr(notification_service, "on_spare_parts_low", sent)
    await spare_parts_stock.announce_low(
        [spare_parts_stock.LowStock(item_id=1, name="PTFE tube Capricorn", remaining=2.5, min_quantity=3, unit="m")]
    )
    sent.assert_awaited_once()
    args = sent.await_args
    assert args.args[:4] == ("PTFE tube Capricorn", 2.5, 3, "m")

    # Never raises: the stock change is already committed.
    sent.side_effect = RuntimeError("provider down")
    await spare_parts_stock.announce_low(
        [spare_parts_stock.LowStock(item_id=1, name="x", remaining=0, min_quantity=1, unit="pcs")]
    )
    await spare_parts_stock.announce_low([])


async def test_an_act_says_whether_it_can_be_reversed(db_session):
    db = db_session
    grease = await _item(db, installable=False, name="Grease", unit="g")
    receipt = await _receive(db, grease, 5, 1.0)
    unchanged = (
        await spare_parts_stock.inventory(
            db, [CountLine(grease.id, expected=5, counted=5)], performer=NOBODY, note=None
        )
    ).acts[0]
    await db.commit()
    receipt_id, unchanged_id = receipt.id, unchanged.id

    assert (await spare_parts_stock.act_detail(db, receipt))["reversible"] is True
    # An inventory that found nothing has nothing to undo.
    assert (await spare_parts_stock.act_detail(db, unchanged))["reversible"] is False
    with pytest.raises(StockRefusal) as refused:
        await spare_parts_stock.reverse(db, unchanged_id, performer=NOBODY, note=None)
    assert (refused.value.status, refused.value.code) == (409, "act_not_reversible")
    await db.rollback()

    reversal = (await spare_parts_stock.reverse(db, receipt_id, performer=NOBODY, note="typo")).acts[0]
    await db.commit()
    reversal_id = reversal.id
    assert (await spare_parts_stock.act_detail(db, await db.get(SparePartAct, receipt_id)))["reversible"] is False
    assert (await spare_parts_stock.act_detail(db, await db.get(SparePartAct, reversal_id)))["reversible"] is False
