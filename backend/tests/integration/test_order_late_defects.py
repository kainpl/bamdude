"""A defect found after the parts were received or given to stock is taken off once: where they went.

The order handed them over as good, and a person writes them off from the shelf. Taken off the order's prints
as well, as many good pieces of its other prints would be nobody's. Which prints the goods came from is written
down as they are received or given: guessed later, a print nobody took would have its defects forgiven, and the
order would offer parts that do not exist."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select, update

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.product import ProductPart
from backend.app.models.project_line import ProjectLine
from backend.app.services import archive_parts, part_stock
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _late(shop: Shop) -> list[tuple[int, int]]:
    """``(defective, of them after they were used)`` of every print."""
    rows = select(PrintArchivePart).order_by(PrintArchivePart.archive_id).execution_options(populate_existing=True)
    return [(row.defective, row.defective_used) for row in await shop.db.scalars(rows)]


async def _taken(shop: Shop) -> list[int]:
    """How many pieces of every print its order took."""
    return list(await shop.db.scalars(select(PrintArchivePart.taken).order_by(PrintArchivePart.id)))


async def _given_eight(shop: Shop) -> tuple[int, int]:
    """The cancel gave 8; the printer was still making 3 more. Both prints."""
    line = await shop.line(20)
    given, late = await shop.printed(8, line), await shop.printed(3, line, status="printing")
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 8
    return given, late


async def test_a_late_print_is_given_whole(shop: Shop):
    given, late = await _given_eight(shop)
    await shop.defective(given, 3)
    assert await shop.bankable() == 0
    await shop.ended(late)
    await shop.banked(3)
    assert await shop.shelf() == 11


@pytest.mark.parametrize("door", ["editor", "remove", "trash"])
async def test_a_late_print_may_leave(shop: Shop, door: str):
    given, late = await _given_eight(shop)
    await shop.defective(given, 3)
    await shop.ended(late)
    assert (await shop.leave("editor", given)).status_code == 409
    assert (await shop.leave(door, late)).status_code == 200


async def test_a_deleted_order_leaves_the_late_print_whole(shop: Shop):
    given, late = await _given_eight(shop)
    await shop.defective(given, 3)
    await shop.ended(late)
    await shop.delete()
    assert await shop.shelf() == 11


async def test_a_defect_of_the_print_nobody_took_is_the_orders(shop: Shop):
    """The late print is still the order's when three of it turn out bad."""
    _given, late = await _given_eight(shop)
    await shop.ended(late)
    await shop.defective(late, 2)
    await shop.banked(1)
    assert await _late(shop) == [(0, 0), (2, 0)]


@pytest.mark.parametrize("mode", ["product", "parts"])
async def test_a_replacement_of_a_received_unit_is_received(shop: Shop, mode: str):
    """Three of eight received turn out bad: written off, printed again and received."""
    line = await shop.line(8, mode=mode)
    archive = await shop.printed(8, line)

    async def does(**values: int) -> None:
        if mode == "parts":
            values = {"parts": [{"part_id": shop.part_id, **values}]}
        await shop.fulfil(line, **values)

    await does(receive=8)
    await shop.defective(archive, 3)
    if mode == "parts":
        body = {"lines": [{"line_id": line, "parts": [{"part_id": shop.part_id, "write_off": 3}]}]}
        assert (await shop.press({**body, "write_off_note": "cracked"})).status_code == 200
    else:
        await does(write_off=3)
    assert (await shop.read())[line]["remaining"] == 3
    await shop.printed(3, line)
    assert (await shop.read())[line]["remaining"] == 0
    assert await shop.can_receive(line) == 3
    await does(receive=3)
    assert await shop.can_receive(line) == 0


async def test_a_defect_among_what_is_left_comes_first(shop: Shop):
    """5 of 8 are received: of 4 bad ones 3 may be the rest, and one was received."""
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=5)
    await shop.defective(archive, 3)
    assert await _late(shop) == [(3, 0)]
    await shop.defective(archive, 4)
    assert await _late(shop) == [(4, 1)]
    assert await shop.can_receive(line) == 0
    await shop.printed(2, line)
    assert await shop.can_receive(line) == 2


