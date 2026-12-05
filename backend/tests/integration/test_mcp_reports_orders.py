"""Orders for reports: the order card's own figures, the journal's completion time, the aggregate."""

from datetime import datetime

import pytest

from backend.app.mcp_server.tools import reports
from backend.app.models.archive import PrintArchive
from backend.app.models.customer import Customer, CustomerContact
from backend.app.models.project import Project, ProjectEvent
from backend.app.services.mcp_reads import orders
from backend.app.services.mcp_reads.orders import (
    OrderIdInput,
    OrdersAggregateInput,
    OrdersInput,
    aggregate_orders,
    get_order,
    list_orders,
)
from backend.tests.integration.test_mcp_reports_prints import grant
from backend.tests.integration.test_workshop_stock_plan_regressions import archive, shop  # noqa: F401

pytestmark = pytest.mark.integration

CARD_FIELDS = (
    "ordered",
    "printed",
    "total_filament_cost",
    "total_energy_cost",
    "total_wear_cost",
    "total_cost",
    "margin",
    "energy_estimated",
    "energy_unavailable",
    "procurement_cost",
    "procurement_partial",
)


async def rows(db, access=None, **args):
    return await list_orders(db, access or grant(), OrdersInput(**args), "test")


async def groups(db, access=None, **args):
    args.setdefault("timezone", "UTC")
    return await aggregate_orders(db, access or grant(), OrdersAggregateInput(**args), "test")


async def make_order(db, name, *, customer=None, price=None, status="active", created_at=None, **fields):
    order = Project(
        name=name,
        customer_id=customer.id if customer else None,
        price=price,
        status=status,
        created_at=created_at or datetime(2026, 10, 5, 12),
        **fields,
    )
    db.add(order)
    await db.flush()
    return order


def completed(db, order, at):
    db.add(
        ProjectEvent(
            project_id=order.id,
            created_at=at,
            kind="status_changed",
            payload={"from": "active", "to": "completed"},
        )
    )


async def add_cost(db, order, *, cost=0.0, energy_cost=None, extra_data=None, status="completed"):
    row = PrintArchive(
        project_id=order.id,
        filename="p.gcode.3mf",
        file_path="",
        file_size=0,
        status=status,
        cost=cost,
        energy_cost=energy_cost,
        extra_data=extra_data,
    )
    db.add(row)
    await db.flush()
    return row


async def test_list_orders_figures_equal_order_card(committing_client, db_session, shop):
    printed, _ = await archive(db_session, shop, status="completed", quantities=(6, 2))
    printed.cost, printed.energy_cost, printed.wear_cost = 1.25, 0.4, 0.1
    card = await db_session.get(Project, shop["order"])
    card.price = 30.0
    other = await make_order(db_session, "Second", price=None)
    await add_cost(db_session, other, cost=2.0, energy_cost=0.3)
    await db_session.commit()
    listed = {row["id"]: row for row in (await rows(db_session)).data["orders"]}
    assert set(listed) == {card.id, other.id}
    for order_id in (card.id, other.id):
        screen = (await committing_client.get(f"/api/v1/projects/{order_id}")).json()["figures"]
        for field in CARD_FIELDS:
            assert listed[order_id]["figures"][field] == screen[field], (order_id, field)
    assert listed[card.id]["figures"]["printed"] == 2
    assert listed[card.id]["code"] == f"OR-{card.id:04d}"
    assert listed[other.id]["figures"]["margin"] is None


async def test_margin_present_when_price_set_even_with_unknown_energy(db_session):
    order = await make_order(db_session, "Priced", price=10.0)
    await add_cost(db_session, order, cost=1.0, extra_data={"energy_provenance": {"kind": "unavailable"}})
    await db_session.commit()
    [row] = (await rows(db_session)).data["orders"]
    assert row["figures"]["margin"] == 9.0
    assert row["figures"]["energy_unavailable"] == 1


async def test_completed_basis_from_journal_and_unknown_group(db_session):
    known = await make_order(db_session, "Known", status="completed", created_at=datetime(2026, 9, 1))
    completed(db_session, known, datetime(2026, 10, 20, 9))
    unknown = await make_order(db_session, "Unknown", status="completed", created_at=datetime(2026, 9, 2))
    reopened = await make_order(db_session, "Reopened", status="active", created_at=datetime(2026, 9, 3))
    completed(db_session, reopened, datetime(2026, 10, 21))
    await db_session.commit()
    listed = {row["id"]: row for row in (await rows(db_session, basis="completed")).data["orders"]}
    assert set(listed) == {known.id, unknown.id}
    assert listed[known.id]["completed_at"].startswith("2026-10-20T09:00")
    assert listed[unknown.id]["completed_at"] is None
    result = await groups(db_session, group_by=["month"], basis="completed")
    assert {g["key"]["month"]: g["metrics"]["orders"] for g in result.data["groups"]} == {
        "2026-10": 1,
        "completed_at_unknown": 1,
    }
    # A bounded period cannot place an order whose completion time is unknown.
    bounded = await groups(
        db_session,
        group_by=["month"],
        basis="completed",
        **{"from": "2026-10-01T00:00:00Z", "to": "2026-11-01T00:00:00Z"},
    )
    assert [g["key"]["month"] for g in bounded.data["groups"]] == ["2026-10"]
    assert "completed_at_unknown" in bounded.coverage.missing
    in_period = await rows(db_session, basis="completed", **{"from": "2026-10-01T00:00:00Z"})
    assert [row["id"] for row in in_period.data["orders"]] == [known.id]


