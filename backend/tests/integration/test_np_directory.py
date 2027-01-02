from uuid import uuid4

import httpx
import pytest

from backend.app.services import nova_poshta as np


@pytest.mark.asyncio
async def test_number_targets_one_city_and_text_remains_searchable(monkeypatch):
    city = uuid4()
    branch = uuid4()

    async def read(secret, model, method, props):
        assert method == "getWarehouses"
        assert props == {"WarehouseId": "52", "CityRef": str(city), "Page": "1", "Limit": "50"}
        return [
            {"Ref": str(branch), "Description": "Відділення №52", "CityRef": str(parent)} for parent in (city, uuid4())
        ]

    monkeypatch.setattr(np, "call", read)
    rows = await np.lookup(None, np.DirectoryRequest(kind="branches", parent=city, query="52"))
    assert rows == [np.Entry(ref=branch, name="Відділення №52", city=city)]
    assert np.DirectoryRequest(kind="branches", parent=city, query="вул").request()[2]["FindByString"] == "вул"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["match", "named", "duplicate", "company", "full", "other", "missing", "second"])
async def test_private_recipient_is_a_parent_not_a_contact(monkeypatch, case):
    owner, contact = str(uuid4()), str(uuid4())
    private = {"Ref": owner, "Description": "Приватна особа", "CounterpartyType": "PrivatePerson"}
    person = {"Ref": contact, "Description": "Приклад Тест", "Phones": "380500000000"}
    calls = []

    async def read(secret, model, method, props):
        assert secret == "fixture" and model == "Counterparty"
        calls.append(method)
        if method == "getCounterparties":
            assert props["CounterpartyProperty"] == "Recipient"
            if props["FindByString"] != "Приватна особа":
                return [dict(private, Description="Приклад Тест")] if case == "named" else []
            return [dict(private, CounterpartyType="Organization")] if case == "company" else [private]
        assert method == "getCounterpartyContactPersons" and props["Ref"] == owner
        if case == "duplicate":
            return [person, dict(person, Ref=str(uuid4()))]
        if case == "full":
            return [person] + [dict(person, Description="Other", Ref=str(uuid4())) for _ in range(49)]
        if case == "other":
            return [dict(person, Description="Інша Особа")]
        if case == "missing":
            return []
        return [person]

    monkeypatch.setattr(np, "call", read)
    req = np.DirectoryRequest(kind="recipients", query="приклад тест", page=2 if case == "second" else 1)
    rows = await np.lookup("fixture", req)
    if case in ("named", "match"):
        assert rows == [np.Entry(ref=owner, name="Приклад Тест", phone=person["Phones"] if case == "match" else None)]
    elif case in ("company", "second"):
        assert rows == []
    else:
        assert rows == [np.Entry(ref=owner, name="Приватна особа")]
    assert len(calls) == (1 if case in ("named", "second") else 2 if case == "company" else 4 if case == "full" else 3)
    if case == "match":
        contacts = await np.lookup("fixture", np.DirectoryRequest(kind="contacts", parent=rows[0].ref))
        assert str(contacts[0].ref) == contact and contacts[0].phone == person["Phones"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,status,again",
    [
        ("getWarehouses", 200, True),
        ("getCounterparties", 429, True),
        ("save", 200, False),
        ("save", 429, False),
        ("getDocumentPrice", 200, True),
    ],
)
async def test_throttle_retry_only_reads(monkeypatch, method, status, again):
    attempts = []

    async def post(self, url, *, json):
        attempts.append(json["calledMethod"])
        return httpx.Response(
            status, json={"success": False, "errors": ["Too many requests"]}, request=httpx.Request("POST", url)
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
async def test_private_contact_with_patronymic_on_second_page(monkeypatch):
    owner = uuid4()
    contact = uuid4()
    first = [{"Ref": str(uuid4()), "Description": "Other"} for _ in range(49)] + [{"Ref": "bad", "Description": "Bad"}]

    async def read(secret, model, method, props):
        if method == "getCounterparties":
            if props["FindByString"] == "Приватна особа":
                return [{"Ref": str(owner), "Description": "Приватна особа", "CounterpartyType": "PrivatePerson"}]
            return []
        assert method == "getCounterpartyContactPersons" and "FindByString" not in props
        if props["Page"] == "1":
            return first
        assert props["Page"] == "2"
        return [
            {
                "Ref": str(contact),
                "Description": "Приклад Тест Іванович",
                "FirstName": "Тест",
                "LastName": "Приклад",
                "Phones": "+38 (050) 000-00-00",
            }
        ]

    monkeypatch.setattr(np, "call", read)
    found = await np.lookup(None, np.DirectoryRequest(kind="recipients", query="Приклад Тест"))
    assert found == [np.Entry(ref=owner, name="Приклад Тест", phone="380500000000")]
    page = await np.lookup_page(None, np.DirectoryRequest(kind="contacts", parent=owner))
    assert len(page.entries) == 49 and page.has_more
    picked = await np.lookup_page(None, np.DirectoryRequest(kind="contacts", parent=owner, query="0500000000"))
    assert [p.ref for p in picked.entries] == [contact] and not picked.has_more
    wrong = await np.lookup_page(None, np.DirectoryRequest(kind="contacts", parent=owner, query="0500000001"))
    assert not wrong.entries


@pytest.mark.asyncio
async def test_picker_and_phone_lookup_keep_every_contact_on_long_page(monkeypatch):
    parent = uuid4()
    rows = [{"Ref": str(uuid4()), "Description": f"Contact {index}"} for index in range(100)]
    rows[59]["Phones"] = "380500000000"

    async def read(secret, model, method, props):
        assert method == "getCounterpartyContactPersons"
        return rows if props["Page"] == "1" else []

    monkeypatch.setattr(np, "call", read)
    req = np.DirectoryRequest(kind="contacts", parent=parent)
    page = await np.lookup_page(None, req)
    assert len(page.entries) == 100 and page.has_more
    assert str(page.entries[59].ref) == rows[59]["Ref"]
    req.query = "0500000000"
    found = await np.lookup_page(None, req)
    assert found.entries == [page.entries[59]] and not found.has_more


@pytest.mark.parametrize("case", ["match", "new_phone", "lost", "ambiguous", "unknown"])
@pytest.mark.asyncio
async def test_private_recipient_reconciles_once(monkeypatch, case):
    parent, person = str(uuid4()), str(uuid4())
    phone = "380500000000"
    row = {"Ref": person, "FirstName": "Тест", "LastName": "Зразок", "Phones": phone}
    writes = []

    async def carrier(key, model, method, props):
        if method == "getCounterparties":
            return [{"Ref": parent, "CounterpartyType": "PrivatePerson"}]
        if method == "getCounterpartyContactPersons":
            assert props["Ref"] == parent
            if case == "ambiguous":
                return [row, {**row, "Ref": str(uuid4())}]
            if case == "match" or (writes and case == "lost"):
                return [row]
            return [{**row, "Ref": str(uuid4()), "Phones": "380500000001"}]
        assert (model, method) == ("CounterpartyGeneral", "save")
        assert props["MiddleName"] == "" and props["CounterpartyType"] == "PrivatePerson"
        writes.append(method)
        if case == "new_phone":
            return [{"Ref": parent, "ContactPerson": {"success": True, "data": [{"Ref": person}]}}]
        raise np.Unavailable

    monkeypatch.setattr(np, "call", carrier)
    assert np.private_name("Latin Name") is None
    name = np.private_name("Зразок Тест")
    if case in ("ambiguous", "unknown"):
        with pytest.raises(np.Unavailable):
            await np.ensure_private(None, name, phone)
    else:
        assert await np.ensure_private(None, name, phone) == (parent, person)
    assert len(writes) == (0 if case in ("match", "ambiguous") else 1)
