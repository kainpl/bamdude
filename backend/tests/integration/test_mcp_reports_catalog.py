"""Products for reports: the catalog's own figures, found by name or by code."""

from datetime import datetime

import pytest

from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, ProductPart, ProductPlate, ProductSku, ProductSkuOption
from backend.app.models.product_category import ProductCategory
from backend.app.models.product_variant import ProductPartOption, ProductVariantGroup, ProductVariantOption
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.mcp_reads.catalog import ProductIdInput, ProductsInput, get_product, list_products
from backend.tests.integration.test_mcp_reports_prints import grant

pytestmark = pytest.mark.integration


async def products(db, **args):
    return (await list_products(db, grant(), ProductsInput(**args), "test")).data["products"]


async def make_product(db, name, *, category=None):
    product = Product(name=name, category_id=category.id if category else None)
    db.add(product)
    await db.flush()
    return product


async def test_list_products_search_by_code(committing_client, db_session):
    shelf = ProductCategory(name="Shelf", name_key="shelf")
    db_session.add(shelf)
    await db_session.flush()
    bracket = await make_product(db_session, "Bracket", category=shelf)
    await make_product(db_session, "Hook")
    library = LibraryFile(filename="b.3mf", file_path="/x/b.3mf", file_type="3mf", file_size=1)
    trashed = LibraryFile(
        filename="t.3mf", file_path="/x/t.3mf", file_type="3mf", file_size=1, deleted_at=datetime(2026, 11, 1)
    )
    db_session.add_all([library, trashed])
    await db_session.flush()
    db_session.add_all(
        [
            ProductPart(product_id=bracket.id, name="Arm", name_key="arm", qty_per_unit=2),
            ProductPlate(product_id=bracket.id, library_file_id=library.id, plate_index=1),
            ProductPlate(product_id=bracket.id, library_file_id=trashed.id, plate_index=1),
            ProductSku(product_id=bracket.id, sku="BR-1", sku_key="br-1", set_key=""),
        ]
    )
    await db_session.commit()
    [row] = await products(db_session, query=f"PR-{bracket.id:04d}")
    assert row["id"] == bracket.id
    assert row["code"] == f"PR-{bracket.id:04d}"
    assert row["category"] == {"id": shelf.id, "name": "Shelf"}
    assert (row["parts_count"], row["plates_count"], row["skus_count"]) == (1, 1, 1)
    assert row["sku"] == "BR-1"
    assert [r["name"] for r in await products(db_session, query="brack")] == ["Bracket"]
    assert {r["name"] for r in await products(db_session)} == {"Bracket", "Hook"}
    screen = (await committing_client.get(f"/api/v1/products/{bracket.id}")).json()
    assert row["plates_count"] == screen["plates_count"]


async def test_product_without_category(db_session):
    shelf = ProductCategory(name="Shelf", name_key="shelf")
    db_session.add(shelf)
    await db_session.flush()
    loose = await make_product(db_session, "Loose")
    await make_product(db_session, "Filed", category=shelf)
    await db_session.commit()
    rows = {r["name"]: r for r in await products(db_session)}
    assert rows["Loose"]["category"] is None
    assert [r["id"] for r in await products(db_session, category_id=shelf.id)] == [rows["Filed"]["id"]]
    assert rows["Loose"]["id"] == loose.id


async def test_get_product_parts_plates_skus(db_session):
    product = await make_product(db_session, "Lamp")
    library = LibraryFile(
        filename="lamp.3mf",
        file_path="/x/lamp.3mf",
        file_type="3mf",
        file_size=1,
        file_metadata={"plates": [{"index": 2, "printable_objects": {"1": "Shade", "2": "Shade"}}]},
    )
    db_session.add(library)
    await db_session.flush()
    shade = ProductPart(product_id=product.id, name="Shade", name_key="shade", qty_per_unit=1)
    bulb = ProductPart(product_id=product.id, kind="purchased", name="Bulb", name_key="bulb", unit_price=2.5)
    group = ProductVariantGroup(product_id=product.id, name="Colour")
    db_session.add_all([shade, bulb, group])
    await db_session.flush()
    red = ProductVariantOption(group_id=group.id, name="Red")
    db_session.add(red)
    db_session.add(ProductPlate(product_id=product.id, library_file_id=library.id, plate_index=2))
    await db_session.flush()
    db_session.add(ProductPartOption(part_id=shade.id, option_id=red.id, group_id=group.id, qty=8))
    own = ProductSku(product_id=product.id, sku="LAMP", sku_key="lamp", set_key="")
    red_sku = ProductSku(product_id=product.id, sku="LAMP-R", sku_key="lamp-r", set_key=str(red.id))
    db_session.add_all([own, red_sku])
    await db_session.flush()
    db_session.add(ProductSkuOption(sku_id=red_sku.id, option_id=red.id, group_id=group.id))
    await db_session.commit()
    data = (await get_product(db_session, grant(), ProductIdInput(product_id=product.id), "test")).data["product"]
    assert data["code"] == f"PR-{product.id:04d}"
    parts = {part["name"]: part for part in data["parts"]}
    assert parts["Shade"]["kind"] == "printed" and parts["Shade"]["qty_per_unit"] == 1
    assert parts["Bulb"]["unit_price"] == 2.5
    assert parts["Shade"]["own_counts"] == [{"option_id": red.id, "qty": 8}] and parts["Bulb"]["own_counts"] == []
    [plate] = data["plates"]
    assert (plate["library_file_id"], plate["plate_index"], plate["file"]) == (library.id, 2, "lamp.3mf")
    assert plate["parts"] == [{"part_id": shade.id, "count": 2}]
    assert data["variants"] == [{"id": group.id, "name": "Colour", "options": [{"id": red.id, "name": "Red"}]}]
    skus = {sku["sku"]: sku for sku in data["skus"]}
    assert skus["LAMP"]["option_ids"] == []
    assert skus["LAMP-R"]["option_ids"] == [red.id]
    assert data["sku"] == "LAMP"
    with pytest.raises(DiagnosticError, match="not_found"):
        await get_product(db_session, grant(), ProductIdInput(product_id=product.id + 99), "test")


async def test_adhoc_products_only_on_ask_with_orders_right(db_session):
    """The catalogue never saw an adhoc product; asking for one is the orders screen's right."""
    await make_product(db_session, "Shelf")
    adhoc = Product(name="One-off plate", origin="adhoc_plate")
    db_session.add(adhoc)
    await db_session.commit()
    assert [r["name"] for r in await products(db_session)] == ["Shelf"]
    asked = await list_products(db_session, grant(), ProductsInput(include_adhoc=True), "test")
    assert {r["name"] for r in asked.data["products"]} == {"Shelf", "One-off plate"}
    no_orders = grant(is_admin=False, permissions=frozenset({"products:read"}))
    with pytest.raises(DiagnosticError, match="forbidden"):
        await list_products(db_session, no_orders, ProductsInput(include_adhoc=True), "test")
