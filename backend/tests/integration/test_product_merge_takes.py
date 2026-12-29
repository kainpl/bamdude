"""The number of a PrintArmy take whose product goes into another one (spec workshop-product-merge, «ДрукАрмія»).

A take counts every line of its product in the order. An order that had both products has more of it after the
merge, and nobody asked PrintArmy for that: BamDude asks its person and sends nothing. PrintArmy is the fake of
``test_drukarmy_calls``. The same tests run on PostgreSQL (``test_product_merge_takes_postgres.py``).
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import update

from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyTake
from backend.app.models.product import Product, ProductPart
from backend.app.models.project_line import ProjectLine
from backend.app.services import drukarmy_sync, drukarmy_takes, line_config, product_merge
from backend.app.services.product_gate import ProductBusy
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_file_versions import CASE, NEW, shelf  # noqa: F401
from backend.tests.integration.test_drukarmy_files import runtime, states, stl  # noqa: F401
from backend.tests.integration.test_drukarmy_known_product import handmade
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND, kept  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, card, farm, file  # noqa: F401
from backend.tests.integration.test_product_merge import merge, preview
from backend.tests.integration.test_product_merge_api import ordered

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def beside(db, project: int, product: int, quantity: int) -> int:
    """One more line of an order."""
    line = ProjectLine(project_id=project, product_id=product, quantity=quantity)
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=None, counts=None, unsliced_ok=True)
    await db.commit()
    return line.id


async def as_parts(db, project: int, two: Two) -> None:
    """The first in an order as single parts."""
    (part,) = two.parts.values()
    line = ProjectLine(project_id=project, product_id=two.first, quantity=1, mode="parts")
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=None, counts={part: 3}, unsliced_ok=True)
    await db.commit()


class Two:
    """A take of 17 with its order, and the product it is to go into."""

    def __init__(self, kept, first: int, second: int, parts: dict[int, int]):  # noqa: F811
        self.kept, self.first, self.second, self.parts = kept, first, second, parts

    async def merged(self) -> Product:
        return await merge(self.kept.db, self.first, self.second, parts=self.parts)

    async def number(self) -> tuple:
        row = await self.kept.row()
        return row.agreed, row.sent_reserved, row.sent_at


@pytest.fixture
async def two(kept) -> Two:  # noqa: F811
    db = kept.db
    first = (await handmade(db, "case.stl")).id
    await kept.of(17)
    ((line,), (ours,)) = await kept.lines(), await kept.farm.all(ProductPart, ProductPart.product_id == first)
    (theirs,) = await kept.farm.all(ProductPart, ProductPart.product_id == line.product_id)
    await db.commit()
    return Two(kept, first, line.product_id, {theirs.id: ours.id})


# --- the number --------------------------------------------------------------------------


async def test_an_order_with_both_asks(two):
    kept, db = two.kept, two.kept.db  # noqa: F811
    await beside(db, kept.project, two.first, 240)
    await kept.sends(20, arrives=False)
    await two.merged()
    assert await two.number() == (None, None, None)
    await kept.passes(2 * ROUND)
    assert kept.there.puts == []
    assert await kept.asks() == (257, None)  # to which of the two lines 17 would go, nobody can say
    shown = await kept.shown()
    assert (shown["ours"], shown["ask"]["theirs"]) == (257, 17)

    # What is printed is no question: of both lines, and no more than was taken.
    await kept.prints(5, line=0)
    await kept.prints(7, line=1)
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 12}]
    answer = await kept.presses("here")
    assert answer.status_code == 200, answer.text
    assert kept.there.puts[-1]["reserved"] == 257
    assert (await two.number())[0] == 257


async def test_a_take_that_could_be_of_either_asks(two):
    """PrintArmy did not show its files, the request had no variant and its line was deleted and added again:
    with two of its products in the order nobody can say which is the take's. After the merge there is one."""
    kept, db = two.kept, two.kept.db  # noqa: F811
    db.add(DrukArmyProduct(product_id=two.first, code="W9"))
    nothing = {"line_id": None, "files": None, "da_variant_id": None}
    await db.execute(update(DrukArmyTake).values(**nothing))
    await beside(db, kept.project, two.first, 240)
    assert await drukarmy_sync.product_of(db, await kept.row()) is None
    shown = await preview(db, two.first, two.second, parts=two.parts)
    (order,) = shown.orders
    assert order.asks_taken.model_dump() == {"taken": 17, "ordered": 257, "lines": 2} and shown.takes == []
    await two.merged()
    assert await two.number() == (None, None, None)
    await kept.passes(2 * ROUND)
    assert kept.there.puts == [] and await kept.asks() == (257, None)