async def test_what_was_found_before_stays_found_before(shop: Shop):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.defective(archive, 2)
    await shop.fulfil(line, receive=6)
    await shop.defective(archive, 5)
    assert await _late(shop) == [(5, 3)]
    await shop.printed(4, line)
    assert await shop.can_receive(line) == 4


@pytest.mark.parametrize(("then", "late", "left"), [(3, 1, 0), (2, 0, 0), (1, 0, 1), (0, 0, 2)])
async def test_a_defect_that_was_a_mistake_is_the_last_one_found(shop: Shop, then: int, late: int, left: int):
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.defective(archive, 2)
    await shop.fulfil(line, receive=6)
    await shop.defective(archive, 5)
    await shop.defective(archive, then)
    assert await _late(shop) == [(then, late)]
    assert await shop.can_receive(line) == left


async def test_a_print_of_a_deleted_order(shop: Shop):
    """What the order used is written on the print then: a defect beyond the rest was among it."""
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=5)
    await shop.delete()
    await shop.defective(archive, 1)
    assert (await shop.shelf(), await _late(shop)) == (2, [(1, 0)])
    await shop.defective(archive, 5)
    assert (await shop.shelf(), await _late(shop)) == (0, [(5, 2)])
    await shop.defective(archive, 0)
    assert await _late(shop) == [(0, 0)]
    assert (await shop.count_into_stock(archive)).status_code == 200
    assert await shop.shelf() == 3


async def test_the_file_read_again(shop: Shop):
    given, late = await _given_eight(shop)
    await shop.defective(given, 3)
    objects = dict.fromkeys(range(8), "body")
    await archive_parts.seed_archive_parts(shop.db, await shop.archive(given), printable_objects=objects)
    await shop.db.commit()
    assert await _late(shop) == [(3, 3), (0, 0)]
    fewer = dict.fromkeys(range(2), "body")
    await archive_parts.seed_archive_parts(shop.db, await shop.archive(given), printable_objects=fewer)
    await shop.db.commit()
    assert await _late(shop) == [(2, 2), (0, 0)]


async def test_a_defect_recorded_before_this_was_written_down(shop: Shop):
    """Nothing tells when it was found: it is taken off the order's prints, as it was then."""
    given, late = await _given_eight(shop)
    await shop.defective(given, 3)
    await shop.db.execute(update(PrintArchivePart).values(taken=0))
    await shop.db.commit()
    await shop.ended(late)
    assert await shop.bankable() == 0


# -- two printers work on one order: the one that started first may finish last ------------------------------------


async def _two_printers(shop: Shop, quantity: int = 16) -> tuple[int, int, int]:
    """The line, the print that started first and is still running, and the finished one the order received whole."""
    line = await shop.line(quantity)
    slow, quick = await shop.printed(8, line, status="printing"), await shop.printed(8, line)
    await shop.fulfil(line, receive=8)
    return line, slow, quick


async def test_a_print_nobody_took_answers_for_its_defects(shop: Shop):
    line, slow, _quick = await _two_printers(shop)
    await shop.ended(slow)
    await shop.defective(slow, 3)
    assert await _late(shop) == [(3, 0), (0, 0)]
    assert await shop.can_receive(line) == 5


async def test_the_print_that_was_received_answers_for_what_is_on_the_shelf(shop: Shop):
    line, slow, quick = await _two_printers(shop)
    await shop.ended(slow)
    await shop.defective(quick, 3)
    assert await _late(shop) == [(0, 0), (3, 3)]
    assert await shop.can_receive(line) == 8


async def test_a_scrapped_print_puts_nothing_on_the_shelf(shop: Shop):
    """The slow one is bad to the last piece: out of the order, or left by it, there is nothing to count."""
    _line, slow, quick = await _two_printers(shop)
    await shop.ended(slow)
    await shop.defective(slow, 8)
    assert (await shop.leave("editor", quick)).status_code == 409
    assert (await shop.leave("editor", slow)).status_code == 200
    assert await shop.shelf() == 0


async def test_a_deleted_order_with_a_scrapped_print(shop: Shop):
    _line, slow, _quick = await _two_printers(shop)
    await shop.ended(slow)
    await shop.defective(slow, 8)
    await shop.delete()
    assert await shop.shelf() == 0


