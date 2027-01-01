"""A durable one-shot reservation. An interrupted save must be reconciled, never replayed."""

import os
from datetime import datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.models.drukarmy import DrukArmyReport, DrukArmyTake
from backend.app.models.stock_issue import NpBooking, StockIssue
from backend.app.models.user import User
from backend.app.schemas.shipping_boxes import Packing
from backend.app.services import nova_poshta as np, np_quote, stock_issues


class Create(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: UUID
    route: np_quote.Route
    recipient: UUID
    contact: UUID
    expected_uah: Decimal = Field(ge=0, le=10000000, decimal_places=2)
    description: str = Field(min_length=2, max_length=100)


class Attach(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: UUID
    number: str = Field(pattern=r"^[0-9]{14}$")


class Status(BaseModel):
    issue_id: int
    operation: str
    waybill: str | None
    places: int
    needs_check: bool


def status(row: NpBooking) -> Status:
    return Status(
        issue_id=row.issue_id,
        operation=row.operation,
        waybill=row.waybill,
        places=row.places,
        needs_check=row.waybill is None,
    )


def enabled():
    return os.getenv("BAMDUDE_NP_CREATE") == "1"


def conflict():
    return HTTPException(409, "Check this dispatch and its existing carrier document before continuing.")


async def locked(db, issue_id):
    issue = await db.scalar(
        select(StockIssue).where(StockIssue.id == issue_id).with_for_update().execution_options(populate_existing=True)
    )
    if issue is None:
        raise HTTPException(404, "Issue not found")
    row = await db.get(NpBooking, issue_id, populate_existing=True)
    return issue, row


async def key_for(db, owner):
    return await db.scalar(select(User.np_secret).where(User.account_identity == owner))


async def check_reports(db, issue, number=None):
    if not issue.project_id:
        return
    reports = (
        await db.scalars(
            select(DrukArmyReport)
            .join(DrukArmyTake)
            .where(
                DrukArmyTake.project_id == issue.project_id,
                (DrukArmyReport.issue_id == issue.id) | DrukArmyReport.issue_id.is_(None),
            )
        )
    ).all()
    for report in reports:
        if report.state == "dropped":
            continue
        if not number or (
            report.issue_id == issue.id and (report.method != "np" or report.da_waybill not in (None, "", number))
        ):
            raise conflict()


def phone(issue):
    digits = "".join(c for c in issue.recipient_phone or "" if c in "0123456789")
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    if not digits.startswith("380") or len(digits) != 12:
        raise conflict()
    return digits


async def prepare(db, issue, actor, body: Create):
    if not enabled():
        raise HTTPException(403, "Nova Poshta creation is disabled.")
    route = body.route
    if (
        issue.waybill
        or not issue.packing
        or issue.units != route.units
        or Packing.model_validate(issue.packing).model_dump(exclude={"groups": {"__all__": {"remember"}}})
        != route.packing.model_dump(exclude={"groups": {"__all__": {"remember"}}})
    ):
        raise conflict()
    await check_reports(db, issue)
    data = await db.scalar(select(User.np_origins).where(User.account_identity == actor.account_identity))
    origin = next((np.Origin.model_validate(o) for o in data or [] if o["name"] == route.origin), None)
    if not origin:
        raise conflict()
    credential = await key_for(db, actor.account_identity)
    estimate = await np_quote.estimate(credential, origin, route)
    if estimate.issues or estimate.cost_uah != body.expected_uah:
        raise conflict()
    try:
        contacts = await np.call(
            credential, "Counterparty", "getCounterpartyContactPersons", {"Ref": str(body.recipient)}
        )
    except np.Unavailable:
        raise conflict() from None
    recipient_phone = phone(issue)
    if not any(
        c.get("Ref") == str(body.contact) and str(c.get("Phones", "")).lstrip("+") == recipient_phone for c in contacts
    ):
        raise conflict()
    props = np_quote.properties(route, origin, estimate)
    props.update(
        Sender=str(origin.sender),
        SenderAddress=str(origin.address),
        ContactSender=str(origin.contact),
        SendersPhone=origin.phone,
        Recipient=str(body.recipient),
        RecipientAddress=str(route.branch),
        ContactRecipient=str(body.contact),
        RecipientsPhone=recipient_phone,
        Description=body.description.strip(),
        PayerType=origin.payer,
        PaymentMethod=origin.payment,
        DateTime=datetime.now(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y"),
        InfoRegClientBarcodes=str(body.operation),
    )
    record = NpBooking(
        issue_id=issue.id,
        operation=str(body.operation),
        owner=actor.account_identity,
        request_data={"props": props, "estimate": estimate.model_dump(mode="json")},
        places=estimate.places,
    )
    db.add(record)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise conflict() from None
    return record, credential


async def finish(db, issue, row, ref, number):
    if issue.waybill and issue.waybill != number:
        raise conflict()
    if await db.scalar(select(StockIssue.id).where(StockIssue.id != issue.id, StockIssue.waybill == number).limit(1)):
        raise conflict()
    row.carrier_ref = ref
    row.waybill = number
    try:
        await stock_issues.update(db, issue, waybill=number)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise conflict() from None
    return status(row)


async def send_once(db, row, credential):
    # Only the request which inserted the unique row can reach save.
    await db.commit()
    try:
        docs = await np.call(credential, "InternetDocument", "save", row.request_data["props"])
        if len(docs) != 1:
            return status(row)
        number = Attach(number=str(docs[0]["IntDocNumber"]), operation=row.operation).number
        ref = str(UUID(docs[0]["Ref"]))
    except (np.Unavailable, KeyError, TypeError, ValueError, AttributeError):
        return status(row)
    issue, current = await locked(db, row.issue_id)
    if current.waybill:
        return status(current)
    return await finish(db, issue, current, ref, number)


async def book(db, issue_id, user, body):
    issue, row = await locked(db, issue_id)
    if row:
        if row.owner != user.account_identity or row.operation != str(body.operation):
            raise conflict()
        return status(row)
    record, credential = await prepare(db, issue, user, body)
    return await send_once(db, record, credential)


async def attach(db, issue_id, user, body):
    issue, row = await locked(db, issue_id)
    if row:
        if (
            row.owner != user.account_identity
            or row.operation != str(body.operation)
            or (row.waybill and row.waybill != body.number)
        ):
            raise conflict()
        if row.waybill:
            return status(row)
    await check_reports(db, issue, body.number)
    try:
        docs = await np.call(
            await key_for(db, user.account_identity),
            "InternetDocument",
            "getDocumentList",
            {"IntDocNumber": body.number, "GetFullList": "1"},
        )
        match = [d for d in docs if str(d.get("IntDocNumber")) == body.number]
        if len(match) != 1 or match[0].get("DeletionMark") not in (False, 0, "0"):
            raise conflict()
        doc = match[0]
        ref = str(UUID(doc["Ref"]))
        places = int(doc["SeatsAmount"])
        if not 1 <= places <= 1000 or str(doc["RecipientsPhone"]).lstrip("+") != phone(issue):
            raise conflict()
        if issue.packing and sum(b["count"] for b in issue.packing["groups"]) != places:
            raise conflict()
        if row and (doc.get("InfoRegClientBarcodes") != row.operation or row.places != places):
            raise conflict()
    except (KeyError, ValueError, AttributeError, TypeError, np.Unavailable):
        raise conflict() from None
    if not row:
        row = NpBooking(
            issue_id=issue.id,
            operation=str(body.operation),
            owner=user.account_identity,
            places=places,
            request_data={"attached": True},
        )
        db.add(row)
    return await finish(db, issue, row, ref, body.number)
