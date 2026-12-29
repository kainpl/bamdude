"""A merge of two products on PostgreSQL: the same cases, as the app connects to it, and whoever meets it."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.api.routes import projects as project_routes
from backend.app.core import database
from backend.app.models.finished_stock import StockItem
from backend.app.models.library import LibraryFolder
from backend.app.models.order_working_plan import OrderWorkingPlan
from backend.app.models.product import Product, product_folders
from backend.app.models.project_line import ProjectLine, ProjectLinePartStock, ProjectProcurement
from backend.app.schemas.project import LineConfigurationIn, ProjectLineUpdate
from backend.app.services import finished_stock, order_line_edit, part_stock, product_facets, product_sync
from backend.app.services.order_fulfilment import ORDER_CHANGED
from backend.app.services.product_gate import ProductBusy
from backend.app.services.product_merge import MergeRefused
from backend.tests.integration.lock_barriers import Barriers, waiting_on_lock
from backend.tests.integration.test_drukarmy_known_product import part
from backend.tests.integration.test_lock_order_sql import ALLOW
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401
from backend.tests.integration.test_product_merge import merge, product
from backend.tests.integration.test_product_merge_api import *  # noqa: F401,F403
from backend.tests.integration.test_product_merge_api import (  # noqa: F401
    everything,
    farm,
    library_file,
    ordered,
    shop,
    twins,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine):  # noqa: F811
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


@pytest.fixture
def sessions(test_engine):  # noqa: F811
    return async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


class Pair:
    """Two products of one kit, each ordered and on the shelf."""

    async def make(self, db) -> Pair:
        for side, name in (("first", "Є"), ("second", "Теж є")):
            made = await product(db, name)
            printed = await part(db, made, "lid.stl")
            bought = await part(db, made, "Гвинт М3", qty=2, kind="purchased", aliases=None)
            order, line = await ordered(db, made.id, 5, name=f"Замовлення {name}")
            item = await finished_stock.item_for(db, made.id, {}, create=True)
            await finished_stock.receive(db, item, 4)
            await part_stock.move(db, part_id=printed.id, delta=3, reason="manual")
            db.add(ProjectLinePartStock(line_id=line.id, part_id=printed.id))
            db.add(ProjectProcurement(project_id=order.id, product_part_id=bought.id, quantity_acquired=1))
            db.add(OrderWorkingPlan(id=order.id, entries=[], facts={}))
            await db.commit()
            ids = {"product": made.id, "part": printed.id, "bought": bought.id}
            setattr(self, side, ids | {"order": order.id, "line": line.id, "item": item.id})
        await library_file(db, "a.gcode.3mf", [{"lid.stl": 1}], self.first["product"], sliced_for_model="P1S")
        await library_file(db, "b.gcode.3mf", [{"lid.stl": 1}], self.second["product"], sliced_for_model="P1S")
        await product_facets.refresh(db, [self.first["product"], self.second["product"]])
        for ids in (self.first, self.second):
            folder = LibraryFolder(name=f"Тека {ids['product']}")
            db.add(folder)
            await db.flush()
            await db.execute(product_folders.insert().values(product_id=ids["product"], library_folder_id=folder.id))
        await db.commit()
        return self

    async def merge(self, db, *, back=False):
        first, second = (self.second, self.first) if back else (self.first, self.second)
        return await merge(db, first["product"], second["product"])


@pytest.fixture
async def pair(db_session) -> Pair:
    return await Pair().make(db_session)


async def met(engine, merging, other, *, at=(product_sync, "absorb")):
    """``other`` comes while the merge stands in the middle, and waits for it. Answers what it came to."""
    barriers = Barriers()
    barriers.wrap(*at)
    db, call = other
    try:
        hold, follow = barriers.hold(merging[0]), barriers.hold(db)
        merged = asyncio.create_task(merging[1]())
        await asyncio.wait_for(hold.reached.wait(), 20)
        came = asyncio.create_task(call())
        async with asyncio.timeout(20):
            while follow.pid is None or not await waiting_on_lock(engine, follow.pid):
                assert not came.done(), came
                await asyncio.sleep(0.02)
        hold.release.set()
        await merged
        return (await asyncio.gather(came, return_exceptions=True))[0]
    finally:
        barriers.restore()


async def test_two_merges_towards_each_other(sessions, pair, db_session):
    async def one(back: bool) -> str:
        async with sessions() as db:
            try:
                await pair.merge(db, back=back)
            except ProductBusy:
                return "busy"
            except MergeRefused as e:
                return e.code
        return "merged"

    came = await asyncio.wait_for(asyncio.gather(one(False), one(True)), 60)
    assert came.count("merged") == 1 and set(came) <= {"merged", "busy", "product_not_found"}
    assert await db_session.scalar(select(func.count()).select_from(Product)) == 1
    assert await db_session.scalar(select(func.sum(StockItem.on_hand))) == 8


async def test_a_merge_meets_a_merge_of_the_same(test_engine, sessions, pair):  # noqa: F811
    """The second press of the same button waits, and finds nothing to merge."""
    async with sessions() as one, sessions() as two:
        came = await met(test_engine, (one, lambda: pair.merge(one)), (two, lambda: pair.merge(two)))
    assert isinstance(came, MergeRefused) and came.code == "product_not_found"


async def an_edit(db, ids):
    data = ProjectLineUpdate(quantity=7)
    return await order_line_edit.edit_line(db, ids["order"], ids["line"], data, actor=None, creds=ALLOW)


async def its_own_edit(db, ids):
    """The sync's, which says what quantity it decided on."""
    data = ProjectLineUpdate(quantity=7)
    return await order_line_edit.edit_line(
        db, ids["order"], ids["line"], data, actor=None, creds=None, source="drukarmy", expected=5
    )