async def test_a_cancelled_order_gives_the_good_pieces_only(shop: Shop):
    line = await shop.line(20)
    slow = await shop.printed(8, line, status="printing")
    await shop.printed(8, line)
    await shop.cancel(prints_to_stock=True)
    assert await shop.shelf() == 8
    await shop.ended(slow)
    await shop.defective(slow, 3)
    await shop.banked(5)


async def test_an_older_print_filed_after_the_receipt(shop: Shop):
    line = await shop.line(20)
    older = await shop.printed(8, line)
    await shop.torn_out(older)
    await shop.printed(8, line)
    await shop.fulfil(line, receive=8)
    assert (await shop.file_under(shop.order_id, older)).status_code == 200
    await shop.defective(older, 3)
    assert await shop.can_receive(line) == 5


async def test_a_print_called_a_success_after_the_receipt(shop: Shop):
    line = await shop.line(20)
    first = await shop.printed(8, line, status="failed")
    await shop.printed(8, line)
    await shop.fulfil(line, receive=8)
    assert (await shop.edit(first, status="completed")).status_code == 200
    await shop.defective(first, 3)
    assert await shop.can_receive(line) == 5


async def test_a_defect_corrected_there_and_back(shop: Shop):
    """The answer does not hang on the way there: the numbers now are the numbers before."""
    line = await shop.line(20)
    first = await shop.printed(8, line)
    await shop.fulfil(line, receive=5)
    await shop.defective(first, 3)
    await shop.printed(8, line)
    await shop.fulfil(line, receive=3)
    assert await shop.can_receive(line) == 5
    await shop.defective(first, 0)
    assert await shop.can_receive(line) == 8
    await shop.defective(first, 3)
    assert await shop.can_receive(line) == 5


async def test_the_one_that_ended_first_is_taken_first(shop: Shop):
    """Both are there when the order receives: a line's own print before another's, then by their end."""
    own, others = await shop.line(4), await shop.line(20)
    slow, quick, mine = await shop.printed(8, others), await shop.printed(8, others), await shop.printed(4, own)
    for archive, hour in ((slow, 9), (quick, 7), (mine, 12)):
        ended = update(PrintArchive).where(PrintArchive.id == archive)
        await shop.db.execute(ended.values(completed_at=datetime(2026, 12, 1, hour)))
    await shop.db.commit()
    await shop.fulfil(own, receive=3)
    assert await _taken(shop) == [0, 0, 3]
    await shop.fulfil(others, receive=10)
    assert await _taken(shop) == [2, 8, 3]


async def test_parts_from_the_free_stock_are_no_prints(shop: Shop):
    """Of the eight lids received two came off the shelf: the print gave six."""
    await shop.second_part()
    line = await shop.line(8)
    lid = await shop.db.scalar(select(ProductPart.id).where(ProductPart.name == "lid"))
    await part_stock.move(shop.db, part_id=lid, delta=2, reason="manual")
    await part_stock.add_parts_for_line(shop.db, await shop.db.get(ProjectLine, line), {lid: 2}, created_by=None)
    await shop.db.commit()
    await shop.printed(8, line, lid=7)
    await shop.fulfil(line, receive=8)
    assert await _taken(shop) == [8, 6]


# -- what a print gave goes with it, or stays with the others ------------------------------------------------------


@pytest.mark.parametrize("door", ["editor", "trash", "remove", "another order"])
async def test_the_others_stand_in_for_a_print_that_leaves(shop: Shop, door: str):
    """Its bad pieces are the shelf's, its good ones go with it; the received are the other print's now."""
    line = await shop.line(20)
    gone, stays = await shop.printed(8, line), await shop.printed(8, line)
    await shop.fulfil(line, receive=8)
    assert await _taken(shop) == [8, 0]
    await shop.defective(gone, 3)
    assert (await shop.leave(door, gone)).status_code == 200
    assert await _taken(shop) == [0, 8]
    assert await shop.shelf() == (5 if door in ("editor", "remove") else 0)
    assert await shop.can_receive(line) == 0
    await shop.defective(stays, 2)
    assert (await _late(shop))[1] == (2, 2)


