"""Batch write-off and manual issue — one transaction, the lock order, «seen = there» (spec
workshop-write-offs-and-manual-issue, items 12–13, 15, 18–19)."""

import pytest
from sqlalchemy import func, select

from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItemMovement
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart
from backend.app.models.stock_issue import StockIssue
from backend.app.models.stock_write_off import StockWriteOff
from backend.app.models.user import User
from backend.app.services import finished_stock, part_stock, stock_issues
from backend.app.services.stock_batches import BatchLine, StockBatchError, issue_batch, write_off_batch

pytestmark = pytest.mark.integration


@pytest.fixture
async def user(db_session):
    person = User(username="stocker", password_hash="x", role="user")
    db_session.add(person)
    await db_session.commit()
    return person


@pytest.fixture
async def customer(db_session):
    row = Customer(name="Acme")
    db_session.add(row)
    await db_session.commit()
    return row


async def _product(db, name, parts=("a", "b")):
    product = Product(name=name)
    db.add(product)
    await db.flush()
    rows = []
    for part in parts:
        row = ProductPart(product_id=product.id, kind="printed", name=part, name_key=part, qty_per_unit=1)
        db.add(row)
        rows.append(row)
    await db.flush()
    return product, rows


async def _position(db, product, options, on_hand):
    item = await finished_stock.item_for(db, product.id, options, create=True)
    await db.flush()
    await finished_stock.receive(db, item, on_hand)
    return item


async def _shelf(db, part, n):
    await part_stock.move(db, part_id=part.id, delta=n, reason="manual", note="count")


async def _count(db, model, *where):
    return await db.scalar(select(func.count()).select_from(model).where(*where))


@pytest.mark.asyncio
async def test_write_off_batch_one_act(db_session, user):
    lamp, (shade, base) = await _product(db_session, "Lamp")
    vase, (rim, foot) = await _product(db_session, "Vase")
    items = [await _position(db_session, lamp, {}, 3), await _position(db_session, vase, {}, 2)]
    await finished_stock.reserve(db_session, items[0], 1)
    for part, n in ((shade, 4), (base, 1), (rim, 2), (foot, 5)):
        await _shelf(db_session, part, n)
    lines = [
        BatchLine(item_id=items[0].id, part_id=None, qty=2, expected=2),
        BatchLine(item_id=items[1].id, part_id=None, qty=2, expected=2),
        *(
            BatchLine(item_id=None, part_id=p.id, qty=n, expected=n)
            for p, n in ((shade, 4), (base, 1), (rim, 2), (foot, 5))
        ),
    ]
    act = await write_off_batch(db_session, lines, note="flooded shelf", actor=user)
    assert act.units == 2 + 2 + 4 + 1 + 2 + 5
    assert (items[0].on_hand, items[0].reserved, items[1].on_hand) == (1, 1, 0)
    assert await _count(db_session, StockItemMovement, StockItemMovement.write_off_id == act.id) == 2
    assert await _count(db_session, ProductPartStockMovement, ProductPartStockMovement.write_off_id == act.id) == 4
    for product, part_ids in ((lamp, (shade.id, base.id)), (vase, (rim.id, foot.id))):
        balances = await part_stock.balances(db_session, product.id)
        assert [balances[pid] for pid in part_ids] == [0, 0]


@pytest.mark.asyncio
async def test_a_changed_row_refuses_the_whole_batch(db_session, user):
    lamp, (shade, _base) = await _product(db_session, "Lamp")
    item = await _position(db_session, lamp, {}, 5)
    await _shelf(db_session, shade, 2)
    await finished_stock.receive(db_session, item, 1)  # someone received one after the dialog read 5
    with pytest.raises(StockBatchError) as e:
        await write_off_batch(
            db_session,
            [
                BatchLine(item_id=None, part_id=shade.id, qty=2, expected=2),
                BatchLine(item_id=item.id, part_id=None, qty=5, expected=5),
            ],
            note="old stock",
            actor=user,
        )
    assert e.value.status == 409
    assert e.value.rows == [{"kind": "item", "id": item.id, "from_reserve": False, "expected": 5, "current": 6}]
    assert await _count(db_session, StockWriteOff) == 0
    assert (await part_stock.balances(db_session, lamp.id))[shade.id] == 2
    assert item.on_hand == 6


@pytest.mark.asyncio
async def test_a_repeated_row_is_refused(db_session, user):
    lamp, (shade, _base) = await _product(db_session, "Lamp")
    await _shelf(db_session, shade, 4)
    with pytest.raises(StockBatchError) as e:
        await write_off_batch(
            db_session,
            [
                BatchLine(item_id=None, part_id=shade.id, qty=1, expected=4),
                BatchLine(item_id=None, part_id=shade.id, qty=1, expected=4),
            ],
            note="x",
            actor=user,
        )
    assert (e.value.status, str(e.value)) == (422, "A row appears twice")
    assert (await part_stock.balances(db_session, lamp.id))[shade.id] == 4


@pytest.mark.asyncio
async def test_more_than_the_window_saw_is_refused(db_session, user):
    # Final review M6: a quantity above what the row showed is the caller's mistake, said
    # plainly — not the ledger's sentence about a balance below zero.
    lamp, (shade, _base) = await _product(db_session, "Lamp")
    await _shelf(db_session, shade, 4)
    with pytest.raises(StockBatchError) as e:
        await write_off_batch(
            db_session,
            [BatchLine(item_id=None, part_id=shade.id, qty=5, expected=4)],
            note="x",
            actor=user,
        )
    assert (e.value.status, str(e.value)) == (422, "A quantity is more than the row shows")
    assert (await part_stock.balances(db_session, lamp.id))[shade.id] == 4


