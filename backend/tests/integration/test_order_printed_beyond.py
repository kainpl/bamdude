"""«Stock & issue» says how many units were printed beyond a line's quantity: so many more can be received once
the line is raised by them (spec drukarmy-shipping, §1)."""

from __future__ import annotations

import pytest

from backend.app.models.product import Product
from backend.app.models.project_line import ProjectLine
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _row(shop: Shop, line_id: int) -> dict:
    [row] = [row for row in (await shop.state())["lines"] if row["line_id"] == line_id]
    return row


async def _beyond(shop: Shop) -> list[int]:
    return [row["over"] for row in (await shop.state())["lines"]]


async def test_the_line_raised_by_them_can_receive_them(shop: Shop):
    line = await shop.line(20)
    await shop.printed(25, line)
    row = await _row(shop, line)
    assert (row["product_id"], row["can_receive"], row["over"]) == (shop.product_id, 20, 5)
    await shop.set(line, quantity=25)
    row = await _row(shop, line)
    assert (row["can_receive"], row["over"]) == (25, 0)


async def test_they_are_seen_after_the_rest_was_issued(shop: Shop):
    line = await shop.line(20)
    await shop.printed(25, line)
    await shop.fulfil(line, receive=20, issue=20)
    row = await _row(shop, line)
    assert (row["can_receive"], row["over"]) == (0, 5)
    await shop.set(line, quantity=25)
    assert await shop.can_receive(line) == 5


async def test_what_was_given_to_free_stock_is_not_there_any_more(shop: Shop):
    line = await shop.line(20)
    await shop.printed(25, line)
    await shop.banked(5)
    assert (await _row(shop, line))["over"] == 0


async def test_a_unit_needs_all_its_parts(shop: Shop):
    await shop.second_part()
    line = await shop.line(20)
    await shop.printed(25, line, lid=22)
    assert (await _row(shop, line))["over"] == 2


@pytest.mark.parametrize("filed", [True, False], ids=["filed to the first line", "filed to none"])
async def test_two_lines_do_not_name_the_same_units(shop: Shop, filed: bool):
    first, second = await shop.line(20), await shop.line(3)
    await shop.printed(23, first if filed else None)
    if filed:
        await shop.printed(4, second)
    rows = [await _row(shop, line) for line in (first, second)]
    left = 27 if filed else 23
    assert sum(row["can_receive"] + row["over"] for row in rows) == left
    for row in rows:
        if row["over"]:
            await shop.set(row["line_id"], quantity=row["ordered"] + row["over"])
    assert sum([await shop.can_receive(line) for line in (first, second)]) == left
    assert await _beyond(shop) == [0, 0]


async def test_defective_ones_are_not_offered(shop: Shop):
    line = await shop.line(20)
    print_id = await shop.printed(25, line)
    await shop.defective(print_id, 4)
    assert (await _row(shop, line))["over"] == 1


async def test_nothing_is_offered_where_nothing_is_printed(shop: Shop, db_session):
    """A line short of prints, a line of parts, and a product nobody prints: it is received on trust."""
    short = await shop.line(20)
    await shop.printed(12, short)
    await shop.line(3, mode="parts")
    bought = Product(name="Bought")
    db_session.add(bought)
    await db_session.flush()
    db_session.add(ProjectLine(project_id=shop.order_id, product_id=bought.id, quantity=4))
    await db_session.commit()
    assert await _beyond(shop) == [0, 0, 0]
