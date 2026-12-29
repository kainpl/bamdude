"""What a cancel does with what is printed, on PostgreSQL: the same cases, and two people at once."""

from __future__ import annotations

import asyncio

import pytest

from backend.tests.integration.test_order_cancel import *  # noqa: F401,F403
from backend.tests.integration.test_order_cancel import Shop, shop  # noqa: F401
from backend.tests.integration.test_order_left_over_postgres import _dates_as_production_sends_them  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.mark.parametrize("other", ["a second cancel", "the surplus action"])
async def test_what_is_printed_is_given_once(shop: Shop, other: str):  # noqa: F811
    """A cancel and another press at once: one of them moves it, the other finds nothing."""
    await shop.printed(8, await shop.line(5))
    body = {"status": "cancelled", "prints_to_stock": True}
    second = (
        shop.client.patch(shop.url, json=body)
        if other == "a second cancel"
        else shop.client.post(f"{shop.url}/bank-surplus")
    )
    answers = await asyncio.gather(shop.client.patch(shop.url, json=body), second)
    assert [answer.status_code for answer in answers] == [200, 200]
    assert await shop.shelf() == 8
