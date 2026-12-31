"""A file is taken out of its product after the order took goods of its prints (m340).

The prints keep whose they were counted as (``print_archive_parts.taken_for``), so the order's books, and what goes
back to stock when it is gone, are the same as with the file in place."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.migrations import m340_print_pieces_taken_for as m340
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.product import ProductPart, ProductPlate
from backend.app.services import part_stock
from backend.app.services.archive_parts import seed_archive_parts
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401 — pytest fixture
from backend.tests.integration.test_product_merge import merge

pytestmark = [pytest.mark.asyncio]


async def _said(shop: Shop) -> list[tuple[int, str, int, int]]:
    """The print, the object, taken by the order, used by one that is gone."""
    row = PrintArchivePart
    said = select(row.archive_id, row.name, row.taken, row.used).order_by(row.id)
    return [tuple(line) for line in await shop.db.execute(said)]


async def _books(*shops: Shop) -> tuple[int, int]:
    """Units and free parts of all these products."""
    shops[0].db.expire_all()
    return sum([await one.finished() for one in shops]), sum([await one.shelf() for one in shops])


async def _whose(shop: Shop) -> list[list[int] | None]:
    """The products each object was counted for when the order took goods of its print."""
    shop.db.expire_all()
    return list(await shop.db.scalars(select(PrintArchivePart.taken_for).order_by(PrintArchivePart.id)))


async def _old(shop: Shop) -> None:
    """As goods received before m338 are: their prints do not say what was taken of them."""
    await shop.db.execute(update(PrintArchivePart).values(taken=0))
    await shop.db.commit()


@pytest.mark.parametrize("goes", ["the order", "the first line", "the second line"])
@pytest.mark.parametrize("off", ["both", "the first", "the second"])
async def test_a_plate_two_products_share(shop: Shop, off: str, goes: str):
    other = await shop.second_product()
    lines = await shop.line(3), await other.line(3)
    print_id = await shop.printed(6)
    await shop.fulfil(lines[0], receive=3)
    await other.fulfil(lines[1], receive=3)
    without = {"both": [shop, other], "the first": [shop], "the second": [other]}[off]
    for one in without:
        await one.unlink()
    if goes != "the order":
        await shop.remove(lines[goes == "the second line"])
    await shop.delete()
    for one in without:
        await one.link()
    await shop.count_into_stock(print_id)
    assert await _books(shop, other) == (6, 0)
    assert await _said(shop) == [(print_id, "body", 0, 6)]


@pytest.mark.parametrize(("small", "big"), [(2, 3), (3, 2), (2, 5), (4, 4)])
async def test_two_sizes_whose_order_goes(shop: Shop, small: int, big: int):
    """Each has a body of its own from a file of its own, and the prints are filed to no line."""
    large = await shop.relative()
    lines = await shop.line(small), await large.line(big)
    prints = await shop.printed(small), await large.printed(big)
    await shop.fulfil(lines[0], receive=small)
    await large.fulfil(lines[1], receive=big)
    await shop.unlink()
    await large.unlink()
    await shop.delete()
    await shop.link()
    await large.link()
    for print_id in prints:
        await shop.count_into_stock(print_id)
    assert await _books(shop) == (small, 0)
    assert await _books(large) == (big, 0)


@pytest.mark.parametrize(("small", "big"), [(2, 3), (3, 2), (2, 5), (3, 3)])
@pytest.mark.parametrize("goes", ["the small one's", "the large one's"])
async def test_two_sizes_one_line_of_which_goes(shop: Shop, small: int, big: int, goes: str):
    large = await shop.relative()
    lines = await shop.line(small), await large.line(big)
    first, second = await shop.printed(small), await large.printed(big)
    await shop.fulfil(lines[0], receive=small)
    await large.fulfil(lines[1], receive=big)
    await shop.unlink()
    await large.unlink()
    which = goes == "the large one's"
    await shop.remove(lines[which])
    assert await _said(shop) == [
        (first, "body", small if which else 0, 0 if which else small),
        (second, "body", 0 if which else big, big if which else 0),
    ]
    await shop.link()
    await large.link()
    again = (shop, large)[which]
    assert await again.can_receive(await again.line(small + big)) == 0


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
async def test_the_only_print_of_a_size_stays(shop: Shop, door: str):
    """The other size has pieces to spare of a file it still has: they are not these."""
    large = await shop.relative()
    lines = await shop.line(3), await large.line(3)
    await shop.printed(3)
    theirs = await large.printed(3)
    await shop.fulfil(lines[0], receive=3)
    await large.fulfil(lines[1], receive=3)
    await shop.unlink()
    await large.unlink()
    await shop.own_plate()
    await shop.printed(3)
    assert (await large.leave(door, theirs)).status_code == 409


async def test_a_print_of_a_purged_file_goes_to_the_next_line(shop: Shop):
    """The line it was received for is gone, and so is the file. The new line has it, and nothing left of it."""
    large = await shop.relative()
    lines = await shop.line(2), await large.line(3)
    ours, _theirs = await shop.printed(3), await large.printed(3)
    await shop.fulfil(lines[0], receive=2)
    await large.fulfil(lines[1], receive=3)
    await shop.unlink()
    await large.unlink()
    await shop.db.execute(update(PrintArchive).values(library_file_id=None))
    await shop.db.commit()
    await shop.remove(lines[0])
    again = await shop.line(2)
    await shop.refile(ours, again)
    assert await shop.can_receive(again) == 1


@pytest.mark.parametrize("goes", ["the order", "the line", "the print"])
async def test_a_part_that_left_its_product_and_came_back(shop: Shop, goes: str):
    """Its pieces are in the units all the same."""
    await shop.second_part()
    line = await shop.line(4)
    print_id = await shop.printed(4, lid=4)
    await shop.fulfil(line, receive=4)
    lid = await shop.db.scalar(select(ProductPart.id).where(ProductPart.name == "lid"))
    gone = await shop.client.delete(f"/api/v1/products/{shop.product_id}/parts/{lid}")
    assert gone.status_code < 300
    if goes == "the line":
        await shop.remove(line)
    elif goes == "the print":
        await shop.printed(4, lid=4)
        assert (await shop.leave("editor", print_id)).status_code == 200
    await shop.delete()
    await shop.second_part()
    await shop.count_into_stock(print_id)
    assert (await shop.free())["lid"] == 0


@pytest.mark.parametrize("theirs", ["another product's", "of no product"])
async def test_a_print_that_gave_nothing_does_not_pay(shop: Shop, theirs: str):
    """The goods are old and their print had left. One of the same object by its name stands in the order."""
    line = await shop.line(4)
    ours = await shop.printed(4)
    large = await shop.relative()
    if theirs == "of no product":
        await large.unclaimed_file()
    other = await large.printed(4)
    await shop.fulfil(line, receive=4)
    await _old(shop)
    await shop.torn_out(ours)
    await shop.delete()
    if theirs == "of no product":
        await large.link()
        await shop.count_into_stock(other)
    assert await large.shelf() == 4


@pytest.mark.parametrize("old", [False, True])
async def test_a_file_that_moves_to_another_product_of_the_order(shop: Shop, old: bool):
    """What the first received of its print is not there for the second."""
    other = await shop.second_product(on_the_plate=False)
    first, second = await shop.line(4), await other.line(4)
    print_id = await shop.printed(6)
    await shop.fulfil(first, receive=4)
    if old:
        await _old(shop)
    await shop.unlink()
    await other.link()
    assert await other.can_receive(second) == 2
    await other.fulfil(second, receive=2)
    await shop.delete()
    await shop.count_into_stock(print_id)
    assert await _books(shop, other) == (6, 0)


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
@pytest.mark.parametrize("old", [False, True])
async def test_a_print_all_of_which_was_received_stays(shop: Shop, door: str, old: bool):
    line = await shop.line(4)
    print_id = await shop.printed(4)
    await shop.fulfil(line, receive=4)
    if old:
        await _old(shop)
    await shop.unlink()
    assert (await shop.leave(door, print_id)).status_code == 409


async def test_another_print_goes_all_the_same(shop: Shop):
    """The order is not short by the one without its file: nobody has to stay for it."""
    line = await shop.line(4)
    await shop.printed(4)
    await shop.fulfil(line, receive=4)
    await shop.unlink()
    await shop.own_plate()
    spare = await shop.printed(4)
    assert (await shop.leave("editor", spare)).status_code == 200


async def test_the_order_shows_what_it_showed(shop: Shop):
    line = await shop.line(6)
    await shop.printed(4)
    await shop.fulfil(line, receive=3)
    before = await shop.read()
    await shop.unlink()
    assert await shop.read() == before
    await shop.fulfil(line, receive=1)
    assert await shop.can_receive(line) == 0


async def test_a_print_nothing_was_taken_of_goes_with_its_file(shop: Shop):
    """Whoever unlinks a wrong file means it: what was not received is not the product's."""
    line = await shop.line(4)
    await shop.printed(4)
    await shop.unlink()
    assert await shop.can_receive(line) == 0


