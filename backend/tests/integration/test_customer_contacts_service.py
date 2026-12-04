"""The issue recipient as a customer contact — one rule (spec issue-recipient-as-contact)."""

import pytest
from sqlalchemy import select

from backend.app.models.customer import Customer, CustomerContact, DeliveryMethod
from backend.app.services import customer_contacts

pytestmark = pytest.mark.integration


async def _customer(db, *contacts: dict) -> Customer:
    customer = Customer(name="Druk Army")
    db.add(customer)
    await db.flush()
    for position, fields in enumerate(contacts):
        db.add(CustomerContact(customer_id=customer.id, position=position, **fields))
    await db.flush()
    return customer


async def _method(db, name: str) -> DeliveryMethod:
    method = DeliveryMethod(name=name, name_key=name.strip().casefold())
    db.add(method)
    await db.flush()
    return method


async def _contacts(db, customer_id: int) -> list[CustomerContact]:
    return list(
        (
            await db.execute(
                select(CustomerContact)
                .where(CustomerContact.customer_id == customer_id)
                .order_by(CustomerContact.position, CustomerContact.id)
            )
        ).scalars()
    )


def recipient(name=None, phone=None, method=None, details=None, picked=None) -> dict:
    return {
        "name": name,
        "phone": phone,
        "delivery_method": method,
        "delivery_details": details,
        "picked_id": picked,
    }


def test_person_key_folds_the_name_and_keeps_the_phone_digits():
    assert customer_contacts.person_key("  ІВАН Петренко ", "+38 (067) 123-45-67") == ("іван петренко", "380671234567")
    assert customer_contacts.person_key(None, None) == ("", "")


@pytest.mark.asyncio
async def test_plan_creates_for_a_new_person(db_session):
    customer = await _customer(db_session, {"name": "Olena", "phone": "0501112233"})
    plan = await customer_contacts.plan(db_session, customer.id, **recipient("Ivan", "0671234567"))
    assert plan.action == "create" and plan.contact_id is None and plan.has_contacts is True


@pytest.mark.asyncio
async def test_plan_same_name_other_case_and_spaces_is_the_same_person(db_session):
    customer = await _customer(db_session, {"name": "Іван", "phone": "0671234567"})
    plan = await customer_contacts.plan(db_session, customer.id, **recipient("  іВАН ", "0671234567"))
    assert plan.action == "none"


@pytest.mark.asyncio
async def test_plan_phone_compared_by_digits(db_session):
    customer = await _customer(db_session, {"name": "Ivan", "phone": "+38 (067) 123 45 67"})
    plan = await customer_contacts.plan(db_session, customer.id, **recipient("Ivan", "380671234567"))
    assert plan.action == "none"


@pytest.mark.asyncio
async def test_plan_name_only_matches_contact_without_phone(db_session):
    customer = await _customer(db_session, {"name": "Ivan"})
    assert (await customer_contacts.plan(db_session, customer.id, **recipient("ivan"))).action == "none"
    other = await customer_contacts.plan(db_session, customer.id, **recipient("ivan", "0671234567"))
    assert other.action == "create"


@pytest.mark.asyncio
async def test_plan_other_delivery_is_update(db_session):
    post = await _method(db_session, "Nova Poshta")
    customer = await _customer(
        db_session, {"name": "Ivan", "phone": "067", "delivery_method_id": post.id, "delivery_details": "branch 12"}
    )
    plan = await customer_contacts.plan(db_session, customer.id, **recipient("Ivan", "067", "Nova Poshta", "branch 40"))
    assert plan.action == "update_delivery" and plan.contact_name == "Ivan"
    plan = await customer_contacts.plan(db_session, customer.id, **recipient("Ivan", "067", None, "branch 12"))
    assert plan.action == "update_delivery"


@pytest.mark.asyncio
async def test_plan_same_delivery_is_none(db_session):
    post = await _method(db_session, "Nova Poshta")
    customer = await _customer(
        db_session, {"name": "Ivan", "phone": "067", "delivery_method_id": post.id, "delivery_details": "branch 12"}
    )
    plan = await customer_contacts.plan(
        db_session, customer.id, **recipient("Ivan", "067", "nova poshta", " branch 12 ")
    )
    assert plan.action == "none"


@pytest.mark.asyncio
async def test_plan_empty_recipient_is_none(db_session):
    customer = await _customer(db_session)
    plan = await customer_contacts.plan(db_session, customer.id, **recipient(None, "  ", "Nova Poshta", "branch 1"))
    assert plan.action == "none" and plan.has_contacts is False