async def test_every_part_of_a_print_that_leaves_is_passed_on_by_itself(shop: Shop):
    """Units received before it was written down of which print they were are nobody's share: the bodies do not
    take the lids' place in the others."""
    await shop.second_part()
    line = await shop.line(20)
    gone = await shop.printed(4, line, lid=4)
    await shop.fulfil(line, receive=4)
    await shop.db.execute(update(PrintArchivePart).values(taken=0))
    await shop.db.commit()
    for _ in range(2):
        await shop.printed(4, line, lid=4)
    await shop.fulfil(line, receive=4)
    assert await _taken(shop) == [4, 4, 0, 0, 0, 0]
    assert (await shop.leave("remove", gone)).status_code == 200
    assert await _taken(shop) == [0, 0, 4, 4, 0, 0]


async def test_a_success_that_was_none(shop: Shop):
    line = await shop.line(20)
    archive, other = await shop.printed(8, line), await shop.printed(8, line)
    await shop.fulfil(line, receive=8)
    assert (await shop.edit(archive, status="failed")).status_code == 200
    assert await _taken(shop) == [0, 8]
    assert (await shop.edit(archive, status="completed")).status_code == 200
    await shop.defective(archive, 3)
    assert await _late(shop) == [(3, 0), (0, 0)]
    await shop.defective(other, 1)
    assert await shop.can_receive(line) == 5


async def test_a_print_moved_between_lines_of_one_product(shop: Shop):
    """The pieces are the same pieces: nothing is asked of the others, nor taken off for the defects."""
    first, second = await shop.line(8), await shop.line(8)
    archive = await shop.printed(8, first)
    await shop.fulfil(first, receive=8)
    await shop.defective(archive, 3)
    await shop.refile(archive, second)
    assert await _taken(shop) == [8]
    await shop.printed(8, second)
    assert await shop.can_receive(second) == 8


async def test_a_print_moved_to_another_product(shop: Shop):
    """What the foreign line received is the other print's now, and this one is whole at home."""
    other = await shop.relative()
    home, foreign = await shop.line(8), await other.line(8)
    wrong = await shop.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    await other.printed(8, foreign)
    assert await _taken(shop) == [4, 0]
    await shop.refile(wrong, home)
    assert await _taken(shop) == [0, 4]
    assert (await shop.can_receive(home), await other.can_receive(foreign)) == (4, 4)


async def test_a_print_of_another_product_is_taken_last(shop: Shop):
    """It stands under the line by hand, and that may be a mistake somebody puts right later."""
    other = await shop.relative()
    _home, foreign = await shop.line(8), await other.line(8)
    await shop.printed(4, foreign)
    await other.printed(4, foreign)
    await other.fulfil(foreign, receive=4)
    assert await _taken(shop) == [0, 4]
    await other.fulfil(foreign, receive=1)
    assert await _taken(shop) == [1, 4]


async def test_a_line_that_goes_takes_its_own(shop: Shop):
    """What the other line received stays written on the prints as the order's."""
    first, second = await shop.line(4), await shop.line(8)
    await shop.printed(4, first)
    late = await shop.printed(8, second)
    await shop.fulfil(first, receive=4, issue=4)
    await shop.fulfil(second, receive=6, issue=6)
    await shop.remove(first)
    assert await _taken(shop) == [0, 6]
    await shop.defective(late, 4)
    assert (await _late(shop))[1] == (4, 2)


@pytest.mark.parametrize("door", ["order page", "editor"])
async def test_a_person_is_told_what_to_write_off(shop: Shop, door: str):
    """Only the parts called bad by this very answer count, and only those that had been used."""
    line = await shop.line(20)
    archive = await shop.printed(8, line)
    await shop.fulfil(line, receive=5)
    row_id = await shop.db.scalar(select(PrintArchivePart.id))

    async def told(defective: int) -> int:
        entries = [{"id": row_id, "defective": defective}]
        if door == "editor":
            answer = await shop.edit(archive, parts_defective=entries)
        else:
            answer = await shop.client.post(f"{shop.url}/archives/{archive}/defects", json={"parts": entries})
        assert answer.status_code == 200, answer.text
        return answer.json()["defects_already_used" if door == "editor" else "already_used"]

    assert [await told(n) for n in (3, 5, 5, 6, 4)] == [0, 2, 0, 1, 0]
