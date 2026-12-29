"""A deleted order gives free stock only what it did not use of its prints, and a print whose parts it
used is neither counted nor filed again."""

from __future__ import annotations

import pytest
from sqlalchemy import update

from backend.app.models.archive import PrintArchive
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

USED = {
    "error": "print_used",
    "message": "An order that was deleted has used parts of this print – they are counted already",
}
COUNTED = "This print has already been counted into stock"


async def _is_used_up(shop: Shop, archive: int) -> None:
    """No door takes the print: neither of the two that file it, nor the stock's."""
    order, before = await shop.another_order(), await shop.shelf()
    answers = [
        await shop.file_under(order, archive),
        await shop.edit(archive, project_id=order),
        await shop.count_into_stock(archive),
    ]
    assert [answer.status_code for answer in answers] == [409, 409, 409]
    assert [answer.json()["detail"] for answer in answers] == [USED, USED, COUNTED]
    assert await shop.shelf() == before


async def _is_ordinary(shop: Shop, archive: int, holds: int) -> None:
    """The next order takes the print, and its parts back off the shelf."""
    before = await shop.shelf()
    assert (await shop.file_under(await shop.another_order(), archive)).status_code == 200
    assert await shop.shelf() == before - holds


async def test_the_rest_of_a_deleted_order(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.delete()
    assert (await shop.shelf(), await shop.finished()) == (6, 2)
    await _is_used_up(shop, archive)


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
    await _is_used_up(shop, archive)


async def test_prints_that_kept_all_they_made_stay_ordinary(shop: Shop):
    line = await shop.line(20)
    older, newer = await shop.printed(4, line), await shop.printed(5, line)
    await shop.fulfil(line, receive=4)
    await shop.delete()
    assert await shop.shelf() == 5
    await _is_used_up(shop, older)
    await _is_ordinary(shop, newer, 5)


async def test_a_line_uses_its_own_prints_first(shop: Shop):
    first, second = await shop.line(5), await shop.line(5)
    other, own = await shop.printed(5, first), await shop.printed(5, second)
    await shop.fulfil(second, receive=5)
    await shop.delete()
    assert await shop.shelf() == 5
    await _is_used_up(shop, own)
    await _is_ordinary(shop, other, 5)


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
    await _is_ordinary(shop, archive, 8)


async def test_a_completed_order_gives_nothing(shop: Shop):
    line = await shop.line(5)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=5, issue=5)
    await shop.complete()
    await shop.delete()
    assert await shop.shelf() == 0
    await _is_used_up(shop, archive)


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
    assert await shop.shelf() == 6


async def test_a_used_print_that_was_no_success_after_all(shop: Shop):
    """Only what stands under its own name goes back, and it is not credited again."""
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.delete()
    assert (await shop.edit(archive, status="failed")).status_code == 200
    assert await shop.shelf() == 0
    assert (await shop.edit(archive, status="completed")).status_code == 200
    assert await shop.shelf() == 0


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
    other = Product(name="Other")
    shop.db.add(other)
    await shop.db.flush()
    part = ProductPart(product_id=other.id, kind="printed", name="body", name_key="body", qty_per_unit=1)
    shop.db.add_all([part, ProductPlate(product_id=other.id, library_file_id=shop.file_id, plate_index=1)])
    await shop.db.flush()
    first, shop.product_id = shop.product_id, other.id
    shop.part, shop.part_id = part, part.id
    await shop.db.commit()
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=2)
    await shop.delete()
    assert await shop.shelf() == 0
    assert await shop.shelf_of(first) == 6
    await _is_used_up(shop, archive)


async def test_a_print_whose_file_no_product_claims(shop: Shop):
    """It was filed by hand and used all the same: the other print keeps what it made."""
    line = await shop.line(20)
    unknown, known = await shop.printed(5, line), await shop.printed(5, line)
    await shop.db.execute(update(PrintArchive).where(PrintArchive.id == unknown).values(library_file_id=None))
    await shop.db.commit()
    await shop.fulfil(line, receive=5)
    await shop.delete()
    assert await shop.shelf() == 5
    await _is_ordinary(shop, known, 5)
    assert (await shop.file_under(await shop.another_order(), unknown)).status_code == 409


async def test_a_line_that_was_removed_first(shop: Shop):
    """What another line used is still known when the order goes."""
    first, second = await shop.line(5), await shop.line(5)
    archive = await shop.printed(9, second)
    await shop.fulfil(second, receive=5)
    await shop._ok(await shop.client.delete(f"{shop.url}/lines/{first}"))
    await shop.delete()
    assert await shop.shelf() == 4
    await _is_used_up(shop, archive)
