"""UA JSON 2.0. Only configured users may initiate a directory lookup."""

import asyncio
from typing import Any, Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.core.encryption import mfa_decrypt, mfa_encrypt


class Origin(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    sender: UUID
    contact: UUID
    phone: str = Field(pattern=r"^380[0-9]{9}$")
    city: UUID
    address: UUID
    kind: Literal["Warehouse", "Doors"]
    payer: Literal["Sender", "Recipient"]
    payment: Literal["Cash", "NonCash"]
    declared_per_unit: int = Field(ge=1, le=1000000, strict=True)


class Origins(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # First entry is the default for a new parcel.
    origins: list[Origin] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def unique_names(self):
        if len({o.name.casefold() for o in self.origins}) != len(self.origins):
            raise ValueError("Give each shipping origin a distinct name.")
        return self


class DirectoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["recipients", "senders", "contacts", "cities", "branches", "addresses"]
    parent: UUID | None = None
    query: str = Field("", max_length=100)
    page: int = Field(1, ge=1, le=1000)

    def request(self):
        props = {"Page": str(self.page), "Limit": "50"}
        if self.query and self.kind not in ("senders", "contacts", "addresses"):
            props["FindByString"] = self.query
        if self.kind == "recipients":
            if len(self.query.strip()) < 2:
                raise ValueError
            return "Counterparty", "getCounterparties", {**props, "CounterpartyProperty": "Recipient"}
        if self.kind == "senders":
            return "Counterparty", "getCounterparties", {**props, "CounterpartyProperty": "Sender"}
        if self.kind == "cities":
            if len(self.query) < 2:
                raise ValueError
            return "Address", "getCities", props
        if self.parent is None:
            raise ValueError
        if self.kind == "branches":
            if self.query.isascii() and self.query.isdecimal():
                # FindByString also matches street numbers and can fill the first page.
                props["WarehouseId"] = props.pop("FindByString")
            return "Address", "getWarehouses", {**props, "CityRef": str(self.parent)}
        method = "getCounterpartyContactPersons" if self.kind == "contacts" else "getCounterpartyAddresses"
        return "Counterparty", method, {**props, "Ref": str(self.parent)}


class Entry(BaseModel):
    ref: UUID
    name: str
    city: UUID | None = None
    phone: str | None = None


class Unavailable(Exception):
    """Never propagate a response body, phone, or credential."""


def encrypt(key: str) -> str:
    encrypted = mfa_encrypt(key)
    if not encrypted.startswith("fernet:") or encrypted == key:
        raise Unavailable
    return encrypted


def _key(ciphertext: str | None) -> str:
    if not ciphertext or not ciphertext.startswith("fernet:"):
        raise Unavailable
    try:
        return mfa_decrypt(ciphertext)
    except (RuntimeError, ValueError):
        raise Unavailable from None


class KeyCheck(BaseModel):
    status: Literal["ok", "missing", "unreadable", "denied", "refused", "unavailable"]
    senders: int | None = None
    at_least: bool = False


class Rejected(Unavailable):
    def __init__(self, *, denied: bool):
        super().__init__()
        self.denied = denied


class _DirectoryBusy(Unavailable):
    pass


async def _response(key: str, model: str, method: str, props: dict[str, Any]) -> dict:
    if not key:
        raise Unavailable
    try:
        async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False) as client:
            response = await client.post(
                "https://api.novaposhta.ua/v2.0/json/",
                json={"apiKey": key, "modelName": model, "calledMethod": method, "methodProperties": props},
            )
            directory = method in {"getWarehouses", "getCities", "getCounterparties", "getCounterpartyContactPersons"}
            if directory and response.status_code == 429:
                raise _DirectoryBusy
            if response.status_code in (401, 403):
                raise Rejected(denied=True)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and (data.get("success") is False or data.get("errors")):
                errors = data.get("errors")
                if (
                    directory
                    and isinstance(errors, list)
                    and any(isinstance(e, str) and "too many requests" in e.casefold() for e in errors)
                ):
                    raise _DirectoryBusy
                denied = isinstance(errors, list) and any(
                    isinstance(error, str)
                    and error.strip(" .").lower()
                    in {
                        "api key expired",
                        "api key is expired",
                        "api key invalid",
                        "api key is invalid",
                        "invalid api key",
                        "api key not found",
                        "api key is not valid",
                    }
                    for error in errors
                )
                raise Rejected(denied=denied)
            if (
                isinstance(data, dict)
                and data.get("success") is True
                and not data.get("errors")
                and isinstance(data.get("data"), list)
                and all(isinstance(row, dict) for row in data["data"])
            ):
                return data
    except (httpx.HTTPError, ValueError):
        pass
    raise Unavailable


async def call(ciphertext: str | None, model: str, method: str, props: dict[str, Any]) -> list[dict]:
    key = _key(ciphertext)
    try:
        return (await _response(key, model, method, props))["data"]
    except _DirectoryBusy:
        # One retry for throttled directory reads only. Never replay a document save.
        await asyncio.sleep(2)
        return (await _response(key, model, method, props))["data"]


async def check_key(ciphertext: str | None) -> KeyCheck:
    if not ciphertext:
        return KeyCheck(status="missing")
    try:
        key = _key(ciphertext)
    except Unavailable:
        return KeyCheck(status="unreadable")
    try:
        result = await _response(key, *DirectoryRequest(kind="senders").request())
    except Rejected as exc:
        return KeyCheck(status="denied" if exc.denied else "refused")
    except Unavailable:
        return KeyCheck(status="unavailable")

    # A page may be capped. Never send the directory or provider messages to the client.
    count = len(result["data"])
    info = result.get("info")
    total = info.get("totalCount") if isinstance(info, dict) else None
    if isinstance(total, str) and total.isascii() and total.isdigit() and len(total) <= 9:
        total = int(total)
    if type(total) is int and count <= total <= 999_999_999:
        return KeyCheck(status="ok", senders=total)
    return KeyCheck(status="ok", senders=count, at_least=count >= 50)


def _name(value: str) -> str:
    return " ".join(value.casefold().replace("’", "'").replace("ʼ", "'").split())


async def _private_recipient(ciphertext: str | None, name: str) -> list[Entry]:
    # Private contacts belong to one counterparty. The client still selects a
    # separate contact by phone, and booking verifies that pair with the carrier.
    private = DirectoryRequest(kind="recipients", query="Приватна особа")
    owners = await call(ciphertext, *private.request())
    if len(owners) != 1 or owners[0].get("CounterpartyType") != "PrivatePerson":
        return []
    try:
        owner = Entry(ref=owners[0]["Ref"], name=owners[0].get("Description") or owners[0].get("DescriptionUA"))
    except (KeyError, ValueError):
        return []
    if _name(owner.name) != _name(private.query):
        return []
    contacts = await lookup(ciphertext, DirectoryRequest(kind="contacts", parent=owner.ref))
    matches = [person for person in contacts if _name(person.name) == _name(name) and person.phone]
    if len(contacts) < 50 and len(matches) == 1:
        return [Entry(ref=owner.ref, name=matches[0].name)]
    return [owner]


async def lookup(ciphertext: str | None, request: DirectoryRequest) -> list[Entry]:
    rows = await call(ciphertext, *request.request())
    if (
        not rows
        and request.kind == "recipients"
        and request.page == 1
        and len(request.query.split()) >= 2
        and _name(request.query) != "приватна особа"
    ):
        return await _private_recipient(ciphertext, request.query)
    result = []
    for row in rows[:50]:
        try:
            title = row.get("Description") or row.get("DescriptionUA")
            if not title and request.kind in ("senders", "contacts"):
                title = " ".join(str(row.get(field) or "") for field in ("LastName", "FirstName", "MiddleName")).strip()
            if not title:
                continue
            if request.kind == "cities":
                title = ", ".join(
                    filter(None, [title, row.get("AreaDescription"), row.get("SettlementTypeDescription")])
                )
            entry = Entry(ref=row["Ref"], name=title, city=row.get("CityRef") or None)
            if request.kind == "contacts":
                number = str(row.get("Phones") or row.get("Phone") or "").strip().removeprefix("+")
                if len(number) == 12 and number.startswith("380") and number.isascii() and number.isdigit():
                    entry.phone = number
            if request.kind == "branches" and entry.city != request.parent:
                continue
            result.append(entry)
        except (KeyError, ValueError, TypeError):
            continue
    return result


async def verify_replacement(encrypted: str, origins: list[Origin]) -> bool:
    """Verify before writing. An incomplete directory must not orphan saved origins."""
    senders = await lookup(encrypted, DirectoryRequest(kind="senders"))
    if not senders:
        return False
    contacts = {}
    addresses = {}
    for origin in origins:
        if not any(sender.ref == origin.sender for sender in senders):
            return False
        if origin.sender not in contacts:
            contacts[origin.sender] = await lookup(encrypted, DirectoryRequest(kind="contacts", parent=origin.sender))
        if not any(
            c.ref == origin.contact and (not c.phone or c.phone == origin.phone) for c in contacts[origin.sender]
        ):
            return False
        # Public warehouses are independent of the sender. Door addresses belong to that account.
        if origin.kind == "Doors":
            if origin.sender not in addresses:
                addresses[origin.sender] = await lookup(
                    encrypted, DirectoryRequest(kind="addresses", parent=origin.sender)
                )
            if not any(a.ref == origin.address and a.city == origin.city for a in addresses[origin.sender]):
                return False
    return True
