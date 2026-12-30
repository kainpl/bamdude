"""«Assemble project» over a ``Shop``: the route, the job and the real packer, run in the test's own process.
``bench`` is the fixture (spec drukarmy-prepare)."""

from __future__ import annotations

import asyncio
import hashlib
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app import assembly_child
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.product import Product, ProductPart, product_files
from backend.app.services.assembly import job as assembly_job
from backend.app.services.slice_dispatch import slice_dispatch
from backend.tests.integration.order_shop import Shop
from backend.tests.integration.test_library_assembly_api import API, _finish, local_presets, without_network
from backend.tests.unit.test_assembly_child import SHAPES, _stl


class Bench:
    def __init__(self, shop: Shop, client: AsyncClient, presets: dict, root: Path):
        self.shop, self.client, self.presets, self.root = shop, client, presets, root

    async def mesh(self, name: str, shape: str = "lid", *, folder: LibraryFolder | None = None, **fields):
        """A model of the product, with its bytes on the disk."""
        data = _stl(SHAPES[shape])
        file = await self.shop.model(name, folder_id=folder and folder.id, **fields)
        path = self.root / file.file_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        file.file_size, file.file_hash = len(data), hashlib.sha256(data).hexdigest()
        await self.shop.db.commit()
        return file

    def target(self, printer: str = "x1") -> dict:
        refs = {"printer_preset": printer, "process_preset": "process", "filament_preset": "filament"}
        return {name: {"source": "local", "id": str(self.presets[key].id)} for name, key in refs.items()}

    async def assemble(
        self,
        parts: Sequence[tuple],
        *,
        product: Product | None = None,
        product_id: int | None = None,
        headers: dict | None = None,
        fill: bool = False,
        **layout,
    ) -> dict:
        """The job's result; ``parts`` – a file and the part it is (or None, or a part's number)."""
        body = {
            "parts": [
                {"file_id": file.id, "fill": fill, "part_id": part.id if isinstance(part, ProductPart) else part}
                for file, part in parts
            ],
            "targets": [self.target()],
            "layout": layout,
            "name": "jar",
        }
        if (wanted := product.id if product is not None else product_id) is not None:
            body["product_id"] = wanted
        said = await self.client.post(f"{API}/library/assemble", json=body, headers=headers)
        return (await _finish(self.client, said))["result"]

    async def relayout(self, file_id: int, parts: int, *, headers: dict | None = None, **body) -> dict:
        said = await self.client.post(
            f"{API}/library/files/{file_id}/relayout",
            json={"parts": [{}] * parts, "targets": [self.target()], "name": "jar", **body},
            headers=headers,
        )
        return (await _finish(self.client, said))["result"]

    async def made(self, result: dict) -> list[LibraryFile]:
        """The files of the result, as they are in the Library."""
        ids = [entry["library_file_id"] for row in result["printers"] for entry in row["files"]]
        async with AsyncSession(self.shop.db.bind) as db:
            return list(await db.scalars(select(LibraryFile).where(LibraryFile.id.in_(ids)).order_by(LibraryFile.id)))

    async def products_of(self, file_id: int) -> set[int]:
        async with AsyncSession(self.shop.db.bind) as db:
            return set(
                await db.scalars(select(product_files.c.product_id).where(product_files.c.library_file_id == file_id))
            )


def joined(result: dict) -> list:
    """What each file of the result says about the product."""
    return [entry.get("product", "unsaid") for row in result["printers"] for entry in row["files"]]


@pytest.fixture
async def bench(shop: Shop, storage: Path, async_client: AsyncClient, monkeypatch):
    presets = await local_presets(shop.db)
    await shop.db.commit()
    without_network(monkeypatch)
    staging = storage / "staging"
    staging.mkdir()

    async def in_process(root: Path, **_how) -> dict:
        try:
            return await asyncio.to_thread(assembly_child.run, root)
        finally:
            shutil.rmtree(root / "src", ignore_errors=True)

    monkeypatch.setattr(assembly_job, "assembly_staging", lambda: staging)
    monkeypatch.setattr(assembly_job, "run_assembly", in_process)
    try:
        yield Bench(shop, async_client, presets, storage)
    finally:
        await slice_dispatch.quiesce_for_restore(20)
        slice_dispatch.open = True
