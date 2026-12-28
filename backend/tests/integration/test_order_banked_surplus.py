"""A part given to free stock no longer covers the line it was printed for."""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.services import archive_defects, line_config

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class Shop:
    """An order of one product of one part, and whatever a person does with it through the API."""

    def __init__(self, client, db, product: Product, part: ProductPart, file: LibraryFile, order: Project):
        self.client, self.db, self.part = client, db, part
        self.product_id, self.file_id, self.order_id = product.id, file.id, order.id

    async def line(self, quantity: int, *, mode: str = "product") -> int:
        line = ProjectLine(project_id=self.order_id, product_id=self.product_id, quantity=quantity, mode=mode)
        if mode == "parts":
            line.quantity = 1
        self.db.add(line)
        await self.db.flush()
        await line_config.seed_line(
            self.db, line, choices=None, counts={self.part.id: quantity} if mode == "parts" else None
        )
        await self.db.commit()
        return line.id

    async def printed(self, quantity: int, line_id: int | None = None) -> int:
        """Without a line the print is filed to none: the order deals it out."""
        archive = PrintArchive(
            project_id=self.order_id,
            project_line_id=line_id,
            library_file_id=self.file_id,
            plate_index=1,
            filename="body",
            file_path="",
            file_size=0,
            status="completed",
            quantity=1,
        )
        self.db.add(archive)
        await self.db.flush()
        self.db.add(PrintArchivePart(archive_id=archive.id, name="body", name_key="body", quantity=quantity))
        await self.db.commit()
        return archive.id

    async def _ok(self, answer):
        assert answer.status_code == 200, answer.text
        return answer.json()

    @property
    def url(self) -> str:
        return f"/api/v1/projects/{self.order_id}"

    async def banked(self, quantity: int) -> None:
        moved = (await self._ok(await self.client.post(f"{self.url}/bank-surplus")))["moved"]
        assert sum(row["delta"] for row in moved) == quantity

    async def set(self, line_id: int, **values) -> None:
        await self._ok(await self.client.patch(f"{self.url}/lines/{line_id}", json=values))

    async def defective(self, print_id: int, quantity: int) -> None:
        archive = await self.db.get(PrintArchive, print_id)
        row_id = await self.db.scalar(select(PrintArchivePart.id).where(PrintArchivePart.archive_id == print_id))
        await archive_defects.record_defects(
            self.db, archive, archive_defects.DefectsWrite(parts=((row_id, quantity),))
        )
        await self.db.commit()

    async def fulfil(self, line_id: int, **values) -> None:
        note = {"write_off_note": "dropped"} if "write_off" in values else {}
        body = {"lines": [{"line_id": line_id, **values}], **note}
        await self._ok(await self.client.post(f"{self.url}/fulfilment", json=body))

    async def read(self) -> dict[int, dict]:
        """Every line: its covered units and its part's figures."""
        lines = (await self._ok(await self.client.get(self.url)))["lines"]
        found = {}
        for line in lines:
            [part] = line["parts"]
            keys = ("usable", "remaining", "surplus", "bankable")
            found[line["id"]] = {"covered": line["covered_units"], **{key: part[key] for key in keys}}
        return found

    async def can_receive(self, line_id: int) -> int:
        lines = (await self._ok(await self.client.get(f"{self.url}/fulfilment")))["lines"]
        [line] = [row for row in lines if row["line_id"] == line_id]
        return line["parts"][0]["can_receive"] if line["mode"] == "parts" else line["can_receive"]


@pytest_asyncio.fixture
async def shop(committing_client, db_session) -> Shop:
    product = Product(name="Pipe")
    file = LibraryFile(filename="body.gcode.3mf", file_path="body.gcode.3mf", file_size=1, file_type="gcode")
    order = Project(name="O")
    db_session.add_all([product, file, order])
    await db_session.flush()
    part = ProductPart(product_id=product.id, kind="printed", name="body", name_key="body", qty_per_unit=1)
    db_session.add_all([part, ProductPlate(product_id=product.id, library_file_id=file.id, plate_index=1)])
    await db_session.commit()
    return Shop(committing_client, db_session, product, part, file, order)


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
