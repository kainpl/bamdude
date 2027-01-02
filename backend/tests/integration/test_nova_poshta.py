from uuid import uuid4

import httpx
import pytest

from backend.app.services import nova_poshta as np

ROOT = "/api/v1/nova-poshta"


@pytest.mark.asyncio
async def test_check_saved_key(committing_client, monkeypatch):
    from cryptography.fernet import Fernet

    from backend.app.core import encryption
    from backend.tests.integration.test_library_folder_ownership import _make_user

    client = committing_client
    url = ROOT + "/key/check"
    monkeypatch.setattr(encryption, "_fernet_instance", Fernet(Fernet.generate_key()))
    key = uuid4().hex
    assert (await client.post(url)).json()["status"] == "missing"
    assert (await client.put(ROOT + "/key", json={"key": key})).is_success
    other, _ = await _make_user(client, username="other", permissions=["orders:read", "orders:update", "stock:move"])
    reader, _ = await _make_user(client, username="readonly", permissions=["orders:read"])
    assert (await client.post(url, headers=other)).json()["status"] == "missing"
    assert (await client.post(url, headers=reader)).status_code == 403
    calls = []

    async def carrier(self, method, endpoint, **kwargs):
        assert method == "POST" and str(endpoint) == "https://api.novaposhta.ua/v2.0/json/"
        calls.append(kwargs["json"])
        return httpx.Response(
            200,
            json={
                "success": True,
                "info": {"totalCount": "68"},
                "data": [{"Ref": str(uuid4()), "Description": "PRIVATE", "secret": key} for _ in range(50)],
            },
            request=httpx.Request("POST", endpoint),
        )

    monkeypatch.setattr(httpx.AsyncClient, "request", carrier)
    # Use the ASGI client's original request implementation, only the carrier should be mocked.
    result = await client.send(client.build_request("POST", url, json={"key": "ignored"}))
    assert result.json() == {"status": "ok", "senders": 68, "at_least": False}
    assert result.headers["cache-control"] == "no-store"
    assert calls == [
        {
            "apiKey": key,
            "modelName": "Counterparty",
            "calledMethod": "getCounterparties",
            "methodProperties": {"Page": "1", "Limit": "50", "CounterpartyProperty": "Sender"},
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "reply", "expected"),
    [
        (200, {"success": True, "data": []}, "ok"),
        (200, {"success": True, "data": [{}] * 50}, "ok"),
        (200, {"success": False, "errors": ["API key expired"]}, "denied"),
        (200, {"success": False, "errors": ["PRIVATE"]}, "refused"),
        (200, {"success": True, "data": "PRIVATE"}, "unavailable"),
        (403, {}, "denied"),
        (429, {}, "unavailable"),
        (500, {}, "unavailable"),
        (0, {}, "unavailable"),
    ],
)
async def test_check_result(monkeypatch, code, reply, expected):
    async def carrier(self, url, *, json):
        if not code:
            raise httpx.ReadTimeout("PRIVATE")
        return httpx.Response(code, json=reply, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", carrier)
    monkeypatch.setattr(np, "mfa_decrypt", lambda _: "PRIVATE")
    assert (await np.check_key("not-encrypted")).status == "unreadable"
    result = await np.check_key("fernet:fake")
    assert result.status == expected and "PRIVATE" not in result.model_dump_json()
    assert result.senders == (len(reply["data"]) if expected == "ok" else None)
    assert result.at_least is (result.senders == 50)


@pytest.mark.asyncio
async def test_private_key(committing_client, monkeypatch, db_session):
    from cryptography.fernet import Fernet
    from sqlalchemy import select

    from backend.app.core import encryption
    from backend.app.models.user import User

    key = "a16" + "b" * 29
    url = ROOT + "/key"
    monkeypatch.setattr(encryption, "_fernet_instance", Fernet(Fernet.generate_key()))
    response = await committing_client.put(url, json={"key": key})
    assert response.json() == {"configured": True}
    ciphertext = await db_session.scalar(select(User.np_secret).where(User.username == "test_admin"))
    assert ciphertext != key and np._key(ciphertext) == key
    data = await committing_client.get(ROOT + "/origins")
    assert data.json()["configured"] and key not in data.text and ciphertext not in data.text
    monkeypatch.setattr(np, "mfa_encrypt", lambda x: x)
    assert (await committing_client.put(url, json={"key": key})).status_code == 503
    bad = await committing_client.put(url, json={"key": key + " "})
    assert bad.status_code == 422 and key not in bad.text
    assert (await committing_client.delete(url)).json() == {"configured": False}
    assert not (await committing_client.get(ROOT + "/origins")).json()["configured"]


@pytest.mark.asyncio
async def test_personal_origins(committing_client, monkeypatch):
    row = dict(
        name="Home",
        phone="380000000000",
        payer="Sender",
        payment="Cash",
        declared_uah=20,
        kind="Warehouse",
        **{k: str(uuid4()) for k in ["sender", "contact", "city", "address"]},
    )
    url = ROOT + "/origins"
    assert (await committing_client.get(url)).json() == {
        "configured": False,
        "origins": [],
        "creation_enabled": False,
    }
    for bad in [[row, row], [dict(row, apiKey="forbidden")], [dict(row, phone="bad")]]:
        assert (await committing_client.put(url, json={"origins": bad})).status_code == 422
    legacy = dict(row)
    legacy["declared_per_unit"] = legacy.pop("declared_uah")
    assert (await committing_client.put(url, json={"origins": [legacy]})).json()["origins"] == [row]
    rows = [row, dict(row, name="Office", kind="Doors")]
    assert (await committing_client.put(url, json={"origins": rows})).status_code == 200
    result = await committing_client.get(url)
    assert result.json()["origins"] == rows
    assert result.headers["cache-control"] == "no-store"
    assert (await committing_client.post(ROOT + "/directory", json={"kind": "branches"})).status_code == 422


@pytest.mark.asyncio
async def test_never_expose_key_or_auto_select(monkeypatch):
    key = "syntheticForTest"
    monkeypatch.setattr(np, "mfa_decrypt", lambda _: key)
    identity = "fernet:fake"
    city = uuid4()
    request = np.DirectoryRequest(kind="branches", parent=city)

    async def post(self, url, *, json):
        assert url == "https://api.novaposhta.ua/v2.0/json/"
        assert json["apiKey"] == key and json["calledMethod"] == "getWarehouses"
        assert json["methodProperties"]["CityRef"] == str(city)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [
                    {"Ref": str(uuid4()), "Description": "Branch", "CityRef": str(c), "extra": key}
                    for c in (city, city, uuid4())
                ],
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    rows = await np.lookup(identity, request)
    assert len(rows) == 2 and key not in str(rows)

    async def reject(self, url, *, json):
        return httpx.Response(200, json={"success": False, "errors": [key]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", reject)
    with pytest.raises(np.Unavailable) as caught:
        await np.lookup(identity, request)
    assert key not in str(caught.value)


@pytest.mark.asyncio
async def test_rotation_retains_key_on_incompatible_contact_and_outage(committing_client, monkeypatch):
    from cryptography.fernet import Fernet

    from backend.app.core import encryption

    monkeypatch.setattr(encryption, "_fernet_instance", Fernet(Fernet.generate_key()))
    url = ROOT + "/key"
    old, new = uuid4().hex, uuid4().hex
    origin = dict(
        name="Depot",
        phone="380000000000",
        payer="Sender",
        payment="Cash",
        declared_uah=1,
        kind="Doors",
        **{k: str(uuid4()) for k in ["sender", "contact", "city", "address"]},
    )
    client = committing_client
    assert (await client.put(url, json={"key": old})).is_success
    assert (await client.put(ROOT + "/origins", json={"origins": [origin]})).is_success
    seen = []

    async def sender(self, endpoint, *, json):
        seen.append(json["apiKey"])
        method = json["calledMethod"]
        if mode == "down" and seen[-1] == new:
            raise httpx.ConnectTimeout("test")
        if method == "getCounterparties":
            assert "FindByString" not in json["methodProperties"]
            data = [{"Ref": origin["sender"], "Description": "Person"}]
        elif method == "getCounterpartyContactPersons":
            data = [
                {
                    "Ref": origin["contact"],
                    "FirstName": "Person",
                    "Phones": "380000000001" if mode == "wrong" else origin["phone"],
                }
            ]
        else:
            assert method == "getCounterpartyAddresses"
            data = [{"Ref": origin["address"], "Description": "Street", "CityRef": origin["city"]}]
        return httpx.Response(200, json={"success": True, "data": data}, request=httpx.Request("POST", endpoint))

    monkeypatch.setattr(httpx.AsyncClient, "post", sender)
    for case, code in [("wrong", 409), ("down", 503), ("ok", 200)]:
        mode = case
        response = await client.request("PUT", url, json={"key": new})
        assert response.status_code == code and new not in response.text and old not in response.text
        await client.request("POST", url + "/check")
        assert seen[-1] == (new if code == 200 else old)
        assert (await client.get(ROOT + "/origins")).json()["origins"] == [origin]


@pytest.mark.asyncio
async def test_replacement_checks_second_directory_pages(monkeypatch):
    sender, contact, city, address = [uuid4() for _ in range(4)]
    origin = np.Origin(
        name="Demo",
        phone="380000000000",
        payer="Sender",
        payment="Cash",
        declared_uah=500,
        kind="Doors",
        sender=sender,
        contact=contact,
        city=city,
        address=address,
    )
    seen = []

    async def read(secret, model, method, props):
        seen.append((method, props["Page"]))
        if props["Page"] == "1":
            return [{"Ref": str(uuid4()), "Description": "Unrelated"} for _ in range(50)]
        assert props["Page"] == "2"
        ref = {
            "getCounterparties": sender,
            "getCounterpartyContactPersons": contact,
            "getCounterpartyAddresses": address,
        }[method]
        return [{"Ref": str(ref), "Description": "Example", "CityRef": str(city)}]

    monkeypatch.setattr(np, "call", read)
    assert await np.verify_replacement("test", [origin])
    assert len(seen) == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["replace_key", "check_key", "directory"])
async def test_no_transaction_is_open_while_the_carrier_answers(db_session, monkeypatch, door):
    """A slow carrier would otherwise hold SQLite's one writer for as long as it takes to answer."""
    from types import SimpleNamespace

    from backend.app.api.routes import nova_poshta as routes
    from backend.app.models.user import User

    user = User(username="shipper", password_hash="-", np_secret="fernet:saved", np_origins=[])
    db_session.add(user)
    await db_session.commit()
    asked = []

    async def response(key, model, method, props):
        asked.append(db_session.in_transaction())
        return {"data": [{"Ref": str(uuid4()), "Description": "Example"}]}

    async def body():
        return {"key": uuid4().hex}

    monkeypatch.setattr(np, "_response", response)
    monkeypatch.setattr(np, "mfa_decrypt", lambda _: "test")
    monkeypatch.setattr(np, "mfa_encrypt", lambda _: "fernet:new")
    if door == "replace_key":
        request = SimpleNamespace(headers={"content-type": "application/json"}, json=body)
        assert await routes.replace_key(request, user, db_session) == {"configured": True}
    elif door == "check_key":
        assert (await routes.check_key(user, db_session)).status == "ok"
    else:
        assert len(await routes.directory(np.DirectoryRequest(kind="senders"), user, db_session)) == 1
    assert asked and not any(asked)
