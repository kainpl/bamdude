"""What an order printed, did not receive and did not give away: how much of it there is, and that a
cancelled order may give it to free stock – once."""

from __future__ import annotations

import pytest

from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_a_cancelled_order_wants_nothing(shop: Shop):
    line = await shop.line(20)
    await shop.printed(8, line)
    assert await shop.bankable() == 0
    await shop.cancel()
    row = (await shop.read())[line]
    assert (row["surplus"], row["bankable"]) == (8, 8)
    await shop.banked(8)
    row = (await shop.read())[line]
    assert (row["surplus"], row["bankable"]) == (8, 0)
    await shop.banked(0)
    assert await shop.shelf() == 8


async def test_what_was_received_is_not_given_again(shop: Shop):
    line = await shop.line(20)
    await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.cancel()
    assert await shop.finished() == 2
    await shop.banked(6)


async def test_a_parts_line_by_its_own_counter(shop: Shop):
    line = await shop.line(10, mode="parts")
    await shop.printed(10, line)
    await shop.fulfil(line, parts=[{"part_id": shop.part_id, "receive": 6, "issue": 4}])
    await shop.cancel()
    assert await shop.shelf() == 2, "what was received and not issued went back"
    await shop.banked(4)
    assert await shop.shelf() == 6


async def test_a_print_shipped_from_one_line_and_moved_to_another(shop: Shop):
    first, second = await shop.line(4), await shop.line(4)
    archive = await shop.printed(4, first)
    await shop.fulfil(first, receive=4, issue=4)
    await shop.refile(archive, second)
    await shop.cancel()
    await shop.banked(0)


async def test_a_print_whose_surplus_was_given_and_that_was_moved(shop: Shop):
    """The other line gets a print whose four spare parts are on the shelf already."""
    first, second = await shop.line(5), await shop.line(5)
    archive = await shop.printed(9, first)
    await shop.banked(4)
    await shop.refile(archive, second)
    await shop.banked(0)
    await shop.fulfil(second, receive=5)
    await shop.banked(0)
    await shop.cancel()
    await shop.banked(0)
    assert (await shop.shelf(), await shop.finished()) == (4, 5)


async def test_a_surplus_of_one_line_is_still_its_own(shop: Shop):
    """A line nothing was printed for yet takes nothing from the surplus of another."""
    first, _second = await shop.line(5), await shop.line(5)
    await shop.printed(9, first)
    await shop.banked(4)


async def test_a_line_that_gives_what_it_has_no_figures_for(shop: Shop):
    """The surplus went under a line that does not count the part any more."""
    first, second = await shop.line(5, mode="parts"), await shop.line(5)
    archive = await shop.printed(9, first)
    await shop.banked(4)
    await shop.refile(archive, second)
    await shop.drop_count(first)
    await shop.cancel()
    await shop.banked(5)
    assert await shop.shelf() == 9


async def test_defects_and_a_failed_print_give_nothing(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.printed(8, line, status="failed")
    await shop.defective(archive, 3)
    await shop.cancel()
    await shop.banked(5)


async def test_a_print_that_ends_after_the_cancel_is_offered(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(6, line, status="printing")
    await shop.cancel()
    assert await shop.bankable() == 0
    await shop.ended(archive)
    await shop.banked(6)


async def test_a_completed_order_offers_only_what_it_did(shop: Shop):
    line = await shop.line(20)
    await shop.printed(25, line)
    await shop.fulfil(line, receive=20, issue=20)
    assert await shop.bankable() == 5
    await shop.complete()
    await shop.banked(5)


async def test_the_list_says_what_the_page_does(shop: Shop):
    line = await shop.line(20)
    await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    parts = await shop.line(10, mode="parts")
    await shop.printed(7, parts)
    await shop.fulfil(parts, parts=[{"part_id": shop.part_id, "receive": 3}])
    await shop.cancel()
    assert await shop.bankable() == 10
    assert (await shop.row())["bankable_surplus"] == 10
    assert (await shop.page())["figures"]["bankable_surplus"] == 10


DOORS = ["editor", "remove", "another order", "trash"]


@pytest.mark.parametrize("door", DOORS)
async def test_a_print_whose_parts_were_given_stays(shop: Shop, door: str):
    line = await shop.line(5)
    archive = await shop.printed(9, line)
    await shop.banked(4)
    answer = await shop.leave(door, archive)
    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"] == "These prints went onto the shelf for the order – they cannot leave it"
    assert await shop.shelf() == 4


async def test_every_print_of_a_cancelled_order_that_gave_all_stays(shop: Shop):
    line = await shop.line(20)
    prints = [await shop.printed(5, line), await shop.printed(3, line)]
    await shop.cancel()
    await shop.banked(8)
    assert [(await shop.leave("remove", one)).status_code for one in prints] == [409, 409]
    assert await shop.shelf() == 8


async def test_what_was_given_and_received_is_covered_together(shop: Shop):
    line = await shop.line(5)
    first, second = await shop.printed(5, line), await shop.printed(4, line)
    await shop.fulfil(line, receive=5)
    await shop.banked(4)
    assert [(await shop.leave("remove", one)).status_code for one in (first, second)] == [409, 409]


async def test_a_print_beyond_what_was_given_may_leave(shop: Shop):
    """Nine made, four given: the other five cover them, so one print may go and the next may not."""
    line = await shop.line(5)
    first, second = await shop.printed(5, line), await shop.printed(4, line)
    await shop.banked(4)
    assert (await shop.leave("remove", second)).status_code == 200
    assert await shop.shelf() == 8
    assert (await shop.leave("remove", first)).status_code == 409


async def test_only_what_makes_it_worse_is_refused(shop: Shop):
    """An order that is short already – a print left before this was asked – lets others go."""
    await shop.second_part()
    line = await shop.line(5)
    gone, body, lid = await shop.printed(9, line), await shop.printed(2, line), await shop.printed(2, line, name="lid")
    await shop.banked(6)
    await shop.torn_out(gone)
    assert (await shop.leave("remove", body)).status_code == 409
    assert (await shop.leave("remove", lid)).status_code == 200


async def test_an_order_that_gave_nothing_lets_every_print_go(shop: Shop):
    line = await shop.line(5)
    archive = await shop.printed(9, line)
    assert (await shop.leave("remove", archive)).status_code == 200
    assert await shop.shelf() == 9
