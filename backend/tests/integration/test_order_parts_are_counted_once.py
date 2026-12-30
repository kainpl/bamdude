"""Whatever is done with an order's prints, no part of them is on the books twice, and none is lost.

Two orders of two products, random steps through the doors a person has – a line is removed and another
added, defects are found and turn out a mistake. How the two are kin is one of ``KIN``. After each step the
free stock, the finished goods and what was issued hold no more than the prints made; when no defect is left,
both orders are gone and every print is counted into the stock, they hold exactly that. With the defects left
standing no good piece is missing: a piece found bad after it was used is a person's to write off, and it is
not taken off the prints as well. And no bad one is there: what was found bad on a print before anything was
taken of its order is never on the books, whichever printer started first. What is written on an order's prints
as taken of them is, object by object, what its books say it received and gave.

One step is left out, a rule of its own: a print from the free stock whose parts have been spent may still
be filed under an order, and the shelf is corrected by hand (``part_stock.reverse_unfiled_print``)."""

from __future__ import annotations

import random
import re
from collections import Counter

import pytest
from sqlalchemy import func, select

from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.project_line import ProjectLine
from backend.app.services import order_metrics, part_stock
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ORDERS = "/api/v1/projects"
#: The steps that receive or give pieces of the prints, or move a print: ``method, path, body``.
TAKES = re.compile(r"^post .*/(fulfilment|bank-surplus|add-archives) |^patch /archives/|^delete .*/lines/|prints_to")
KIN = {
    "one plate": "they share a plate and its object",
    "one plate and one more": "the first prints that object from a plate of its own as well",
    "one name": "the second has no plate: a print is its own only by the line a person files it under",
    "relatives": "each has a body of its own under one name, and only a plate of something else in common",
    "one plate, two materials": "a line may want one of them, and a print of the other is its own by hand alone",
}


