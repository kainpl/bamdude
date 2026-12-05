"""Stock for reports: the stock page's levels, the ledgers, dispatch notes and write-off acts."""

from datetime import datetime

import pytest

from backend.app.mcp_server.tools import reports
from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItem, StockItemMovement
from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.models.stock_issue import StockIssue, StockIssueLine
from backend.app.models.stock_write_off import StockWriteOff, StockWriteOffLine
from backend.app.services import part_stock
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.mcp_reads.stock import (
    DispatchNotesInput,
    MovementsInput,
    StockInput,
    WriteOffsInput,
    list_dispatch_notes,
    list_stock,
    list_stock_movements,
    list_write_offs,
)
from backend.tests.integration.test_mcp_reports_prints import grant

pytestmark = pytest.mark.integration


async def shelf(db):
    product = Product(name="Hook")
    db.add(product)
    await db.flush()
    part = ProductPart(product_id=product.id, kind="printed", name="Arm", name_key="arm", qty_per_unit=2)
    item = StockItem(product_id=product.id, on_hand=5, reserved=2, min_qty=4)
    full = StockItem(product_id=product.id, config_key="x", on_hand=9, reserved=0, min_qty=1)
    db.add_all([part, item, full])
    await db.flush()
    return product, part, item, full


async def test_stock_levels_equal_stock_page(committing_client, db_session):
    product, part, item, full = await shelf(db_session)
    await part_stock.move(db_session, part_id=part.id, delta=7, reason="manual", note="count")
    await db_session.commit()
    result = await list_stock(db_session, grant(), StockInput(), "test")
    finished = {row["id"]: row for row in result.data["stock"] if row["kind"] == "finished"}
    screen = {row["id"]: row for row in (await committing_client.get("/api/v1/stock/items?mode=all")).json()["items"]}
    for item_id, row in finished.items():
        for field in ("on_hand", "reserved", "available", "min_qty", "below_min", "sku"):
            assert row[field] == screen[item_id][field], (item_id, field)
    assert finished[item.id]["code"] == f"SK-{item.id:04d}"
    assert finished[item.id]["below_min"] is True
    [parts] = [row for row in result.data["stock"] if row["kind"] == "part"]
    assert (parts["part_id"], parts["name"], parts["on_shelf"]) == (part.id, "Arm", 7)
    assert parts["product"] == {"id": product.id, "name": "Hook"}
    low = await list_stock(db_session, grant(), StockInput(below_min=True), "test")
    assert [row["id"] for row in low.data["stock"]] == [item.id]
    only_parts = await list_stock(db_session, grant(), StockInput(kind="parts"), "test")
    assert [row["kind"] for row in only_parts.data["stock"]] == ["part"]
    paged = await list_stock(db_session, grant(), StockInput(limit=1), "test")
    second = await list_stock(db_session, grant(), StockInput(limit=1, cursor=paged.next_cursor), "test")
    third = await list_stock(db_session, grant(), StockInput(limit=1, cursor=second.next_cursor), "test")
    assert [r["kind"] for r in (*paged.data["stock"], *second.data["stock"], *third.data["stock"])] == [
        "finished",
        "finished",
        "part",
    ]
    assert third.next_cursor is None


async def test_movements_filtered_by_order(db_session):
    _product, part, item, _full = await shelf(db_session)
    order = Project(name="Shop order")
    other = Project(name="Other order")
    db_session.add_all([order, other])
    await db_session.flush()
    db_session.add_all(
        [
            StockItemMovement(item_id=item.id, kind="reserve", delta_reserved=2, project_id=order.id),
            StockItemMovement(item_id=item.id, kind="receipt", delta_on_hand=5),
            StockItemMovement(item_id=item.id, kind="reserve", delta_reserved=1, project_id=other.id),
        ]
    )
    await part_stock.move(db_session, part_id=part.id, delta=3, reason="manual")
    await db_session.commit()
    rows = (
        await list_stock_movements(db_session, grant(), MovementsInput(kind="finished", order_id=order.id), "test")
    ).data["movements"]
    assert [(r["kind"], r["delta_reserved"], r["order"]["id"]) for r in rows] == [("reserve", 2, order.id)]
    assert rows[0]["item"]["code"] == f"SK-{item.id:04d}"
    every = (await list_stock_movements(db_session, grant(), MovementsInput(kind="finished"), "test")).data["movements"]
    assert len(every) == 3
    parts = (await list_stock_movements(db_session, grant(), MovementsInput(kind="parts"), "test")).data["movements"]
    assert [(r["part_id"], r["delta"], r["reason"]) for r in parts] == [(part.id, 3, "manual")]
    # Which order a movement served is the orders' to show.
    stock_only = grant(is_admin=False, permissions=frozenset({"stock:read"}))
    hidden = await list_stock_movements(db_session, stock_only, MovementsInput(kind="finished"), "test")
    assert all(r["order"] is None for r in hidden.data["movements"])
    assert "order_refs_hidden" in hidden.warnings
    with pytest.raises(DiagnosticError, match="forbidden"):
        await list_stock_movements(db_session, stock_only, MovementsInput(kind="finished", order_id=order.id), "test")


