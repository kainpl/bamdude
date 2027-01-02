"""Dispatch and carrier reconciliation using synthetic carrier replies only."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import update

from backend.app.core import encryption
from backend.app.models.stock_issue import NpBooking, StockIssue
from backend.app.models.user import User
from backend.app.services import nova_poshta as np, np_booking, np_quote

ROOT = "/api/v1/nova-poshta"
pytestmark = pytest.mark.asyncio


@pytest.fixture
async def parcel(committing_client, db_session, monkeypatch):
    monkeypatch.setattr(encryption, "_fernet_instance", Fernet(Fernet.generate_key()))
    secret = "a" * 32
    assert (await committing_client.put(ROOT + "/key", json={"key": secret})).status_code == 200
    phone = "380000000000"
    origin = np.Origin(
        name="Office",
        sender=uuid4(),
        contact=uuid4(),
        address=uuid4(),
        city=uuid4(),
        phone=phone,
        kind="Warehouse",
        payer="Sender",
        payment="Cash",
        declared_uah=500,
    )
    assert (
        await committing_client.put(ROOT + "/origins", json={"origins": [origin.model_dump(mode="json")]})
    ).status_code == 200
    group = {
        "count": 5,
        "gross_g": 30000,
        "length_mm": 600,
        "width_mm": 400,
        "height_mm": 300,
        "name": "Box",
        "units": 100,
    }
    issue = StockIssue(recipient_phone=phone, units=500, packing={"groups": [group]})
    db_session.add(issue)
    await db_session.commit()
    url = f"{ROOT}/issues/{issue.id}"
    route = np_quote.Route(
        origin="Office", city=uuid4(), branch=uuid4(), packing=issue.packing, units=500, declared_uah=675
    )
    body = {
        "route": route.model_dump(mode="json"),
        "recipient": str(uuid4()),
        "contact": str(uuid4()),
        "operation": str(uuid4()),
        "description": "Synthetic goods",
        "expected_uah": 35,
    }
    doc = {
        "IntDocNumber": "20450000000001",
        "Ref": str(uuid4()),
        "SeatsAmount": 5,
        "RecipientsPhone": phone,
        "DeletionMark": False,
        "InfoRegClientBarcodes": body["operation"],
    }

    p = SimpleNamespace(
        client=committing_client,
        db=db_session,
        issue=issue,
        url=url,
        body=body,
        doc=doc,
        docs=[],
        calls=[],
        secret=secret,
        issues=[],
        save="success",
        offline=False,
        partial=False,
        writer=None,
        remove_origin=False,
        op={"operation": body["operation"]},
    )
    sessions = []

    def observe(original):
        async def run(db, *args, **kwargs):
            sessions.append(db)
            return await original(db, *args, **kwargs)

        return run

    for method in ("ask", "attach", "send_once", "release"):
        monkeypatch.setattr(np_booking, method, observe(getattr(np_booking, method)))

    async def check_free():
        assert sessions and not sessions[-1].in_transaction()
        if p.writer:
            await p.writer(issue.id)

    async def quote(*args):
        await check_free()
        if p.remove_origin:
            await db_session.execute(update(User).values(np_origins=[]))
            await db_session.commit()
        result = np_quote.measures(route, origin)
        result.cost_uah = Decimal("35")
        result.issues = p.issues
        return result

    async def carrier(cipher, model, method, props):
        await check_free()
        p.calls.append(method)
        if method == "getCounterpartyContactPersons":
            if getattr(p, "page_six", False):
                return (
                    [{"Ref": str(uuid4()), "Phones": phone} for _ in range(50)]
                    if int(props["Page"]) < 6
                    else [{"Ref": body["contact"], "Phones": phone}]
                )
            return [{"Ref": body["contact"], "Phones": getattr(p, "contact_phone", phone)}]
        if method == "save":
            assert props["Cost"] == "675"
            assert props["SeatsAmount"] == "5" and props["Weight"] == "150"
            if p.save == "lost":
                raise np.Unavailable
            if p.save == "refused":
                raise np.Rejected(denied=False)
        else:
            assert method == "getDocumentList"
        return [p.doc]

    async def listing(token, model, method, props):
        await check_free()
        assert method == "getDocumentList"
        if p.offline:
            raise np.Unavailable
        return {"data": p.docs, "info": {"totalCount": len(p.docs) + int(p.partial)}}

    monkeypatch.setattr(np_quote, "estimate", quote)
    monkeypatch.setattr(np, "call", carrier)
    monkeypatch.setattr(np, "_response", listing)
    monkeypatch.setenv("BAMDUDE_NP_CREATE", "1")
    return p


async def create(p, save="success"):
    p.save = save
    return await p.client.post(p.url + "/create", json=p.body)


async def attach(p, operation=None):
    return await p.client.post(
        p.url + "/attach", json={"operation": operation or str(uuid4()), "number": p.doc["IntDocNumber"]}
    )


async def change(p, number):
    return await p.client.patch(f"/api/v1/stock-issues/{p.issue.id}", json={"waybill": number})


def error(response, code, status=409):
    assert response.status_code == status, response.text
    assert response.json()["detail"]["error"] == code, response.text


async def test_creation_disabled_by_default(parcel, monkeypatch):
    monkeypatch.delenv("BAMDUDE_NP_CREATE", raising=False)
    assert (await create(parcel)).status_code == 403
    assert not parcel.calls


async def test_create_once(parcel):
    first = await create(parcel)
    assert first.status_code == 200 and first.json()["waybill"] == parcel.doc["IntDocNumber"]
    assert (await create(parcel)).json() == first.json()
    parcel.body["operation"] = str(uuid4())
    error(await create(parcel), "np_current")
    assert parcel.calls.count("save") == 1


async def test_recheck_origin_before_save(parcel):
    parcel.remove_origin = True
    error(await create(parcel), "np_origin")
    assert "save" not in parcel.calls


async def test_clear_then_relink(parcel):
    assert (await attach(parcel)).status_code == 200
    assert (await change(parcel, "20 4500 0000 0001")).status_code == 200
    assert (await parcel.client.get(parcel.url)).json()["waybill"] == parcel.doc["IntDocNumber"]
    assert (await change(parcel, None)).status_code == 200
    assert (await parcel.client.get(parcel.url)).json() is None
    parcel.doc.update(IntDocNumber="20450000000002", Ref=str(uuid4()))
    assert (await attach(parcel)).status_code == 200


async def test_move_link_to_right_note(parcel):
    assert (await attach(parcel)).status_code == 200
    second = StockIssue(recipient_phone=parcel.issue.recipient_phone, units=500, packing=parcel.issue.packing)
    parcel.db.add(second)
    await parcel.db.commit()
    other = SimpleNamespace(**vars(parcel))
    other.url = f"{ROOT}/issues/{second.id}"
    error(await attach(other), "np_used")
    assert (await change(parcel, None)).status_code == 200
    assert (await attach(other)).status_code == 200


async def test_colleague_corrects_and_links(parcel):
    assert (await attach(parcel)).status_code == 200
    await parcel.db.execute(update(NpBooking).values(owner=str(uuid4())))
    await parcel.db.commit()
    error(await parcel.client.get(parcel.url), "np_owner")
    error(await attach(parcel), "np_owner")
    parcel.doc.update(IntDocNumber="20450000000002", Ref=str(uuid4()))
    assert (await change(parcel, parcel.doc["IntDocNumber"])).status_code == 200
    assert (await attach(parcel)).status_code == 200


@pytest.fixture
async def unknown(parcel, monkeypatch):
    result = await create(parcel, "lost")
    assert result.status_code == 200 and result.json()["needs_check"]
    stamp = np_booking.utcnow() + timedelta(minutes=3)
    monkeypatch.setattr(np_booking, "utcnow", lambda: stamp)
    return parcel


async def release(p, confirmed=False):
    return await p.client.post(p.url + "/release", json={**p.op, "confirmed": confirmed})


async def test_lost_cannot_retry_or_edit(unknown):
    error(await unknown.client.post(unknown.url + "/retry", json=unknown.op), "np_current")
    assert (await change(unknown, unknown.doc["IntDocNumber"])).status_code == 409
    unknown.doc["SeatsAmount"] = 2
    error(await attach(unknown, unknown.op["operation"]), "np_boxes")
    unknown.doc["SeatsAmount"] = 5
    assert (await attach(unknown, unknown.op["operation"])).status_code == 200
    assert unknown.calls.count("save") == 1


async def test_cannot_skip_grace_period(parcel):
    await create(parcel, "lost")
    error(await release(parcel, True), "np_wait")


async def test_exact_operation_always_blocks(unknown):
    unknown.docs = [{**unknown.doc, "InfoRegClientBarcodes": "elsewhere"}, unknown.doc]
    unknown.partial = True
    for confirmed in (True, False):
        response = await release(unknown, confirmed)
        error(response, "np_found")
        assert unknown.doc["IntDocNumber"] in response.text
    assert (await unknown.client.get(unknown.url)).json()["needs_check"]


async def check_confirmation(p, code, status=409):
    error(await release(p), code, status)
    assert (await p.client.get(p.url)).json()["needs_check"]
    assert (await release(p, True)).status_code == 204
    assert (await p.client.get(p.url)).json() is None
    assert p.calls.count("save") == 1


async def test_same_phone_needs_confirmation(unknown):
    unknown.docs = [{**unknown.doc, "InfoRegClientBarcodes": "elsewhere"}]
    await check_confirmation(unknown, "np_same_phone")


async def test_old_attempt_needs_confirmation(unknown):
    row = await unknown.db.get(NpBooking, unknown.issue.id)
    row.request_data = {**row.request_data, "first_date": "01.01.2020"}
    await unknown.db.commit()
    await check_confirmation(unknown, "np_window")


async def test_offline_needs_confirmation(unknown):
    unknown.offline = True
    await check_confirmation(unknown, "np_unavailable", 502)


async def replace_key(p, token):
    await p.db.execute(update(User).values(np_secret=np.encrypt(token)))
    await p.db.commit()


async def test_changed_key_needs_confirmation(unknown):
    await replace_key(unknown, "b" * 32)
    await check_confirmation(unknown, "np_original")


async def test_removed_key_needs_confirmation(unknown):
    await unknown.db.execute(update(User).values(np_secret=None))
    await unknown.db.commit()
    await check_confirmation(unknown, "np_original")


async def test_new_key_of_the_same_account_still_finds_the_waybill(unknown):
    await replace_key(unknown, "b" * 32)
    unknown.docs = [unknown.doc]
    error(await release(unknown), "np_original")
    response = await release(unknown, True)
    error(response, "np_found")
    assert unknown.doc["IntDocNumber"] in response.text
    assert (await unknown.client.get(unknown.url)).json()["needs_check"]


async def test_resaved_key_is_still_original(unknown):
    await replace_key(unknown, unknown.secret)
    assert (await release(unknown)).status_code == 204


async def test_ignore_other_phone_formats(unknown):
    unknown.docs = [
        {"IntDocNumber": "20450000000002", "RecipientsPhone": "+48123456789"},
        {"IntDocNumber": "20450000000003"},
    ]
    assert (await release(unknown)).status_code == 204


async def test_crash_before_save(parcel, monkeypatch):
    async def crash(db, row, credential):
        await db.commit()
        return np_booking.status(row)

    monkeypatch.setattr(np_booking, "send_once", crash)
    assert (await create(parcel)).json()["needs_check"]
    stamp = np_booking.utcnow() + timedelta(minutes=3)
    monkeypatch.setattr(np_booking, "utcnow", lambda: stamp)
    assert (await release(parcel)).status_code == 204
    assert "save" not in parcel.calls


@pytest.fixture
async def refused(parcel):
    error(await create(parcel, "refused"), "np_refused")
    assert (await parcel.client.get(parcel.url)).json()["can_retry"]
    parcel.save = "success"
    return parcel


async def test_refused_manual(refused):
    assert (await change(refused, refused.doc["IntDocNumber"])).status_code == 200


async def test_refused_link(refused):
    assert (await attach(refused)).status_code == 200


async def test_refused_retry_same_phone(refused):
    refused.docs = [{**refused.doc, "InfoRegClientBarcodes": "elsewhere"}]
    response = await refused.client.post(refused.url + "/retry", json=refused.op)
    assert response.status_code == 200 and response.json()["operation"] != refused.op["operation"]
    error(await refused.client.post(refused.url + "/retry", json=refused.op), "np_current")
    assert refused.calls.count("save") == 2


async def test_refused_new_operation_same_phone(refused):
    refused.docs = [{**refused.doc, "InfoRegClientBarcodes": "elsewhere"}]
    refused.body["operation"] = str(uuid4())
    assert (await create(refused)).status_code == 200
    assert refused.calls.count("save") == 2


async def test_refused_matching_operation_blocks_retry(refused):
    refused.docs = [refused.doc]
    error(await refused.client.post(refused.url + "/retry", json=refused.op), "np_found")
    assert refused.calls.count("save") == 1


@pytest.mark.parametrize("failure", ["partial", "offline"])
async def test_retry_requires_complete_list(refused, failure):
    setattr(refused, failure, True)
    error(await refused.client.post(refused.url + "/retry", json=refused.op), "np_unavailable", 502)
    assert refused.calls.count("save") == 1


@pytest.mark.parametrize(
    ("problem", "code", "status"),
    [
        ("KeyDenied", "np_key_denied", 409),
        ("OriginUnavailable", "np_unavailable", 502),
        ("DestinationUnavailable", "np_unavailable", 502),
        ("PriceUnavailable", "np_unavailable", 502),
        ("RateLimited", "np_unavailable", 502),
        ("TooHeavy", "np_limits", 409),
    ],
)
async def test_estimate_reason(parcel, problem, code, status):
    parcel.issues = [problem]
    error(await create(parcel), code, status)
    assert "save" not in parcel.calls


async def test_other_operation_needs_release(unknown):
    error(await attach(unknown), "np_pending")
    assert unknown.calls.count("save") == 1


async def test_orphan_has_release_only_and_admin_must_confirm(unknown):
    await unknown.db.execute(update(NpBooking).values(owner=str(uuid4())))
    await unknown.db.commit()
    response = await unknown.client.get(unknown.url)
    assert response.json()["release_only"]
    error(await attach(unknown), "np_owner")
    error(await release(unknown), "np_original")
    unknown.docs = [unknown.doc]
    error(await release(unknown, True), "np_found")
    unknown.docs.clear()
    assert (await release(unknown, True)).status_code == 204
    assert (await unknown.client.get(unknown.url)).json() is None
    assert unknown.calls.count("save") == 1


async def test_regular_user_has_no_access_to_orphan(unknown, monkeypatch):
    await unknown.db.execute(update(NpBooking).values(owner=str(uuid4())))
    await unknown.db.commit()
    monkeypatch.setattr(np_booking.User, "is_admin", property(lambda _: False))
    error(await unknown.client.get(unknown.url), "np_owner")
    error(await release(unknown, True), "np_owner")


@pytest.mark.parametrize("retrying", [False, True])
async def test_earlier_site_report_does_not_block_new_parcel(parcel, retrying):
    from backend.app.models.drukarmy import DrukArmyReport, DrukArmyTake
    from backend.app.models.project import Project

    project = Project(name="Synthetic")
    parcel.db.add(project)
    await parcel.db.flush()
    take = DrukArmyTake(project_id=project.id, request_id=1, da_id=2, asked=520)
    parcel.issue.project_id = project.id
    parcel.db.add(take)
    await parcel.db.flush()
    parcel.db.add(DrukArmyReport(take_id=take.id, known=None, da_id=3, quantity=20, state="there", method="datn"))
    await parcel.db.commit()
    if retrying:
        error(await create(parcel, "refused"), "np_refused")
        parcel.save = "success"
        response = await parcel.client.post(parcel.url + "/retry", json=parcel.op)
    else:
        response = await create(parcel)
    assert response.status_code == 200, response.text


async def test_contact_on_sixth_page_is_not_a_phone_mismatch(parcel):
    parcel.page_six = True
    response = await create(parcel)
    error(response, "np_contact")
    assert "250" not in response.text and "save" not in parcel.calls


async def test_matched_contact_with_different_phone(parcel):
    parcel.contact_phone = "380000000001"
    error(await create(parcel), "np_phone")
    assert "save" not in parcel.calls