async def a_configuration(db, ids):
    data = LineConfigurationIn(part_counts={ids["part"]: 2})
    return await project_routes.configure_line(ids["order"], ids["line"], data, db, None, creds=ALLOW)


@pytest.mark.parametrize("door", [an_edit, its_own_edit, a_configuration])
async def test_an_edit_of_the_line_that_waited(test_engine, sessions, pair, db_session, door):  # noqa: F811
    """It held the gate of a product that is gone: the order is not what it was made for. Asked again, it goes."""
    async with sessions() as merging, sessions() as editing:
        came = await met(
            test_engine, (merging, lambda: pair.merge(merging)), (editing, lambda: door(editing, pair.second))
        )
        await editing.rollback()
        if door is its_own_edit:
            assert isinstance(came, order_line_edit.LineChanged), came
        else:
            assert isinstance(came, HTTPException), came
            assert (came.status_code, came.detail) == (409, ORDER_CHANGED)
        line = await db_session.get(ProjectLine, pair.second["line"], populate_existing=True)
        assert (line.product_id, line.quantity) == (pair.first["product"], 5)
        await db_session.rollback()
        moved = pair.second | {"part": pair.first["part"]}
        await door(editing, moved)
        await editing.commit()


async def test_a_merge_after_an_edit_of_the_line(test_engine, sessions, pair, db_session):  # noqa: F811
    """The edit came first: the merge waits for it, and takes the line with the new quantity."""
    async with sessions() as editing, sessions() as merging:
        await an_edit(editing, pair.second)
        follow = Barriers().hold(merging)
        merged = asyncio.create_task(pair.merge(merging))
        async with asyncio.timeout(20):
            while follow.pid is None or not await waiting_on_lock(test_engine, follow.pid):
                assert not merged.done(), merged
                await asyncio.sleep(0.02)
        await editing.commit()
        await merged
    line = await db_session.get(ProjectLine, pair.second["line"], populate_existing=True)
    assert (line.product_id, line.quantity) == (pair.first["product"], 7)


async def test_goods_that_come_meanwhile(test_engine, sessions, pair, db_session):  # noqa: F811
    """Goods being received hold their shelf: the merge does not begin. Those that come during it wait, and
    stand on the same shelf, which is the first's by then."""
    ids, items = pair.second, select(StockItem.product_id, StockItem.on_hand).order_by(StockItem.id)

    async def receive(db) -> None:
        await finished_stock.receive(db, await finished_stock.lock_item(db, ids["item"]), 6)

    before = await everything(db_session)
    async with sessions() as receiving, sessions() as merging:
        await receive(receiving)
        with pytest.raises(ProductBusy):
            await asyncio.wait_for(pair.merge(merging), 10)
        await receiving.rollback()
        await merging.rollback()
        assert await everything(db_session) == before
        came = await met(test_engine, (merging, lambda: pair.merge(merging)), (receiving, lambda: receive(receiving)))
        assert came is None
        await receiving.commit()
    first = pair.first["product"]
    assert (await db_session.execute(items)).tuples().all() == [(first, 4), (first, 10)]


HELD = {
    "projects": "id = :order",
    "project_lines": "id = :line",
    "stock_items": "id = :item",
    "stock_item_movements": "item_id = :item",
    "product_parts": "id = :part",
    "product_part_stock_movements": "product_part_id = :part",
    "project_line_part_stock": "part_id = :part",
    "project_procurement": "product_part_id = :bought",
    "product_plates": "product_id = :product",
    "product_files": "product_id = :product",
    "product_folders": "product_id = :product",
    "product_facets": "product_id = :product",
    "order_working_plans": "id = :order",
}
#: What a merge only reads of the product that stays.
READ_OF_THE_FIRST = {"projects", "order_working_plans"}


async def test_nobody_is_waited_for_behind_the_gate(sessions, pair, db_session):
    """Whoever holds a row the merge will move or delete ends it at once; nothing is written, nothing waits."""
    before = await everything(db_session)
    held = [(side, table) for side in ("first", "second") for table in HELD]
    held = [(side, table) for side, table in held if side == "second" or table not in READ_OF_THE_FIRST]
    let_through = []
    for side, table in held:
        async with sessions() as holding, sessions() as merging:
            ids = getattr(pair, side)
            where = HELD[table]
            named = {name: number for name, number in ids.items() if f":{name}" in where}
            found = await holding.execute(text(f"SELECT 1 FROM {table} WHERE {where} FOR UPDATE"), named)  # noqa: S608
            assert found.first() is not None, table
            try:
                await asyncio.wait_for(pair.merge(merging), 10)
            except ProductBusy:
                continue
            let_through.append((side, table))
            break  # merged: the rest has nothing to hold
    assert let_through == []
    # A row that is being added to the second product now holds its number.
    async with sessions() as holding, sessions() as merging:
        await holding.execute(
            text("SELECT 1 FROM products WHERE id = :product FOR KEY SHARE"), {"product": pair.second["product"]}
        )
        with pytest.raises(ProductBusy):
            await asyncio.wait_for(pair.merge(merging), 10)
    assert await everything(db_session) == before
    async with sessions() as merging:
        await pair.merge(merging)
