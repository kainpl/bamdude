"""Whatever is done with an order's prints, no part of them is on the books twice, and none is lost.

Two orders of two products that share a plate and its object, random steps through the doors a person
has – a line is removed and another added too. After each, the free stock,
the finished goods and what was issued hold no more than the prints made; when both orders are gone,
they hold exactly that.

One step is left out, a rule of its own: a print from the free stock whose parts have been spent may still
be filed under an order, and the shelf is corrected by hand (``part_stock.reverse_unfiled_print``)."""

from __future__ import annotations

import random

import pytest
from sqlalchemy import func, select

from backend.app.models.project_line import ProjectLine
from backend.app.services import part_stock
from backend.tests.fixtures.order_shop import Shop, shop  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ORDERS = "/api/v1/projects"


class Walk:
    def __init__(self, shop: Shop, seed: int):
        self.shop, self.client, self.db, self.pick = shop, shop.client, shop.db, random.Random(seed)
        self.made, self.issued, self.log = 0, 0, []
        self.orders: list[int] = []
        self.prints: list[int] = []
        self.shops = [shop]

    async def begin(self) -> None:
        self.shops.append(await self.shop.second_product())
        self.orders = [self.shop.order_id]
        customer = (await self.client.get(f"{ORDERS}/{self.shop.order_id}")).json()["customer_id"]
        answer = await self.client.post(f"{ORDERS}/", json={"name": "Second", "customer_id": customer})
        self.orders.append(answer.json()["id"])
        for order in self.orders:
            for mode in self.pick.sample(["product", "product", "parts"], 2):
                await self.add_line(order, mode)

    async def add_line(self, order: int, mode: str) -> None:
        shop, quantity = self.pick.choice(self.shops), self.pick.randint(2, 6)
        body = {"product_id": shop.product_id, "mode": mode}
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
            + ["add line", "remove line"]
        )
        url = f"{ORDERS}/{order}"
        if does == "add line" or line is None:
            await self.add_line(order, self.pick.choice(["product", "parts"]))
        elif does == "remove line":
            await self.do("delete", f"{url}/lines/{line.id}")
        elif does == "print":
            count, self.shop.order_id = self.pick.randint(1, 5), order
            under = self.pick.choice([None, line.id])
            self.prints.append(await self.shop.printed(count, under))
            self.log.append((f"print {self.prints[-1]} of {count}", order, under))
            self.made += count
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
            elif does in ("file", "reline") and not await self.spent(archive):
                body = {"archive_ids": [archive], "project_line_id": self.pick.choice([None, line.id])}
                await self.do("post", f"{url}/add-archives", body)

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


@pytest.mark.parametrize("seed", range(12))
async def test_no_part_is_counted_twice_and_none_is_lost(shop: Shop, seed: int):
    walk = Walk(shop, seed)
    await walk.begin()
    for _ in range(30):
        await walk.step()
        walk.db.expire_all()
        assert await walk.on_the_books() <= walk.made, walk.story()
    for order in walk.orders:
        await walk.do("delete", f"{ORDERS}/{order}", must=True)
    walk.db.expire_all()
    assert await walk.on_the_books() == walk.made, walk.story()
