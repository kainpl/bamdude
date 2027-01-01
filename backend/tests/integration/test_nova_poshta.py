from uuid import uuid4

import httpx
import pytest

from backend.app.services import nova_poshta as np

ROOT = "/api/v1/nova-poshta"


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
        declared_per_unit=20,
        kind="Warehouse",
        **{k: str(uuid4()) for k in ["sender", "contact", "city", "address"]},
    )
    url = ROOT + "/origins"
    assert (await committing_client.get(url)).json() == {"configured": False, "origins": [], "creation_enabled": False}
    for bad in [[row, row], [dict(row, apiKey="forbidden")], [dict(row, phone="bad")]]:
        assert (await committing_client.put(url, json={"origins": bad})).status_code == 422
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
