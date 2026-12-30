"""What an order has left of its prints, on PostgreSQL: the same cases, and two people at once."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import event

from backend.app.core.database import _strip_tz_from_params
from backend.app.services import order_fulfilment, part_stock
from backend.tests.integration.test_order_left_over import *  # noqa: F401,F403
from backend.tests.integration.test_order_left_over import DOORS, Shop, shop  # noqa: F401
from backend.tests.integration.test_printer_status_batch_postgres import test_engine  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.slow, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def _dates_as_production_sends_them(test_engine):  # noqa: F811
    """The trash stamps a date with a zone; the application's own engine takes the zone off."""
    event.listen(test_engine.sync_engine, "before_cursor_execute", _strip_tz_from_params, retval=True)


async def _together(monkeypatch, owner, name: str, first, second) -> list[int]:
    """``first`` stops inside ``owner.name``, behind its locks, until ``second`` is on its way."""
    inside, go = asyncio.Event(), asyncio.Event()
    original = getattr(owner, name)

    async def held(*args, **kwargs):
        answer = await original(*args, **kwargs)
        if not inside.is_set():
            inside.set()
            await go.wait()
        return answer

    monkeypatch.setattr(owner, name, held)
    one = asyncio.create_task(first())
    await asyncio.wait_for(inside.wait(), 20)
    two = asyncio.create_task(second())
    await asyncio.sleep(0.5)
    go.set()
    return [answer.status_code for answer in await asyncio.wait_for(asyncio.gather(one, two), 60)]


@pytest.mark.parametrize("door", DOORS)
async def test_the_surplus_is_given_while_a_print_leaves(shop: Shop, monkeypatch, door: str):  # noqa: F811
    line = await shop.line(5)
    archive = await shop.printed(9, line)
    answers = await _together(
        monkeypatch,
        part_stock,
        "lock_parts",
        lambda: shop.client.post(f"{shop.url}/bank-surplus"),
        lambda: shop.leave(door, archive),
    )
    assert answers == [200, 409]
    assert await shop.shelf() == 4


@pytest.mark.parametrize("door", DOORS)
async def test_a_print_leaves_while_the_surplus_is_given(shop: Shop, monkeypatch, door: str):  # noqa: F811
    line = await shop.line(5)
    archive = await shop.printed(9, line)
    answers = await _together(
        monkeypatch,
        order_fulfilment,
        "ensure_prints_can_leave",
        lambda: shop.leave(door, archive),
        lambda: shop.client.post(f"{shop.url}/bank-surplus"),
    )
    assert answers == [200, 200]
    assert await shop.shelf() == (9 if door in ("editor", "remove") else 0)
