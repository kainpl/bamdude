"""The dialogs' list of what can be written off or issued (spec
workshop-write-offs-and-manual-issue, item 23)."""

import pytest

from backend.app.models.product import Product, ProductPart
from backend.app.services import finished_stock, part_stock
from backend.tests.fixtures.product_skus import give_sku

pytestmark = pytest.mark.integration


@pytest.fixture
async def shelves(db_session):
    """Lamp: a position of 2 free, «shade» ×3, «base» ×0, a purchased «bolt».
    Vase: a position of 2, both held without an order; nothing else.
    Cup: nothing at all."""
    lamp = Product(name="Lamp")
    vase = Product(name="Vase")
    cup = Product(name="Cup")
    db_session.add_all([lamp, vase, cup])
    await db_session.flush()
    await give_sku(db_session, lamp, "LMP-1")
    shade = ProductPart(product_id=lamp.id, kind="printed", name="shade", name_key="shade", qty_per_unit=1)
    base = ProductPart(product_id=lamp.id, kind="printed", name="base", name_key="base", qty_per_unit=1)
    bolt = ProductPart(product_id=lamp.id, kind="purchased", name="bolt", name_key="bolt", qty_per_unit=1)
    db_session.add_all([shade, base, bolt])
    await db_session.flush()
    await part_stock.move(db_session, part_id=shade.id, delta=3, reason="manual", note="seed")
    lamp_item = await finished_stock.item_for(db_session, lamp.id, {}, create=True)
    vase_item = await finished_stock.item_for(db_session, vase.id, {}, create=True)
    await db_session.flush()
    await finished_stock.receive(db_session, lamp_item, 2)
    await finished_stock.receive(db_session, vase_item, 2)
    await finished_stock.reserve(db_session, vase_item, 2)
    await db_session.commit()
    return {"lamp": lamp, "vase": vase, "shade": shade, "lamp_item": lamp_item, "vase_item": vase_item}


async def _pick(client, **params):
    r = await client.get("/api/v1/stock/pickable", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _rows(page):
    return {
        product["product_name"]: [
            (row["kind"], row["label"], row["free"], row["manual_reserved"]) for row in product["rows"]
        ]
        for product in page["items"]
    }


@pytest.mark.asyncio
async def test_only_rows_with_something(committing_client, shelves):
    page = await _pick(committing_client, purpose="write_off")
    item_code = f"SK-{shelves['lamp_item'].id:04d}"
    assert _rows(page) == {"Lamp": [("item", item_code, 2, 0), ("part", "shade", 3, 0)]}
    assert page["items"][0]["sku"] == "LMP-1"
    assert page["meta"]["total"] == 1


@pytest.mark.asyncio
async def test_manual_reserve_rows_only_for_issue(committing_client, shelves):
    page = await _pick(committing_client, purpose="issue")
    vase_code = f"SK-{shelves['vase_item'].id:04d}"
    assert _rows(page)["Vase"] == [("item", vase_code, 0, 2)]
    assert list(_rows(page)) == ["Lamp", "Vase"]


@pytest.mark.asyncio
async def test_search_by_part_name(committing_client, shelves):
    assert list(_rows(await _pick(committing_client, purpose="issue", q="shad"))) == ["Lamp"]
    assert list(_rows(await _pick(committing_client, purpose="issue", q="vas"))) == ["Vase"]
    code = f"SK-{shelves['vase_item'].id:04d}"
    assert list(_rows(await _pick(committing_client, purpose="issue", q=code))) == ["Vase"]
    assert _rows(await _pick(committing_client, purpose="issue", q="nothing")) == {}


@pytest.mark.asyncio
async def test_pages_by_product(committing_client, shelves):
    first = await _pick(committing_client, purpose="issue", per_page=1, page=1)
    second = await _pick(committing_client, purpose="issue", per_page=1, page=2)
    assert (list(_rows(first)), list(_rows(second))) == (["Lamp"], ["Vase"])
    assert len(first["items"][0]["rows"]) == 2  # a product's rows are never split across pages
    assert first["meta"]["total"] == 2
    r = await committing_client.get("/api/v1/stock/pickable", params={"purpose": "issue", "per_page": 101})
    assert r.status_code == 422
