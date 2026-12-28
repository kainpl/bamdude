"""PrintArmy's product on PostgreSQL: the same cases with its locks, and two people taking one product
at the same moment."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyVariant
from backend.app.models.product import Product, ProductPart
from backend.tests.integration.test_drukarmy_catalog import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_catalog import SMALL, Shop, file, shop  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine):  # noqa: F811
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_the_same_product_taken_by_two_people_at_once(test_engine, db_session):  # noqa: F811
    maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    async def one():
        async with maker() as db:
            return await Shop(db).take(file("корпус.stl", 2), variant=SMALL)

    first, second = await asyncio.gather(one(), one())
    assert first.product.id == second.product.id and first.choices == second.choices
    assert sorted((first.created, second.created)) == [False, True]
    counts = [
        await db_session.scalar(select(func.count()).select_from(model))
        for model in (DrukArmyProduct, DrukArmyVariant, Product, ProductPart)
    ]
    assert counts == [1, 1, 1, 1]
