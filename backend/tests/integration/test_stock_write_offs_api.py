"""Write-off acts and the multi-line manual issue over the API (spec
workshop-write-offs-and-manual-issue, items 15–21)."""

import pytest
from httpx import AsyncClient

from backend.app.models.customer import Customer
from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.services import finished_stock, part_stock, stock_write_offs
from backend.tests.auth_helpers import mint_test_access
from backend.tests.fixtures.product_skus import give_sku

pytestmark = pytest.mark.integration

_PW = "Str0ng-Passw0rd!"


@pytest.fixture
async def shelf(db_session):
    """Lamp (SKU LMP-1) with 5 on the shelf and its part «shade» ×3; customer Acme."""
    lamp = Product(name="Lamp")
    db_session.add(lamp)
    await db_session.flush()
    await give_sku(db_session, lamp, "LMP-1")
    shade = ProductPart(product_id=lamp.id, kind="printed", name="shade", name_key="shade", qty_per_unit=1)
    acme = Customer(name="Acme")
    db_session.add_all([shade, acme])
    await db_session.flush()
    item = await finished_stock.item_for(db_session, lamp.id, {}, create=True)
    await db_session.flush()
    await finished_stock.receive(db_session, item, 5)
    await part_stock.move(db_session, part_id=shade.id, delta=3, reason="manual", note="seed")
    await db_session.commit()
    return {"lamp": lamp, "shade": shade, "item": item, "acme": acme}


async def _person(client: AsyncClient, name: str, permissions: list[str]) -> dict:
    admin = {"Authorization": f"Bearer {await mint_test_access(username='test_admin')}"}
    group = await client.post(
        "/api/v1/groups/", headers=admin, json={"name": f"{name}_group", "permissions": permissions}
    )
    assert group.status_code == 201, group.text
    user = await client.post(
        "/api/v1/users/",
        headers=admin,
        json={"username": name, "password": _PW, "role": "user", "group_ids": [group.json()["id"]]},
    )
    assert user.status_code == 201, user.text
    login = await client.post("/api/v1/auth/login", json={"username": name, "password": _PW})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _write_off(shelf, *, item_expected=5, part_expected=3):
    return {
        "note": "flooded",
        "lines": [
            {"item_id": shelf["item"].id, "qty": min(5, item_expected), "expected": item_expected},
            {"part_id": shelf["shade"].id, "qty": min(3, part_expected), "expected": part_expected},
        ],
    }


@pytest.mark.asyncio
async def test_write_off_needs_stock_adjust(async_client: AsyncClient, shelf):
    mover = await _person(async_client, "mover", ["stock:read", "stock:move"])
    r = await async_client.post("/api/v1/stock/write-offs", headers=mover, json=_write_off(shelf))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_issue_needs_stock_move(async_client: AsyncClient, shelf):
    adjuster = await _person(async_client, "adjuster", ["stock:read", "stock:adjust"])
    body = {"customer_id": shelf["acme"].id, "lines": [{"item_id": shelf["item"].id, "qty": 1, "expected": 5}]}
    r = await async_client.post("/api/v1/stock-issues/", headers=adjuster, json=body)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_write_off_round_trip(committing_client, shelf):
    r = await committing_client.post("/api/v1/stock/write-offs", json=_write_off(shelf))
    assert r.status_code == 201, r.text
    created = r.json()
    assert (created["code"], created["units"]) == (f"WO-{created['id']:04d}", 8)
    page = (await committing_client.get("/api/v1/stock/write-offs")).json()
    [row] = page["items"]
    assert (row["code"], row["note"], row["units"], row["lines_count"]) == (created["code"], "flooded", 8, 2)
    assert [(s["product_name"], s["part_name"], s["quantity"]) for s in row["summary"]] == [
        ("Lamp", None, 5),
        ("Lamp", "shade", 3),
    ]
    assert row["created_by_name"] == "test_admin"
    assert page["meta"]["total"] == 1
    found = (await committing_client.get("/api/v1/stock/write-offs", params={"q": "shade"})).json()
    assert len(found["items"]) == 1
    assert (await committing_client.get("/api/v1/stock/write-offs", params={"q": "nothing"})).json()["items"] == []
    doc = (await committing_client.get(f"/api/v1/stock/write-offs/{created['id']}")).json()
    assert [(line["position"], line["sku"], line["part_name"], line["quantity"]) for line in doc["lines"]] == [
        (1, "LMP-1", None, 5),
        (2, "LMP-1", "shade", 3),
    ]
    assert "supplier" in doc
    assert (await committing_client.get("/api/v1/stock/write-offs/99999")).status_code == 404


