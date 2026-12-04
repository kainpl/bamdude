"""The write-off act's writer and the two write-off doors (spec workshop-write-offs-and-manual-issue,
items 7–11)."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItemMovement
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart
from backend.app.models.stock_write_off import StockWriteOffLine
from backend.app.models.user import User
from backend.app.services import finished_stock, part_stock, product_delete, stock_issues, stock_write_offs
from backend.tests.fixtures.product_skus import give_sku

pytestmark = pytest.mark.integration


@pytest.fixture
async def user(db_session):
    person = User(username="stocker", password_hash="x", role="user")
    db_session.add(person)
    await db_session.commit()
    return person


@pytest.fixture
async def lamp(db_session):
    product = Product(name="Lamp")
    db_session.add(product)
    await db_session.flush()
    await give_sku(db_session, product, "LMP-1")
    shade = ProductPart(product_id=product.id, kind="printed", name="shade", name_key="shade", qty_per_unit=1)
    db_session.add(shade)
    await db_session.commit()
    return product, shade


async def _item(db, product, on_hand=0):
    item = await finished_stock.item_for(db, product.id, {}, create=True)
    await db.flush()
    if on_hand:
        await finished_stock.receive(db, item, on_hand)
    return item


async def _parts(db, part, n):
    await part_stock.move(db, part_id=part.id, delta=n, reason="manual", note="count")


@pytest.mark.asyncio
async def test_write_off_finished_keeps_reserve(db_session, lamp, user):
    product, _ = lamp
    item = await _item(db_session, product, 5)
    await finished_stock.reserve(db_session, item, 2)
    act = await stock_write_offs.create(db_session, note="cracked", actor=user)
    move = await finished_stock.write_off(db_session, item, 3, note="cracked", actor=user, write_off_id=act.id)
    assert (item.on_hand, item.reserved) == (2, 2)
    assert (move.kind, move.delta_on_hand, move.delta_reserved, move.write_off_id) == ("written_off", -3, 0, act.id)


@pytest.mark.asyncio
async def test_write_off_more_than_free_refused(db_session, lamp, user):
    product, _ = lamp
    item = await _item(db_session, product, 5)
    await finished_stock.reserve(db_session, item, 2)
    act = await stock_write_offs.create(db_session, note="cracked", actor=user)
    with pytest.raises(finished_stock.FinishedStockError) as e:
        await finished_stock.write_off(db_session, item, 4, note="cracked", actor=user, write_off_id=act.id)
    assert str(e.value) == "Only 3 available"
    with pytest.raises(finished_stock.FinishedStockError) as e:
        await finished_stock.write_off(db_session, item, 1, note="  ", actor=user, write_off_id=act.id)
    assert e.value.status == 422


@pytest.mark.asyncio
async def test_part_write_off_and_issue_signs(db_session, lamp, user):
    _, shade = lamp
    await _parts(db_session, shade, 6)
    act = await stock_write_offs.create(db_session, note="warped", actor=user)
    out = await part_stock.write_off(db_session, shade.id, 2, note="warped", created_by=user.id, write_off_id=act.id)
    assert (out.reason, out.delta, out.write_off_id, out.note) == ("written_off", -2, act.id, "warped")
    with pytest.raises(part_stock.PartStockError):
        await part_stock.write_off(db_session, shade.id, 5, note="warped", created_by=user.id, write_off_id=act.id)
    customer = Customer(name="Acme")
    db_session.add(customer)
    await db_session.flush()
    issue = await stock_issues.create(
        db_session,
        customer_id=customer.id,
        project_id=None,
        recipient=stock_issues.Recipient(),
        waybill=None,
        note=None,
        actor=user,
    )
    given = await part_stock.issue(db_session, shade.id, 3, created_by=user.id, stock_issue_id=issue.id)
    assert (given.reason, given.delta, given.stock_issue_id) == ("issued", -3, issue.id)
    assert (await part_stock.balances(db_session, shade.product_id))[shade.id] == 1


@pytest.mark.asyncio
async def test_seal_writes_lines_once(db_session, lamp, user):
    product, shade = lamp
    item = await _item(db_session, product, 4)
    await _parts(db_session, shade, 3)
    act = await stock_write_offs.create(db_session, note="flood", actor=user)
    await finished_stock.write_off(db_session, item, 4, note="flood", actor=user, write_off_id=act.id)
    await part_stock.write_off(db_session, shade.id, 3, note="flood", created_by=user.id, write_off_id=act.id)
    lines = await stock_write_offs.seal(db_session, act, actor=user)
    assert [(line.position, line.product_name, line.sku, line.part_name, line.quantity) for line in lines] == [
        (1, "Lamp", "LMP-1", None, 4),
        (2, "Lamp", "LMP-1", "shade", 3),
    ]
    assert (act.units, act.created_by_name) == (7, "stocker")
    with pytest.raises(stock_write_offs.StockWriteOffError):
        await stock_write_offs.seal(db_session, act, actor=user)


@pytest.mark.asyncio
async def test_seal_of_an_empty_act_is_refused(db_session, user):
    act = await stock_write_offs.create(db_session, note="nothing", actor=user)
    with pytest.raises(stock_write_offs.StockWriteOffError):
        await stock_write_offs.seal(db_session, act, actor=user)


@pytest.mark.asyncio
async def test_issue_seal_includes_manual_part_issue(db_session, lamp, user):
    _, shade = lamp
    await _parts(db_session, shade, 2)
    customer = Customer(name="Acme")
    db_session.add(customer)
    await db_session.flush()
    issue = await stock_issues.create(
        db_session,
        customer_id=customer.id,
        project_id=None,
        recipient=stock_issues.Recipient(),
        waybill=None,
        note=None,
        actor=user,
    )
    await part_stock.issue(db_session, shade.id, 2, created_by=user.id, stock_issue_id=issue.id)
    lines = await stock_issues.seal(db_session, issue, actor=user)
    assert [(line.part_name, line.quantity) for line in lines] == [("shade", 2)]


@pytest.mark.asyncio
async def test_act_survives_product_delete(db_session, lamp, user):
    product, shade = lamp
    item = await _item(db_session, product, 2)
    await _parts(db_session, shade, 1)
    act = await stock_write_offs.create(db_session, note="gone", actor=user)
    await finished_stock.write_off(db_session, item, 2, note="gone", actor=user, write_off_id=act.id)
    await part_stock.write_off(db_session, shade.id, 1, note="gone", created_by=user.id, write_off_id=act.id)
    await stock_write_offs.seal(db_session, act, actor=user)
    await db_session.commit()
    loaded = (
        await db_session.execute(
            select(Product)
            .options(selectinload(Product.library_files), selectinload(Product.library_folders))
            .where(Product.id == product.id)
        )
    ).scalar_one()
    await product_delete.delete_product(db_session, loaded)
    await db_session.commit()
    lines = (
        (await db_session.execute(select(StockWriteOffLine).where(StockWriteOffLine.write_off_id == act.id)))
        .scalars()
        .all()
    )
    assert [
        (line.product_name, line.part_name, line.product_id) for line in sorted(lines, key=lambda x: x.position)
    ] == [
        ("Lamp", None, None),
        ("Lamp", "shade", None),
    ]
    assert (
        await db_session.scalar(select(StockItemMovement.id).where(StockItemMovement.write_off_id == act.id))
    ) is None
    assert (
        await db_session.scalar(
            select(ProductPartStockMovement.id).where(ProductPartStockMovement.write_off_id == act.id)
        )
    ) is None