class Walk:
    def __init__(self, shop: Shop, seed: int, kin: str):
        self.shop, self.client, self.db, self.pick = shop, shop.client, shop.db, random.Random(seed)
        self.made, self.issued, self.log = 0, 0, []
        self.orders: list[int] = []
        self.prints: list[int] = []
        self.shops, self.kin = [shop], kin
        #: Still on the printer, or called a failure: ``print → pieces``, none of them made yet.
        self.running: dict[int, int] = {}
        #: Prints an order may have taken pieces of, and the bad pieces of each that it surely did not take.
        self.touched: set[int] = set()
        self.dead: dict[int, int] = {}
        self.seen = 0

    async def begin(self) -> None:
        if self.kin == "relatives":
            self.shops.append(await self.shop.relative())
        else:
            self.shops.append(await self.shop.second_product(on_the_plate=self.kin != "one name"))
        if self.kin == "one plate and one more":
            await self.shop.own_plate()
        self.orders = [self.shop.order_id]
        customer = (await self.client.get(f"{ORDERS}/{self.shop.order_id}")).json()["customer_id"]
        answer = await self.client.post(f"{ORDERS}/", json={"name": "Second", "customer_id": customer})
        self.orders.append(answer.json()["id"])
        for order in self.orders:
            for mode in self.pick.sample(["product", "product", "parts"], 2):
                await self.add_line(order, mode)

    def material(self, *others: None) -> str | None:
        return self.pick.choice(["PLA", "PETG", *others]) if self.kin == "one plate, two materials" else None

    async def add_line(self, order: int, mode: str) -> None:
        shop, quantity = self.pick.choice(self.shops), self.pick.randint(2, 6)
        body = {"product_id": shop.product_id, "mode": mode, "material": self.material(None)}
        body |= {"part_counts": {shop.part_id: quantity}} if mode == "parts" else {"quantity": quantity}
        await self.do("post", f"{ORDERS}/{order}/lines", body)

    async def do(self, method: str, url: str, body: dict | None = None, *, must: bool = False):
        """One request: done or refused, never a failure."""
        answer = await self.client.request(method, url, json=body)
        self.log.append((method, url.removeprefix("/api/v1"), body, answer.status_code))
        assert answer.status_code == 200 or (not must and 400 <= answer.status_code < 500), (
            f"{self.story()}\n{answer.text}"
        )
        return answer.json() if answer.status_code == 200 else None

    async def line(self, order: int) -> ProjectLine | None:
        lines = (await self.db.scalars(select(ProjectLine).where(ProjectLine.project_id == order))).all()
        return self.pick.choice(lines) if lines else None

    async def step(self) -> None:
        order = self.pick.choice(self.orders)
        line = await self.line(order)
        does = self.pick.choice(
            ["print", "print", "receive", "receive", "bank", "reline", "unfile", "file", "quantity", "stock", "status"]
            + ["add line", "remove line", "defects", "defects", "receive all", "start", "finish", "finish"]
        )
        url = f"{ORDERS}/{order}"
        if does == "add line" or line is None:
            await self.add_line(order, self.pick.choice(["product", "parts"]))
        elif does == "remove line":
            await self.do("delete", f"{url}/lines/{line.id}")
        elif does == "finish":
            await self.finish()
        elif does in ("print", "start"):
            maker, count = self.pick.choice(self.shops), self.pick.randint(1, 5)
            maker.order_id = order
            under = self.pick.choice([None, line.id])
            material = self.material()
            status = "completed" if does == "print" else self.pick.choice(["printing", "failed"])
            archive = await maker.printed(count, under, material=material, status=status)
            self.log.append((f"{status} {archive} of {count}, product {maker.product_id}, {material}", order, under))
            if does == "print":
                self.prints.append(archive)
                self.made += count
            else:
                self.running[archive] = count
        elif does == "receive":
            take, give = self.pick.randint(0, 4), self.pick.randint(0, 3)
            numbers = {"receive": take, "issue": give}
            row = {"line_id": line.id}
            row |= (
                {"parts": [{"part_id": self.part_of(line), **numbers}]}
                if line.mode == "parts"
                else {**numbers, "assemble": self.pick.choice([0, 0, 1])}
            )
            if await self.do("post", f"{url}/fulfilment", {"lines": [row]}) is not None:
                self.issued += give
        elif does == "receive all":
            await self.receive_all(order)
        elif does == "bank":
            await self.do("post", f"{url}/bank-surplus")
        elif does == "quantity" and line.mode == "product":
            await self.do("patch", f"{url}/lines/{line.id}", {"quantity": self.pick.randint(1, 8)})
        elif does == "stock" and line.mode == "product":
            await self.do("patch", f"{url}/lines/{line.id}", {"from_stock_units": self.pick.randint(0, 3)})
        elif does == "status":
            await self.set_status(url)
        elif self.prints:
            archive = self.pick.choice(self.prints)
            if does == "unfile":
                await self.do("patch", f"/api/v1/archives/{archive}", {"project_id": None})
            elif does == "defects":
                await self.finds(archive, self.pick.choice([0, 1, 2, 5]))
            elif does in ("file", "reline") and not await self.spent(archive):
                body = {"archive_ids": [archive], "project_line_id": self.pick.choice([None, line.id])}
                await self.do("post", f"{url}/add-archives", body)

    async def finish(self) -> None:
        """One that started long ago ends now, by itself or by a person's word."""
        if self.running:
            archive = self.pick.choice(sorted(self.running))
            await self.shop.ended(archive)
            self.made += self.running.pop(archive)
            self.prints.append(archive)
            self.log.append((f"print {archive} ended",))

    async def settle(self) -> None:
        """After a step: one through these doors may have taken pieces of any finished print."""
        steps, self.seen = self.log[self.seen :], len(self.log)
        if any(TAKES.search(f"{step[0]} {step[1]} {step[2]}") for step in steps if step[-1] == 200):
            self.touched.update(self.prints)
        rows = await self.db.execute(select(PrintArchivePart.archive_id, PrintArchivePart.defective))
        for archive, bad in rows.all():
            self.dead[archive] = min(self.dead.get(archive, 0), bad) if archive in self.touched else bad

    async def prints_agree(self) -> None:
        """The prints say what the books of their order say."""
        for order in self.orders:
            if (ctx := await order_metrics.load_order_context(self.db, order)) is None:
                continue
            booked, written = Counter(), Counter()
            for (_line, part), pieces in order_metrics.gone_by_line_part(ctx).items():
                booked[ctx.object_of(part)] += pieces
            objects = ctx.objects_of_rows()
            for row in (row for rows in ctx.archive_parts_by_archive.values() for row in rows):
                written[objects[row.id]] += row.taken
                assert min(row.taken, row.used) >= 0 and row.taken + row.used <= row.quantity, self.story()
            assert +booked == +written, self.story()

    def good(self) -> int:
        """No more than this may be on the books."""
        return self.made - sum(self.dead[archive] for archive in self.prints)

    async def receive_all(self, order: int) -> None:
        """Whatever the order offers, line by line: what is offered twice is on the books twice now."""
        url = f"{ORDERS}/{order}/fulfilment"
        for line in (await self.do("get", url, must=True))["lines"]:
            [now] = [row for row in (await self.do("get", url))["lines"] if row["line_id"] == line["line_id"]]
            parts = [{"part_id": part["part_id"], "receive": part["can_receive"]} for part in now["parts"]]
            row = {"parts": parts} if now["mode"] == "parts" else {"receive": now["can_receive"]}
            await self.do("post", url, {"lines": [{"line_id": line["line_id"], **row}]})

    async def finds(self, archive: int, bad: int) -> None:
        made = await self.db.scalar(select(PrintArchivePart.quantity).where(PrintArchivePart.archive_id == archive))
        await self.shop.defective(archive, min(bad, made))
        self.log.append((f"defects of {archive}", min(bad, made)))

    async def set_status(self, url: str) -> None:
        """Reopened, or cancelled: with what is printed, exactly what the preview named goes."""
        body = self.pick.choice(
            [{"status": "active"}, {"status": "cancelled"}, {"status": "cancelled", "prints_to_stock": True}]
        )
        named = sum(part["count"] for part in (await self.do("get", f"{url}/cancel-preview", must=True))["parts"])
        before = await self.given()
        await self.do("patch", url, body)
        assert await self.given() - before == (named if "prints_to_stock" in body else 0), self.story()

    def part_of(self, line: ProjectLine) -> int:
        return next(shop.part_id for shop in self.shops if shop.product_id == line.product_id)

    async def free(self) -> int:
        return sum([await shop.shelf() for shop in self.shops])

    async def given(self) -> int:
        """Everything the orders gave to the free stock as their surplus."""
        moves = part_stock.ProductPartStockMovement
        return await self.db.scalar(
            select(func.coalesce(func.sum(moves.delta), 0)).where(moves.reason == "surplus_banked")
        )

    async def spent(self, archive: int) -> bool:
        """What this print gave the free stock is no longer all there."""
        moves = part_stock.ProductPartStockMovement
        parts = set(await self.db.scalars(select(moves.product_part_id).where(moves.archive_id == archive)))
        free = sum([await shop.shelf() for shop in self.shops if shop.part_id in parts])
        return await part_stock.unfiled_credit_net(self.db, archive) > free

    def story(self) -> str:
        """The steps so far, one to a line – what to repeat by hand when a walk goes wrong."""
        return "\n".join(["", *(repr(entry) for entry in self.log)])

    async def on_the_books(self) -> int:
        reserved = part_stock.ProductPartStockMovement
        lent = await self.db.scalar(
            select(func.coalesce(func.sum(-reserved.delta), 0)).where(
                reserved.reason.in_(("reserved_for_order", "reserved_parts_for_order", "reservation_released"))
            )
        )
        finished = sum([await shop.finished() for shop in self.shops])
        return await self.free() + int(lent) + finished + self.issued + await self.held_parts()

    async def held_parts(self) -> int:
        """Received for a parts line and still on the shelf for it."""
        rows = await part_stock.line_part_stock(
            self.db, list(await self.db.scalars(select(ProjectLine.id).where(ProjectLine.mode == "parts")))
        )
        return sum(part_stock.part_held(row) for parts in rows.values() for row in parts.values())


