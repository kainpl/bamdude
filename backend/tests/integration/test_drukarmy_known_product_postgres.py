"""A take that goes into a product there is, on PostgreSQL: the same cases with its locks, and two people
taking it at the same moment."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core import database
from backend.app.models.product import Product, ProductPart
from backend.app.models.product_variant import ProductVariantOption
from backend.tests.integration.test_drukarmy_known_product import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_known_product import (  # noqa: F401
    FLASK_1000,
    Shop,
    farm,
    kit_of,
    shop,
    weight,
)
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine):  # noqa: F811
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_two_people_at_once_join_one_product(test_engine, farm, db_session):  # noqa: F811
    maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    async def one():
        async with maker() as db:
            return await Shop(db).take(*kit_of(FLASK_1000), options=weight("1000"))

    first, second = await asyncio.gather(one(), one())
    assert first.product.id == second.product.id == farm.product.id and first.choices == second.choices
    counts = [
        await db_session.scalar(select(func.count()).select_from(model))
        for model in (Product, ProductPart, ProductVariantOption)
    ]
    assert counts == [1, 4, 4]
