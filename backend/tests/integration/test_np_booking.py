from decimal import Decimal
from uuid import uuid4

import pytest

from backend.app.models.stock_issue import StockIssue
from backend.app.services import nova_poshta as np, np_quote

ROOT = "/api/v1/nova-poshta"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        "success",
        "unknown",
        "refused",
        "refused_duplicate",
        "refused_partial",
        "refused_missing",
        "refused_manual",
        "refused_link",
        "origin_removed",
    ],
)
async def test_no_retry_after_timeout(committing_client, db_session, monkeypatch, outcome):
    lost = outcome == "unknown"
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
    calls = []
    from backend.app.services import np_booking

    sessions = []

    def observe(original):
        async def run(db, *args):
            sessions.append(db)
            return await original(db, *args)

        return run

    for method in ("ask", "attach", "send_once"):
        monkeypatch.setattr(np_booking, method, observe(getattr(np_booking, method)))

    async def quote(*args):
        assert sessions and not sessions[-1].in_transaction()
        if outcome == "origin_removed":
            from sqlalchemy import update

            from backend.app.models.user import User

            await db_session.execute(update(User).values(np_origins=[]))
            await db_session.commit()
        result = np_quote.measures(route, origin)
        result.cost_uah = Decimal("35")
        return result

    async def mock(secret, model, method, props):
        assert sessions and not sessions[-1].in_transaction()
        calls.append(method)
        if method == "getCounterpartyContactPersons":
            return [{"Ref": body["contact"], "Phones": phone}]
        if method == "save":
            assert props["Cost"] == "675"
            assert props["SeatsAmount"] == "5" and props["Weight"] == "150"
            if lost:
                raise np.Unavailable
            if outcome.startswith("refused") and calls.count("save") == 1:
                raise np.Rejected(denied=False)
        else:
            assert method == "getDocumentList"
        return [doc]

    monkeypatch.setattr(np_quote, "estimate", quote)
    monkeypatch.setattr(np, "call", mock)
    monkeypatch.delenv("BAMDUDE_NP_CREATE", raising=False)
    assert (await committing_client.post(url + "/create", json=body)).status_code == 403
    monkeypatch.setenv("BAMDUDE_NP_CREATE", "1")
    first = await committing_client.post(url + "/create", json=body)
    if outcome == "origin_removed":
        assert first.status_code == 409 and "save" not in calls
        assert (await committing_client.get(url)).json() is None
        return
    if outcome.startswith("refused"):
        assert first.status_code == 409 and "np_refused" in first.text
        state = (await committing_client.get(url)).json()
        assert state["refused"] and state["can_retry"] and not state["needs_check"]
        if outcome == "refused_manual":
            assert (
                await committing_client.patch(f"/api/v1/stock-issues/{issue.id}", json={"waybill": doc["IntDocNumber"]})
            ).status_code == 200
        elif outcome == "refused_link":
            confirm = {"operation": str(uuid4()), "number": doc["IntDocNumber"]}
            assert (await committing_client.post(url + "/attach", json=confirm)).status_code == 200
        else:

            async def listing(key, model, method, props):
                assert method == "getDocumentList" and not sessions[-1].in_transaction()
                if outcome == "refused_missing":
                    raise np.Unavailable
                docs = [doc] if outcome == "refused_duplicate" else []
                return {"data": docs, "info": {"totalCount": 1 if outcome == "refused_partial" else len(docs)}}

            monkeypatch.setattr(np, "_key", lambda _: "mock")
            monkeypatch.setattr(np, "_response", listing)
            req = {"operation": body["operation"]}
            again = await committing_client.post(url + "/retry", json=req)
            if outcome == "refused":
                assert again.status_code == 200 and again.json()["waybill"] == doc["IntDocNumber"]
                assert again.json()["operation"] != body["operation"]
            else:
                assert again.status_code == 409
            assert (await committing_client.post(url + "/retry", json=req)).status_code == 409
        assert calls.count("save") == (2 if outcome == "refused" else 1)
        return
    assert first.status_code == 200, first.text
    assert first.json()["needs_check"] == lost
    assert (await committing_client.post(url + "/create", json=body)).json() == first.json()
    assert (await committing_client.post(url + "/create", json={**body, "operation": str(uuid4())})).status_code == 409
    assert calls.count("save") == 1
    if lost:
        assert (await committing_client.post(url + "/retry", json={"operation": body["operation"]})).status_code == 409
        assert (
            await committing_client.patch(f"/api/v1/stock-issues/{issue.id}", json={"waybill": doc["IntDocNumber"]})
        ).status_code == 409
        confirm = {"operation": body["operation"], "number": doc["IntDocNumber"]}
        doc["SeatsAmount"] = 2
        assert (await committing_client.post(url + "/attach", json=confirm)).status_code == 409
        doc["SeatsAmount"] = 5
        assert (await committing_client.post(url + "/attach", json=confirm)).status_code == 200
    assert (await committing_client.get(url)).json()["waybill"] == doc["IntDocNumber"]