async def _walked(shop: Shop, seed: int, kin: str) -> Walk:
    walk = Walk(shop, seed, kin)
    await walk.begin()
    for _ in range(30):
        await walk.step()
        walk.db.expire_all()
        await walk.settle()
        await walk.prints_agree()
        assert await walk.on_the_books() <= walk.good(), walk.story()
    return walk


@pytest.mark.parametrize("kin", KIN)
@pytest.mark.parametrize("seed", range(10))
async def test_no_good_part_is_lost_to_a_defect(shop: Shop, seed: int, kin: str):
    """The printers still running finish last, some of it bad, and the orders take whatever they offer."""
    walk = await _walked(shop, 1000 + seed, kin)
    while walk.running:
        await walk.finish()
        await walk.finds(walk.prints[-1], walk.pick.choice([1, 2, 5]))
        await walk.settle()
    for order in walk.orders:
        await walk.receive_all(order)
        await walk.do("post", f"{ORDERS}/{order}/bank-surplus")
    walk.db.expire_all()
    assert await walk.on_the_books() <= walk.good(), walk.story()
    for order in walk.orders:
        await walk.do("delete", f"{ORDERS}/{order}", must=True)
    for archive in walk.prints:
        await shop.count_into_stock(archive)
    walk.db.expire_all()
    rows = await walk.db.scalars(select(PrintArchivePart).where(PrintArchivePart.archive_id.in_(walk.prints)))
    found_before = sum(row.defective - row.defective_used for row in rows)
    assert walk.made - found_before <= await walk.on_the_books() <= walk.good(), walk.story()


@pytest.mark.parametrize("kin", KIN)
@pytest.mark.parametrize("seed", range(10))
async def test_no_part_is_counted_twice_and_none_is_lost(shop: Shop, seed: int, kin: str):
    walk = await _walked(shop, seed, kin)
    for order in walk.orders:
        await walk.receive_all(order)
    walk.db.expire_all()
    assert await walk.on_the_books() <= walk.good(), walk.story()
    for archive in walk.prints:
        await walk.finds(archive, 0)
    for order in walk.orders:
        await walk.do("delete", f"{ORDERS}/{order}", must=True)
    for archive in walk.prints:
        # One that left its order defective in full was never credited: a person counts it in.
        await shop.count_into_stock(archive)
    walk.db.expire_all()
    assert await walk.on_the_books() == walk.made, walk.story()