async def test_the_next_order_does_not_know_whose_it_was(shop: Shop):
    """The print left the first one, whose other prints answer for its goods. It gave nothing to the next one."""
    line = await shop.line(4)
    print_id = await shop.printed(4)
    await shop.fulfil(line, receive=4)
    await shop.printed(4)
    assert await _whose(shop) == [[shop.product_id], None]
    assert (await shop.leave("another order", print_id)).status_code == 200
    assert await _whose(shop) == [None, [shop.product_id]]


@pytest.mark.parametrize("left", ["one of two files", "a whole-file plate"])
async def test_a_print_says_only_whose_it_was(shop: Shop, left: str):
    """The products of the order its plate belonged to – not others of the farm that have the file."""
    stranger = await shop.second_product()
    line = await shop.line(4)
    if left == "a whole-file plate":
        await shop.db.execute(update(ProductPlate).values(plate_index=0))
        await shop.db.commit()
    await shop.printed(4)
    await shop.fulfil(line, receive=4)
    assert await _whose(shop) == [[shop.product_id]]
    await shop.db.execute(delete(ProductPlate).where(ProductPlate.product_id != stranger.product_id))
    await shop.db.commit()
    assert await shop.can_receive(await stranger.line(4)) == 0


async def test_a_file_read_again_changes_nothing(shop: Shop):
    line = await shop.line(4)
    print_id = await shop.printed(4)
    await shop.fulfil(line, receive=4)
    archive = await shop.archive(print_id)
    await seed_archive_parts(shop.db, archive, printable_objects={1: "body", 2: "body", 3: "lid"})
    await shop.db.commit()
    assert await _whose(shop) == [[shop.product_id], None]


