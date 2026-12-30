"""The doors that write a whole list of a product – its attachments, its cover, a part's names – while another
product goes into it (spec workshop-product-merge). Each reads the list and writes it back: what a merge put
there in between has to stay, for the product it came from is gone. The same tests run on PostgreSQL
(``test_product_merge_doors_postgres.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select

from backend.app.api.routes import products as route
from backend.app.models.drukarmy import DrukArmyProduct
from backend.app.models.product import Product, ProductPart, product_files
from backend.app.services import drukarmy, drukarmy_files, part_images, product_gate
from backend.tests.integration.test_library_card_api import PNG_A, make_card_file
from backend.tests.integration.test_product_attachments_api import PNG
from backend.tests.integration.test_product_merge import answers_of, attached, files_of, pictured  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@dataclass
class Beside:
    """Two products, and the merge of the second into the first that comes just before a door of the first (or
    of the second) takes hold of it: after its first reading, else before its gate."""

    client: Any
    db: Any
    first: int
    second: int
    parts: dict[str, int]
    own: str  # the first's document
    merging: dict
    merged: bool = False

    async def confirms(self) -> None:
        """The merge as both products are now."""
        path = f"/api/v1/products/{self.first}/merge/preview"
        told = await self.client.post(path, json={**self.merging, "revision": None})
        assert told.status_code == 200 and told.json()["can_merge"], told.text
        self.merging["revision"] = told.json()["revision"]

    async def merge(self) -> None:
        if self.merged:
            return
        self.merged = True
        done = await self.client.post(f"/api/v1/products/{self.first}/merge", json=self.merging)
        assert done.status_code == 200, done.text

    async def product(self) -> Product:
        await self.db.rollback()
        return await self.db.get(Product, self.first, populate_existing=True)

    async def names(self, category: str) -> list[str]:
        """What its page lists, in its order."""
        answer = await self.client.get(f"/api/v1/products/{self.first}/attachments")
        return [a["original_name"] for a in answer.json() if a["category"] == category]

    async def nothing_is_lost(self) -> None:
        """Every file in the first's folders is somebody's, and every one that is named is there."""
        await part_images.drain()
        product = await self.product()
        named = {a["filename"] for a in product.attachments} | {product.cover_image_filename} - {None}
        for part in await self.db.scalars(select(ProductPart).where(ProductPart.product_id == self.first)):
            if part.image_photo:
                named |= {part.image_photo, part_images.small_photo_name(part.image_photo)}
        assert {path.name for path in files_of(self.first)} == named
        assert files_of(self.second) == set()
        await self.db.rollback()


@pytest.fixture
async def beside(pictured, db_session, monkeypatch) -> Beside:  # noqa: F811
    client, first, second, ids, own = pictured
    db = db_session
    (await db.get(ProductPart, ids["П:lid.stl"])).aliases = ["lid.stl", "старий ключ"]
    found = Beside(client, db, first.id, second.id, ids, own, {"source_id": second.id, "answers": answers_of(ids)})
    await db.commit()
    await found.confirms()

    read, gate = route._get, product_gate.product_gate

    async def reads(db, product_id, *, fresh=False):
        product = await read(db, product_id, fresh=fresh)
        if not fresh:
            await found.merge()
        return product

    async def gates(db, product_ids):
        await found.merge()
        return await gate(db, product_ids)

    monkeypatch.setattr(route, "_get", reads)
    monkeypatch.setattr(product_gate, "product_gate", gates)
    return found


async def test_an_upload(beside):
    await attached(beside.client, beside.first, "нове.csv", "bom_docs")
    assert beside.merged
    assert await beside.names("bom_docs") == ["bom.csv", "їхнє.csv", "нове.csv"]
    assert await beside.names("pictures") == ["a.png"]
    await beside.nothing_is_lost()


async def test_an_upload_to_the_one_that_goes(beside):
    answer = await beside.client.post(
        f"/api/v1/products/{beside.second}/attachments",
        data={"category": "pictures"},
        files={"file": ("нове.png", PNG, "image/png")},
    )
    assert beside.merged and answer.status_code == 404, answer.text
    await beside.nothing_is_lost()


async def test_an_order_of_the_documents(beside):
    answer = await beside.client.patch(
        f"/api/v1/products/{beside.first}/attachments/order", json={"category": "bom_docs", "filenames": [beside.own]}
    )
    assert beside.merged and answer.status_code == 200, answer.text
    assert await beside.names("bom_docs") == ["bom.csv", "їхнє.csv"]
    await beside.nothing_is_lost()


async def test_a_document_deleted(beside):
    answer = await beside.client.delete(f"/api/v1/products/{beside.first}/attachments/{beside.own}")
    assert beside.merged and answer.status_code == 200, answer.text
    assert await beside.names("bom_docs") == ["їхнє.csv"]
    await beside.nothing_is_lost()


async def test_a_cover_uploaded(beside):
    """The second's cover came with the merge; the person's own takes its place, and its file goes."""
    path = f"/api/v1/products/{beside.first}/cover-image"
    answer = await beside.client.put(path, files={"file": ("c.png", PNG + "моя".encode(), "image/png")})
    assert beside.merged and answer.status_code == 200, answer.text
    assert (await beside.product()).cover_image_filename == answer.json()["filename"]
    await beside.nothing_is_lost()


async def test_a_cover_taken_off(beside):
    answer = await beside.client.delete(f"/api/v1/products/{beside.first}/cover-image")
    assert beside.merged and answer.status_code == 200, answer.text
    assert (await beside.product()).cover_image_filename is None
    await beside.nothing_is_lost()


async def test_a_card_read_again(beside, tmp_path):
    db, members = beside.db, {"Auxiliaries/Model Pictures/a.png": PNG_A}
    file = await make_card_file(db, tmp_path, members=members, designer="Хтось")
    await db.execute(product_files.insert().values(product_id=beside.first, library_file_id=file.id))
    await db.commit()
    file_id = file.id
    await beside.confirms()
    assert not beside.merged
    answer = await beside.client.post(f"/api/v1/products/{beside.first}/card/reread", params={"file_id": file_id})
    assert beside.merged and answer.status_code == 200, answer.text
    assert await beside.names("bom_docs") == ["bom.csv", "їхнє.csv"]
    assert await beside.names("pictures") == ["a.png", "a.png"]  # the second's, and the file's
    assert (await beside.product()).designer == "Хтось"
    await beside.nothing_is_lost()


@pytest.mark.parametrize("what", ["add", "remove"])
async def test_a_name_of_a_part(beside, what):
    """The second's lid is this lid: its names came with the merge."""
    lid = beside.parts["П:lid.stl"]
    path = f"/api/v1/products/{beside.first}/parts/{lid}/aliases"
    if what == "add":
        answer = await beside.client.post(path, json={"name_key": "новий ключ"})
    else:
        answer = await beside.client.delete(path, params={"name_key": "старий ключ"})
    assert beside.merged and answer.status_code == 200, answer.text
    await beside.db.rollback()
    aliases = (await beside.db.get(ProductPart, lid, populate_existing=True)).aliases
    assert set(aliases) == {"lid.stl", "3388267_lid.stl"} | ({"старий ключ", "новий ключ"} if what == "add" else set())


