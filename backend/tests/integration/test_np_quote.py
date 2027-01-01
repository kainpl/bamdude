from uuid import uuid4

import pytest

from backend.app.services import nova_poshta as np, np_quote as q


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("total", "each", "size", "expected"),
    [
        (0, 0, 100, None),
        (100, 0, 100, "ReceivingWeight"),
        (0, 25, 100, "ReceivingPlace"),
        (0, 0, 35, "ReceivingSize"),
        (0, None, 100, "Unverified"),
    ],
)
async def test_check_both_ends_and_all_places(committing_client, monkeypatch, total, each, size, expected):
    sender = np.Origin(
        name="Home",
        phone="380000000000",
        payer="Sender",
        payment="Cash",
        declared_per_unit=20,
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

    async def mock(secret, model, method, props):
        calls.append(method)
        if method == "getWarehouses":
            incoming = props["Ref"] == str(route.branch)
            limits = {"Width": 100, "Length": 100, "Height": size if incoming else 100}
            return [
                {
                    **props,
                    "WarehouseStatus": "Working",
                    "TotalMaxWeightAllowed": total if incoming else 0,
                    "PlaceMaxWeightAllowed": each if incoming else 0,
                    "ReceivingLimitationsOnDimensions": limits,
                    "SendingLimitationsOnDimensions": limits,
                }
            ]
        assert model == "InternetDocument" and method == "getDocumentPrice"
        assert props["Weight"] == "150" and len(props["OptionsSeat"]) == 5 and props["Cost"] == "10000"
        return [{"Cost": "123.45"}]

    monkeypatch.setattr(np, "call", mock)
    result = await committing_client.post(url + "/quote", json=route.model_dump(mode="json"))
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["volume_g"] == 147000 and data["gross_g"] == 150000
    assert data["issues"] == ([expected] if expected else [])
    assert data["cost_uah"] == (None if expected else "123.45")
    assert calls == ["getWarehouses"] * 2 + ([] if expected else ["getDocumentPrice"])