async def test_a_product_that_is_deleted_is_forgotten(shop: Shop):
    """The next one may get its number."""
    other = await shop.second_product()
    lines = await shop.line(2), await other.line(2)
    await shop.printed(6)
    await shop.banked(2)
    assert await _whose(shop) == [[shop.product_id, other.product_id]]
    for one, line, left in ((other, lines[1], [[shop.product_id]]), (shop, lines[0], [None])):
        await shop.remove(line)
        gone = await shop.client.delete(f"/api/v1/products/{one.product_id}")
        assert gone.status_code < 300, gone.text
        assert await _whose(shop) == left


# --- the shelf remembers too --------------------------------------------------------------


@pytest.mark.parametrize("linked", ["to nobody", "to another product", "to both"])
async def test_a_defect_of_a_print_on_the_shelf(shop: Shop, linked: str):
    """Its pieces are taken off, and come back, where they lie – whoever has the file by then."""
    other = await shop.second_product(on_the_plate=False)
    await shop.unlink()
    await other.link()
    print_id = await shop.printed(4)
    assert (await shop.leave("editor", print_id)).status_code == 200
    if linked != "to both":
        await other.unlink()
    if linked != "to nobody":
        await shop.link()
    for bad, left in ((1, 3), (3, 1), (0, 4)):
        await shop.defective(print_id, bad)
        assert (await shop.shelf(), await other.shelf()) == (0, left)