@pytest.mark.asyncio
async def test_plan_picked_contact_wins_among_namesakes(db_session):
    customer = await _customer(
        db_session,
        {"name": "Ivan", "phone": "067", "delivery_details": "a"},
        {"name": "Ivan", "phone": "067", "delivery_details": "b"},
    )
    first, second = await _contacts(db_session, customer.id)
    plain = await customer_contacts.plan(db_session, customer.id, **recipient("Ivan", "067", None, "c"))
    assert plain.contact_id == first.id
    picked = await customer_contacts.plan(db_session, customer.id, **recipient("Ivan", "067", None, "c", second.id))
    assert picked.contact_id == second.id


@pytest.mark.asyncio
async def test_remember_creates_at_the_end_and_first_becomes_main(db_session):
    post = await _method(db_session, "Nova Poshta")
    empty = await _customer(db_session)
    done = await customer_contacts.remember(db_session, empty.id, **recipient("Ivan", "067", "Nova Poshta", "b 1"))
    assert done.action == "create"
    (made,) = await _contacts(db_session, empty.id)
    assert made.position == 0 and made.id == done.contact_id
    assert (made.name, made.phone, made.delivery_method_id, made.delivery_details) == ("Ivan", "067", post.id, "b 1")

    full = await _customer(db_session, {"name": "Olena"}, {"name": "Serhii"})
    await customer_contacts.remember(db_session, full.id, **recipient("Ivan", "067"))
    rows = await _contacts(db_session, full.id)
    assert [c.name for c in rows] == ["Olena", "Serhii", "Ivan"] and rows[-1].position == 2


@pytest.mark.asyncio
async def test_remember_updates_only_delivery(db_session):
    post = await _method(db_session, "Nova Poshta")
    courier = await _method(db_session, "Courier")
    customer = await _customer(
        db_session,
        {
            "name": "Ivan",
            "phone": "067",
            "role": "printer",
            "email": "i@x.ua",
            "city": "Lviv",
            "note": "n",
            "delivery_method_id": post.id,
            "delivery_details": "branch 12",
        },
    )
    done = await customer_contacts.remember(db_session, customer.id, **recipient("ivan", "067", "Courier", "Main st 1"))
    assert done.action == "update_delivery"
    (row,) = await _contacts(db_session, customer.id)
    assert (row.delivery_method_id, row.delivery_details) == (courier.id, "Main st 1")
    assert (row.name, row.role, row.email, row.city, row.note) == ("Ivan", "printer", "i@x.ua", "Lviv", "n")


@pytest.mark.asyncio
async def test_remember_same_person_same_delivery_writes_nothing(db_session):
    customer = await _customer(db_session, {"name": "Ivan", "phone": "067", "delivery_details": "b"})
    done = await customer_contacts.remember(db_session, customer.id, **recipient("Ivan", "067", None, "b"))
    assert done.action == "none" and len(await _contacts(db_session, customer.id)) == 1


@pytest.mark.asyncio
async def test_remember_unknown_method_name_saves_without_method(db_session):
    customer = await _customer(db_session)
    await customer_contacts.remember(db_session, customer.id, **recipient("Ivan", "067", "Gone Post", "b 1"))
    (row,) = await _contacts(db_session, customer.id)
    assert row.delivery_method_id is None and row.delivery_details == "b 1"


@pytest.mark.asyncio
async def test_search_text_digits_and_limit(db_session):
    post = await _method(db_session, "Нова Пошта")
    many = [{"name": f"Person {i:02d}", "phone": f"050{i:07d}"} for i in range(25)]
    customer = await _customer(
        db_session,
        {"name": "Іван", "phone": "+38 (067) 123 45 67", "delivery_method_id": post.id, "delivery_details": "№ 40"},
        *many,
    )
    assert len(await customer_contacts.search(db_session, customer.id, None)) == 20
    assert [c.name for c in await customer_contacts.search(db_session, customer.id, "іва")] == ["Іван"]
    assert [c.name for c in await customer_contacts.search(db_session, customer.id, "0671")] == ["Іван"]
    assert [c.name for c in await customer_contacts.search(db_session, customer.id, "нова")] == ["Іван"]
    assert [c.name for c in await customer_contacts.search(db_session, customer.id, "№ 40")] == ["Іван"]
    # Three digits search the phone's digits; two are only text («6 7» is in no phone as typed).
    assert [c.name for c in await customer_contacts.search(db_session, customer.id, "67 1")] == ["Іван"]
    assert await customer_contacts.search(db_session, customer.id, "6 7") == []
