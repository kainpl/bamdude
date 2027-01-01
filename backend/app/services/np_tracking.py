"""Status is a snapshot. A quote is never proof that the sender paid."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.app.core.permissions import Permission
from backend.app.models.stock_issue import NpBooking, StockIssue
from backend.app.models.user import User
from backend.app.services import nova_poshta as np, np_booking, np_markings


class Expense(BaseModel):
    operation: UUID
    paid_uah: Decimal | None = Field(ge=0, le=10000000, decimal_places=2)


def view(row):
    estimate = row.request_data.get("estimate") or {}
    return {
        "tracking": row.tracking,
        "estimated_uah": estimate.get("cost_uah"),
        "payer": (row.tracking or {}).get("payer") or estimate.get("payer"),
        "sender_kopecks": row.sender_kopecks,
    }


async def refresh(db, user, issue_id):
    row = await np_markings.confirmed(db, user, issue_id)
    phone = row.request_data.get("props", {}).get("RecipientsPhone", "")
    if not phone and row.request_data.get("attached"):
        phone = np_booking.phone(await db.get(StockIssue, issue_id))
    previous = row.tracking
    number = row.waybill
    try:
        docs = await np.call(
            await np_booking.key_for(db, row.owner),
            "TrackingDocument",
            "getStatusDocuments",
            {"Documents": [{"DocumentNumber": number, "Phone": phone}]},
        )
        if len(docs) != 1 or str(docs[0].get("Number")) != number:
            raise np.Unavailable
        item = docs[0]
        code = str(item.get("StatusCode", ""))
        status = item.get("Status")
        if not code.isdigit() or len(code) > 6 or code == "0" or not isinstance(status, str) or not status.strip():
            raise np.Unavailable
    except np.Unavailable:
        raise HTTPException(502, "No matching tracking response. Previous status retained.") from None
    row = await np_markings.confirmed(db, user, issue_id, True)
    if row.waybill != number:
        raise np_booking.conflict()
    if row.tracking != previous:
        return view(row)
    payer = item.get("PayerType")
    row.tracking = {
        "code": code,
        "carrier_kopecks": carrier_price(item.get("DocumentCost")),
        "status": status.strip()[:250],
        "checked_at": datetime.now(UTC).isoformat(),
        "payer": payer if payer in ("Recipient", "Sender", "ThirdPerson") else None,
    }
    return view(row)


def carrier_price(raw):
    """Carrier price for the entire document, never evidence of payment."""
    value = str(raw).strip()
    if not re.fullmatch(r"[0-9]{1,8}(?:[.,][0-9]{1,2})?", value):
        return None
    price = Decimal(value.replace(",", "."))
    return int(price * 100) if price <= 10_000_000 else None


async def refresh_due(db, retries):
    """At most one document per admitted sync pass. Back off even on network failure."""
    now = datetime.now(UTC)
    for key, until in list(retries.items()):
        if until <= now:
            del retries[key]
    checked = NpBooking.tracking["checked_at"].as_string()
    code = NpBooking.tracking["code"].as_string()
    candidates = (
        await db.execute(
            select(NpBooking.issue_id, User.id)
            .join(User, User.account_identity == NpBooking.owner)
            .join(StockIssue, StockIssue.id == NpBooking.issue_id)
            .where(
                User.is_active.is_(True),
                User.np_secret.is_not(None),
                NpBooking.waybill == StockIssue.waybill,
                NpBooking.carrier_ref.is_not(None),
                NpBooking.requested_at >= (now - timedelta(days=45)).replace(tzinfo=None),
                code.is_(None) | code.notin_(("2", "9", "102", "103")),
                checked.is_(None) | (checked < (now - timedelta(minutes=30)).isoformat()),
                NpBooking.issue_id.notin_(list(retries)),
            )
            .order_by(checked.asc().nulls_first(), NpBooking.issue_id)
            .limit(10)
        )
    ).all()
    for issue_id, user_id in candidates:
        retries[issue_id] = now + timedelta(minutes=30)
        user = await db.get(User, user_id, populate_existing=True)
        if (
            not user
            or not user.is_active
            or not await np_booking.key_for(db, user.account_identity)
            or not all(
                user.has_permission(p.value)
                for p in (Permission.ORDERS_READ, Permission.ORDERS_UPDATE, Permission.STOCK_MOVE)
            )
        ):
            continue
        await refresh(db, user, issue_id)
        await db.commit()
        return issue_id
    return None