@pytest.mark.parametrize("linked", ["to nobody", "to another product"])
async def test_a_part_wrongly_called_all_defective(shop: Shop, linked: str):
    """The lids of the print lie on the shelf, so the bodies go there too when that turns out a mistake."""
    other = await shop.second_product(on_the_plate=False)
    await shop.second_part()
    print_id = await shop.printed(4, lid=2)
    await shop.defective(print_id, 4)
    assert (await shop.leave("editor", print_id)).status_code == 200
    assert await shop.free() == {"body": 0, "lid": 2}
    await shop.unlink()
    if linked == "to another product":
        await other.link()
    await shop.defective(print_id, 0)
    assert await shop.free() == {"body": 4, "lid": 2}
    assert await other.shelf() == 0


@pytest.mark.parametrize(
    ("known", "off"), [("before it lay there", False), ("while it lay there", False), ("while it lay there", True)]
)
async def test_each_object_lies_where_it_lies(shop: Shop, known: str, off: bool):
    """Two products have the plate: the first counts the bodies, the second both. The bodies are the first's
    though none of them is there for the moment, and its file is gone by then."""
    other = await shop.second_product()
    await other.second_part()
    print_id = await shop.printed(4, lid=2)
    if known == "before it lay there":
        await shop.defective(print_id, 4)
    assert (await shop.leave("editor", print_id)).status_code == 200
    if known == "while it lay there":
        assert (await shop.shelf(), await other.free()) == (4, {"body": 0, "lid": 2})
        if off:
            await shop.unlink()
        await shop.defective(print_id, 4)
    assert (await shop.shelf(), await other.free()) == (0, {"body": 0, "lid": 2})
    await shop.defective(print_id, 0)
    assert (await shop.shelf(), await other.free()) == (4, {"body": 0, "lid": 2})


async def test_a_print_taken_out_again_whose_lids_are_sold(shop: Shop):
    other = await shop.second_product()
    await other.second_part()
    print_id = await shop.printed(4, lid=2)
    assert (await shop.leave("editor", print_id)).status_code == 200
    lid = await shop.db.scalar(select(ProductPart.id).where(ProductPart.name == "lid"))
    await part_stock.move(shop.db, part_id=lid, delta=-2, reason="manual", note="sold")
    await shop.db.commit()
    assert (await shop.file_under(shop.order_id, print_id)).status_code == 200
    assert await shop.shelf() == 0
    assert (await shop.leave("editor", print_id)).status_code == 200
    assert (await shop.shelf(), await other.shelf()) == (4, 0)


@pytest.mark.parametrize("filed", [False, True])
async def test_another_products_line_goes_while_a_part_is_renamed(shop: Shop, filed: bool):
    """The part does not know the object for a while. Its pieces wait for it."""
    lamp = await shop.lamp()
    line, theirs = await shop.line(8), await lamp.line(1)
    await shop.printed(4, line if filed else None)
    await shop.fulfil(line, receive=4)

    async def called(name: str) -> None:
        values = {"name": name, "name_key": name}
        await shop.db.execute(update(ProductPart).where(ProductPart.id == shop.part_id).values(values))
        await shop.db.commit()

    await called("pipe")
    await shop.remove(theirs)
    await called("body")
    await shop.printed(4)
    assert await shop.can_receive(line) == 4


# --- two products become one ---------------------------------------------------------------


@pytest.mark.parametrize("off", ["before", "after", "never"])
@pytest.mark.parametrize("goes", ["the first", "the second"])
async def test_products_that_become_one(shop: Shop, off: str, goes: str):
    """Goods of a plate both have, or of one the product that goes had alone."""
    other = await shop.second_product(on_the_plate=goes == "the first")
    kept, gone = (other, shop) if goes == "the first" else (shop, other)
    if goes == "the second":
        await gone.own_plate()
    line = await gone.line(4)
    await gone.printed(6)
    await gone.fulfil(line, receive=4)
    if off == "before":
        await gone.unlink()
    await merge(shop.db, kept.product_id, gone.product_id, parts={gone.part_id: kept.part_id})
    if off == "after":
        await kept.unlink()
    assert await _whose(shop) == [[kept.product_id]]
    assert await kept.can_receive(line) == 0
    assert await kept.can_receive(await kept.line(4)) == 2


