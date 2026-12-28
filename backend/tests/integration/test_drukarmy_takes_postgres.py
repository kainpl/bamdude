"""Taking a PrintArmy request on PostgreSQL: the same cases, and two presses, two people, at once."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event

import backend.app.main  # noqa: F401  – whatever binds ``is_postgres`` does it before the patch below
from backend.app.core import database, db_dialect
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyTake
from backend.app.models.product import Product
from backend.app.models.project import Project
from backend.tests.integration.test_drukarmy_takes import *  # noqa: F401,F403
from backend.tests.integration.test_drukarmy_takes import Farm, clock, farm, refused, takes, ukrainian  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db_dialect, "is_postgres", lambda: True)  # ``upsert_setting`` asks the configured URL
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


async def test_two_presses_at_once_send_one(farm: Farm):  # noqa: F811
    both = await asyncio.gather(farm.press(), farm.press())
    assert sorted(resp.status_code for resp in both) == [200, 409]
    refused(next(resp for resp in both if resp.status_code == 409), 409, "drukarmy_take_running")
    assert len(farm.fake.posts) == 1 and len(await farm.all(Project)) == 1


async def test_two_orders_of_one_take_and_two_takes_of_one_product(farm: Farm):  # noqa: F811
    first, second = farm.taken_there(20), farm.taken_there(5)
    made = await asyncio.gather(*(farm.order(number) for number in (first, first, second)))
    assert made[0] == made[1] and made[2]["project_id"] != made[0]["project_id"]
    counts = [len(await farm.all(model)) for model in (Project, DrukArmyTake, Product, DrukArmyProduct)]
    assert counts == [2, 2, 1, 1]
