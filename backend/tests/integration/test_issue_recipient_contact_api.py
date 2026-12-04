"""An issue keeps its recipient as the customer's contact (spec issue-recipient-as-contact)."""

import pytest
from sqlalchemy import func, select

from backend.app.models.customer import CustomerContact
from backend.app.models.project import Project
from backend.app.models.stock_issue import StockIssue
from backend.tests.integration.test_order_fulfilment_api import order  # noqa: F401 - fixture
from backend.tests.integration.test_stock_write_offs_api import _person, shelf  # noqa: F401 - fixture

pytestmark = pytest.mark.integration


async def _contacts(db, customer_id):
    rows = await db.execute(
        select(CustomerContact)
        .where(CustomerContact.customer_id == customer_id)
        .order_by(CustomerContact.position, CustomerContact.id)
    )
    return list(rows.scalars())


def _manual(acme_id, item_id, recipient):
    return {
        "customer_id": acme_id,
        "recipient": recipient,
        "lines": [{"item_id": item_id, "qty": 1, "expected": 5}],
    }


@pytest.mark.asyncio
async def test_order_issue_saves_a_new_contact(committing_client, db_session, order):  # noqa: F811
    acme_id = order["acme"].id
    body = {
        "lines": [{"line_id": order["line_id"], "issue": 1}],
        "recipient": {
            "name": "Petro",
            "phone": "+380 67 000",
            "delivery_method": "Nova Poshta",
            "delivery_details": "B7",
            "save_as_contact": True,
        },
    }
    r = await committing_client.post(f"/api/v1/projects/{order['id']}/fulfilment", json=body)
    assert r.status_code == 200, r.text
    db_session.expire_all()
    contacts = await _contacts(db_session, acme_id)
    assert [c.name for c in contacts] == ["Ivan", "Petro"]
    assert (contacts[1].phone, contacts[1].delivery_details, contacts[1].delivery_method_id) == (
        "+380 67 000",
        "B7",
        contacts[0].delivery_method_id,
    )


@pytest.mark.asyncio
async def test_order_issue_without_the_flag_keeps_the_contacts(committing_client, db_session, order):  # noqa: F811
    acme_id = order["acme"].id
    body = {"lines": [{"line_id": order["line_id"], "issue": 1}], "recipient": {"name": "Petro", "phone": "1"}}
    assert (await committing_client.post(f"/api/v1/projects/{order['id']}/fulfilment", json=body)).status_code == 200
    db_session.expire_all()
    assert [c.name for c in await _contacts(db_session, acme_id)] == ["Ivan"]


@pytest.mark.asyncio
async def test_order_batch_that_issues_nothing_saves_no_contact(committing_client, db_session, order):  # noqa: F811
    acme_id = order["acme"].id
    body = {
        "lines": [{"line_id": order["line_id"], "assemble": 1}],
        "recipient": {"name": "Petro", "phone": "1", "save_as_contact": True},
    }
    assert (await committing_client.post(f"/api/v1/projects/{order['id']}/fulfilment", json=body)).status_code == 200
    db_session.expire_all()
    assert [c.name for c in await _contacts(db_session, acme_id)] == ["Ivan"]


@pytest.mark.asyncio
async def test_manual_issue_updates_delivery_of_the_same_person(committing_client, db_session, shelf):  # noqa: F811
    acme_id, item_id = shelf["acme"].id, shelf["item"].id
    db_session.add(CustomerContact(customer_id=shelf["acme"].id, name="Ivan", phone="050 111", delivery_details="a"))
    await db_session.commit()
    recipient = {"name": "ivan", "phone": "050111", "delivery_details": "b", "save_as_contact": True}
    r = await committing_client.post("/api/v1/stock-issues/", json=_manual(acme_id, item_id, recipient))
    assert r.status_code == 201, r.text
    db_session.expire_all()
    (contact,) = await _contacts(db_session, acme_id)
    assert (contact.name, contact.phone, contact.delivery_details) == ("Ivan", "050 111", "b")


@pytest.mark.asyncio
async def test_flag_without_customers_update_is_403_and_writes_nothing(async_client, db_session, shelf):  # noqa: F811
    acme_id, item_id = shelf["acme"].id, shelf["item"].id
    shipper = await _person(async_client, "shipper", ["stock:read", "stock:move", "customers:read"])
    recipient = {"name": "Petro", "phone": "1", "save_as_contact": True}
    r = await async_client.post("/api/v1/stock-issues/", headers=shipper, json=_manual(acme_id, item_id, recipient))
    assert r.status_code == 403, r.text
    db_session.expire_all()
    assert await db_session.scalar(select(func.count(StockIssue.id))) == 0
    assert await _contacts(db_session, acme_id) == []
    # The same person without the flag issues as before.
    recipient.pop("save_as_contact")
    r = await async_client.post("/api/v1/stock-issues/", headers=shipper, json=_manual(acme_id, item_id, recipient))
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_recipients_search_answers_choices(committing_client, order):  # noqa: F811
    acme = order["acme"].id
    r = await committing_client.get(f"/api/v1/customers/{acme}/recipients", params={"q": "501112"})
    assert r.status_code == 200, r.text
    [choice] = r.json()
    assert choice["code"] == f"CT-{choice['id']:04d}"
    assert {k: choice[k] for k in ("name", "phone", "delivery_method", "delivery_details")} == {
        "name": "Ivan",
        "phone": "+380501112233",
        "delivery_method": "Nova Poshta",
        "delivery_details": "Branch 5",
    }
    assert (await committing_client.get(f"/api/v1/customers/{acme}/recipients", params={"q": "zzz"})).json() == []
    assert (await committing_client.get("/api/v1/customers/999999/recipients")).status_code == 404


