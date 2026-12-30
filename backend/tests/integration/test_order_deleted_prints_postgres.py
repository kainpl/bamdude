"""What a deleted order leaves of its prints, on PostgreSQL: the same cases, and two people at once."""

from __future__ import annotations

import pytest

from backend.app.services import order_fulfilment, order_surplus
from backend.tests.integration.test_order_deleted_prints import *  # noqa: F401,F403
from backend.tests.integration.test_order_deleted_prints import Shop, shop  # noqa: F401
from backend.tests.integration.test_order_left_over_postgres import (  # noqa: F401
    _dates_as_production_sends_them,
    _together,
)
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


def _receives(shop: Shop, line: int):  # noqa: F811
    return shop.client.post(f"{shop.url}/fulfilment", json={"lines": [{"line_id": line, "receive": 5}]})


@pytest.mark.parametrize("gone", ["line", "order"])
async def test_a_receipt_while_its_line_goes(shop: Shop, monkeypatch, gone: str):  # noqa: F811
    line = await shop.line(5)
    await shop.printed(5, line)
    url = shop.url if gone == "order" else f"{shop.url}/lines/{line}"
    answers = await _together(
        monkeypatch, order_surplus, "keep_used", lambda: shop.client.delete(url), lambda: _receives(shop, line)
    )
    assert answers[0] == 200 and 400 <= answers[1] < 500
    if gone == "line":
        await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (5, 0)


@pytest.mark.parametrize("gone", ["line", "order"])
async def test_a_line_goes_while_it_receives(shop: Shop, monkeypatch, gone: str):  # noqa: F811
    line = await shop.line(5)
    await shop.printed(5, line)
    url = shop.url if gone == "order" else f"{shop.url}/lines/{line}"
    answers = await _together(
        monkeypatch, order_fulfilment, "apply", lambda: _receives(shop, line), lambda: shop.client.delete(url)
    )
    assert answers == [200, 200]
    if gone == "line":
        await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (0, 5)