async def test_the_names_of_a_part_in_its_dialog(beside):
    """The dialog saves the whole list; what the part got since it was opened stays, and what it lost does
    not come back."""
    lid = beside.parts["П:lid.stl"]
    path = f"/api/v1/products/{beside.first}/parts/{lid}"
    names = {"aliases": ["новий ключ", "зниклий ключ"], "aliases_seen": ["старий ключ", "зниклий ключ"]}
    answer = await beside.client.patch(path, json=names)
    assert beside.merged and answer.status_code == 200, answer.text
    assert answer.json()["aliases"] == ["lid.stl", "3388267_lid.stl", "новий ключ"]


@pytest.mark.parametrize(
    "said", [{"aliases": ["новий ключ"]}, {"remarks": "x"}, {"sourcing_url": "https://a.test"}, {"unit_price": 5}]
)
async def test_a_part_of_the_one_that_goes_in_its_dialog(beside, said):
    path = f"/api/v1/products/{beside.second}/parts/{beside.parts['Д:3388267_lid.stl']}"
    answer = await beside.client.patch(path, json=said)
    assert beside.merged and answer.status_code == 404, answer.text


@pytest.mark.parametrize("made", ["first", "second"])
async def test_the_pictures_of_a_product_drukarmy_has_made(beside, monkeypatch, made):
    """BamDude loads them behind the take's back. The product may have got another one's since, or have become
    a part of it: the pictures go where the product is."""

    async def picture(_url):
        return PNG

    monkeypatch.setattr(drukarmy, "download_picture", picture)
    code = DrukArmyProduct(id=901, code="W9", product_id=getattr(beside, made))
    beside.db.add(code)
    await beside.db.commit()
    await beside.confirms()
    await drukarmy_files._add_pictures(code.id, ["https://pictures.test/1", "https://pictures.test/2"])
    assert beside.merged
    assert await beside.names("pictures") == ["a.png", "1.png", "2.png"]
    await beside.nothing_is_lost()


async def test_the_pictures_of_a_product_that_is_deleted(beside, monkeypatch):
    asked = []

    async def picture(url):
        asked.append(url)
        return PNG

    monkeypatch.setattr(drukarmy, "download_picture", picture)
    code = DrukArmyProduct(id=901, code="W9", product_id=None)
    beside.db.add(code)
    await beside.db.commit()
    await drukarmy_files._add_pictures(code.id, ["https://pictures.test/1", "https://pictures.test/2"])
    assert not beside.merged and asked == ["https://pictures.test/1"]
