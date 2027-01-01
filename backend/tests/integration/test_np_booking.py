from decimal import Decimal
from uuid import uuid4

import pytest

from backend.app.models.stock_issue import StockIssue
from backend.app.services import nova_poshta as np, np_quote

ROOT = "/api/v1/nova-poshta"


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [True, False])
async def test_no_retry_after_timeout(committing_client, db_session, monkeypatch, lost):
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
        declared_per_unit=4,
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
    route = np_quote.Route(origin="Office", city=uuid4(), branch=uuid4(), packing=issue.packing, units=500)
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
    calls = []

    async def quote(*args):
        result = np_quote.measures(route, origin)
        result.cost_uah = Decimal("35")
        return result

    async def mock(secret, model, method, props):
        calls.append(method)
        if method == "getCounterpartyContactPersons":
            return [{"Ref": body["contact"], "Phones": phone}]
        if method == "save":
            assert props["SeatsAmount"] == "5" and props["Weight"] == "150"
            if lost:
                raise np.Unavailable
        else:
            assert method == "getDocumentList"
        return [doc]

    monkeypatch.setattr(np_quote, "estimate", quote)
    monkeypatch.setattr(np, "call", mock)
    monkeypatch.delenv("BAMDUDE_NP_CREATE", raising=False)
    assert (await committing_client.post(url + "/create", json=body)).status_code == 403
    monkeypatch.setenv("BAMDUDE_NP_CREATE", "1")
    first = await committing_client.post(url + "/create", json=body)
    assert first.status_code == 200, first.text
    assert first.json()["needs_check"] == lost
    assert (await committing_client.post(url + "/create", json=body)).json() == first.json()
    assert (await committing_client.post(url + "/create", json={**body, "operation": str(uuid4())})).status_code == 409
    assert calls.count("save") == 1
    if lost:
        confirm = {"operation": body["operation"], "number": doc["IntDocNumber"]}
        doc["SeatsAmount"] = 2
        assert (await committing_client.post(url + "/attach", json=confirm)).status_code == 409
        doc["SeatsAmount"] = 5
        assert (await committing_client.post(url + "/attach", json=confirm)).status_code == 200
    assert (await committing_client.get(url)).json()["waybill"] == doc["IntDocNumber"]
    tracking = url + "/tracking"
    assert (await committing_client.get(tracking)).json()["sender_kopecks"] is None
    item = {"Number": doc["IntDocNumber"], "StatusCode": "9", "Status": "Delivered", "PayerType": "Recipient"}

    async def tracking_call(secret, model, method, props):
        assert model == "TrackingDocument" and method == "getStatusDocuments"
        return [item]

    monkeypatch.setattr(np, "call", tracking_call)
    result = (await committing_client.post(tracking)).json()
    assert result["payer"] == "Recipient" and result["sender_kopecks"] is None
    item["Number"] = "20450000000002"
    assert (await committing_client.post(tracking)).status_code == 502
    assert (await committing_client.get(tracking)).json() == result
    for amount, expected in [("0", 0), ("124.07", 12407), ("124.07", 12407), (None, None)]:
        updated = await committing_client.put(
            url + "/expense", json={"operation": body["operation"], "paid_uah": amount}
        )
        assert updated.json()["sender_kopecks"] == expected
    assert (
        await committing_client.patch(f"/api/v1/stock-issues/{issue.id}", json={"waybill": "invalid"})
    ).status_code == 409
