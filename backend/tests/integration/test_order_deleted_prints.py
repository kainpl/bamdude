"""What an order used of its prints stays used when the order, or a line of it, is gone: only the rest is
counted into stock or by another order, and a print with nothing left is taken nowhere."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select, update

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.product import ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.app.services import archive_parts
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

USED = {
    "error": "print_used",
    "message": "Every part of this print is counted already: an order, or a line of it, that is gone now "
    "received them or gave them to free stock",
}


LINE_STAYS = (
    "The goods received for «{0}» would be left without their prints – file those prints under a line of «{0}» first"
)
RECEIVED_THERE = "Goods of their line were received from these prints – they cannot move to another line"


async def _is_used_up(shop: Shop, archive: int) -> None:
    """No door takes the print: neither of the two that file it, nor the stock's."""
    order, before = await shop.another_order(), await shop.shelf()
    answers = [
        await shop.file_under(order, archive),
        await shop.edit(archive, project_id=order),
        await shop.count_into_stock(archive),
    ]
    assert [answer.status_code for answer in answers] == [409, 409, 409]
    assert [answer.json()["detail"] for answer in answers] == [USED, USED, USED["message"]]
    assert await shop.shelf() == before


async def _gives_the_next_order(shop: Shop, archive: int, holds: int) -> None:
    """The next order takes the print, and what stands of it off the shelf – and has exactly that."""
    before = await shop.shelf()
    order = await shop.another_order()
    assert (await shop.file_under(order, archive)).status_code == 200
    assert await shop.shelf() == before - holds
    shop.order_id = order
    assert [row["usable"] for row in (await shop.read()).values()] == [holds]


