"""Customers for reports: the customers page's figures; a private person's data behind the opt-in.

A name that may be a person's (every kind but ``company``), every contact and a customer's notes
are personal (spec mcp-reports,
«Персональні дані»): they leave only with the key's opt-in (``common.personal``). Search never
matches a name it would not show — a hidden person is found by its code only. The orders' counts
and money are the orders' to show (``orders:read``, WS-13 E13 O12), as on the customers page.
"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from backend.app.mcp_server.contracts import EmptyInput
from backend.app.models.customer import Customer, CustomerContact
from backend.app.models.project import Project
from backend.app.schemas.customer import CustomerFigures
from backend.app.services import order_metrics
from backend.app.services.entity_codes import code_for, id_from_query
from backend.app.services.farm_diagnostics import paging
from backend.app.services.farm_diagnostics.access import DiagnosticError
from backend.app.services.farm_diagnostics.contracts import PositiveId
from backend.app.services.list_paging import like_contains
from backend.app.services.mcp_reads import common

TOOL = "reports.customers"


class CustomersInput(common.RowsPage):
    #: Words of a customer's name, or its code (``CU-…``); a private person's name only with the opt-in.
    query: str = Field(default="", max_length=255)
    kind: Literal["company", "regular", "private", "any"] = "any"


class CustomerIdInput(EmptyInput):
    customer_id: PositiveId


def _word(word: str, access):
    name = Customer.name.ilike(like_contains(word), escape="\\")
    if not common.personal(access):
        # A hidden name must not be found by: the match itself would tell it.
        name = and_(name, Customer.kind == "company")
    fields = [name]
    if (customer_id := id_from_query("customer", word)) is not None:
        fields.append(Customer.id == customer_id)
    return or_(*fields)


def _withheld(customers, access) -> set[str]:
    return {reason for customer in customers if (reason := common.customer_name_withheld(customer, access))}


async def list_customers(db, access, args: CustomersInput, request_id):
    started = datetime.now(UTC)
    words = args.query.split()
    filters = {"query": " ".join(words), "kind": args.kind}
    conditions = [_word(word, access) for word in words]
    if args.kind != "any":
        conditions.append(Customer.kind == args.kind)
    if args.cursor:
        last, upper = paging.decode(args.cursor, access, TOOL, filters)
    else:
        last, upper = 0, await db.scalar(select(func.max(Customer.id))) or 0
    found = list(
        await db.scalars(
            select(Customer)
            .where(*conditions, Customer.id > last, Customer.id <= upper)
            .order_by(Customer.id)
            .limit(args.limit + 1)
        )
    )
    shown = found[: args.limit]
    sees_orders = access.permits("orders:read")
    figures = await order_metrics.light_figures_by_customer(db) if sees_orders and shown else {}
    rows = [
        {
            **common.customer_ref(customer, access),
            "figures": figures.get(customer.id, order_metrics.empty_light_figures()).model_dump()
            if sees_orders
            else None,
        }
        for customer in shown
    ]
    count = common.fit(rows)
    page = rows[:count]
    cursor = paging.encode(access, TOOL, filters, last=page[-1]["id"], upper=upper) if len(found) > count else None
    withheld = _withheld(shown[:count], access)
    if not sees_orders and page:
        withheld.add("order_figures_hidden")
    return common.result(
        request_id,
        started,
        {"customers": page},
        cursor=cursor,
        hidden="personal_data_hidden" in withheld,
        notes=withheld - {"personal_data_hidden"},
    )


async def get_customer(db, access, args: CustomerIdInput, request_id):
    started = datetime.now(UTC)
    customer = await db.scalar(
        select(Customer)
        .where(Customer.id == args.customer_id)
        .options(selectinload(Customer.contacts).selectinload(CustomerContact.delivery_method))
    )
    if customer is None:
        raise DiagnosticError("not_found")
    sees_personal = common.personal(access)
    sees_orders = access.permits("orders:read")
    withheld = _withheld([customer], access)
    if not sees_personal and (customer.contacts or customer.notes):
        withheld.add("personal_data_hidden")
    if not sees_orders:
        withheld.add("order_figures_hidden")
    orders = []
    figures = None
    if sees_orders:
        figures = CustomerFigures.model_validate(await order_metrics.customer_figures(db, customer.id)).model_dump()
        orders = [
            {
                "id": order_id,
                "code": code_for("order", order_id),
                "name": name,
                "status": status,
                "price": price,
                "created_at": common.iso(created_at),
            }
            for order_id, name, status, price, created_at in (
                await db.execute(
                    select(Project.id, Project.name, Project.status, Project.price, Project.created_at)
                    .where(Project.customer_id == customer.id)
                    .order_by(Project.id.desc())
                )
            ).all()
        ]
    contacts = [
        {
            "id": contact.id,
            "code": code_for("contact", contact.id),
            "name": contact.name,
            "role": contact.role,
            "phone": contact.phone,
            "email": contact.email,
            "city": contact.city,
            "delivery_method": contact.delivery_method.name if contact.delivery_method else None,
            "delivery_details": contact.delivery_details,
            "note": contact.note,
        }
        for contact in sorted(customer.contacts, key=lambda contact: (contact.position, contact.id))
    ]
    data = {
        **common.customer_ref(customer, access),
        "created_at": common.iso(customer.created_at),
        "notes": customer.notes if sees_personal else None,
        "contacts": contacts if sees_personal else [],
        "figures": figures,
        "orders": orders,
    }
    return common.result(
        request_id,
        started,
        {"customer": data},
        hidden="personal_data_hidden" in withheld,
        notes=withheld - {"personal_data_hidden"},
    )