async def test_a_merge_leaves_others_alone(shop: Shop):
    """Product 1 is not product 11."""
    line = await shop.line(4)
    await shop.printed(4)
    await shop.fulfil(line, receive=4)
    other = shop.product_id * 10 + 1
    await shop.db.execute(update(PrintArchivePart).values(taken_for=[other]))
    await shop.db.commit()
    lamp = await shop.lamp()
    await merge(shop.db, lamp.product_id, shop.product_id, parts={shop.part_id: None})
    assert await _whose(shop) == [[other]]


# --- what was taken before this was written down -------------------------------------------


async def _seeded(shop: Shop) -> list[list[int] | None]:
    await m340.seed(async_sessionmaker(shop.db.bind))
    return await _whose(shop)


async def _forgotten(shop: Shop) -> None:
    await shop.db.execute(update(PrintArchivePart).values(taken=0, taken_for=None))
    await shop.db.commit()


@pytest.mark.parametrize("how", ["received", "received by the parts", "given to stock"])
async def test_an_older_order_that_took_goods(shop: Shop, how: str):
    line = await shop.line(4, mode="parts" if how == "received by the parts" else "product")
    await shop.printed(6)
    await shop.printed(4, status="failed")
    if how == "given to stock":
        await shop.banked(2)
    elif how == "received by the parts":
        await shop.fulfil(line, parts=[{"part_id": shop.part_id, "receive": 4}])
    else:
        await shop.fulfil(line, receive=4)
    await _forgotten(shop)
    for _ in range(2):  # a second run changes nothing
        assert await _seeded(shop) == [[shop.product_id], None]
    await shop.unlink()
    assert await shop.can_receive(line) == (4 if how == "given to stock" else 0)


@pytest.mark.parametrize("off", [True, False])
async def test_an_older_order_that_goes_on(shop: Shop, off: bool):
    """It gives a surplus after it was seeded. Of which print that is nobody can tell: the older goods are not
    written on theirs."""
    line = await shop.line(5)
    prints = [await shop.printed(5)]
    await shop.fulfil(line, receive=5)
    await _forgotten(shop)
    await _seeded(shop)
    prints.append(await shop.printed(4))
    await shop.banked(4)
    if off:
        await shop.unlink()
    await shop.delete()
    if off:
        await shop.link()
    for print_id in prints:
        await shop.count_into_stock(print_id)
    assert await _books(shop) == (5, 4)


async def test_an_older_order_that_took_nothing(shop: Shop):
    await shop.line(4)
    await shop.printed(4)
    assert await _seeded(shop) == [None]


@pytest.mark.parametrize("plate", ["its own", "the whole file"])
async def test_whose_an_older_print_is(shop: Shop, plate: str):
    """Of the order's products alone, and its own plate comes before the whole file."""
    other, stranger = await shop.second_product(), await shop.second_product()
    whole = ProductPlate.product_id == other.product_id
    if plate == "the whole file":
        whole = ProductPlate.product_id != stranger.product_id
    await shop.db.execute(update(ProductPlate).where(whole).values(plate_index=0))
    await shop.db.commit()
    line = await shop.line(2)
    await other.line(2)
    await shop.printed(4)
    await shop.fulfil(line, receive=2)
    await _forgotten(shop)
    both = [shop.product_id, other.product_id]
    assert await _seeded(shop) == [both if plate == "the whole file" else both[:1]]


async def test_what_is_written_already_stays(shop: Shop):
    """And a file that has left its product already says nothing."""
    line = await shop.line(6)
    for _ in range(2):
        await shop.printed(3)
    await shop.fulfil(line, receive=3)
    first = await shop.db.scalar(select(PrintArchivePart.id).order_by(PrintArchivePart.id).limit(1))
    await shop.db.execute(update(PrintArchivePart).where(PrintArchivePart.id == first).values(taken_for=[7, 8]))
    await shop.db.commit()
    assert await _seeded(shop) == [[7, 8], [shop.product_id]]
    await _forgotten(shop)
    await shop.unlink()
    assert await _seeded(shop) == [None, None]