@pytest.mark.parametrize("quantity", [20, 17])
async def test_a_line_a_person_put_in_place_of_the_takes(two, quantity):
    """The draft's line was deleted and the person's own product ordered instead. The take counts nothing here,
    for its files are the draft's; after the merge they are the person's, and so is the line."""
    kept, db = two.kept, two.kept.db  # noqa: F811
    (line,) = await kept.lines()
    await beside(db, kept.project, two.first, quantity)
    gone = await kept.farm.client.delete(f"/api/v1/projects/{kept.project}/lines/{line.id}")
    assert gone.status_code in (200, 204), gone.text
    await kept.passes(2 * ROUND)
    assert kept.there.puts == []
    shown = await preview(db, two.first, two.second, parts=two.parts)
    asked = [{"taken": 17, "ordered": 20, "lines": 1}] if quantity == 20 else []  # one number is no question
    assert shown.orders == [] and [one.asks_taken.model_dump() for one in shown.takes] == asked
    assert [one.project_id for one in shown.takes] == [kept.project] * len(asked)
    await two.merged()
    await kept.passes(2 * ROUND)
    assert kept.there.puts == []
    assert await kept.asks() == ((20, 17) if quantity == 20 else None)


async def test_a_take_of_either_beside_a_line_of_parts(two):
    """A take that could be of either again, with the first only as parts: they are no units, but they are why
    nobody could tell whose the take is."""
    kept, db = two.kept, two.kept.db  # noqa: F811
    db.add(DrukArmyProduct(product_id=two.first, code="W9"))
    await db.execute(update(DrukArmyTake).values(line_id=None, files=None, da_variant_id=None))
    await as_parts(db, kept.project, two)
    await kept.sets(25)
    await kept.passes(2 * ROUND)
    assert kept.there.puts == []
    (order,) = (await preview(db, two.first, two.second, parts=two.parts)).orders
    assert order.asks_taken.model_dump() == {"taken": 17, "ordered": 25, "lines": 1}
    await two.merged()
    await kept.passes(2 * ROUND)
    assert kept.there.puts == [] and await kept.asks() == (25, 17)


@pytest.fixture
async def unshown(two) -> Two:
    """PrintArmy shows the files of a closed request no more, so the draft is empty; the person ordered their
    own product and deleted its line. Nothing says whose the take is but the order's products themselves."""
    kept, db = two.kept, two.kept.db  # noqa: F811
    (line,) = await kept.lines()
    await db.execute(update(DrukArmyTake).values(files=None, da_variant_id=None))
    await beside(db, kept.project, two.first, 20)
    gone = await kept.farm.client.delete(f"/api/v1/projects/{kept.project}/lines/{line.id}")
    assert gone.status_code in (200, 204), gone.text
    return two


@pytest.mark.parametrize("into", ["the person's", "the draft"])
async def test_a_take_known_by_nothing(unshown, into):
    """The person's product is no PrintArmy's until the merge gives it the code."""
    two, kept, db = unshown, unshown.kept, unshown.kept.db  # noqa: F811
    if into == "the draft":
        two = Two(kept, two.second, two.first, {ours: theirs for theirs, ours in two.parts.items()})
    await kept.passes(2 * ROUND)
    assert kept.there.puts == [] and await kept.asks() is None
    shown = await preview(db, two.first, two.second, parts=two.parts)
    asked = [order.asks_taken for order in shown.orders if order.asks_taken] + [o.asks_taken for o in shown.takes]
    assert [one.model_dump() for one in asked] == [{"taken": 17, "ordered": 20, "lines": 1}]
    await two.merged()
    await kept.passes(2 * ROUND)
    assert kept.there.puts == [] and await kept.asks() == (20, 17)


async def test_a_number_from_there_into_the_persons_line(unshown):
    kept, there = unshown.kept, unshown.kept.there
    await kept.sets(17)
    there.put(kept.number, reserved=25)
    await unshown.merged()
    await kept.passes(2 * ROUND)
    assert await kept.quantities() == [17] and await kept.asks() == (17, 25)


@pytest.mark.parametrize("mode", ["product", "parts"])
async def test_a_take_of_a_third_product_goes_on(unshown, mode):
    """The one product of PrintArmy's in the order is the take's. The merge makes another one of them, and
    what was known stays known."""
    two, kept, db = unshown, unshown.kept, unshown.kept.db  # noqa: F811
    third = (await handmade(db, "third.stl", sku="T3")).id
    db.add(DrukArmyProduct(product_id=third, code="W10"))
    ours = await beside(db, kept.project, third, 17)
    if mode == "parts":
        (line, _) = await kept.lines()
        await as_parts(db, kept.project, two)
        await kept.farm.client.delete(f"/api/v1/projects/{kept.project}/lines/{line.id}")
    shown = await preview(db, two.first, two.second, parts=two.parts)
    assert (shown.orders, shown.takes) == ([], [])
    await two.merged()
    assert (await two.number())[0] == 17
    path = f"/api/v1/projects/{kept.project}/lines/{ours}"
    assert (await kept.farm.client.patch(path, json={"quantity": 25})).status_code == 200
    await kept.passes(5)
    assert kept.there.puts == [{"reserved": 25}] and (await two.number())[0] == 25


