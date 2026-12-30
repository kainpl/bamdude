"""A project assembled for an order's line goes into its product, with the objects called as the product
knows them (spec drukarmy-prepare §4)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.group import Group
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.product import Product
from backend.app.models.project_line import ProjectLine
from backend.app.services import product_sync
from backend.app.services.assembly import job as assembly_job
from backend.tests.integration.assembly_bench import Bench, bench, joined  # noqa: F401
from backend.tests.integration.order_shop import Shop, shop, storage  # noqa: F401
from backend.tests.integration.test_library_assembly_api import API
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.integration.test_order_print_groups import only

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ASSEMBLES = ["library:read_all", "library:upload", "orders:read"]


async def before_publishing(monkeypatch, change) -> None:
    """``change`` happens while the project is being laid out."""
    real = assembly_job.run_assembly

    async def packs(root, **how):
        result = await real(root, **how)
        await change()
        return result

    monkeypatch.setattr(assembly_job, "run_assembly", packs)


async def test_a_project_outside_the_products_folder_joins_it(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    body, lid = await bench.mesh("body.stl"), await bench.mesh("lid.stl")
    result = await bench.assemble([(body, shop.body), (lid, shop.lid)], product=shop.product)
    assert joined(result) == ["joined"]
    (made,) = await bench.made(result)
    assert await bench.products_of(made.id) == {shop.product.id}
    group = await only(shop)
    assert (group.state, [plate.library_file_id for plate in group.plates]) == ("assembled", [made.id])
    assert await shop.parts() == ["body", "lid"]


async def test_the_folders_link_needs_no_right(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    headers, _me = await _make_user(bench.client, username="maker", permissions=ASSEMBLES)
    body = await bench.mesh("body.stl", folder=shop.linked)
    result = await bench.assemble([(body, shop.body)], product=shop.product, headers=headers)
    assert joined(result) == ["joined"]


async def test_without_the_right_it_is_assembled_and_said(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    headers, _me = await _make_user(bench.client, username="maker", permissions=ASSEMBLES)
    result = await bench.assemble([(await bench.mesh("body.stl"), shop.body)], product=shop.product, headers=headers)
    assert (result["outcome"], joined(result)) == ("ok", ["no_right"])
    (made,) = await bench.made(result)
    assert await bench.products_of(made.id) == set()


async def test_the_right_taken_away_while_it_ran(bench: Bench, monkeypatch):  # noqa: F811
    shop = bench.shop  # noqa: F811
    headers, _me = await _make_user(bench.client, username="maker", permissions=[*ASSEMBLES, "products:update"])
    body = await bench.mesh("body.stl")
    assert joined(await bench.assemble([(body, shop.body)], product=shop.product, headers=headers)) == ["joined"]

    async def taken_away():
        await shop.db.execute(update(Group).where(Group.name == "fo_maker").values(permissions=ASSEMBLES))
        await shop.db.commit()

    await before_publishing(monkeypatch, taken_away)
    assert joined(await bench.assemble([(body, shop.body)], product=shop.product, headers=headers)) == ["no_right"]


async def test_the_product_deleted_meanwhile(bench: Bench, monkeypatch):  # noqa: F811
    shop = bench.shop  # noqa: F811
    other = Product(name="Інший")
    shop.db.add(other)
    body = await bench.mesh("body.stl")

    async def deleted():
        await shop.db.execute(delete(Product).where(Product.id == other.id))
        await shop.db.commit()

    await before_publishing(monkeypatch, deleted)
    result = await bench.assemble([(body, None)], product=other)
    assert (result["outcome"], joined(result)) == ("ok", ["gone"])


async def test_a_failure_to_join_never_takes_the_file_back(bench: Bench, monkeypatch):  # noqa: F811
    shop = bench.shop  # noqa: F811
    body = await bench.mesh("body.stl")

    async def broken(*_args, **_how):
        raise RuntimeError("the database went away")

    monkeypatch.setattr(product_sync, "join_products", broken)
    result = await bench.assemble([(body, shop.body)], product=shop.product)
    assert (result["outcome"], joined(result)) == ("ok", ["failed"])
    assert len(await bench.made(result)) == 1


async def test_a_renamed_file_keeps_the_products_name(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    renamed = await bench.mesh("copy (2).stl")
    result = await bench.assemble([(renamed, shop.body)], product=shop.product)
    (made,) = await bench.made(result)
    assert made.file_metadata["assembly_objects"] == {"body.stl": 1}
    assert await shop.parts() == ["body", "lid"]
    assert (await shop.recipes())[0][2].yield_by_part == {shop.body.id: 1}


async def test_drukarmys_name_is_used_when_the_product_knows_it(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    maker = await shop.person("maker")
    shop.body.aliases = ["body.stl", "1751_body final.stl"]
    renamed, theirs = await bench.mesh("щось інше.stl"), await shop.theirs("1751_Body final.stl", shop.body)
    await shop.copy(theirs, maker, renamed)
    await shop.db.commit()
    (made,) = await bench.made(await bench.assemble([(renamed, shop.body)], product=shop.product))
    assert made.file_metadata["assembly_objects"] == {"1751_Body final.stl": 1}


async def test_a_part_gone_meanwhile_keeps_the_files_own_name(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    renamed = await bench.mesh("copy (2).stl")
    (made,) = await bench.made(await bench.assemble([(renamed, 987654)], product=shop.product))
    assert made.file_metadata["assembly_objects"] == {"copy (2).stl": 1}


async def test_the_line_deleted_while_the_window_was_open(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    body = await bench.mesh("body.stl")
    await shop.db.execute(delete(ProjectLine).where(ProjectLine.id == shop.line.id))
    await shop.db.commit()
    assert joined(await bench.assemble([(body, shop.body)], product=shop.product)) == ["joined"]


async def test_who_reads_neither_orders_nor_products(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    headers, _me = await _make_user(bench.client, username="maker", permissions=["library:read_all", "library:upload"])
    body = await bench.mesh("body.stl")
    ask = {"parts": [{"file_id": body.id}], "targets": [bench.target()], "name": "jar"}
    said = await bench.client.post(
        f"{API}/library/assemble", json={**ask, "product_id": shop.product.id}, headers=headers
    )
    assert said.status_code == 403
    assert joined(await bench.assemble([(body, None)], headers=headers)) == ["unsaid"]


async def test_from_the_library_nothing_is_joined_or_renamed(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    result = await bench.assemble([(await bench.mesh("copy (2).stl"), shop.body)])
    (made,) = await bench.made(result)
    assert joined(result) == ["unsaid"] and await bench.products_of(made.id) == set()
    assert made.file_metadata["assembly_objects"] == {"copy (2).stl": 1}
    assert "models_at" not in made.file_metadata


async def test_a_relaid_project_joins_what_the_previous_one_was_in(bench: Bench):  # noqa: F811
    """It is a copy of what stands in the products already, so no right to change them is asked."""
    shop = bench.shop  # noqa: F811
    headers, _me = await _make_user(
        bench.client, username="maker", permissions=[*ASSEMBLES, "library:delete_all", "products:update"]
    )
    body = await bench.mesh("body.stl")
    (first,) = await bench.made(await bench.assemble([(body, shop.body)], product=shop.product, headers=headers))
    await shop.db.execute(update(Group).where(Group.name == "fo_maker").values(permissions=ASSEMBLES))
    day = datetime(2026, 5, 1)
    for file, made_at in ((body, day), (first, day + timedelta(1))):
        await shop.db.execute(update(LibraryFile).where(LibraryFile.id == file.id).values(created_at=made_at))
    await shop.db.commit()
    result = await bench.relayout(first.id, 1, headers=headers, trash_previous=False)
    (again,) = await bench.made(result)
    assert joined(result) == ["unsaid"] and await bench.products_of(again.id) == {shop.product.id}
    assert again.file_metadata["models_at"] == (day + timedelta(1)).isoformat()
    (third,) = await bench.made(await bench.relayout(again.id, 1, headers=headers, trash_previous=False))
    assert third.file_metadata["models_at"] == again.file_metadata["models_at"], "the models are the first one's"
    # The model got another version after the first project: the re-laid ones still hold the old one.
    shop.db.add(
        LibraryFileVersion(
            library_file_id=body.id, file_hash="b" * 64, file_size=1, origin="upload", created_at=day + timedelta(2)
        )
    )
    assert {plate.library_file_id: plate.outdated for plate in (await only(shop)).plates} == {
        first.id: True,
        again.id: True,
        third.id: True,
    }


async def test_every_file_of_a_set_joins(bench: Bench):  # noqa: F811
    shop = bench.shop  # noqa: F811
    parts = [(await bench.mesh("body.stl", "big200"), shop.body), (await bench.mesh("lid.stl", "big200"), shop.lid)]
    result = await bench.assemble(parts, product=shop.product, split_plates=True)
    assert joined(result) == ["joined", "joined"]
    made = await bench.made(result)
    assert [file.file_metadata["assembly_objects"] for file in made] == [
        {"body.stl": 1},
        {"lid.stl": 1},
    ]


async def test_joining_adds_and_withdraws_nothing(shop: Shop):  # noqa: F811
    other = Product(name="Інший")
    shop.db.add(other)
    file = await shop.sliced({"body.stl": 1})
    now = await product_sync.join_products(shop.db, file.id, [other.id, 987654])
    assert now == {shop.product.id, other.id}
    await shop.db.commit()
    async with AsyncSession(shop.db.bind) as db:
        linked = set(
            await db.scalars(
                select(product_sync.product_files.c.product_id).where(
                    product_sync.product_files.c.library_file_id == file.id
                )
            )
        )
    assert linked == {shop.product.id, other.id}
