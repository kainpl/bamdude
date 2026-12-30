"""Every configuration shows its own SKU, search finds a product by any of its SKUs, and the
documents record the SKU of what left (spec workshop-variant-skus, rules 11–14)."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItem, StockItemChoice
from backend.app.models.product import Product, ProductPart
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.stock_issue import StockIssueLine
from backend.app.models.user import User
from backend.app.services import (
    combination_gate,
    finished_stock,
    line_config,
    part_stock,
    product_skus,
    product_variants,
    stock_issues,
    stock_write_offs,
)
from backend.app.services.stock_issues import Recipient
from backend.tests.fixtures.product_skus import give_sku

pytestmark = pytest.mark.integration


@pytest.fixture
async def shop(db_session):
    """Lamp (SKU LMP) with Colour {black, white (standard)}, SKU {black} → LMP-B, its part «shade»
    ×4 free; a black position of 3 and a white one of 2; Acme; a clerk."""
    lamp = Product(name="Lamp")
    acme = Customer(name="Acme")
    clerk = User(username="clerk", password_hash="x", role="user")
    db_session.add_all([lamp, acme, clerk])
    await db_session.flush()
    colour = ProductVariantGroup(product_id=lamp.id, name="Colour", position=0)
    db_session.add(colour)
    await db_session.flush()
    black = ProductVariantOption(group_id=colour.id, name="black", position=0)
    white = ProductVariantOption(group_id=colour.id, name="white", position=1)
    db_session.add_all([black, white])
    await db_session.flush()
    colour.default_option_id = white.id
    shade = ProductPart(product_id=lamp.id, kind="printed", name="shade", name_key="shade", qty_per_unit=1)
    db_session.add(shade)
    await db_session.flush()
    await give_sku(db_session, lamp, "LMP")
    await give_sku(db_session, lamp, "LMP-B", [black.id])
    await part_stock.move(db_session, part_id=shade.id, delta=4, reason="manual", note="seed")
    black_item = await finished_stock.item_for(db_session, lamp.id, {colour.id: black.id}, create=True)
    await finished_stock.receive(db_session, black_item, 3)
    white_item = await finished_stock.item_for(db_session, lamp.id, {colour.id: white.id}, create=True)
    await finished_stock.receive(db_session, white_item, 2)
    await db_session.commit()
    return {
        "lamp": lamp,
        "colour": colour.id,
        "black": black.id,
        "white": white.id,
        "shade": shade,
        "black_item": black_item.id,
        "white_item": white_item.id,
        "acme": acme,
        "clerk": clerk,
    }


async def _items(client, **params) -> dict[int, str | None]:
    response = await client.get("/api/v1/stock/items", params={"page": 1, **params})
    assert response.status_code == 200, response.text
    return {item["id"]: item["sku"] for item in response.json()["items"]}


@pytest.mark.asyncio
async def test_stock_item_carries_its_configurations_sku(committing_client, shop):
    assert await _items(committing_client) == {shop["black_item"]: "LMP-B", shop["white_item"]: "LMP"}
    page = (await committing_client.get(f"/api/v1/stock/items/{shop['black_item']}")).json()
    assert page["sku"] == "LMP-B"
    assert page["product"]["sku"] == "LMP"  # the product's own SKU stays the product's


@pytest.mark.asyncio
async def test_a_position_older_than_a_group_resolves_by_the_standard(committing_client, db_session, shop):
    await product_variants.create_group(db_session, shop["lamp"].id, "Tail", ["straight", "angled"])
    await db_session.commit()
    straight = await db_session.scalar(select(ProductVariantOption.id).where(ProductVariantOption.name == "straight"))
    tail = await db_session.scalar(select(ProductVariantOption.group_id).where(ProductVariantOption.id == straight))
    # A position whose stored choices predate the group: only the merge with the standards
    # gives it «straight» (review minor 5 — `create_group` writes the choice itself).
    await db_session.execute(
        delete(StockItemChoice).where(StockItemChoice.item_id == shop["black_item"], StockItemChoice.group_id == tail)
    )
    await product_skus.create(db_session, shop["lamp"].id, "LMP-BS", [shop["black"], straight])
    await db_session.commit()
    assert (
        await db_session.scalar(
            select(StockItemChoice.option_id).where(
                StockItemChoice.item_id == shop["black_item"], StockItemChoice.group_id == tail
            )
        )
    ) is None
    assert (await _items(committing_client))[shop["black_item"]] == "LMP-BS"


@pytest.mark.asyncio
async def test_pickable_rows_carry_their_sku(committing_client, shop):
    page = (await committing_client.get("/api/v1/stock/pickable", params={"purpose": "issue"})).json()
    [product] = page["items"]
    assert product["sku"] == "LMP"
    assert {(row["kind"], row["id"]): row["sku"] for row in product["rows"]} == {
        ("item", shop["black_item"]): "LMP-B",
        ("item", shop["white_item"]): "LMP",
        ("part", shop["shade"].id): "LMP",
    }


@pytest.mark.asyncio
async def test_order_line_product_sku_is_resolved(committing_client, db_session, shop, monkeypatch):
    # The lamp has no plate, so no combination is printable; what a line's SKU is does not ask.
    async def open_gate(*_args, **_kwargs):
        return None

    monkeypatch.setattr(combination_gate, "ensure_available", open_gate)
    order = Project(name="Hall", customer_id=shop["acme"].id)
    db_session.add(order)
    await db_session.flush()
    lines = []
    for choice in (shop["black"], shop["white"]):
        line = ProjectLine(project_id=order.id, product_id=shop["lamp"].id, quantity=1, mode="product")
        db_session.add(line)
        await db_session.flush()
        await line_config.seed_line(db_session, line, choices={shop["colour"]: choice}, counts=None)
        lines.append(line.id)
    parts_line = ProjectLine(project_id=order.id, product_id=shop["lamp"].id, quantity=1, mode="parts")
    db_session.add(parts_line)
    await db_session.flush()
    await line_config.seed_line(db_session, parts_line, choices=None, counts={shop["shade"].id: 1})
    await db_session.commit()
    detail = (await committing_client.get(f"/api/v1/projects/{order.id}")).json()
    by_id = {line["id"]: line["product_sku"] for line in detail["lines"]}
    assert by_id == {lines[0]: "LMP-B", lines[1]: "LMP", parts_line.id: "LMP"}


@pytest.mark.asyncio
async def test_search_finds_the_product_by_a_combination_sku(committing_client, db_session, shop):
    other = Product(name="Other")
    db_session.add(other)
    await db_session.flush()
    await give_sku(db_session, other, "A%B")
    db_session.add(ProductPart(product_id=other.id, kind="printed", name="cup", name_key="cup", qty_per_unit=1))
    await finished_stock.receive(db_session, await finished_stock.item_for(db_session, other.id, {}, create=True), 1)
    await db_session.commit()

    async def names(url, **params):
        body = (await committing_client.get(url, params=params)).json()
        if isinstance(body, list):
            return sorted(p["name"] for p in body)
        if "products" in body:
            return sorted(p["name"] for p in body["products"])
        if url.endswith("/pickable"):
            return sorted(p["product_name"] for p in body["items"])
        return sorted({i["product"]["name"] for i in body["items"]})

    for url, extra in (
        ("/api/v1/products/", {}),
        ("/api/v1/stock", {"with_stock": "false"}),
        ("/api/v1/stock/items", {"page": 1}),
        ("/api/v1/stock/catalog", {}),
        ("/api/v1/stock/pickable", {"purpose": "issue"}),
    ):
        assert await names(url, q="lmp-b", **extra) == ["Lamp"], url
        assert await names(url, q="%", **extra) == ["Other"], url


@pytest.mark.asyncio
async def test_the_lists_a_product_is_picked_from_carry_its_combination_skus(committing_client, db_session, shop):
    """A picker searches the list it holds, so the list itself has to bring every SKU."""
    db_session.add(Product(name="Plain"))
    await give_sku(db_session, shop["lamp"], "LMP-A", [shop["white"]])
    await db_session.commit()
    for url in ("/api/v1/products/", "/api/v1/stock/catalog"):
        rows = {p["name"]: p for p in (await committing_client.get(url)).json()}
        assert (rows["Lamp"]["sku"], rows["Lamp"]["combination_skus"]) == ("LMP", ["LMP-A", "LMP-B"]), url
        assert (rows["Plain"]["sku"], rows["Plain"]["combination_skus"]) == (None, []), url
    detail = (await committing_client.get(f"/api/v1/products/{shop['lamp'].id}")).json()
    assert detail["combination_skus"] == ["LMP-A", "LMP-B"]


@pytest.mark.asyncio
async def test_issue_note_records_the_resolved_sku(db_session, shop):
    issue = await stock_issues.create(
        db_session,
        customer_id=shop["acme"].id,
        project_id=None,
        recipient=Recipient(),
        waybill=None,
        note=None,
        actor=None,
    )
    black = await db_session.get(StockItem, shop["black_item"])
    await finished_stock.issue(db_session, black, 1, customer_id=shop["acme"].id, stock_issue_id=issue.id)
    await part_stock.move(
        db_session, part_id=shop["shade"].id, delta=-1, reason="issued", note="x", stock_issue_id=issue.id
    )
    await stock_issues.seal(db_session, issue, actor=None)
    await db_session.commit()
    await product_skus.update(db_session, shop["lamp"].id, await _sku_id(db_session, "LMP-B"), sku="LMP-BLACK")
    await db_session.commit()
    rows = (
        await db_session.execute(
            select(StockIssueLine.sku, StockIssueLine.part_name).where(StockIssueLine.issue_id == issue.id)
        )
    ).all()
    assert sorted(rows, key=lambda r: r[1] or "") == [("LMP-B", None), ("LMP", "shade")]


@pytest.mark.asyncio
async def test_write_off_act_records_the_resolved_sku(db_session, shop):
    act = await stock_write_offs.create(db_session, note="cracked", actor=shop["clerk"])
    black = await db_session.get(StockItem, shop["black_item"])
    await finished_stock.write_off(db_session, black, 1, note="cracked", actor=shop["clerk"], write_off_id=act.id)
    await part_stock.move(
        db_session, part_id=shop["shade"].id, delta=-1, reason="written_off", note="cracked", write_off_id=act.id
    )
    lines = await stock_write_offs.seal(db_session, act, actor=shop["clerk"])
    assert sorted(((line.sku, line.part_name) for line in lines), key=lambda r: r[1] or "") == [
        ("LMP-B", None),
        ("LMP", "shade"),
    ]


async def _sku_id(db, text: str) -> int:
    from backend.app.models.product import ProductSku

    return await db.scalar(select(ProductSku.id).where(ProductSku.sku == text))