@pytest.mark.asyncio
async def test_an_uncounted_part_is_refused(db_session, user):
    lamp, (shade, _base) = await _product(db_session, "Lamp")
    bolt = ProductPart(product_id=lamp.id, kind="purchased", name="bolt", name_key="bolt", qty_per_unit=1)
    db_session.add(bolt)
    await db_session.flush()
    await _shelf(db_session, shade, 3)
    with pytest.raises(StockBatchError) as e:
        await write_off_batch(
            db_session,
            [
                BatchLine(item_id=None, part_id=shade.id, qty=3, expected=3),
                BatchLine(item_id=None, part_id=bolt.id, qty=1, expected=1),
            ],
            note="x",
            actor=user,
        )
    assert e.value.status == 422
    assert "bolt" in str(e.value)
    assert await _count(db_session, StockWriteOff) == 0
    assert (await part_stock.balances(db_session, lamp.id))[shade.id] == 3


@pytest.mark.asyncio
async def test_a_write_off_needs_a_note_and_a_row(db_session, user):
    lamp, (shade, _base) = await _product(db_session, "Lamp")
    await _shelf(db_session, shade, 1)
    with pytest.raises(StockBatchError) as e:
        await write_off_batch(db_session, [BatchLine(None, shade.id, 1, 1)], note=" ", actor=user)
    assert e.value.status == 422
    with pytest.raises(StockBatchError) as e:
        await write_off_batch(db_session, [], note="x", actor=user)
    assert e.value.status == 422


@pytest.mark.asyncio
async def test_issue_batch_one_note(db_session, user, customer):
    lamp, (shade, base) = await _product(db_session, "Lamp")
    vase, (rim, _foot) = await _product(db_session, "Vase")
    items = [await _position(db_session, lamp, {}, 3), await _position(db_session, vase, {}, 4)]
    for part, n in ((shade, 2), (base, 2), (rim, 2)):
        await _shelf(db_session, part, n)
    issue = await issue_batch(
        db_session,
        [
            BatchLine(items[0].id, None, 1, 3),
            BatchLine(items[1].id, None, 4, 4),
            BatchLine(None, shade.id, 2, 2),
            BatchLine(None, base.id, 1, 2),
            BatchLine(None, rim.id, 2, 2),
        ],
        customer_id=customer.id,
        recipient=None,
        waybill="20450000000000",
        note=None,
        actor=user,
    )
    assert (issue.customer_id, issue.waybill, issue.units) == (customer.id, "20450000000000", 1 + 4 + 2 + 1 + 2)
    rows = (
        (
            await db_session.execute(
                select(ProductPartStockMovement).where(ProductPartStockMovement.stock_issue_id == issue.id)
            )
        )
        .scalars()
        .all()
    )
    assert {(r.reason, r.delta) for r in rows} == {("issued", -2), ("issued", -1)}
    assert len(rows) == 3
    assert await _count(db_session, StockIssue) == 1


@pytest.mark.asyncio
async def test_issue_from_manual_reserve_compares_the_reserve(db_session, user, customer):
    lamp, _parts = await _product(db_session, "Lamp")
    item = await _position(db_session, lamp, {}, 3)
    await finished_stock.reserve(db_session, item, 3)  # all of it held without an order
    with pytest.raises(StockBatchError) as e:
        await issue_batch(
            db_session,
            [BatchLine(item.id, None, 2, 2, from_reserve=True)],
            customer_id=customer.id,
            recipient=None,
            waybill=None,
            note=None,
            actor=user,
        )
    assert e.value.rows == [{"kind": "item", "id": item.id, "from_reserve": True, "expected": 2, "current": 3}]
    issue = await issue_batch(
        db_session,
        [BatchLine(item.id, None, 2, 3, from_reserve=True)],
        customer_id=customer.id,
        recipient=None,
        waybill=None,
        note=None,
        actor=user,
    )
    assert (item.on_hand, item.reserved, issue.units) == (1, 1, 2)


@pytest.mark.asyncio
async def test_from_reserve_is_not_a_write_off(db_session, user):
    lamp, _parts = await _product(db_session, "Lamp")
    item = await _position(db_session, lamp, {}, 2)
    with pytest.raises(StockBatchError) as e:
        await write_off_batch(db_session, [BatchLine(item.id, None, 1, 0, from_reserve=True)], note="x", actor=user)
    assert e.value.status == 422


@pytest.mark.asyncio
async def test_issue_without_expected_skips_the_check(db_session, user, customer):
    lamp, _parts = await _product(db_session, "Lamp")
    item = await _position(db_session, lamp, {}, 5)
    issue = await issue_batch(
        db_session,
        [BatchLine(item.id, None, 2, None)],
        customer_id=customer.id,
        recipient=stock_issues.Recipient(name="Ivan"),
        waybill=None,
        note="by hand",
        actor=user,
    )
    assert (item.on_hand, issue.recipient_name, issue.units) == (3, "Ivan", 2)
    with pytest.raises(StockBatchError) as e:
        await issue_batch(
            db_session,
            [BatchLine(item.id, None, 9, None)],
            customer_id=customer.id,
            recipient=None,
            waybill=None,
            note=None,
            actor=user,
        )
    assert (e.value.status, str(e.value)) == (409, "Only 3 available")
