"""An order of one product of one part, and whatever a person does with it through the API.

Import ``shop`` (and ``Shop`` for its type) in the test file that asks for it."""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy import delete, func, select, update

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItem
from backend.app.models.library import LibraryFile
from backend.app.models.line_config import ProjectLinePartCount
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.models.stock_issue import StockIssue
from backend.app.models.stock_write_off import StockWriteOff
from backend.app.services import archive_defects, line_config, part_stock


class Shop:
    """The order, its product, its part, its file – and the doors."""

    def __init__(self, client, db, product: Product, part: ProductPart, file: LibraryFile, order: Project):
        self.client, self.db, self.part, self.part_id = client, db, part, part.id
        self.product_id, self.file_id, self.order_id = product.id, file.id, order.id

    async def line(self, quantity: int, *, mode: str = "product", material: str | None = None) -> int:
        line = ProjectLine(
            project_id=self.order_id, product_id=self.product_id, quantity=quantity, mode=mode, material=material
        )
        if mode == "parts":
            line.quantity = 1
        self.db.add(line)
        await self.db.flush()
        await line_config.seed_line(
            self.db, line, choices=None, counts={self.part.id: quantity} if mode == "parts" else None
        )
        await self.db.commit()
        return line.id

    async def printed(
        self,
        quantity: int,
        line_id: int | None = None,
        *,
        status: str = "completed",
        name: str = "body",
        material: str | None = None,
        **beside: int,
    ) -> int:
        """Without a line the print is filed to none: the order deals it out. ``beside`` – what else is on the plate."""
        archive = PrintArchive(
            project_id=self.order_id,
            project_line_id=line_id,
            library_file_id=self.file_id,
            plate_index=1,
            filename="body",
            file_path="",
            file_size=0,
            status=status,
            filament_type=material,
            quantity=1,
        )
        self.db.add(archive)
        await self.db.flush()
        for key, count in {name: quantity, **beside}.items():
            self.db.add(PrintArchivePart(archive_id=archive.id, name=key, name_key=key, quantity=count))
        await self.db.commit()
        return archive.id

    async def _ok(self, answer):
        assert answer.status_code == 200, answer.text
        return answer.json()

    @property
    def url(self) -> str:
        return f"/api/v1/projects/{self.order_id}"

    async def banked(self, quantity: int) -> None:
        answer = await self._ok(await self.client.post(f"{self.url}/bank-surplus"))
        assert sum(row["delta"] for row in answer["moved"]) == quantity
        assert answer["nothing_to_bank"] is (quantity == 0)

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

    async def state(self) -> dict:
        return await self._ok(await self.client.get(f"{self.url}/fulfilment"))

    async def window(self, line_id: int, **values) -> dict:
        """What the issue window would send, opened now."""
        seen = (await self.state())["seen"]
        ids = {name: seen[name] for name in ("issue_id", "write_off_id")}
        return {"lines": [{"line_id": line_id, **values}], "seen": ids}

    async def press(self, body: dict):
        """«Execute»; the answer is the caller's to read."""
        return await self.client.post(f"{self.url}/fulfilment", json=body)

    async def documents(self) -> tuple[int, int]:
        """How many dispatch notes and write-off acts the order has."""
        counts = [
            await self.db.scalar(select(func.count()).select_from(table).where(table.project_id == self.order_id))
            for table in (StockIssue, StockWriteOff)
        ]
        return counts[0], counts[1]

    async def cancel(self, **values) -> None:
        await self._ok(await self.client.patch(self.url, json={"status": "cancelled", **values}))

    async def cancel_preview(self) -> dict:
        return await self._ok(await self.client.get(f"{self.url}/cancel-preview"))

    async def journal(self) -> list[str]:
        """The kinds of the order's events, the newest first."""
        events = (
            select(ProjectEvent.kind).where(ProjectEvent.project_id == self.order_id).order_by(ProjectEvent.id.desc())
        )
        return list(await self.db.scalars(events))

    async def status(self) -> str:
        return (await self.page())["status"]

    async def complete(self) -> None:
        await self._ok(await self.client.post(f"{self.url}/fulfilment", json={"complete": True}))

    async def refile(self, print_id: int, line_id: int | None) -> None:
        """The print goes to another line of the same order; None – to no line."""
        await self._ok(await self.moves("editor", print_id, line_id))

    async def moves(self, door: str, print_id: int, line_id: int | None):
        """The same by one of the two doors; the answer is the caller's to read."""
        if door == "editor":
            return await self.edit(print_id, project_line_id=line_id)
        return await self.client.post(
            f"{self.url}/add-archives", json={"archive_ids": [print_id], "project_line_id": line_id}
        )

    async def leave(self, door: str, print_id: int):
        """The print leaves the order by one of the four doors; the answer is the caller's to read."""
        if door == "editor":
            return await self.client.patch(f"/api/v1/archives/{print_id}", json={"project_id": None})
        if door == "trash":
            return await self.client.delete(f"/api/v1/archives/{print_id}")
        order, action = self.url, "remove-archives"
        if door == "another order":
            order, action = f"/api/v1/projects/{await self.another_order()}", "add-archives"
        return await self.client.post(f"{order}/{action}", json={"archive_ids": [print_id]})

    async def delete(self) -> None:
        await self._ok(await self.client.delete(self.url))

    async def file_under(self, order_id: int, *print_ids: int):
        """The bulk filing door; the answer is the caller's to read."""
        url = f"/api/v1/projects/{order_id}/add-archives"
        return await self.client.post(url, json={"archive_ids": list(print_ids)})

    async def count_into_stock(self, print_id: int):
        return await self.client.post(f"/api/v1/archives/{print_id}/count-into-stock")

    async def edit(self, print_id: int, **values):
        return await self.client.patch(f"/api/v1/archives/{print_id}", json=values)

    async def another_order(self) -> int:
        """A new order of the same product."""
        body = {"name": "Next", "lines": [{"product_id": self.product_id, "quantity": 5}]}
        return (await self._ok(await self.client.post("/api/v1/projects/", json=body)))["id"]

    async def torn_out(self, print_id: int) -> None:
        """Out of the order past every door, as a copy from before the rule may hold it."""
        await self.db.execute(
            update(PrintArchive).where(PrintArchive.id == print_id).values(project_id=None, project_line_id=None)
        )
        await self.db.commit()

    async def second_product(self, *, on_the_plate: bool = True) -> Shop:
        """Another product of the same order that counts the same object: its own lines and shelf.
        ``on_the_plate`` – its plate is the shop's file too."""
        product = Product(name="Other pipe")
        self.db.add(product)
        await self.db.flush()
        part = ProductPart(product_id=product.id, kind="printed", name="body", name_key="body", qty_per_unit=1)
        self.db.add(part)
        if on_the_plate:
            self.db.add(ProductPlate(product_id=product.id, library_file_id=self.file_id, plate_index=1))
        await self.db.commit()
        file, order = await self.db.get(LibraryFile, self.file_id), await self.db.get(Project, self.order_id)
        return Shop(self.client, self.db, product, part, file, order)

    async def lamp(self) -> Shop:
        """A third product of the same order, with a part and a file of its own: nothing in common with the others."""
        lamp = await self.second_product(on_the_plate=False)
        lamp.part.name = lamp.part.name_key = "shade"
        product = await self.db.get(Product, lamp.product_id)
        product.name = "Lamp"
        await self.db.commit()
        await lamp.own_plate()
        return lamp

    async def relative(self) -> Shop:
        """Another size of the product: a body of its own from a file of its own, under the same name. The two
        share the plate of a clip neither counts."""
        other = await self.second_product(on_the_plate=False)
        large, clips = (
            LibraryFile(filename=name, file_path=name, file_size=1, file_type="gcode")
            for name in ("large.gcode.3mf", "clips.gcode.3mf")
        )
        self.db.add_all([large, clips])
        await self.db.flush()
        for product_id, file in ((other.product_id, large), (other.product_id, clips), (self.product_id, clips)):
            self.db.add(ProductPlate(product_id=product_id, library_file_id=file.id, plate_index=1))
        await self.db.commit()
        other.file_id = large.id
        return other

    async def own_plate(self) -> None:
        """A second plate with the product's object, of a file no other product has: its prints from now on."""
        file = LibraryFile(filename="own.gcode.3mf", file_path="own.gcode.3mf", file_size=1, file_type="gcode")
        self.db.add(file)
        await self.db.flush()
        self.db.add(ProductPlate(product_id=self.product_id, library_file_id=file.id, plate_index=1))
        await self.db.commit()
        self.file_id = file.id

    async def unclaimed_file(self) -> None:
        """A file no product has: its prints from now on."""
        file = LibraryFile(filename="loose.gcode.3mf", file_path="loose.gcode.3mf", file_size=1, file_type="gcode")
        self.db.add(file)
        await self.db.commit()
        self.file_id = file.id

    async def unlink(self) -> None:
        """The product's file is taken out of it."""
        await self.db.execute(delete(ProductPlate).where(ProductPlate.product_id == self.product_id))
        await self.db.commit()

    async def link(self) -> None:
        """And put back."""
        self.db.add(ProductPlate(product_id=self.product_id, library_file_id=self.file_id, plate_index=1))
        await self.db.commit()

    async def remove(self, line_id: int) -> None:
        """The line goes, its prints stay with the order."""
        await self._ok(await self.client.delete(f"{self.url}/lines/{line_id}"))

    async def second_part(self) -> None:
        """The product counts a lid too, one to a body."""
        part = ProductPart(product_id=self.product_id, kind="printed", name="lid", name_key="lid", qty_per_unit=1)
        self.db.add(part)
        await self.db.commit()

    async def ended(self, print_id: int) -> None:
        """The printer finished what it was printing."""
        await self.db.execute(update(PrintArchive).where(PrintArchive.id == print_id).values(status="completed"))
        await self.db.commit()

    async def shelf(self) -> int:
        """The free stock of the part."""
        return (await part_stock.balances(self.db, self.product_id))[self.part_id]

    async def free(self) -> dict[str, int]:
        """The free stock of every part of the product."""
        parts = await self.db.execute(
            select(ProductPart.id, ProductPart.name).where(ProductPart.product_id == self.product_id)
        )
        balances = await part_stock.balances(self.db, self.product_id)
        return {name: balances[part_id] for part_id, name in parts}

    async def archive(self, print_id: int) -> PrintArchive:
        return await self.db.get(PrintArchive, print_id, populate_existing=True)

    async def finished(self) -> int:
        """Units of the product on the finished goods shelf, held or free."""
        total = select(func.coalesce(func.sum(StockItem.on_hand), 0)).where(StockItem.product_id == self.product_id)
        return int(await self.db.scalar(total))

    async def bankable(self) -> int:
        return sum(row["bankable"] for row in (await self.read()).values())

    async def drop_count(self, line_id: int) -> None:
        """The parts line does not ask for the part any more."""
        await self.db.execute(delete(ProjectLinePartCount).where(ProjectLinePartCount.line_id == line_id))
        await self.db.commit()

    async def page(self) -> dict:
        return await self._ok(await self.client.get(self.url))

    async def row(self) -> dict:
        """The order as the list shows it."""
        [row] = [
            row for row in await self._ok(await self.client.get("/api/v1/projects/")) if row["id"] == self.order_id
        ]
        return row

    async def read(self) -> dict[int, dict]:
        """Every line that has the part: its covered units and the part's figures."""
        found = {}
        for line in (await self.page())["lines"]:
            for part in line["parts"]:
                if part["part_id"] == self.part_id:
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
    customer = Customer(name="C")
    db_session.add(customer)
    await db_session.flush()
    order = Project(name="O", customer_id=customer.id)
    db_session.add_all([product, file, order])
    await db_session.flush()
    part = ProductPart(product_id=product.id, kind="printed", name="body", name_key="body", qty_per_unit=1)
    db_session.add_all([part, ProductPlate(product_id=product.id, library_file_id=file.id, plate_index=1)])
    await db_session.commit()
    return Shop(committing_client, db_session, product, part, file, order)
