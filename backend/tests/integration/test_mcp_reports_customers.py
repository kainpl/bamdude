"""Customers for reports: the customers page's figures, a private person's data behind the opt-in."""

import pytest

from backend.app.models.archive import PrintArchive
from backend.app.models.customer import Customer, CustomerContact
from backend.app.models.project import Project
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.mcp_reads.customers import (
    CustomerIdInput,
    CustomersInput,
    get_customer,
    list_customers,
)
from backend.tests.integration.test_mcp_reports_prints import grant

pytestmark = pytest.mark.integration

RIGHTS = frozenset({"customers:read", "orders:read", "archives:read_all"})


async def people(db):
    acme = Customer(name="Acme Works", kind="company", notes="pays late")
    jane = Customer(name="Jane Roe", kind="private", notes="allergic to PETG fumes")
    # A regular customer may be a person as well: only a company's name is not personal.
    regular = Customer(name="Petro Regular", kind="regular")
    db.add_all([acme, jane, regular])
    await db.flush()
    db.add(CustomerContact(customer_id=jane.id, name="Jane", phone="+380000000002", email="jane@example.test"))
    db.add_all(
        [
            Project(name="Brackets", customer_id=acme.id, price=40.0, status="completed"),
            Project(name="Hooks", customer_id=acme.id, price=10.0, status="cancelled"),
            Project(name="Gift", customer_id=jane.id, price=12.5, status="active"),
        ]
    )
    await db.flush()
    gift = (await db.execute(Project.__table__.select().where(Project.name == "Gift"))).first()
    db.add(PrintArchive(project_id=gift.id, filename="g.3mf", file_path="", file_size=0, status="completed", cost=2.0))
    await db.commit()
    return acme, jane


async def test_list_customers_figures_equal_customers_list(committing_client, db_session):
    acme, jane = await people(db_session)
    rows = {
        row["id"]: row
        for row in (await list_customers(db_session, grant(), CustomersInput(), "test")).data["customers"]
    }
    screen = {row["id"]: row for row in (await committing_client.get("/api/v1/customers/")).json()}
    for customer_id in (acme.id, jane.id):
        assert rows[customer_id]["figures"] == screen[customer_id]["figures"]
    assert rows[acme.id]["code"] == f"CU-{acme.id:04d}"
    assert rows[acme.id]["figures"]["total_price"] == 40.0
    # The orders' counts and money are the orders' to show.
    no_orders = grant(is_admin=False, permissions=frozenset({"customers:read"}), personal_allowed=True)
    hidden = await list_customers(db_session, no_orders, CustomersInput(), "test")
    assert all(row["figures"] is None for row in hidden.data["customers"])
    assert "order_figures_hidden" in hidden.warnings


async def test_person_name_and_contacts_hidden_without_personal(db_session):
    acme, jane = await people(db_session)
    plain = grant(is_admin=False, permissions=RIGHTS)
    listed = {
        row["id"]: row for row in (await list_customers(db_session, plain, CustomersInput(), "test")).data["customers"]
    }
    assert listed[acme.id]["name"] == "Acme Works"
    assert listed[jane.id]["name"] is None
    assert [row["name"] for row in listed.values() if row["kind"] == "regular"] == [None]
    seen = await get_customer(db_session, plain, CustomerIdInput(customer_id=jane.id), "test")
    data = seen.data["customer"]
    assert (data["name"], data["contacts"], data["notes"]) == (None, [], None)
    assert "personal_data_hidden" in seen.warnings
    opted = grant(is_admin=False, permissions=RIGHTS, personal_allowed=True)
    data = (await get_customer(db_session, opted, CustomerIdInput(customer_id=jane.id), "test")).data["customer"]
    assert data["name"] == "Jane Roe"
    assert data["notes"] == "allergic to PETG fumes"
    [contact] = data["contacts"]
    assert (contact["phone"], contact["email"], contact["code"]) == (
        "+380000000002",
        "jane@example.test",
        f"CT-{contact['id']:04d}",
    )
    with pytest.raises(DiagnosticError, match="not_found"):
        await get_customer(db_session, opted, CustomerIdInput(customer_id=jane.id + 99), "test")


async def test_search_does_not_match_hidden_person_names(db_session):
    acme, jane = await people(db_session)
    plain = grant(is_admin=False, permissions=RIGHTS)

    async def found(access, query, **args):
        rows = (await list_customers(db_session, access, CustomersInput(query=query, **args), "test")).data
        return [row["id"] for row in rows["customers"]]

    assert await found(plain, "roe") == []
    assert await found(plain, "acme") == [acme.id]
    assert await found(plain, f"CU-{jane.id:04d}") == [jane.id]
    assert await found(grant(is_admin=False, permissions=RIGHTS, personal_allowed=True), "roe") == [jane.id]
    assert await found(plain, "", kind="private") == [jane.id]
    assert await found(plain, "petro") == []


async def test_get_customer_figures_equal_customer_page(committing_client, db_session):
    acme, jane = await people(db_session)
    for customer in (acme, jane):
        data = (await get_customer(db_session, grant(), CustomerIdInput(customer_id=customer.id), "test")).data[
            "customer"
        ]
        screen = (await committing_client.get(f"/api/v1/customers/{customer.id}")).json()
        assert data["figures"] == screen["figures"]
    data = (await get_customer(db_session, grant(), CustomerIdInput(customer_id=acme.id), "test")).data["customer"]
    assert {(o["name"], o["status"], o["price"]) for o in data["orders"]} == {
        ("Brackets", "completed", 40.0),
        ("Hooks", "cancelled", 10.0),
    }
    assert all(o["code"] == f"OR-{o['id']:04d}" for o in data["orders"])
    # A customer's notes may name people whatever its kind: they follow the opt-in.
    assert data["notes"] is None
    opted = grant(personal_allowed=True)
    data = (await get_customer(db_session, opted, CustomerIdInput(customer_id=acme.id), "test")).data["customer"]
    assert data["notes"] == "pays late"