async def test_the_rest_of_a_deleted_order(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (6, 2)
    await _gives_the_next_order(shop, archive, 6)


async def test_what_was_given_is_not_given_again(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.cancel()
    await shop.banked(8)
    await shop.delete()
    assert await shop.shelf() == 8
    await _is_used_up(shop, archive)


async def test_a_parts_line(shop: Shop):
    line = await shop.line(10, mode="parts")
    archive = await shop.printed(10, line)
    await shop.fulfil(line, parts=[{"part_id": shop.part_id, "receive": 6, "issue": 4}])
    await shop.delete()
    assert await shop.shelf() == 6, "two held and four never received"
    await _gives_the_next_order(shop, archive, 4)


async def test_prints_that_kept_all_they_made_stay_ordinary(shop: Shop):
    line = await shop.line(20)
    older, newer = await shop.printed(4, line), await shop.printed(5, line)
    await shop.fulfil(line, receive=4)
    await shop.delete()
    assert await shop.shelf() == 5
    await _is_used_up(shop, older)
    await _gives_the_next_order(shop, newer, 5)


async def test_a_line_uses_its_own_prints_first(shop: Shop):
    first, second = await shop.line(5), await shop.line(5)
    other, own = await shop.printed(5, first), await shop.printed(5, second)
    await shop.fulfil(second, receive=5)
    await shop.delete()
    assert await shop.shelf() == 5
    await _is_used_up(shop, own)
    await _gives_the_next_order(shop, other, 5)


async def test_what_one_line_used_of_a_print_that_is_now_anothers(shop: Shop):
    first, second = await shop.line(4), await shop.line(4)
    archive = await shop.printed(4, first)
    await shop.fulfil(first, receive=4, issue=4)
    await shop.refile(archive, second)
    await shop.delete()
    assert await shop.shelf() == 0
    await _is_used_up(shop, archive)


async def test_nothing_used_is_as_before(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.printed(8, line, status="failed")
    await shop.delete()
    assert await shop.shelf() == 8
    await _gives_the_next_order(shop, archive, 8)


async def test_a_completed_order_gives_nothing(shop: Shop):
    line = await shop.line(5)
    archive = await shop.printed(5, line)
    await shop.fulfil(line, receive=5, issue=5)
    await shop.complete()
    await shop.delete()
    assert await shop.shelf() == 0
    await _is_used_up(shop, archive)


async def test_the_surplus_of_a_completed_order(shop: Shop):
    """It went out with the goods, or it lies somewhere: only a person can say."""
    line = await shop.line(5)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=5, issue=5)
    await shop.complete()
    await shop.delete()
    assert await shop.shelf() == 0
    assert (await shop.count_into_stock(archive)).status_code == 200
    assert await shop.shelf() == 3


async def test_an_order_closed_before_receipts_were_counted_gives_nothing(shop: Shop):
    archive = await shop.printed(8, await shop.line(5))
    await shop.db.execute(update(Project).where(Project.id == shop.order_id).values(status="completed"))
    await shop.db.commit()
    await shop.delete()
    assert await shop.shelf() == 0
    assert (await shop.count_into_stock(archive)).status_code == 200


async def test_defects_recorded_later(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.delete()
    await shop.defective(archive, 1)
    assert await shop.shelf() == 5
    await shop.defective(archive, 8)
    assert await shop.shelf() == 0


async def test_a_used_print_that_was_no_success_after_all(shop: Shop):
    """Only what stands under its own name goes, and comes back."""
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.delete()
    assert (await shop.edit(archive, status="failed")).status_code == 200
    assert await shop.shelf() == 0
    assert (await shop.edit(archive, status="completed")).status_code == 200
    assert await shop.shelf() == 6


async def test_the_file_read_again(shop: Shop):
    """The rows are made anew, and what was used stays used."""
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.delete()
    objects = dict.fromkeys(range(8), "body")
    await archive_parts.seed_archive_parts(shop.db, await shop.archive(archive), printable_objects=objects)
    await shop.db.commit()
    rows = await shop.db.execute(select(PrintArchivePart.quantity, PrintArchivePart.used))
    assert rows.all() == [(8, 2)]


async def test_a_batch_with_a_used_print_files_nothing(shop: Shop):
    line = await shop.line(20)
    used, spare = await shop.printed(4, line), await shop.printed(5, line)
    await shop.fulfil(line, receive=4)
    await shop.delete()
    assert (await shop.file_under(await shop.another_order(), spare, used)).status_code == 409
    assert await shop.shelf() == 5
    assert (await shop.archive(spare)).project_id is None


async def test_an_object_two_products_count(shop: Shop):
    """The credit goes to the product that was first, though the order was for the other."""
    other = await shop.second_product()
    line = await other.line(20)
    archive = await shop.printed(8, line)
    await other.fulfil(line, receive=2)
    await shop.delete()
    assert (await shop.shelf(), await other.shelf(), await other.finished()) == (6, 0, 2)
    await _gives_the_next_order(shop, archive, 6)


async def test_a_print_filed_under_another_products_line(shop: Shop):
    """The line of a product that does not have the plate counts the object all the same."""
    other = await shop.second_product(on_the_plate=False)
    line = await other.line(20)
    archive = await shop.printed(8, line)
    await other.fulfil(line, receive=5, issue=5)
    await shop.delete()
    assert (await shop.shelf(), await other.shelf()) == (3, 0)
    await _gives_the_next_order(shop, archive, 3)


async def test_a_plate_that_became_another_products(shop: Shop):
    other = await shop.second_product(on_the_plate=False)
    line = await shop.line(20)
    await shop.printed(8, line)
    await shop.cancel(prints_to_stock=True)
    await shop.db.execute(update(ProductPlate).values(product_id=other.product_id))
    await shop.db.commit()
    await shop.delete()
    assert (await shop.shelf(), await other.shelf()) == (8, 0)


async def test_a_print_moved_to_the_line_of_another_product(shop: Shop):
    """Both count the object: what the first line used is not the second's to give."""
    other = await shop.second_product()
    first, second = await shop.line(4), await other.line(4)
    archive = await shop.printed(4, first)
    await shop.fulfil(first, receive=4, issue=4)
    await shop.refile(archive, second)
    assert await other.can_receive(second) == 0
    await shop.cancel(prints_to_stock=True)
    await shop.delete()
    assert (await shop.shelf(), await other.shelf()) == (0, 0)


async def test_a_print_whose_file_no_product_claims(shop: Shop):
    """It was filed by hand and used all the same: the other print keeps what it made."""
    line = await shop.line(20)
    unknown, known = await shop.printed(5, line), await shop.printed(5, line)
    await shop.db.execute(update(PrintArchive).where(PrintArchive.id == unknown).values(library_file_id=None))
    await shop.db.commit()
    await shop.fulfil(line, receive=5)
    await shop.delete()
    assert await shop.shelf() == 5
    await _gives_the_next_order(shop, known, 5)
    assert (await shop.file_under(await shop.another_order(), unknown)).status_code == 409


async def test_a_line_that_was_removed_first(shop: Shop):
    """What another line used is still known when the order goes."""
    first, second = await shop.line(5), await shop.line(5)
    archive = await shop.printed(9, second)
    await shop.fulfil(second, receive=5)
    await shop.remove(first)
    await shop.delete()
    assert await shop.shelf() == 4
    await _gives_the_next_order(shop, archive, 4)


async def test_a_removed_line_that_gave_everything(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.cancel(prints_to_stock=True)
    await shop.remove(line)
    assert await shop.shelf() == 8
    again = await shop.line(20)
    assert (await shop.read())[again]["usable"] == 0
    await shop.banked(0)
    await shop.delete()
    assert await shop.shelf() == 8
    await _is_used_up(shop, archive)


async def test_a_print_leaves_the_order_after_its_line(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=5)
    await shop.remove(line)
    assert (await shop.leave("editor", archive)).status_code == 200
    assert (await shop.shelf(), await shop.finished()) == (3, 5)


@pytest.mark.parametrize("mode", ["product", "parts"])
async def test_a_removed_line_and_a_new_one(shop: Shop, mode: str):
    """The new line has what the first one left."""
    line = await shop.line(8, mode=mode)
    await shop.printed(8, line)
    takes = {"receive": 5, "issue": 5}
    await shop.fulfil(line, **({"parts": [{"part_id": shop.part_id, **takes}]} if mode == "parts" else takes))
    await shop.remove(line)
    again = await shop.line(8)
    assert await shop.can_receive(again) == 3
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (3, 0)


async def test_a_removed_line_used_its_own_prints_first(shop: Shop):
    first, second = await shop.line(5), await shop.line(5)
    await shop.printed(5, first)
    await shop.printed(5, second)
    await shop.fulfil(second, receive=5)
    await shop.remove(second)
    assert (await shop.read())[first]["usable"] == 5
    assert await shop.can_receive(first) == 5


async def test_a_removed_line_whose_print_is_now_anothers(shop: Shop):
    first, second = await shop.line(4), await shop.line(4)
    archive = await shop.printed(4, first)
    await shop.fulfil(first, receive=4, issue=4)
    await shop.refile(archive, second)
    await shop.remove(first)
    assert await shop.can_receive(second) == 0
    await shop.delete()
    assert await shop.shelf() == 0


async def test_two_sizes_of_one_product(shop: Shop):
    """Each has a body of its own, and only a plate of clips in common: what one used is not the other's."""
    large = await shop.relative()
    first, second = await shop.line(5), await large.line(5)
    archive = await shop.printed(5, first)
    await large.printed(5, second)
    await shop.fulfil(first, receive=5, issue=5)
    assert (await shop.leave("editor", archive)).status_code == 409
    assert await large.can_receive(second) == 5
    await shop.defective(archive, 2)
    assert await large.can_receive(second) == 5
    assert (await shop.cancel_preview())["parts"] == [{"name": "body", "count": 5}]
    await shop.cancel(prints_to_stock=True)
    await shop.delete()
    assert (await shop.shelf(), await large.shelf()) == (0, 5)


async def test_a_print_moved_to_a_product_without_its_plate(shop: Shop):
    """Whoever counts it, it is the same four pieces."""
    other = await shop.second_product(on_the_plate=False)
    first, second = await shop.line(4), await other.line(4)
    archive = await shop.printed(4, first)
    await shop.fulfil(first, receive=4, issue=4)
    await shop.refile(archive, second)
    assert await other.can_receive(second) == 0
    await shop.delete()
    assert (await shop.shelf(), await other.shelf()) == (0, 0)


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
@pytest.mark.parametrize("shares_the_plate", [False, True])
async def test_the_print_that_joins_two_products_stays(shop: Shop, door: str, shares_the_plate: bool):
    """What was received of it is its own: the other product's prints do not answer for it once it is gone."""
    other = await shop.second_product(on_the_plate=shares_the_plate)
    first, second = await shop.line(5), await other.line(4)
    joining = await shop.printed(4, second)
    if shares_the_plate:
        await shop.own_plate()
    own = await shop.printed(5, first)
    await other.fulfil(second, receive=4)
    assert (await shop.leave(door, joining)).status_code == 409
    assert (await shop.leave(door, own)).status_code == 200
    await shop.delete()
    held = await shop.shelf() + await other.shelf() + await shop.finished() + await other.finished()
    assert held == (4 if door == "another order" else 9)


@pytest.mark.parametrize("door", ["editor", "the order"])
@pytest.mark.parametrize("to", ["its own line", "no line"])
@pytest.mark.parametrize("shares_a_plate", [False, True])
async def test_a_print_received_under_a_foreign_line_does_not_go_home(
    shop: Shop, door: str, to: str, shares_a_plate: bool
):
    """There it would be received again: what the foreign line has of it is on the books."""
    other = await shop.second_product(on_the_plate=shares_a_plate)
    if shares_a_plate:
        await shop.own_plate()
    home, foreign = await shop.line(4), await other.line(4)
    archive = await shop.printed(4, foreign)
    target = home if to == "its own line" else None
    before = [await shop.can_receive(home), await other.can_receive(foreign)]
    assert before == [0, 4]
    await shop._ok(await shop.moves(door, archive, target))
    await shop._ok(await shop.moves(door, archive, foreign))
    await other.fulfil(foreign, receive=4)
    refused = await shop.moves(door, archive, target)
    assert (refused.status_code, refused.json()["detail"]) == (409, RECEIVED_THERE)
    assert await shop.can_receive(home) == 0
    await shop.delete()
    assert await shop.shelf() + await other.shelf() + await other.finished() == 4


async def test_a_print_of_no_line_in_the_order(shop: Shop):
    """The order has no line of its product: out of the foreign one nothing would answer for it."""
    other = await shop.second_product(on_the_plate=False)
    foreign = await other.line(4)
    archive = await shop.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    assert (await shop.moves("editor", archive, None)).status_code == 409
    await shop.delete()
    assert await shop.shelf() + await other.shelf() + await other.finished() == 4


async def test_a_removed_line_leaves_another_its_own_print(shop: Shop):
    """The large one's line held the only print of the small one: what the small one's line received is that
    print's, and the removed line's came from the large prints."""
    large = await shop.relative()
    small_line, large_line = await shop.line(4), await large.line(6)
    await shop.printed(2, large_line)
    first = await large.printed(2, small_line)
    await large.printed(4)
    await shop.fulfil(small_line, receive=2)
    await large.fulfil(large_line, receive=2)
    await shop.refile(first, None)
    await shop.remove(large_line)
    await shop.delete()
    assert (await shop.finished(), await large.finished()) == (2, 2)
    assert (await shop.shelf(), await large.shelf()) == (0, 4)


async def test_a_line_whose_prints_another_received_stays(shop: Shop):
    """Two sizes were one object only by the print filed under that line: without it nothing would say
    where the other line's goods came from."""
    large = await shop.relative()
    small_line, large_line = await shop.line(4), await large.line(6)
    first = await large.printed(2, small_line)
    await shop.printed(1, large_line)
    await shop.fulfil(small_line, receive=2)
    await shop.refile(first, None)
    refused = await shop.client.delete(f"{shop.url}/lines/{large_line}")
    assert (refused.status_code, refused.json()["detail"]) == (409, LINE_STAYS.format("Pipe"))
    assert await large.can_receive(large_line) == 1
    await shop.refile(first, small_line)
    await shop.remove(large_line)
    await shop.delete()
    assert await shop.finished() + await shop.shelf() + await large.shelf() == 3


@pytest.mark.parametrize("received", [0, 3])
async def test_a_line_of_another_material_goes_after_a_defect(shop: Shop, received: int):
    """The other line's goods are its own print's, and it was not that print that ran short."""
    petg, pla = await shop.line(5, material="PETG"), await shop.line(5, material="PLA")
    leaves = await shop.printed(8, material="PETG")
    bad = await shop.printed(5, material="PLA")
    await shop.fulfil(pla, receive=5)
    if received:
        await shop.fulfil(petg, receive=received)
    await shop.defective(bad, 2)
    await shop.remove(petg)
    assert (await shop.leave("remove", leaves)).status_code == 200
    assert (await shop.shelf(), await shop.finished()) == (8 - received, 5 + received)
    await shop.defective(bad, 0)
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (8 - received, 5 + received)


async def test_a_line_goes_whose_prints_no_product_claims(shop: Shop):
    """The same of prints from outside the library: each is its line's by hand alone."""
    await shop.db.execute(delete(ProductPlate))
    await shop.db.commit()
    first, second = await shop.line(5), await shop.line(5)
    await shop.printed(8, first)
    bad = await shop.printed(5, second)
    await shop.fulfil(second, receive=5)
    await shop.defective(bad, 2)
    await shop.remove(first)


async def test_goods_of_a_print_of_another_material(shop: Shop):
    """Received under the wrong line by hand and filed back: with its line gone the print still answers for them."""
    petg, pla = await shop.line(5, material="PETG"), await shop.line(5, material="PLA")
    archive = await shop.printed(8, pla, material="PETG")
    await shop.fulfil(pla, receive=5)
    await shop.refile(archive, petg)
    await shop.remove(petg)
    assert (await shop.leave("remove", archive)).status_code == 409
    again = await shop.line(8, material="PETG")
    assert await shop.can_receive(again) == 3
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (3, 5)


async def test_a_wrong_print_goes_home_after_a_defect(shop: Shop):
    """Nothing was received of it: the line's own print made all that was, and is only short of it now."""
    other = await shop.second_product(on_the_plate=False)
    await other.own_plate()
    home, foreign = await shop.line(4), await other.line(4)
    wrong, own = await shop.printed(4, foreign), await other.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    await shop.defective(own, 1)
    await shop.refile(wrong, home)
    assert (await shop.can_receive(home), await other.can_receive(foreign)) == (4, 0)
    await shop.defective(own, 0)
    assert (await shop.can_receive(home), await other.can_receive(foreign)) == (4, 0)


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
async def test_the_goods_of_a_replacement_stay_its_own(shop: Shop, door: str):
    """The line's own print was scrapped before the receipt: its pieces answer for nothing that was received.
    Under another line, or under none, the replacement still does – and so it does not leave the order."""
    pla, petg = await shop.line(5, material="PLA"), await shop.line(5, material="PETG")
    await shop.defective(await shop.printed(5, pla, material="PLA"), 5)
    instead = await shop.printed(5, pla, material="PETG")
    await shop.fulfil(pla, receive=5)
    assert (await shop.leave(door, instead)).status_code == 409
    await shop.refile(instead, petg)
    assert await shop.can_receive(petg) == 0
    assert (await shop.leave(door, instead)).status_code == 409
    await shop.remove(petg)
    assert (await shop.leave(door, instead)).status_code == 409
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (0, 5)


@pytest.mark.parametrize("door", ["editor", "the order"])
async def test_a_replacement_of_another_product_does_not_go_home(shop: Shop, door: str):
    other = await shop.second_product(on_the_plate=False)
    await other.own_plate()
    home, foreign = await shop.line(4), await other.line(4)
    await shop.defective(await other.printed(4, foreign), 4)
    instead = await shop.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    refused = await shop.moves(door, instead, home)
    assert (refused.status_code, refused.json()["detail"]) == (409, RECEIVED_THERE)
    assert await shop.can_receive(home) == 0


async def test_a_replacement_no_product_claims(shop: Shop):
    """A print from outside the library is its line's by hand alone: neither moved to no line nor left there by
    the line's removal does it answer for what was received of it."""
    await shop.db.execute(delete(ProductPlate))
    await shop.db.commit()
    first, second = await shop.line(5), await shop.line(5)
    await shop.defective(await shop.printed(5, first), 5)
    instead = await shop.printed(5, first)
    await shop.fulfil(first, receive=5)
    refused = await shop.moves("editor", instead, None)
    assert (refused.status_code, refused.json()["detail"]) == (409, RECEIVED_THERE)
    await shop.refile(instead, second)
    refused = await shop.client.delete(f"{shop.url}/lines/{second}")
    assert (refused.status_code, refused.json()["detail"]) == (409, LINE_STAYS.format("Pipe"))
    await shop.refile(instead, first)
    await shop.remove(second)
    assert (await shop.leave("remove", instead)).status_code == 409


async def test_the_goods_that_would_lose_their_prints_are_named(shop: Shop):
    """Not those of the prints under the line that goes: these only made the two sizes one object."""
    large = await shop.relative()
    small_line, first, second = await shop.line(4), await large.line(6), await large.line(6)
    theirs = await large.printed(2, small_line)
    await shop.printed(1, first)
    await shop.fulfil(small_line, receive=2)
    await shop.refile(theirs, second)
    refused = await shop.client.delete(f"{shop.url}/lines/{first}")
    assert (refused.status_code, refused.json()["detail"]) == (409, LINE_STAYS.format("Pipe"))
    await shop.refile(theirs, small_line)
    await shop.remove(first)


@pytest.mark.parametrize("filed", [True, False])
async def test_the_last_line_of_a_product_whose_print_another_received(shop: Shop, filed: bool):
    """The order knows the print by that line alone: its product claims the plate, and no other does."""
    other = await shop.second_product(on_the_plate=False)
    home, foreign = await shop.line(4), await other.line(4)
    theirs = await shop.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    await shop.printed(1, foreign)
    await shop.refile(theirs, home if filed else None)
    refused = await shop.client.delete(f"{shop.url}/lines/{home}")
    assert (refused.status_code, refused.json()["detail"]) == (409, LINE_STAYS.format("Other pipe"))
    await shop.refile(theirs, foreign)
    await shop.remove(home)
    assert (await shop.leave("editor", theirs)).status_code == 409
    await shop.delete()
    assert await shop.shelf() + await other.shelf() + await other.finished() == 5


async def test_only_goods_the_removal_leaves_are_named(shop: Shop):
    """A line whose print stands under its neighbour has nothing of its own – and lacks nothing: the two are of
    one product."""
    first, neighbour = await shop.line(4), await shop.line(4)
    moved = await shop.printed(4, first)
    await shop.fulfil(first, receive=4)
    await shop.refile(moved, neighbour)
    other = await shop.second_product(on_the_plate=False)
    await other.unclaimed_file()
    theirs, goes = await other.line(2), await other.line(2)
    print_id = await other.printed(2, theirs)
    await other.fulfil(theirs, receive=2)
    await shop.refile(print_id, goes)
    refused = await shop.client.delete(f"{shop.url}/lines/{goes}")
    assert (refused.status_code, refused.json()["detail"]) == (409, LINE_STAYS.format("Other pipe"))
    await shop.refile(print_id, theirs)
    await shop.remove(goes)


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
async def test_a_print_whose_file_was_unlinked_does_not_take_its_goods_along(shop: Shop, door: str):
    """No product counts it now, and it is still the one the goods came from."""
    line = await shop.line(4)
    received = await shop.printed(4)
    await shop.fulfil(line, receive=4)
    await shop.printed(1, line)
    await shop.unlink()
    assert (await shop.leave(door, received)).status_code == 409
    await shop.link()
    assert (await shop.leave(door, received)).status_code == 409
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (1, 4)


async def test_the_others_answer_for_a_print_whose_file_was_unlinked(shop: Shop):
    line = await shop.line(4)
    received = await shop.printed(4)
    await shop.fulfil(line, receive=4)
    await shop.printed(5, line)
    await shop.unlink()
    assert (await shop.leave("editor", received)).status_code == 200
    await shop.link()
    assert await shop.can_receive(line) == 0
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (1, 4)
    assert (await shop.count_into_stock(received)).status_code == 200
    assert await shop.shelf() == 5


async def test_a_print_whose_file_was_unlinked_stays_used(shop: Shop):
    """Another print goes, and it says all the same what was received of it."""
    line = await shop.line(4)
    received = await shop.printed(4)
    await shop.fulfil(line, receive=4)
    stays, goes = await shop.printed(4, line), await shop.printed(4, line)
    await shop.unlink()
    assert (await shop.leave("editor", goes)).status_code == 200
    taken = select(PrintArchivePart.archive_id, PrintArchivePart.taken).where(PrintArchivePart.taken > 0)
    assert (await shop.db.execute(taken)).all() == [(received, 4)]
    await shop.link()
    assert (await shop.leave("editor", stays)).status_code == 200
    assert (await shop.leave("editor", received)).status_code == 409


@pytest.mark.parametrize("goes", ["the line", "the order"])
async def test_what_an_order_used_of_a_print_whose_file_was_unlinked(shop: Shop, goes: str):
    """It is written on that print, not on the one that is there to be counted."""
    line = await shop.line(4)
    received = await shop.printed(4)
    await shop.fulfil(line, receive=4)
    whole = await shop.printed(4, line)
    await shop.unlink()
    if goes == "the line":
        await shop.remove(line)
        await shop.link()
        await shop.line(4)
    await shop.delete()
    if goes == "the order":
        # The order had as much as it received: what stood on the shelf nobody could tell.
        assert await shop.shelf() == 0
        await shop.link()
        assert (await shop.count_into_stock(whole)).status_code == 200
    assert (await shop.shelf(), await shop.finished()) == (4, 4)
    await _is_used_up(shop, received)
    await _gives_the_next_order(shop, whole, 4)


async def _taken(shop: Shop) -> list[tuple[int, str, int, int]]:
    """What the prints say: the print, the object, taken by the order, used by one that is gone."""
    row = PrintArchivePart
    said = select(row.archive_id, row.name, row.taken, row.used).order_by(row.id)
    return [tuple(line) for line in await shop.db.execute(said)]


@pytest.mark.parametrize("linked", ["before the order goes", "after"])
async def test_a_line_goes_whose_kits_came_from_a_print_without_its_file(shop: Shop, linked: str):
    """Each of its objects answers for its own part."""
    await shop.second_part()
    first, second = await shop.line(4), await shop.line(4)
    print_id = await shop.printed(8, lid=8)
    await shop.fulfil(first, receive=4)
    await shop.fulfil(second, receive=4)
    await shop.unlink()
    await shop.remove(first)
    assert await _taken(shop) == [(print_id, "body", 4, 4), (print_id, "lid", 4, 4)]
    if linked == "after":
        await shop.delete()
        await shop.link()
    else:
        await shop.link()
        await shop.delete()
    assert (await shop.free(), await shop.finished()) == ({"body": 0, "lid": 0}, 8)
    assert (await shop.count_into_stock(print_id)).status_code == 409


async def test_a_print_without_its_file_is_filed_under_the_line_that_stays(shop: Shop):
    await shop.second_part()
    first, second = await shop.line(4), await shop.line(4)
    print_id = await shop.printed(8, lid=8)
    await shop.fulfil(first, receive=4)
    await shop.fulfil(second, receive=4)
    await shop.unlink()
    await shop.remove(first)
    await shop.refile(print_id, second)
    await shop.banked(0)


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
@pytest.mark.parametrize("lines", [1, 2])
async def test_one_of_two_prints_without_their_file_leaves(shop: Shop, door: str, lines: int):
    """The one that stays answers for its own, and the others take over what the leaving one gave – no more."""
    await shop.second_part()
    received = [await shop.line(8 // lines) for _ in range(lines)]
    stays, goes = await shop.printed(4, lid=4), await shop.printed(4, lid=4)
    for line in received:
        await shop.fulfil(line, receive=8 // lines)
    third = await shop.printed(6, received[0], lid=6)
    await shop.unlink()
    assert (await shop.leave(door, goes)).status_code == 200
    assert [row[2] for row in await _taken(shop) if row[0] == stays] == [4, 4]
    assert [row[2] for row in await _taken(shop) if row[0] == third] == [4, 4]


async def test_two_products_whose_files_were_unlinked(shop: Shop):
    """The lamps' print leaves, and it is the lamps that are asked about."""
    lamp = await shop.lamp()
    pipes, lamps = await shop.line(4), await lamp.line(4)
    await shop.printed(4)
    goes = await lamp.printed(4, name="shade")
    await shop.fulfil(pipes, receive=4)
    await lamp.fulfil(lamps, receive=4)
    instead = await lamp.printed(4, lamps, name="shade")
    await shop.unlink()
    await lamp.unlink()
    assert (await shop.leave("editor", goes)).status_code == 200
    assert [row[2] for row in await _taken(shop) if row[0] == instead] == [4]
    assert (await shop.leave("editor", instead)).status_code == 409


@pytest.mark.parametrize("filed", [True, False])
async def test_a_print_leaves_after_a_part_left_the_product(shop: Shop, filed: bool):
    """No print can answer for a part nobody counts, and it goes onto no shelf."""
    await shop.second_part()
    line = await shop.line(4)
    goes = await shop.printed(4, line if filed else None, lid=4)
    await shop.fulfil(line, receive=4)
    instead = await shop.printed(4, line if filed else None, lid=4)
    lid = await shop.db.scalar(select(ProductPart.id).where(ProductPart.name == "lid"))
    gone = await shop.client.delete(f"/api/v1/products/{shop.product_id}/parts/{lid}")
    assert gone.status_code < 300
    assert (await shop.leave("editor", goes)).status_code == 200
    assert (await shop.leave("editor", instead)).status_code == 409


@pytest.mark.parametrize("goes", ["the order", "the line"])
async def test_goods_no_other_print_explains_are_of_the_one_without_its_file(shop: Shop, goes: str):
    """Received before the prints said what was taken of them (m338): the objects of that name are what there is."""
    await shop.second_part()
    line = await shop.line(4)
    print_id = await shop.printed(5, lid=4)
    await shop.fulfil(line, receive=4)
    await shop.db.execute(update(PrintArchivePart).values(taken=0))
    await shop.db.commit()
    await shop.unlink()
    if goes == "the line":
        await shop.remove(line)
    await shop.delete()
    await shop.link()
    await shop.count_into_stock(print_id)
    assert (await shop.free(), await shop.finished()) == ({"body": 1, "lid": 0}, 4)


@pytest.mark.parametrize("same_name", [True, False])
@pytest.mark.parametrize("goes", ["the order", "the old line", "the new line"])
async def test_a_print_without_its_file_answers_for_no_other_product(shop: Shop, goes: str, same_name: bool):
    """The other's goods were received before the prints said whose they were (m338). Their own print has them."""
    if same_name:
        old = await shop.second_product(on_the_plate=False)
        await old.own_plate()
    else:
        old = await shop.lamp()
    old_line, new_line = await old.line(4), await shop.line(4)
    theirs = await old.printed(4, name=old.part.name)
    await old.fulfil(old_line, receive=4)
    await shop.db.execute(update(PrintArchivePart).values(taken=0))
    await shop.db.commit()
    ours = await shop.printed(4)
    await shop.fulfil(new_line, receive=4)
    await shop.unlink()
    if goes != "the order":
        await shop.remove(old_line if goes == "the old line" else new_line)
    await shop.delete()
    await shop.link()
    for print_id in (theirs, ours):
        assert (await shop.count_into_stock(print_id)).status_code == 409
    assert (await old.shelf(), await old.finished(), await shop.shelf(), await shop.finished()) == (0, 4, 0, 4)


async def test_the_goods_of_a_line_that_goes_are_not_the_ones_named(shop: Shop):
    """They go with it. And of a product whose print has no file nothing is taken by that."""
    other, lamp = await shop.second_product(on_the_plate=False), await shop.lamp()
    home, foreign, lamps = await shop.line(6), await other.line(6), await lamp.line(6)
    theirs = await shop.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    await shop.printed(1, foreign)
    await shop.refile(theirs, home)
    await shop.printed(5, home)
    await shop.fulfil(home, receive=5)
    await lamp.printed(6, name="shade")
    await lamp.fulfil(lamps, receive=6)
    await lamp.unlink()
    refused = await shop.client.delete(f"{shop.url}/lines/{home}")
    assert (refused.status_code, refused.json()["detail"]) == (409, LINE_STAYS.format("Other pipe"))
    await shop.refile(theirs, foreign)
    await shop.remove(home)


async def test_what_was_not_received_goes_home(shop: Shop):
    """A print filed under the wrong product is put right while nothing of it is used."""
    other = await shop.second_product(on_the_plate=False)
    home, foreign = await shop.line(8), await other.line(8)
    wrong, right = await shop.printed(4, foreign), await shop.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    await shop.refile(wrong, home)
    assert (await shop.can_receive(home), await other.can_receive(foreign)) == (4, 0)
    assert (await shop.moves("editor", right, home)).status_code == 409


@pytest.mark.parametrize("bad", [2, 5])
async def test_a_defect_that_was_a_mistake_brings_nothing_back(shop: Shop, bad: int):
    line = await shop.line(5)
    archive = await shop.printed(5, line)
    await shop.fulfil(line, receive=5, issue=5)
    await shop.defective(archive, bad)
    await shop.remove(line)
    await shop.defective(archive, 0)
    assert await shop.can_receive(await shop.line(5)) == 0
    await shop.delete()
    assert await shop.shelf() == 0
    await _is_used_up(shop, archive)


async def test_a_defect_that_was_a_mistake_after_all_was_given(shop: Shop):
    archive = await shop.printed(5, await shop.line(5))
    await shop.cancel(prints_to_stock=True)
    await shop.defective(archive, 2)
    await shop.delete()
    await shop.defective(archive, 0)
    assert await shop.shelf() == 5
    await _is_used_up(shop, archive)


async def test_a_hidden_piece_is_looked_for_on_the_lines_own_print(shop: Shop):
    first, second = await shop.line(5), await shop.line(5)
    own, other = await shop.printed(5, first), await shop.printed(5, second)
    await shop.fulfil(first, receive=5, issue=5)
    await shop.fulfil(second, receive=5, issue=5)
    await shop.defective(own, 2)
    await shop.defective(other, 3)
    await shop.remove(first)
    rows = await shop.db.execute(
        select(PrintArchivePart.archive_id, PrintArchivePart.used).order_by(PrintArchivePart.archive_id)
    )
    assert rows.all() == [(own, 5), (other, 0)]


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
async def test_a_print_called_defective_after_it_was_used_stays(shop: Shop, door: str):
    """Without it nothing in the order answers for what was received; one the order never needed may go."""
    line = await shop.line(5)
    archive = await shop.printed(5, line)
    await shop.fulfil(line, receive=5, issue=5)
    await shop.defective(archive, 5)
    assert (await shop.leave(door, archive)).status_code == 409
    await shop.defective(archive, 0)
    never_used = await shop.printed(5, line)
    await shop.defective(never_used, 5)
    assert (await shop.leave(door, never_used)).status_code == 200


@pytest.mark.parametrize("door", ["editor", "remove", "another order"])
async def test_a_used_print_stays_with_its_order(shop: Shop, door: str):
    """Its line is gone, its goods are not: nothing of it is anybody else's, and it could not come back."""
    line = await shop.line(5)
    archive = await shop.printed(5, line)
    await shop.fulfil(line, receive=5)
    await shop.remove(line)
    refused = await shop.leave(door, archive)
    assert (refused.status_code, refused.json()["detail"]["error"]) == (409, "print_used")
    assert (await shop.archive(archive)).project_id == shop.order_id
    assert (await shop.leave("trash", archive)).status_code == 200


@pytest.mark.parametrize(("known_late", "left"), [(True, 2), (False, 0)])
async def test_a_removed_line_leaves_the_others_what_they_used(shop: Shop, known_late: bool, left: int):
    """What the first line received was good then: its own print answers for it, and the rest of the second's
    stays. A defect recorded before that was written down (m338) says nothing of the kind: the first line's rest
    is taken from the second's print, and not from what the second received."""
    first, second = await shop.line(4), await shop.line(8)
    archive = await shop.printed(4, first)
    await shop.fulfil(first, receive=4, issue=4)
    await shop.printed(8, second)
    await shop.fulfil(second, receive=6, issue=6)
    await shop.defective(archive, 4)
    if not known_late:
        await shop.db.execute(update(PrintArchivePart).values(taken=0))
        await shop.db.commit()
    await shop.remove(first)
    assert await shop.can_receive(second) == left
    await shop.delete()
    assert await shop.shelf() == left
