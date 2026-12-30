"""A product, an order for it and library files, as the tests of «prepare for printing» need them
(spec drukarmy-prepare). ``shop`` is the fixture; its files are real, in a storage of the test's own."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes.library import save_3mf_bytes_to_library
from backend.app.core.config import settings as app_settings
from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyProduct, DrukArmyProductFile, DrukArmyTake
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.product import Product, ProductPart, product_folders
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import line_config
from backend.app.services.plan_engine import plan_for_order
from backend.app.services.product_composition import recipes_for_products
from backend.app.services.product_sync import sync_product_for_file
from backend.tests.assembled_project import assembled_bytes


class Shop:
    """«Рукоятка» of a body and a lid; its folder is linked to it, its order wants ten."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.sets = 0

    async def open(self) -> Shop:
        self.product = Product(name="Рукоятка")
        self.db.add(self.product)
        await self.db.flush()
        self.body = await self.part("body", "body.stl")
        self.lid = await self.part("lid", "lid.stl")
        self.linked = await self.folder("Рукоятка")
        await self.db.execute(
            insert(product_folders).values(product_id=self.product.id, library_folder_id=self.linked.id)
        )
        self.order, self.line = await self.order_of(self.product, 10)
        await self.db.commit()
        return self

    async def part(self, name: str, key: str, per: int = 1, **fields) -> ProductPart:
        part = ProductPart(
            product_id=self.product.id,
            kind=fields.pop("kind", "printed"),
            name=name,
            name_key=key,
            aliases=[key],
            qty_per_unit=per,
            option_links=[],
            **fields,
        )
        self.db.add(part)
        await self.db.flush()
        return part

    async def folder(self, name: str, **fields) -> LibraryFolder:
        folder = LibraryFolder(name=name, **fields)
        self.db.add(folder)
        await self.db.flush()
        return folder

    async def order_of(
        self, product: Product, quantity: int, *, choices=None, counts=None, **fields
    ) -> tuple[Project, ProjectLine]:
        order = Project(name="Замовлення", status="active", priority="normal")
        self.db.add(order)
        await self.db.flush()
        line = ProjectLine(project_id=order.id, product_id=product.id, quantity=quantity, **fields)
        self.db.add(line)
        await self.db.flush()
        await line_config.seed_line(self.db, line, choices=choices, counts=counts, unsliced_ok=True)
        return order, line

    async def assembled(self, *plates: dict[str, int], folder: LibraryFolder | None = None, **how) -> LibraryFile:
        """A project «Assemble project» made, as it comes into the Library."""
        self.sets += 1
        how.setdefault("set_id", f"{self.sets:032x}")
        saved = await save_3mf_bytes_to_library(
            self.db,
            content=assembled_bytes(plates, title=f"jar {self.sets}", **how),
            filename=f"jar {self.sets} - X1.3mf",
            folder=await self.with_products(folder),
            source_type="assembled",
            destination="unique",
            swap_origin="generated",
        )
        return saved.file

    async def with_products(self, folder: LibraryFolder | None) -> LibraryFolder | None:
        if folder is None:
            return None
        return await self.db.scalar(
            select(LibraryFolder)
            .where(LibraryFolder.id == folder.id)
            .options(selectinload(LibraryFolder.products))
            .execution_options(populate_existing=True)
        )

    async def sliced(self, objects: dict[str, int], *, material: str = "PLA", layer: float = 0.2, **fields):
        """A sliced file of the product: one plate."""
        names = [name for name, n in objects.items() for _ in range(n)]
        meta = {
            "sliced_for_model": "X1C",
            "layer_height": layer,
            "has_sliced_gcode": True,
            "plates": [
                {
                    "index": 1,
                    "printable_objects": {str(n): name for n, name in enumerate(names, 1)},
                    "print_time_seconds": 600,
                    "filaments": [{"slot_id": 1, "type": material, "used_grams": 10}],
                }
            ],
            **fields.pop("meta", {}),
        }
        return await self.linked_file(f"sliced {len(names)}.gcode.3mf", "gcode", file_metadata=meta, **fields)

    async def linked_file(self, name: str, kind: str, *, join: bool = True, **fields) -> LibraryFile:
        self.sets += 1
        file = LibraryFile(
            filename=name, file_path=f"{self.sets}/{name}", file_size=10, file_type=kind, file_hash=None, **fields
        )
        self.db.add(file)
        await self.db.flush()
        if join:
            await sync_product_for_file(self.db, library_file_id=file.id, product_ids=[self.product.id])
        await self.db.commit()
        return file

    async def person(self, name: str, role: str = "user") -> User:
        user = User(username=name, email=f"{name}@example.com", password_hash="x", role=role, is_active=True)
        self.db.add(user)
        await self.db.flush()
        return user

    async def model(self, name: str, **fields) -> LibraryFile:
        """A model linked to the product."""
        return await self.linked_file(name, name.rpartition(".")[2].lower(), **fields)

    async def theirs(
        self, name: str, part: ProductPart | None, params: dict | None = None, *, printable: bool = True
    ) -> DrukArmyProductFile:
        """A file DrukArmy has of the product."""
        code = await self.db.scalar(select(DrukArmyProduct).where(DrukArmyProduct.product_id == self.product.id))
        if code is None:
            code = DrukArmyProduct(code="W1", product_id=self.product.id)
            self.db.add(code)
            await self.db.flush()
        self.sets += 1
        file = DrukArmyProductFile(
            da_product_id=code.id,
            da_created_at=datetime(2026, 5, 1, 10, self.sets),
            da_name=name,
            library_name=name,
            part_id=part.id if part is not None else None,
            printable=printable,
            params=params,
        )
        self.db.add(file)
        await self.db.flush()
        return file

    async def copy(
        self, of: DrukArmyProductFile, person: User, file: LibraryFile | None, state: str = "ready", **fields
    ) -> DrukArmyFileCopy:
        """A person's copy of it."""
        copy = DrukArmyFileCopy(
            file_id=of.id, user_id=person.id, library_file_id=file and file.id, state=state, **fields
        )
        self.db.add(copy)
        await self.db.flush()
        return copy

    async def taken(self, person: User, files: Sequence[tuple[DrukArmyProductFile, int]], line=None) -> DrukArmyTake:
        """The order's line was made of a take of these files."""
        line = line or self.line
        self.sets += 1
        take = DrukArmyTake(
            da_id=self.sets,
            request_id=57474,
            request_key="key57474",
            user_id=person.id,
            project_id=line.project_id,
            line_id=line.id,
            asked=10,
            reserved=10,
            files=[[file.id, count] for file, count in files],
        )
        self.db.add(take)
        await self.db.commit()
        return take

    async def recipes(self):
        await self.db.execute(select(LibraryFile).execution_options(populate_existing=True))
        product = await self.db.scalar(
            select(Product)
            .where(Product.id == self.product.id)
            .options(selectinload(Product.parts), selectinload(Product.plates))
            .execution_options(populate_existing=True)
        )
        return (await recipes_for_products(self.db, [product]))[product.id]

    async def parts(self) -> list[str]:
        """The product's parts by name."""
        return sorted(await self.db.scalars(select(ProductPart.name).where(ProductPart.product_id == self.product.id)))

    async def plan(self):
        """The plan of the order's own line, read as a request does: by a session of its own."""
        await self.db.commit()
        async with AsyncSession(self.db.bind) as db:
            plan = await plan_for_order(db, self.order.id)
        return next(line for line in plan.lines if line.line_id == self.line.id)


@pytest.fixture
def storage(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(app_settings, "base_dir", tmp_path, raising=False)
    monkeypatch.setattr(app_settings, "archive_dir", tmp_path / "data", raising=False)
    return tmp_path


@pytest.fixture
async def shop(db_session, storage) -> Shop:
    return await Shop(db_session).open()
