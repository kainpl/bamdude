"""A second press on PostgreSQL: the same cases, and two presses at once."""

from __future__ import annotations

import asyncio

import pytest

from backend.tests.integration.test_fulfilment_second_press import *  # noqa: F401,F403
from backend.tests.integration.test_fulfilment_second_press import Shop, shop  # noqa: F401
from backend.tests.integration.test_order_left_over_postgres import _dates_as_production_sends_them  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


async def test_two_presses_at_once(shop: Shop):  # noqa: F811
    line = await shop.line(20)
    await shop.printed(8, line)
    body = await shop.window(line, receive=2, issue=2)
    answers = await asyncio.gather(shop.press(body), shop.press(body))
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    assert await shop.documents() == (1, 0)
