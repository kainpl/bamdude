"""A durable one-shot reservation. An interrupted save must be reconciled, never replayed."""

import hmac
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.core.auth import SECRET_KEY
from backend.app.models.drukarmy import DrukArmyReport, DrukArmyTake
from backend.app.models.finished_stock import utcnow
from backend.app.models.stock_issue import NpBooking, StockIssue
from backend.app.models.user import User
from backend.app.schemas.np_booking import Attach as Attach, Create as Create, Status as Status
from backend.app.schemas.shipping_boxes import Packing
from backend.app.services import drukarmy_reports, nova_poshta as np, np_quote, stock_issues
from backend.app.services.drukarmy_connection import _refusal
from backend.app.services.drukarmy_shipping import key


def status(row: NpBooking) -> Status:
    refused = not row.waybill and row.request_data.get("refused") is True
    return Status(
        issue_id=row.issue_id,
        operation=row.operation,
        waybill=row.waybill,
        places=row.places,
        needs_check=row.waybill is None and not refused,
        refused=refused,
        can_retry=refused and enabled() and "origin" in row.request_data,
    )


def enabled():
    return os.getenv("BAMDUDE_NP_CREATE") == "1"


def conflict():
    return _refusal(409, "np_current", "The dispatch changed or already has a waybill. Refresh it before continuing.")


def check_owner(row, owner):
    if row and row.owner != owner:
        raise _refusal(
            409, "np_owner", "Another user manages this waybill. Ask them to check it in their Nova Poshta account."
        )


def _credential_id(credential):
    # A fresh Fernet nonce must not change the identity of the same saved key.
    secret = hmac.digest(SECRET_KEY.encode(), b"bamdude:np-booking:v1", "sha256")
    return hmac.digest(secret, np._key(credential).encode(), "sha256").hex()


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
        if report.state == "dropped" or (report.issue_id is None and drukarmy_reports.of_the_site(report)):
            continue
        if report.issue_id != issue.id:
            if not number:
                raise _refusal(
                    409, "np_report", "Reconcile the shipping method and waybill with the PrintArmy report first."
                )
            continue
        if report.method != "np" or (report.da_waybill and key(report.da_waybill, "np") != number):
            raise _refusal(
                409, "np_report", "Reconcile the shipping method and waybill with the PrintArmy report first."
            )
        if not number and (report.state != "refused" or report.sent_at or report.da_id):
            raise _refusal(
                409, "np_report", "Reconcile the shipping method and waybill with the PrintArmy report first."
            )


def phone(issue):
    return normalized_phone(issue.recipient_phone)


def _digits(value):
    digits = "".join(c for c in value or "" if c in "0123456789")
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    return digits


def _same_phone(value, expected):
    return isinstance(value, str) and _digits(value) == expected


def normalized_phone(value):
    digits = _digits(value)
    if not digits.startswith("380") or len(digits) != 12:
        raise _refusal(409, "np_phone", "Check the recipient phone against the dispatch note.")
    return digits


@dataclass(frozen=True, slots=True, repr=False)
class Asked:
    """What the carrier priced. Recheck the same account, origin, phone and packing under the write lock."""

    owner: str
    credential: str | None
    origin: np.Origin
    props: dict
    estimate: np_quote.Estimate
    private_name: tuple[str, str, str] | None = None


async def _account(db, owner, name, *, lock=False):
    query = select(User.np_origins, User.np_secret).where(User.account_identity == owner, User.is_active.is_(True))
    account = (await db.execute(query.with_for_update() if lock else query)).first()
    if account:
        origin = next((np.Origin.model_validate(o) for o in account[0] or [] if o["name"] == name), None)
        if origin:
            return origin, account[1]
    raise _refusal(409, "np_origin", "The dispatch location is missing or changed. Select it again.")