@pytest.mark.asyncio
async def test_stock_changed_is_structured(committing_client, shelf):
    r = await committing_client.post("/api/v1/stock/write-offs", json=_write_off(shelf, item_expected=4))
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["error"] == "stock_changed"
    assert detail["rows"] == [
        {"kind": "item", "id": shelf["item"].id, "from_reserve": False, "expected": 4, "current": 5}
    ]
    assert (await committing_client.get("/api/v1/stock/write-offs")).json()["items"] == []


@pytest.mark.asyncio
async def test_a_write_off_without_a_note_is_422(committing_client, shelf):
    body = _write_off(shelf)
    body["note"] = "  "
    r = await committing_client.post("/api/v1/stock/write-offs", json=body)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_manual_issue_of_a_position_and_parts(committing_client, shelf):
    body = {
        "customer_id": shelf["acme"].id,
        "waybill": "20450000000001",
        "lines": [
            {"item_id": shelf["item"].id, "qty": 2, "expected": 5},
            {"part_id": shelf["shade"].id, "qty": 3, "expected": 3},
        ],
    }
    r = await committing_client.post("/api/v1/stock-issues/", json=body)
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["issue_code"], out["units"]) == (f"DN-{out['issue_id']:04d}", 5)
    note = (await committing_client.get(f"/api/v1/stock-issues/{out['issue_id']}")).json()
    assert [(line["part_name"], line["quantity"]) for line in note["lines"]] == [(None, 2), ("shade", 3)]
    missing = {"lines": body["lines"]}
    assert (await committing_client.post("/api/v1/stock-issues/", json=missing)).status_code == 422


@pytest.mark.asyncio
async def test_order_act_readable_with_orders_read(async_client: AsyncClient, db_session, shelf):
    order = Project(name="Spring", customer_id=shelf["acme"].id)
    db_session.add(order)
    await db_session.flush()
    act = await stock_write_offs.create(db_session, note="broken", actor=None, project=order)
    await part_stock.write_off(db_session, shelf["shade"].id, 1, note="broken", created_by=None, write_off_id=act.id)
    await stock_write_offs.seal(db_session, act, actor=None)
    await db_session.commit()
    reader = await _person(async_client, "order_reader", ["orders:read"])
    listed = await async_client.get("/api/v1/stock/write-offs", params={"project_id": order.id}, headers=reader)
    assert listed.status_code == 200, listed.text
    assert [row["order_code"] for row in listed.json()["items"]] == [f"OR-{order.id:04d}"]
    assert (await async_client.get("/api/v1/stock/write-offs", headers=reader)).status_code == 403
    assert (await async_client.get(f"/api/v1/stock/write-offs/{act.id}", headers=reader)).status_code == 200


@pytest.mark.asyncio
async def test_moves_issue_still_answers_stock_move_out(committing_client, shelf):
    r = await committing_client.post(
        "/api/v1/stock/moves",
        json={"kind": "issue", "item_id": shelf["item"].id, "qty": 2, "customer_id": shelf["acme"].id},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["on_hand"], out["issue_code"]) == (3, f"DN-{out['issue_id']:04d}")
    note = (await committing_client.get(f"/api/v1/stock-issues/{out['issue_id']}")).json()
    assert [line["quantity"] for line in note["lines"]] == [2]
    too_many = await committing_client.post(
        "/api/v1/stock/moves",
        json={"kind": "issue", "item_id": shelf["item"].id, "qty": 9, "customer_id": shelf["acme"].id},
    )
    assert too_many.status_code == 409


@pytest.mark.asyncio
async def test_journal_row_names_the_act(committing_client, shelf):
    created = (await committing_client.post("/api/v1/stock/write-offs", json=_write_off(shelf))).json()
    rows = (await committing_client.get("/api/v1/stock/journal")).json()["items"]
    written = [row for row in rows if row["kind"] == "written_off"]
    assert len(written) == 2
    assert {row["write_off"]["code"] for row in written} == {created["code"]}
