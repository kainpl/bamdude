"""An issue's recipient as one of the customer's contacts — the one rule (spec issue-recipient-as-contact).

A recipient is **the same person** as a contact when the name (trimmed, Unicode casefold) and the
phone's digits are equal; the delivery is not part of it. What saving does follows from that:

* ``create`` — no contact is the same person: a new contact at the end of the list;
* ``update_delivery`` — one is, with another delivery method or details: only those two change;
* ``none`` — one is, with the same delivery; or the recipient names nobody (no name, no phone).

The issue dialog asks :func:`plan` to show its box; the issue itself calls :func:`remember`, which
decides again inside the issue's transaction — the contacts may have changed in between.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.customer import CustomerContact, DeliveryMethod, delivery_method_key

Action = Literal["create", "update_delivery", "none"]

#: How many contacts a search answers — the dialog's list, not the customer's whole book.
SEARCH_LIMIT = 20
#: A query with this many digits also searches the phones' digits («0671» finds «+38 (067) 1…»).
PHONE_DIGITS_MIN = 3

_NON_DIGITS = re.compile(r"\D")


@dataclass(frozen=True)
class ContactPlan:
    action: Action
    contact_id: int | None = None
    contact_name: str | None = None
    #: The customer has any contact at all — the dialog checks «save» by default only when not.
    has_contacts: bool = False


def _text(value: str | None) -> str | None:
    return (value or "").strip() or None


def _digits(value: str | None) -> str:
    return _NON_DIGITS.sub("", value or "")


def person_key(name: str | None, phone: str | None) -> tuple[str, str]:
    """``(folded name, phone digits)`` — who a recipient or a contact is."""
    return ((name or "").strip().casefold(), _digits(phone))


async def _method_id(db: AsyncSession, name: str | None) -> int | None:
    """The directory row a method's NAME means now; a name no longer in it means none."""
    name = _text(name)
    if name is None:
        return None
    return (
        await db.execute(select(DeliveryMethod.id).where(DeliveryMethod.name_key == delivery_method_key(name)))
    ).scalar_one_or_none()


async def _contacts(db: AsyncSession, customer_id: int) -> list[CustomerContact]:
    return list(
        (
            await db.execute(
                select(CustomerContact)
                .options(selectinload(CustomerContact.delivery_method))
                .where(CustomerContact.customer_id == customer_id)
                .order_by(CustomerContact.position, CustomerContact.id)
            )
        ).scalars()
    )


async def _decide(
    db: AsyncSession,
    customer_id: int,
    *,
    name: str | None,
    phone: str | None,
    delivery_method: str | None,
    delivery_details: str | None,
    picked_id: int | None,
) -> tuple[ContactPlan, CustomerContact | None, int | None]:
    contacts = await _contacts(db, customer_id)
    has = bool(contacts)
    key = person_key(name, phone)
    if key == ("", ""):
        return ContactPlan("none", has_contacts=has), None, None
    same = [c for c in contacts if person_key(c.name, c.phone) == key]
    method_id = await _method_id(db, delivery_method)
    if not same:
        return ContactPlan("create", has_contacts=has), None, method_id
    contact = next((c for c in same if c.id == picked_id), same[0])
    if contact.delivery_method_id == method_id and _text(contact.delivery_details) == _text(delivery_details):
        return ContactPlan("none", contact.id, contact.name, has), contact, method_id
    return ContactPlan("update_delivery", contact.id, contact.name, has), contact, method_id


async def plan(
    db: AsyncSession,
    customer_id: int,
    *,
    name: str | None,
    phone: str | None,
    delivery_method: str | None,
    delivery_details: str | None,
    picked_id: int | None = None,
) -> ContactPlan:
    """What saving this recipient would do — nothing is written."""
    decided, _contact, _method = await _decide(
        db,
        customer_id,
        name=name,
        phone=phone,
        delivery_method=delivery_method,
        delivery_details=delivery_details,
        picked_id=picked_id,
    )
    return decided


async def remember(
    db: AsyncSession,
    customer_id: int,
    *,
    name: str | None,
    phone: str | None,
    delivery_method: str | None,
    delivery_details: str | None,
    picked_id: int | None = None,
) -> ContactPlan:
    """Save the recipient as the customer's contact, decided anew; flushed, committed by the caller."""
    decided, contact, method_id = await _decide(
        db,
        customer_id,
        name=name,
        phone=phone,
        delivery_method=delivery_method,
        delivery_details=delivery_details,
        picked_id=picked_id,
    )
    if decided.action == "create":
        last = (
            await db.execute(
                select(func.max(CustomerContact.position)).where(CustomerContact.customer_id == customer_id)
            )
        ).scalar_one_or_none()
        contact = CustomerContact(
            customer_id=customer_id,
            position=0 if last is None else last + 1,
            name=_text(name),
            phone=_text(phone),
            delivery_method_id=method_id,
            delivery_details=_text(delivery_details),
        )
        db.add(contact)
        await db.flush()
        return ContactPlan("create", contact.id, contact.name, True)
    if decided.action == "update_delivery" and contact is not None:
        contact.delivery_method_id = method_id
        contact.delivery_details = _text(delivery_details)
        await db.flush()
    return decided


def _matches(contact: CustomerContact, needle: str, digits: str) -> bool:
    method = contact.delivery_method.name if contact.delivery_method is not None else None
    if any(
        needle in (value or "").casefold() for value in (contact.name, contact.phone, contact.delivery_details, method)
    ):
        return True
    return len(digits) >= PHONE_DIGITS_MIN and digits in _digits(contact.phone)


async def search(db: AsyncSession, customer_id: int, q: str | None, limit: int = SEARCH_LIMIT) -> list[CustomerContact]:
    """The customer's contacts an issue may take its recipient from: name, phone, details or the
    method's name contain the query (Unicode casefold), or — three digits and more — the phone's
    digits do. In the list's order, at most ``limit``."""
    contacts = await _contacts(db, customer_id)
    needle = (q or "").strip().casefold()
    if needle:
        digits = _digits(needle)
        contacts = [c for c in contacts if _matches(c, needle, digits)]
    return contacts[:limit]