async def ask(db, actor, body: Create, recipient_phone, recipient_name=None) -> Asked:
    """Call before taking the note's lock or applying a dispatch. Never send a document here."""
    if not enabled():
        raise HTTPException(403, "Nova Poshta creation is disabled.")
    route = body.route
    owner = actor.account_identity
    if body.private_recipient and await db.scalar(
        select(NpBooking.issue_id).where(NpBooking.operation == str(body.operation))
    ):
        raise conflict()
    origin, credential = await _account(db, owner, route.origin)
    recipient_phone = normalized_phone(recipient_phone)
    await db.commit()
    estimate = await np_quote.estimate(credential, origin, route)
    if estimate.issues:
        if "KeyDenied" in estimate.issues:
            raise _refusal(409, "np_key_denied", "Nova Poshta declined the saved key. Check it in settings.")
        if any(code.endswith("Unavailable") or code in ("RateLimited", "Unverified") for code in estimate.issues):
            raise _refusal(
                502,
                "np_unavailable",
                "Nova Poshta did not confirm the data. Check the carrier account before retrying.",
            )
        raise _refusal(409, "np_limits", "Check the route, dimensions and branch limits before creating a waybill.")
    if estimate.cost_uah != body.expected_uah:
        raise _refusal(409, "np_price", "The delivery price changed. Calculate the tariff again.")
    try:
        if body.private_recipient:
            name = np.private_name(recipient_name)
            if not name:
                raise _refusal(409, "np_name", "Enter the recipient's surname and first name in Ukrainian.")
            recipient, contact_ref = await np.ensure_private(credential, name, recipient_phone)
        else:
            recipient, contact_ref = str(body.recipient), str(body.contact)
            async for contacts, _ in np.contact_pages(credential, body.recipient):
                contact = next((c for c in contacts if c.get("Ref") == str(body.contact)), None)
                if contact is not None:
                    if np.contact_phone(contact) != recipient_phone:
                        raise _refusal(409, "np_phone", "Check the recipient phone against the dispatch note.")
                    break
            else:
                raise _refusal(409, "np_contact", "Contact not found. Select the recipient again or search by phone.")
    except np.ContactRefused:
        raise _refusal(
            409,
            "np_contact_refused",
            "Nova Poshta refused the contact. Check the recipient details. Nothing was issued.",
        ) from None
    except np.AmbiguousContact:
        raise _refusal(
            409, "np_contact_choice", "Select a saved contact. Nova Poshta could not identify one unique recipient."
        ) from None
    except np.Unavailable:
        if body.private_recipient:
            raise _refusal(
                502,
                "np_contact_unknown",
                "Nova Poshta did not confirm the contact. Check the address book before trying again. Nothing was issued.",
            ) from None
        raise _refusal(
            502, "np_unavailable", "Nova Poshta did not confirm the data. Check the carrier account before retrying."
        ) from None
    props = np_quote.properties(route, origin, estimate)
    props.update(
        Sender=str(origin.sender),
        SenderAddress=str(origin.address),
        ContactSender=str(origin.contact),
        SendersPhone=origin.phone,
        Recipient=recipient,
        RecipientAddress=str(route.branch),
        ContactRecipient=contact_ref,
        RecipientsPhone=recipient_phone,
        Description=body.description.strip(),
        PayerType=origin.payer,
        PaymentMethod=origin.payment,
        DateTime=datetime.now(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y"),
        InfoRegClientBarcodes=str(body.operation),
    )
    return Asked(owner, credential, origin, props, estimate, name if body.private_recipient else None)


async def reserve(db, issue, actor, body: Create, asked: Asked):
    """Local checks only, in the same transaction as the issue."""
    route = body.route
    omitted = {"groups": {"__all__": {"remember"}}}
    if not enabled() or issue.waybill or asked.owner != actor.account_identity:
        raise conflict()
    if body.private_recipient and (
        not asked.private_name or np.private_name(issue.recipient_name) != asked.private_name
    ):
        raise conflict()
    if phone(issue) != asked.props["RecipientsPhone"]:
        raise _refusal(409, "np_phone", "Check the recipient phone against the dispatch note.")
    if await _account(db, asked.owner, route.origin, lock=True) != (asked.origin, asked.credential):
        raise _refusal(409, "np_origin", "The dispatch location is missing or changed. Select it again.")
    if (
        not issue.packing
        or issue.units != route.units
        or Packing.model_validate(issue.packing).model_dump(exclude=omitted)
        != route.packing.model_dump(exclude=omitted)
    ):
        raise _refusal(409, "np_boxes", "The packing differs from the dispatch note. Check the boxes and quantities.")
    await check_reports(db, issue)
    props, estimate, credential = asked.props, asked.estimate, asked.credential
    record = NpBooking(
        issue_id=issue.id,
        operation=str(body.operation),
        owner=actor.account_identity,
        request_data={
            "account": _credential_id(credential),
            "props": props,
            "estimate": estimate.model_dump(mode="json"),
            "origin": route.origin,
        },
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
    if issue.waybill and key(issue.waybill, "np") != number:
        raise conflict()
    if await db.scalar(select(StockIssue.id).where(StockIssue.id != issue.id, StockIssue.waybill == number).limit(1)):
        raise _refusal(409, "np_used", "This number is already linked to another dispatch note.")
    row.carrier_ref = ref
    row.waybill = number
    try:
        await stock_issues.update(db, issue, waybill=number)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _refusal(409, "np_used", "This number is already linked to another dispatch note.") from None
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
    except np.Rejected:
        # Only success:false is a refusal. A lost or contradictory answer stays fenced.
        operation = row.operation
        _, current = await locked(db, row.issue_id)
        if not current or current.operation != operation:
            raise conflict() from None
        if current.waybill:
            return status(current)
        current.request_data = {**current.request_data, "refused": True}
        await drukarmy_reports.hold_for_waybill(db, current.issue_id)
        refused = status(current)
        await db.commit()
        return refused
    except (np.Unavailable, KeyError, TypeError, ValueError, AttributeError):
        return status(row)
    operation = row.operation
    issue, current = await locked(db, row.issue_id)
    if not current or current.operation != operation:
        raise conflict()
    if current.waybill:
        return status(current)
    return await finish(db, issue, current, ref, number)


async def verify_no_duplicate(credential, props, since, *, unknown=False):
    """Exact operation wins, even on an incomplete page. Only uncertain saves need phone reconciliation."""
    now = datetime.now(ZoneInfo("Europe/Kyiv")).date()
    try:
        first = datetime.strptime(since, "%d.%m.%Y").date()
        if not 0 <= (now - first).days <= 6:
            raise _refusal(
                409, "np_window", "The automatic check covers seven days. Reconcile the document with Nova Poshta."
            )
        reply = await np._response(
            np._key(credential),
            "InternetDocument",
            "getDocumentList",
            {"DateTimeFrom": since, "DateTimeTo": now.strftime("%d.%m.%Y"), "GetFullList": "1"},
        )
        docs = reply["data"]
        if not isinstance(docs, list):
            raise np.Unavailable
        for doc in docs:
            if isinstance(doc, dict) and doc.get("InfoRegClientBarcodes") == props["InfoRegClientBarcodes"]:
                number = str(doc.get("IntDocNumber", ""))
                if len(number) == 14 and number.isascii() and number.isdigit():
                    raise _refusal(
                        409,
                        "np_found",
                        f"Nova Poshta already created waybill {number}. Link this number to the dispatch.",
                    )
                raise _refusal(
                    409, "np_found", "Nova Poshta recorded this operation. Check the waybill number in your account."
                )
        if (
            reply.get("warnings")
            or str(reply["info"]["totalCount"]) != str(len(docs))
            or any(not isinstance(d, dict) or not d.get("IntDocNumber") for d in docs)
        ):
            raise np.Unavailable
        if unknown and any(_same_phone(d.get("RecipientsPhone"), props["RecipientsPhone"]) for d in docs):
            raise _refusal(
                409,
                "np_same_phone",
                "Another parcel has the same recipient phone. Check the dispatch in your Nova Poshta account.",
            )
    except (np.Unavailable, TypeError, ValueError, KeyError, AttributeError):
        raise _refusal(
            502, "np_unavailable", "Nova Poshta did not confirm the data. Check the carrier account before retrying."
        ) from None


async def retry(db, issue_id, user, operation):
    """Repeat only an explicit refusal. Never replay a pending or ambiguous save."""
    issue, row = await locked(db, issue_id)
    check_owner(row, user.account_identity)
    if (
        not row
        or issue.waybill
        or row.waybill
        or row.carrier_ref
        or row.owner != user.account_identity
        or row.operation != str(operation)
        or not status(row).can_retry
    ):
        raise conflict()
    snapshot = row.request_data
    props = snapshot["props"]
    if phone(issue) != props["RecipientsPhone"]:
        raise _refusal(409, "np_phone", "Check the recipient phone against the dispatch note.")
    since = snapshot.get("first_date", props["DateTime"])
    body = Create(
        operation=uuid4(),
        recipient=props["Recipient"],
        contact=props["ContactRecipient"],
        description=props["Description"],
        expected_uah=snapshot["estimate"]["cost_uah"],
        route=np_quote.Route(
            origin=snapshot["origin"],
            city=props["CityRecipient"],
            branch=props["RecipientAddress"],
            units=issue.units,
            packing=issue.packing,
            declared_uah=int(props["Cost"]),
        ),
    )
    await check_reports(db, issue)
    await db.commit()
    asked = await ask(db, user, body, props["RecipientsPhone"])
    # A corrected payment method is allowed. Keep the priced parties, packing and payer unchanged.
    if snapshot.get("account") != _credential_id(asked.credential):
        raise _refusal(409, "np_original", "Use the same Nova Poshta key as on the original request.")
    if any(
        v != asked.props.get(k)
        for k, v in props.items()
        if k not in {"DateTime", "InfoRegClientBarcodes", "PaymentMethod"}
    ):
        raise conflict()
    await verify_no_duplicate(asked.credential, props, since)
    issue, row = await locked(db, issue_id)
    if (
        not row
        or issue.waybill
        or row.waybill
        or row.carrier_ref
        or row.owner != user.account_identity
        or row.operation != str(operation)
        or row.request_data != snapshot
    ):
        raise conflict()
    await db.delete(row)
    await db.flush()
    record, credential = await reserve(db, issue, user, body, asked)
    record.request_data = {**record.request_data, "first_date": since}
    return await send_once(db, record, credential)


async def check_release_owner(db, row, user, *, lock=False):
    """Only a local administrator may recover an unknown reservation left without an active owner."""
    if row and row.owner != user.account_identity and user.is_admin and status(row).needs_check and not row.carrier_ref:
        query = select(User.is_active).where(User.account_identity == row.owner)
        if lock:
            query = query.with_for_update()
        if not await db.scalar(query):
            return
    check_owner(row, user.account_identity)


async def release(db, issue_id, user, operation, *, confirmed=False):
    """Release an ambiguous request only after a deliberate, read-only check. Never call save."""
    actor = user.account_identity
    issue, row = await locked(db, issue_id)
    await check_release_owner(db, row, user)
    if not row or row.operation != str(operation) or issue.waybill or not status(row).needs_check or row.carrier_ref:
        raise conflict()
    if utcnow() - row.requested_at < timedelta(minutes=2):
        raise _refusal(
            409, "np_wait", "The previous request may still be running. Wait two minutes before checking again."
        )
    owner = row.owner
    data = row.request_data
    # An administrator checks their own account, never the departed person's key.
    credential = await key_for(db, actor)
    props = data["props"]
    await db.commit()
    overridden = []
    try:
        original = data.get("account") == _credential_id(credential)
    except np.Unavailable:
        original = False
    if owner != actor or not original:
        if not confirmed:
            raise _refusal(
                409,
                "np_original",
                "The original Nova Poshta key is unavailable. Check the account used for this dispatch.",
            )
        overridden.append("np_original")
    # The list is read with another key too: it may be a new key of the same account, and our operation in it stops
    # the release whatever a person confirmed.
    try:
        await verify_no_duplicate(credential, props, data.get("first_date", props["DateTime"]), unknown=True)
    except HTTPException as exc:
        reason = exc.detail.get("error") if isinstance(exc.detail, dict) else None
        if not confirmed or reason not in {"np_same_phone", "np_window", "np_unavailable"}:
            raise
        overridden.append(reason)
    issue, row = await locked(db, issue_id)
    if (
        not row
        or row.operation != str(operation)
        or row.owner != owner
        or issue.waybill
        or row.waybill
        or row.carrier_ref
        or row.request_data != data
        or await key_for(db, actor) != credential
    ):
        raise conflict()
    await check_release_owner(db, row, user, lock=True)
    await drukarmy_reports.hold_for_waybill(db, issue_id)
    await db.delete(row)
    await db.commit()
    logging.getLogger(__name__).info(
        "Nova Poshta: dispatch %s, account %s released operation %s, owner=%s confirmed=%s override=%s",
        issue_id,
        actor,
        operation,
        owner,
        confirmed,
        ",".join(overridden) or None,
    )


async def book(db, issue_id, user, body):
    if body.private_recipient:
        raise _refusal(409, "np_contact_dispatch", "Add a private recipient only when issuing the goods.")
    issue = await db.get(StockIssue, issue_id)
    if not issue:
        raise HTTPException(404, "Issue not found")
    row = await db.get(NpBooking, issue_id)
    check_owner(row, user.account_identity)
    if (
        row
        and row.owner == user.account_identity
        and status(row).refused
        and row.operation != str(body.operation)
        and not issue.waybill
    ):
        old = row.operation
        snapshot = row.request_data
        asked = await ask(db, user, body, issue.recipient_phone)
        if snapshot.get("account") != _credential_id(asked.credential):
            raise _refusal(409, "np_original", "Use the same Nova Poshta key as on the original request.")
        props = snapshot["props"]
        since = snapshot.get("first_date", props["DateTime"])
        await verify_no_duplicate(asked.credential, props, since)
        issue, row = await locked(db, issue_id)
        if (
            not row
            or row.operation != old
            or row.owner != asked.owner
            or row.request_data != snapshot
            or row.waybill
            or issue.waybill
            or row.carrier_ref
        ):
            raise conflict()
        await db.delete(row)
        await db.flush()
        record, credential = await reserve(db, issue, user, body, asked)
        record.request_data = {**record.request_data, "first_date": since}
        result = await send_once(db, record, credential)
        if result.refused:
            raise _refusal(409, "np_refused", "Nova Poshta refused the waybill. Check the shipment and try again.")
        return result
    if row:
        if (
            row.owner != user.account_identity
            or row.operation != str(body.operation)
            or key(row.waybill, "np") != key(issue.waybill, "np")
        ):
            raise conflict()
        return status(row)
    if issue.waybill:
        raise conflict()
    asked = await ask(db, user, body, issue.recipient_phone)
    issue, row = await locked(db, issue_id)
    if row:
        if (
            row.owner != user.account_identity
            or row.operation != str(body.operation)
            or key(row.waybill, "np") != key(issue.waybill, "np")
        ):
            raise conflict()
        return status(row)
    record, credential = await reserve(db, issue, user, body, asked)
    result = await send_once(db, record, credential)
    if result.refused:
        raise HTTPException(
            409,
            {"error": "np_refused", "message": "Nova Poshta refused the waybill. Check the shipment and try again."},
        )
    return result


async def attach(db, issue_id, user, body):
    issue = await db.get(StockIssue, issue_id)
    if issue is None:
        raise HTTPException(404, "Issue not found")
    owner = user.account_identity
    row = await db.get(NpBooking, issue_id)
    check_owner(row, owner)
    if row and row.waybill:
        if row.waybill == body.number and row.operation == str(body.operation):
            return status(row)
        raise conflict()
    if row and status(row).needs_check and row.operation != str(body.operation):
        raise _refusal(
            409, "np_pending", "Check the previous waybill and release its reservation before linking another number."
        )
    await check_reports(db, issue, body.number)
    expected = (issue.waybill, row and row.operation, row and row.waybill)
    credential = await key_for(db, owner)
    await db.commit()
    try:
        docs = await np.call(
            credential, "InternetDocument", "getDocumentList", {"IntDocNumber": body.number, "GetFullList": "1"}
        )
        match = [d for d in docs if str(d.get("IntDocNumber")) == body.number]
        if len(match) != 1 or match[0].get("DeletionMark") not in (False, 0, "0"):
            raise _refusal(409, "np_number", "Check the waybill number and its status in Nova Poshta.")
        doc = match[0]
        ref = str(UUID(doc["Ref"]))
        places = int(doc["SeatsAmount"])
        recipient_phone = str(doc["RecipientsPhone"]).lstrip("+")
    except (KeyError, ValueError, AttributeError, TypeError, np.Unavailable):
        raise _refusal(
            502, "np_unavailable", "Nova Poshta did not confirm the data. Check the carrier account before retrying."
        ) from None
    issue, row = await locked(db, issue_id)
    if expected != (issue.waybill, row and row.operation, row and row.waybill) or (row and row.owner != owner):
        raise conflict()
    if recipient_phone != phone(issue):
        raise _refusal(409, "np_phone", "Check the recipient phone against the dispatch note.")
    if await key_for(db, owner) != credential or not 1 <= places <= 1000:
        raise conflict()
    await check_reports(db, issue, body.number)
    if issue.packing and sum(b["count"] for b in issue.packing["groups"]) != places:
        raise _refusal(409, "np_boxes", "The packing differs from the dispatch note. Check the boxes and quantities.")
    if row and not row.waybill and not status(row).refused:
        if doc.get("InfoRegClientBarcodes") != row.operation or row.places != places:
            raise conflict()
    else:
        if row:
            await db.delete(row)
            await db.flush()
        row = NpBooking(
            issue_id=issue.id,
            operation=str(body.operation),
            owner=owner,
            places=places,
            request_data={"attached": True},
        )
        db.add(row)
    return await finish(db, issue, row, ref, body.number)