async def make_note(db):
    customer = Customer(name="Acme", kind="company")
    db.add(customer)
    await db.flush()
    note = StockIssue(
        customer_id=customer.id,
        customer_name="Acme",
        recipient_name="John Doe",
        recipient_phone="+380000000001",
        delivery_method="Courier",
        delivery_details="Street 1",
        waybill="WB-77",
        note="fragile",
        units=3,
        created_at=datetime(2026, 11, 3),
    )
    db.add(note)
    await db.flush()
    db.add(StockIssueLine(issue_id=note.id, position=1, product_name="Hook", sku="HK", quantity=3))
    await db.commit()
    return customer, note


async def notes(db, access, **args):
    return await list_dispatch_notes(db, access, DispatchNotesInput(**args), "test")


async def test_dispatch_note_recipient_needs_personal_and_right(db_session):
    customer, note = await make_note(db_session)
    rights = frozenset({"stock:read", "customers:read"})
    plain = await notes(db_session, grant(is_admin=False, permissions=rights))
    [row] = plain.data["dispatch_notes"]
    assert row["code"] == f"DN-{note.id:04d}"
    assert row["customer"]["name"] == "Acme"
    assert row["lines"] == [{"product_name": "Hook", "part_name": None, "sku": "HK", "quantity": 3}]
    assert (row["recipient_name"], row["recipient_phone"], row["delivery_details"], row["waybill"]) == (None,) * 4
    assert row["delivery_method"] == "Courier"
    assert "personal_data_hidden" in plain.warnings
    shipper = grant(is_admin=False, permissions=frozenset({"stock:read", "stock:move"}), personal_allowed=True)
    [row] = (await notes(db_session, shipper)).data["dispatch_notes"]
    assert (row["recipient_name"], row["recipient_phone"], row["waybill"]) == ("John Doe", "+380000000001", "WB-77")
    stock_only = grant(is_admin=False, permissions=frozenset({"stock:read"}), personal_allowed=True)
    [row] = (await notes(db_session, stock_only)).data["dispatch_notes"]
    assert (row["recipient_name"], row["waybill"], row["delivery_method"], row["note"]) == (None,) * 4
    # Without the stock right a note opens only in its customer's or order's context.
    customers_only = grant(is_admin=False, permissions=frozenset({"customers:read"}))
    assert reports.available(customers_only, "bamdude_list_dispatch_notes") is True
    with pytest.raises(DiagnosticError, match="forbidden"):
        await notes(db_session, customers_only)
    [row] = (await notes(db_session, customers_only, customer_id=customer.id)).data["dispatch_notes"]
    assert row["id"] == note.id


async def test_write_offs_lines(db_session):
    order = Project(name="Spoiled")
    db_session.add(order)
    await db_session.flush()
    act = StockWriteOff(note="dropped on the floor", project_id=order.id, order_code=f"OR-{order.id:04d}", units=2)
    loose = StockWriteOff(note="warped", units=1)
    db_session.add_all([act, loose])
    await db_session.flush()
    db_session.add_all(
        [
            StockWriteOffLine(write_off_id=act.id, position=1, product_name="Hook", quantity=1),
            StockWriteOffLine(write_off_id=act.id, position=2, product_name="Hook", part_name="Arm", quantity=1),
            StockWriteOffLine(write_off_id=loose.id, position=1, product_name="Hook", quantity=1),
        ]
    )
    await db_session.commit()
    rows = (await list_write_offs(db_session, grant(), WriteOffsInput(order_id=order.id), "test")).data["write_offs"]
    [row] = rows
    assert row["code"] == f"WO-{act.id:04d}"
    assert row["reason"] == "dropped on the floor"
    assert row["order"] == {"id": order.id, "code": f"OR-{order.id:04d}", "name": None}
    assert [(line["part_name"], line["quantity"]) for line in row["lines"]] == [(None, 1), ("Arm", 1)]
    found = (await list_write_offs(db_session, grant(), WriteOffsInput(reason="warp"), "test")).data["write_offs"]
    assert [r["id"] for r in found] == [loose.id]
    orders_only = grant(is_admin=False, permissions=frozenset({"orders:read"}))
    with pytest.raises(DiagnosticError, match="forbidden"):
        await list_write_offs(db_session, orders_only, WriteOffsInput(), "test")
    assert (
        len(
            (await list_write_offs(db_session, orders_only, WriteOffsInput(order_id=order.id), "test")).data[
                "write_offs"
            ]
        )
        == 1
    )
