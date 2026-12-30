"""An assembled project is something to slice, and nothing else: no part comes of it, no print is counted
twice (spec drukarmy-prepare §2)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.product import Product, ProductPart
from backend.app.services.order_from_files import create_job_order, parts_preview
from backend.app.services.product_sync import resync_file_products
from backend.tests.integration.order_shop import Shop, shop, storage  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_it_is_a_recipe_not_sliced(shop: Shop):  # noqa: F811
    file = await shop.assembled({"body.stl": 2}, {"body.stl": 1, "lid.stl": 1}, folder=shop.linked)
    [(plate, found, recipe)] = await shop.recipes()
    assert (found.id, plate.plate_index, recipe.sliced) == (file.id, 0, False)
    assert recipe.yield_by_part == {shop.body.id: 3, shop.lid.id: 1} and recipe.unassigned == {}


async def test_the_plan_asks_for_slicing_not_for_a_file(shop: Shop):  # noqa: F811
    assert (await shop.plan()).unsatisfiable_reasons == {shop.body.id: "no_plate", shop.lid.id: "no_plate"}
    file = await shop.assembled({"body.stl": 1}, folder=shop.linked)
    line = await shop.plan()
    assert line.unsatisfiable_reasons == {shop.body.id: "needs_slicing", shop.lid.id: "no_plate"}
    assert line.rows == [] and [p.id for p, f, _ in await shop.recipes() if f.id == file.id] == line.not_sliced


async def test_an_unknown_object_makes_no_part(shop: Shop):  # noqa: F811
    file = await shop.assembled({"bodyy.stl": 1, "lid.stl": 1}, folder=shop.linked)
    await resync_file_products(shop.db, file.id)
    assert await shop.parts() == ["body", "lid"]
    [(_plate, _file, recipe)] = await shop.recipes()
    assert recipe.unassigned == {"bodyy.stl": 1} and recipe.yield_by_part == {shop.lid.id: 1}


async def test_its_sliced_copy_counts_as_before(shop: Shop):  # noqa: F811
    await shop.assembled({"body.stl": 5, "lid.stl": 5}, folder=shop.linked)
    sliced = await shop.sliced({"body.stl": 5, "lid.stl": 5})
    line = await shop.plan()
    assert line.unsatisfiable == [] and line.surplus_after == {}
    assert [(row.library_file_id, row.count) for row in line.rows] == [(sliced.id, 2)]


async def test_an_order_made_of_such_a_project_has_its_parts(shop: Shop):  # noqa: F811
    """A one-off product is made of its file, so there the objects are its parts."""
    file = await shop.assembled({"гак.stl": 4})
    preview = await parts_preview(shop.db, [file.id])
    assert [(part.name_key, [y.count for y in part.yields]) for part in preview.parts] == [("гак.stl", [4])]
    order = await create_job_order(shop.db, name="гаки", file_ids=[file.id], targets={"гак.stl": 8})
    product = await shop.db.scalar(select(Product).where(Product.origin == "adhoc_job"))
    parts = (await shop.db.scalars(select(ProductPart).where(ProductPart.product_id == product.id))).all()
    assert [(part.name, part.qty_per_unit) for part in parts] == [("гак.stl", 1)]
    assert [(line.product_id, line.quantity) for line in order.lines] == [(product.id, 8)]