@pytest.mark.parametrize("other", ["elsewhere", "as parts"])
async def test_an_order_with_one_goes_on(two, other):
    kept, db = two.kept, two.kept.db  # noqa: F811
    if other == "elsewhere":
        await ordered(db, two.first, 240)
    else:  # a line of parts is no unit of the product
        await as_parts(db, kept.project, two)
    await two.merged()
    assert (await two.number())[0] == 17
    await kept.passes(3)
    assert kept.there.puts == [] and await kept.asks() is None
    await kept.sets(25)
    await kept.passes(5)
    assert kept.there.puts == [{"reserved": 25}] and (await two.number())[0] == 25


# --- a reading or a number on its way --------------------------------------------------------


async def waits_for(lock: asyncio.Lock, doing: asyncio.Task) -> None:
    async with asyncio.timeout(20):
        while not lock._waiters:
            assert not doing.done()
            await asyncio.sleep(0)


async def test_a_number_on_its_way(two):
    """The sync has decided and holds the take: the merge begins when its number has arrived."""
    kept, db = two.kept, two.kept.db  # noqa: F811
    await beside(db, kept.project, two.first, 240)
    async with (lock := drukarmy_takes.lock(kept.number)):
        merging = asyncio.create_task(two.merged())
        await waits_for(lock, merging)
        assert not db.in_transaction()  # nobody waits for the merge while it waits
        await kept.sends(20)
        await drukarmy_takes.note(db, kept.number, agreed=20, reserved=20, sent_reserved=None, sent_at=None)
    await merging
    assert not lock.locked()
    assert await two.number() == (None, None, None)
    kept.there.puts.clear()
    await kept.passes(2 * ROUND)
    assert kept.there.puts == [] and await kept.asks() == (257, None)


async def test_a_take_that_is_not_let_go(two, monkeypatch):
    kept, db = two.kept, two.kept.db  # noqa: F811
    await beside(db, kept.project, two.first, 240)
    monkeypatch.setattr(product_merge, "_TAKES_WAIT", 0.05)
    async with drukarmy_takes.lock(kept.number):
        with pytest.raises(ProductBusy):
            await two.merged()
        await db.rollback()
    assert not drukarmy_takes.lock(kept.number).locked()
    assert await db.get(Product, two.second, populate_existing=True) is not None
    assert [line.product_id for line in await kept.lines()] == [two.second, two.first]
    assert (await two.number())[0] == 17


async def test_an_order_that_got_both_since(two, monkeypatch):
    """The takes to hold are read before the product's gate, so they are asked for again behind it."""
    kept, db, gate = two.kept, two.kept.db, product_merge.product_gate  # noqa: F811

    async def late(session, ids):
        await beside(session, kept.project, two.first, 240)
        await gate(session, ids)

    monkeypatch.setattr(product_merge, "product_gate", late)
    with pytest.raises(product_merge.MergeRefused) as refused:
        await two.merged()
    await db.rollback()
    assert (refused.value.status, refused.value.code) == (409, "merge_changed")
    assert (await two.number())[0] == 17


# --- its files ---------------------------------------------------------------------------------


async def test_a_file_that_changed_there_still_finds_its_part(shelf):  # noqa: F811
    db = shelf.db
    first = (await handmade(db, "case.stl")).id
    mine = await shelf.taken()
    (line,) = await shelf.all(ProjectLine)
    (ours,) = await shelf.all(ProductPart, ProductPart.product_id == first)
    theirs = {
        part.name_key: part.id for part in await shelf.all(ProductPart, ProductPart.product_id == line.product_id)
    }
    await db.commit()
    await merge(db, first, line.product_id, parts={theirs[CASE]: ours.id})
    shelf.renews()
    await shelf.day()
    block = await shelf.renewed(mine)
    assert set(states(block).values()) == {("ready", None)} and not block["can_update"]
    assert await shelf.content() == stl(f"корпус {NEW}")
    # And the next take of it is of the same part.
    await shelf.taken(4)
    (_, line) = await shelf.all(ProjectLine)
    assert line.product_id == first and len(await shelf.all(ProductPart)) == 2
    part = await db.get(ProductPart, ours.id, populate_existing=True)
    assert (part.name, sorted(part.aliases)) == ("case.stl", ["case.stl", CASE])