async def test_aggregate_orders_by_customer_month(db_session):
    acme = Customer(name="Acme", kind="company")
    db_session.add(acme)
    await db_session.flush()
    first = await make_order(db_session, "A1", customer=acme, price=20.0, created_at=datetime(2026, 9, 10))
    await add_cost(db_session, first, cost=5.0)
    second = await make_order(db_session, "A2", customer=acme, price=None, created_at=datetime(2026, 9, 20))
    await add_cost(db_session, second, cost=1.0)
    loose = await make_order(db_session, "Loose", price=8.0, created_at=datetime(2026, 10, 2))
    await add_cost(db_session, loose, cost=3.0)
    await db_session.commit()
    result = await groups(db_session, group_by=["customer", "month"])
    got = {(g["key"]["customer"], g["key"]["month"]): g for g in result.data["groups"]}
    acme_sep = got[(acme.id, "2026-09")]
    assert acme_sep["labels"]["customer"] == "Acme"
    assert acme_sep["metrics"]["orders"] == 2
    assert acme_sep["metrics"]["price"] == 20.0
    assert acme_sep["metrics"]["total_cost"] == 6.0
    assert acme_sep["metrics"]["margin"] == 15.0
    assert acme_sep["metrics"]["orders_with_price"] == 1
    assert got[(None, "2026-10")]["metrics"]["margin"] == 5.0
    assert result.data["totals"]["orders"] == 3
    assert result.data["totals"]["margin"] == 20.0
    by_status = await groups(db_session, group_by=["status"], status=["active"])
    assert [g["key"]["status"] for g in by_status.data["groups"]] == ["active"]


async def test_aggregate_a_cancelled_order_is_not_revenue(committing_client, db_session):
    """The farm's rule (``order_metrics``): a cancelled order is not revenue — its price and margin
    stay out, as the customers page's total price does; what was spent on it stays a cost."""
    acme = Customer(name="Acme", kind="company")
    db_session.add(acme)
    await db_session.flush()
    done = await make_order(db_session, "Done", customer=acme, price=40.0, status="completed")
    await add_cost(db_session, done, cost=5.0)
    dropped = await make_order(db_session, "Dropped", customer=acme, price=10.0, status="cancelled")
    await add_cost(db_session, dropped, cost=2.0)
    await db_session.commit()
    [group] = (await groups(db_session, group_by=["customer"])).data["groups"]
    screen = {row["id"]: row for row in (await committing_client.get("/api/v1/customers/")).json()}
    assert group["metrics"]["price"] == screen[acme.id]["figures"]["total_price"] == 40.0
    assert group["metrics"]["orders_with_price"] == 1
    assert group["metrics"]["margin"] == 35.0
    assert group["metrics"]["total_cost"] == 7.0
    assert group["metrics"]["orders"] == 2


async def test_order_contact_hidden_without_personal(db_session):
    shopper = Customer(name="Jane Roe", kind="private")
    db_session.add(shopper)
    await db_session.flush()
    contact = CustomerContact(customer_id=shopper.id, name="Jane", phone="+380000000000", email="j@example.test")
    db_session.add(contact)
    await db_session.flush()
    order = await make_order(db_session, "Gift", customer=shopper, contact_id=contact.id, notes="wrap it")
    db_session.add(
        ProjectEvent(
            project_id=order.id,
            created_at=datetime(2026, 10, 6),
            kind="goods_issued",
            payload={"issue_id": 1, "units": 1, "waybill": "WB-1"},
        )
    )
    await db_session.commit()
    rights = frozenset({"orders:read", "archives:read_all", "customers:read"})
    plain = grant(is_admin=False, permissions=rights)
    seen = await get_order(db_session, plain, OrderIdInput(order_id=order.id), "test")
    data = seen.data["order"]
    assert data["contact"] is None
    assert data["customer"]["name"] is None
    assert data["notes"] == "wrap it"
    [issued] = [event for event in data["events"] if event["kind"] == "goods_issued"]
    assert issued["payload"]["waybill"] is None
    assert "personal_data_hidden" in seen.warnings
    opted = grant(is_admin=False, permissions=rights, personal_allowed=True)
    data = (await get_order(db_session, opted, OrderIdInput(order_id=order.id), "test")).data["order"]
    assert data["contact"]["phone"] == "+380000000000"
    assert data["customer"]["name"] == "Jane Roe"
    [issued] = [event for event in data["events"] if event["kind"] == "goods_issued"]
    assert issued["payload"]["waybill"] == "WB-1"


async def test_scoped_key_cannot_read_orders():
    scoped = grant(printer_ids=frozenset({1}))
    for name in ("bamdude_list_orders", "bamdude_get_order", "bamdude_aggregate_orders"):
        assert reports.available(scoped, name) is False
        assert reports.available(grant(), name) is True


async def test_aggregate_orders_pages_of_500(db_session, monkeypatch):
    monkeypatch.setattr(orders, "ORDERS_PER_PAGE", 2)
    for index in range(3):
        order = await make_order(db_session, f"O{index}", price=10.0, created_at=datetime(2026, 9, 1 + index))
        await add_cost(db_session, order, cost=1.0)
    await db_session.commit()
    first = await groups(db_session, group_by=["month"])
    assert first.data["totals"]["orders"] == 2
    assert first.coverage.truncated is True
    assert first.next_cursor
    second = await groups(db_session, group_by=["month"], cursor=first.next_cursor)
    assert second.data["totals"]["orders"] == 1
    assert second.next_cursor is None
    assert first.data["totals"]["margin"] + second.data["totals"]["margin"] == 27.0