@pytest.mark.asyncio
async def test_contact_plan_answers_the_action(committing_client, order):  # noqa: F811
    url = f"/api/v1/customers/{order['acme'].id}/contact-plan"
    same = {"name": "IVAN", "phone": "380501112233", "delivery_method": "Nova Poshta", "delivery_details": "Branch 5"}
    assert (await committing_client.get(url, params=same)).json() == {
        "action": "none",
        "contact_id": (await committing_client.get(url, params=same)).json()["contact_id"],
        "contact_name": "Ivan",
        "has_contacts": True,
    }
    moved = (await committing_client.get(url, params={**same, "delivery_details": "Branch 9"})).json()
    assert (moved["action"], moved["contact_name"]) == ("update_delivery", "Ivan")
    new = (await committing_client.get(url, params={"name": "Petro"})).json()
    assert (new["action"], new["contact_id"]) == ("create", None)


@pytest.mark.asyncio
async def test_search_needs_customers_read_and_plan_customers_update(async_client, order):  # noqa: F811
    """A shipper sees the default recipient only, as before: the whole contact book is for whoever keeps
    the contacts, and the box's plan for whoever may write them (spec issue-recipient-as-contact)."""
    acme = order["acme"].id
    shipper = await _person(async_client, "only_ships", ["stock:read", "stock:move"])
    reader = await _person(async_client, "reads_customers", ["customers:read"])
    keeper = await _person(async_client, "keeps_customers", ["customers:read", "customers:update"])
    search, plan = f"/api/v1/customers/{acme}/recipients", f"/api/v1/customers/{acme}/contact-plan"
    assert (await async_client.get(search, headers=shipper)).status_code == 403
    assert (await async_client.get(plan, headers=shipper)).status_code == 403
    assert (await async_client.get(search, headers=reader)).status_code == 200
    assert (await async_client.get(plan, headers=reader)).status_code == 403
    assert (await async_client.get(plan, headers=keeper)).status_code == 200


@pytest.mark.asyncio
async def test_fulfilment_state_names_the_customer(committing_client, order):  # noqa: F811
    body = (await committing_client.get(f"/api/v1/projects/{order['id']}/fulfilment")).json()
    assert body["customer_id"] == order["acme"].id


@pytest.mark.asyncio
async def test_the_dialog_starts_from_the_orders_own_contact_among_namesakes(
    committing_client,
    db_session,
    order,  # noqa: F811
):
    """Two contacts of one person: the order's own one is the one the dialog's box speaks for, so an
    untouched issue does not copy its delivery onto the other (final review, finding 1)."""
    acme_id = order["acme"].id
    first = (await _contacts(db_session, acme_id))[0]
    second = CustomerContact(
        customer_id=acme_id,
        position=1,
        name="Ivan",
        phone="+380501112233",
        delivery_method_id=first.delivery_method_id,
        delivery_details="Branch 9",
    )
    db_session.add(second)
    await db_session.flush()
    second_id = second.id
    (await db_session.get(Project, order["id"])).contact_id = second_id
    await db_session.commit()
    state = (await committing_client.get(f"/api/v1/projects/{order['id']}/fulfilment")).json()
    recipient = state["recipient"]
    assert (recipient["delivery_details"], recipient["contact_id"]) == ("Branch 9", second_id)
    params = {k: v for k, v in recipient.items() if v is not None}
    plan = (await committing_client.get(f"/api/v1/customers/{acme_id}/contact-plan", params=params)).json()
    assert (plan["action"], plan["contact_id"]) == ("none", second_id)


@pytest.mark.asyncio
async def test_a_single_row_issue_with_the_flag_asks_customers_update(async_client, db_session, shelf):  # noqa: F811
    acme_id, item_id = shelf["acme"].id, shelf["item"].id
    shipper = await _person(async_client, "row_shipper", ["stock:read", "stock:move"])
    body = {
        "kind": "issue",
        "item_id": item_id,
        "qty": 1,
        "customer_id": acme_id,
        "recipient": {"name": "Petro", "save_as_contact": True},
    }
    r = await async_client.post("/api/v1/stock/moves", headers=shipper, json=body)
    assert r.status_code == 403, r.text
    db_session.expire_all()
    assert await _contacts(db_session, acme_id) == []


def test_every_door_that_takes_a_recipient_asks_customers_update():
    """A route that builds an issue's ``Recipient`` from its request can keep it as a contact, so it
    asks ``customers:update`` when the flag is set (spec issue-recipient-as-contact)."""
    import ast
    from pathlib import Path

    routes = Path(__file__).resolve().parents[2] / "app" / "api" / "routes"
    doors = []
    for path in sorted(routes.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and "Recipient(**" in ast.unparse(node):
                doors.append((path.name, node.name, "CUSTOMERS_UPDATE" in ast.unparse(node)))
    assert len(doors) == 3, doors
    assert all(asks for _file, _name, asks in doors), doors
