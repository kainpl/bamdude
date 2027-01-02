from uuid import uuid4

import httpx
import pytest

from backend.app.api.routes import nova_poshta as routes
from backend.app.services import nova_poshta as np, np_quote as q


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("total", "each", "size", "expected"),
    [
        (0, 0, 100, None),
        (100, 0, 100, "ReceivingWeight"),
        (0, 25, 100, "ReceivingPlace"),
        (0, 0, 35, "ReceivingSize"),
        (0, None, 100, "DestinationUnavailable"),
        (0, 0, 100, "Unverified"),
    ],
)
async def test_check_both_ends_and_all_places(committing_client, monkeypatch, total, each, size, expected):
    sender = np.Origin(
        name="Home",
        phone="380000000000",
        payer="Sender",
        payment="Cash",
        declared_uah=500,
        kind="Warehouse",
        sender=uuid4(),
        contact=uuid4(),
        city=uuid4(),
        address=uuid4(),
    )
    url = "/api/v1/nova-poshta"
    assert (
        await committing_client.put(url + "/origins", json={"origins": [sender.model_dump(mode="json")]})
    ).status_code == 200
    box = {
        "name": "large",
        "count": 5,
        "gross_g": 30000,
        "length_mm": 700,
        "width_mm": 400,
        "height_mm": 420,
        "units": 100,
    }
    route = q.Route(origin="Home", city=uuid4(), branch=uuid4(), units=500, packing={"groups": [box]})
    calls = []
    original = routes.selected_origin
    sessions = []

    async def capture_session(db, user, name):
        sessions.append(db)
        return await original(db, user, name)

    monkeypatch.setattr(routes, "selected_origin", capture_session)

    async def mock(secret, model, method, props):
        assert len(sessions) == 1 and not sessions[0].in_transaction()
        calls.append(method)
        if method == "getWarehouses":
            incoming = props["Ref"] == str(route.branch)
            limits = {"Width": 100, "Length": 100, "Height": size if incoming else 100}
            return [
                {
                    **props,
                    "WarehouseStatus": "Working",
                    "CategoryOfWarehouse": "Postomat" if incoming and expected == "Unverified" else "Branch",
                    "TotalMaxWeightAllowed": total if incoming else 0,
                    "PlaceMaxWeightAllowed": each if incoming else 0,
                    "ReceivingLimitationsOnDimensions": limits,
                    "SendingLimitationsOnDimensions": limits,
                }
            ]
        assert model == "InternetDocument" and method == "getDocumentPrice"
        assert props["Weight"] == "150" and len(props["OptionsSeat"]) == 5 and props["Cost"] == "500"
        return [{"Cost": "123.45"}]

    monkeypatch.setattr(np, "call", mock)
    result = await committing_client.post(url + "/quote", json=route.model_dump(mode="json"))
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["declared_uah"] == 500
    assert data["volume_g"] == 147000 and data["gross_g"] == 150000
    assert data["issues"] == ([expected] if expected else [])
    assert data["cost_uah"] == (None if expected else "123.45")
    assert calls == ["getWarehouses"] * 2 + ([] if expected else ["getDocumentPrice"])


@pytest.mark.asyncio
@pytest.mark.parametrize("assessed,issue", [(500, None), (1500, "AssessmentMismatch"), (None, "RateLimited")])
async def test_total_for_all_places(monkeypatch, assessed, issue):
    sender = np.Origin(
        name="Demo",
        phone="380000000000",
        payer="Sender",
        payment="Cash",
        declared_per_unit=500,
        kind="Warehouse",
        sender=uuid4(),
        contact=uuid4(),
        city=uuid4(),
        address=uuid4(),
    )
    box = {"name": "Box", "count": 3, "units": 50, "gross_g": 6000, "length_mm": 300, "width_mm": 250, "height_mm": 200}
    route = q.Route(origin="Demo", city=uuid4(), branch=uuid4(), units=150, packing={"groups": [box]})
    assert q.measures(route, sender).declared_uah == 500

    async def branch(*args):
        pass

    async def price(secret, model, method, props):
        assert props["Cost"] == "500" and props["SeatsAmount"] == "3"
        if assessed is None:
            raise np.RateLimited
        return [{"Cost": "60", "AssessedCost": assessed}]

    monkeypatch.setattr(q, "check_branch", branch)
    monkeypatch.setattr(np, "call", price)
    result = await q.estimate("fixture", sender, route)
    assert result.issues == ([issue] if issue else [])
    assert result.cost_uah == (None if issue else 60)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,status,again",
    [
        ("getWarehouses", 200, True),
        ("getCounterparties", 429, True),
        ("save", 200, False),
        ("save", 429, False),
        ("getDocumentPrice", 200, True),
        ("getDocumentPrice", 429, True),
    ],
)
async def test_throttle_retry_only_reads(monkeypatch, method, status, again):
    attempts = []

    async def post(self, url, *, json):
        attempts.append(json["calledMethod"])
        return httpx.Response(
            status, json={"success": False, "errors": ["To many requests"]}, request=httpx.Request("POST", url)
        )

    async def sleep(delay):
        assert again and delay == 2

    monkeypatch.setattr(np, "mfa_decrypt", lambda _: "test")
    monkeypatch.setattr(np.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(np.asyncio, "sleep", sleep)
    with pytest.raises(np.Unavailable):
        await np.call("fernet:test", "Address" if method != "save" else "InternetDocument", method, {})
    assert attempts == [method] * (2 if again else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [{"errorCodes": ["20000401501"]}, {"errors": ["Too many requests"]}])
async def test_price_recovers_after_throttle(monkeypatch, failure):
    calls = []

    async def post(self, url, *, json):
        calls.append(json["calledMethod"])
        data = {"success": False, **failure} if len(calls) == 1 else {"success": True, "data": [{"Cost": 17}]}
        return httpx.Response(200, json=data, request=httpx.Request("POST", url))

    async def sleep(delay):
        assert delay == 2

    monkeypatch.setattr(np, "mfa_decrypt", lambda _: "test")
    monkeypatch.setattr(np.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(np.asyncio, "sleep", sleep)
    assert await np.call("fernet:test", "InternetDocument", "getDocumentPrice", {}) == [{"Cost": 17}]
    assert calls == ["getDocumentPrice"] * 2
