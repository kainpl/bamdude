"""Status is a snapshot. A quote is never proof that the sender paid."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field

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
    payer = item.get("PayerType")
    row.tracking = {
        "code": code,
        "status": status.strip()[:250],
        "checked_at": datetime.now(UTC).isoformat(),
        "payer": payer if payer in ("Recipient", "Sender", "ThirdPerson") else None,
    }
    return view(row)
