"""A part given to free stock no longer covers the line it was printed for."""

from __future__ import annotations

import pytest

from backend.app.models.archive import PrintArchive
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _twenty_of_twenty_five(shop: Shop) -> int:
    """20 ordered, 25 printed, the 5 over given to free stock."""
    line = await shop.line(20)
    await shop.printed(25, line)
    await shop.banked(5)
    return line


async def test_a_raised_line_does_not_count_what_was_banked(shop: Shop):
    line = await _twenty_of_twenty_five(shop)
    await shop.set(line, quantity=25)
    row = (await shop.read())[line]
    assert (row["covered"], row["remaining"], row["usable"]) == (20, 5, 25)
    assert await shop.can_receive(line) == 20


async def test_nothing_moves_while_the_quantity_stays(shop: Shop):
    line = await _twenty_of_twenty_five(shop)
    assert (await shop.read())[line] == {"covered": 20, "remaining": 0, "usable": 25, "surplus": 5, "bankable": 0}
    assert await shop.can_receive(line) == 20


async def test_the_shortage_is_taken_back_from_stock(shop: Shop):
    line = await _twenty_of_twenty_five(shop)
    await shop.set(line, quantity=25)
    await shop.set(line, from_stock_units=5)
    row = (await shop.read())[line]
    assert (row["covered"], row["remaining"]) == (25, 0)


async def test_five_more_prints_cover_it(shop: Shop):
    line = await _twenty_of_twenty_five(shop)
    await shop.set(line, quantity=25)
    await shop.printed(5, line)
    assert (await shop.read())[line] == {"covered": 25, "remaining": 0, "usable": 30, "surplus": 5, "bankable": 0}


@pytest.mark.parametrize("mode", ["product", "parts"])
async def test_a_defect_among_the_rest_shows(shop: Shop, mode: str):
    line = await shop.line(20, mode=mode)
    print_id = await shop.printed(25, line)
    await shop.banked(5)
    assert (await shop.read())[line]["covered"] == 20
    await shop.defective(print_id, 3)
    row = (await shop.read())[line]
    assert (row["covered"], row["remaining"]) == (17, 3)
    assert await shop.can_receive(line) == 17


async def test_a_write_off_among_the_rest_shows(shop: Shop):
    line = await _twenty_of_twenty_five(shop)
    await shop.fulfil(line, receive=20)
    await shop.fulfil(line, write_off=2)
    row = (await shop.read())[line]
    assert (row["covered"], row["remaining"]) == (18, 2)


@pytest.mark.parametrize("received", [False, True])
@pytest.mark.parametrize("raised", ["first", "second"])
async def test_the_orders_shortage_is_right_whichever_line_is_raised(shop: Shop, raised: str, received: bool):
    first, second = await shop.line(20), await shop.line(10)
    await shop.printed(35)
    await shop.banked(5)
    if received:
        await shop.fulfil(first, receive=20)
        await shop.fulfil(second, receive=10)
    line, quantity = (first, 25) if raised == "first" else (second, 15)
    await shop.set(line, quantity=quantity)
    short = {key: row["remaining"] for key, row in (await shop.read()).items()}
    assert sum(short.values()) == 5
    if received:
        assert short[line] == 5


async def test_a_later_line_that_gave_away_is_not_short(shop: Shop):
    first, second = await shop.line(20), await shop.line(10)
    print_id = await shop.printed(15, second)
    await shop.banked(5)
    # The same print, filed to no line any more.
    (await shop.db.get(PrintArchive, print_id)).project_line_id = None
    await shop.db.commit()
    await shop.printed(21)
    rows = await shop.read()
    assert [rows[line]["remaining"] for line in (first, second)] == [0, 0]
    assert [rows[line]["covered"] for line in (first, second)] == [20, 10]
