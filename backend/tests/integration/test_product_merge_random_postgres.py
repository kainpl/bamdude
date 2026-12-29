"""Ten of the random pairs merged on PostgreSQL, which keeps the foreign keys itself."""

from __future__ import annotations

import pytest
from sqlalchemy import event

from backend.app.core import database
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401
from backend.tests.integration.test_product_merge_random import many_pairs

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def as_the_app_connects(test_engine):  # noqa: F811
    event.listen(test_engine.sync_engine, "before_cursor_execute", database._strip_tz_from_params, retval=True)


@pytest.mark.parametrize("seed", range(2))
async def test_any_two_products(db_session, seed):
    await many_pairs(db_session, seed, 5)
