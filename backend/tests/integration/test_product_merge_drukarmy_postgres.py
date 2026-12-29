"""The codes of two products that became one, on PostgreSQL: the same cases with its locks, and a take that
meets the merge."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.models.product import Product
from backend.app.services import drukarmy_catalog, product_sync
from backend.app.services.product_gate import ProductBusy
from backend.tests.integration.lock_barriers import Barriers, waiting_on_lock
from backend.tests.integration.test_drukarmy_catalog import Shop
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401
from backend.tests.integration.test_product_merge_drukarmy import *  # noqa: F401,F403
from backend.tests.integration.test_product_merge_drukarmy import (  # noqa: F401
    FLASK_1000,
    farm,
    kit_of,
    merge,
    shop,
    twins,
    weight,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine):  # noqa: F811
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


@pytest.mark.parametrize(("done", "busy"), [(product_sync, True), (drukarmy_catalog, False)])
async def test_a_take_that_waited(test_engine, twins, db_session, done, busy):  # noqa: F811
    """A take of the second's code comes while the merge is going on. Once the code is the first's, it waits for
    that and goes there. Before it, it waits at the gate of a product that is gone then, and has to be tried
    again. Nothing is made anew."""
    maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    first, second, choice = twins.first, twins.second, {twins.kind: twins.farm.frag, twins.grams: twins.w1000}
    await db_session.commit()
    barriers = Barriers()
    barriers.wrap(done, "absorb")
    try:
        async with maker() as merging, maker() as taking:
            hold, follow = barriers.hold(merging), barriers.hold(taking)
            merged = asyncio.create_task(merge(merging, first, second))
            await asyncio.wait_for(hold.reached.wait(), 20)

            async def take():
                return await Shop(taking).take(*kit_of(FLASK_1000), options=weight("1000"))

            taken = asyncio.create_task(take())
            async with asyncio.timeout(20):
                while follow.pid is None or not await waiting_on_lock(test_engine, follow.pid):
                    assert not taken.done()
                    await asyncio.sleep(0.02)
            hold.release.set()
            await merged
            if busy:
                with pytest.raises(ProductBusy):
                    await taken
                await taking.rollback()
            built = await (take() if busy else taken)
    finally:
        barriers.restore()
    assert (built.product.id, built.choices, built.part_counts, built.notes) == (first, choice, {}, [])
    assert await db_session.scalar(select(func.count()).select_from(Product)) == 1
