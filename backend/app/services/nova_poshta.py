"""UA JSON 2.0. Only configured users may initiate a directory lookup."""

import asyncio
import re
from typing import Any, Literal
from uuid import UUID

import httpx
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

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
    # Existing profiles stored the entered amount under the old JSON key.
    declared_uah: int = Field(
        ge=1, le=1000000, strict=True, validation_alias=AliasChoices("declared_uah", "declared_per_unit")
    )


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


class DirectoryPage(BaseModel):
    entries: list[Entry]
    has_more: bool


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


class RateLimited(Unavailable):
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
            if response.status_code == 429 and method != "save":
                raise RateLimited
            if response.status_code in (401, 403) and method != "save":
                raise Rejected(denied=True)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and (data.get("success") is False or data.get("errors")):
                if method == "save" and (data.get("success") is not False or data.get("data")):
                    raise Unavailable
                errors = data.get("errors")
                codes = data.get("errorCodes")
                if method != "save" and (
                    isinstance(codes, list)
                    and any(str(code) == "20000401501" for code in codes)
                    or isinstance(errors, list)
                    and any(
                        isinstance(e, str) and e.strip(" .").casefold() in {"to many requests", "too many requests"}
                        for e in errors
                    )
                ):
                    raise RateLimited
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
    except RateLimited:
        if method not in {
            "getWarehouses",
            "getCities",
            "getCounterparties",
            "getCounterpartyContactPersons",
            "getCounterpartyAddresses",
            "getDocumentPrice",
        }:
            raise
        # One retry for throttled directory and price reads only. Never replay a document save.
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


def contact_phone(row):
    number = str(row.get("Phones") or row.get("Phone") or "").strip()
    number = number.translate(str.maketrans("", "", "+() -"))
    if len(number) == 10 and number.startswith("0"):
        number = "38" + number
    if len(number) == 12 and number.startswith("380") and number.isascii() and number.isdigit():
        return number
    return None


async def contact_pages(ciphertext, parent, *, limit=5):
    """Read a bounded number of pages. A repeated full page never proves uniqueness."""
    seen = set()
    for page in range(1, limit + 1):
        req = DirectoryRequest(kind="contacts", parent=parent, page=page)
        rows = await call(ciphertext, *req.request())
        refs = {str(row.get("Ref")) for row in rows}
        if seen.intersection(refs):
            return
        yield rows, len(rows) < 50
        if len(rows) < 50:
            return
        seen.update(refs)


async def _private_recipient(ciphertext, name):
    private = DirectoryRequest(kind="recipients", query="Приватна особа")
    owners = await call(ciphertext, *private.request())
    if len(owners) != 1 or owners[0].get("CounterpartyType") != "PrivatePerson":
        return []
    entries = _entries(owners, private)
    if not entries or _name(entries[0].name) != _name(private.query):
        return []
    owner = entries[0]
    contacts = DirectoryRequest(kind="contacts", parent=owner.ref)
    match = None
    async for rows, complete in contact_pages(ciphertext, owner.ref):
        for row in rows:
            people = _entries([row], contacts)
            if not people or not people[0].phone:
                continue
            person = people[0]
            given, family = row.get("FirstName"), row.get("LastName")
            short = f"{family} {given}" if family and given else person.name
            if _name(name) not in (_name(short), _name(person.name)):
                continue
            if match:
                return [owner]
            match = Entry(ref=owner.ref, name=short if _name(name) == _name(short) else person.name, phone=person.phone)
        if complete and match:
            return [match]
    return [owner]


async def lookup_page(ciphertext, request: DirectoryRequest) -> DirectoryPage:
    if request.kind == "contacts" and request.parent and request.query and request.page == 1:
        # The carrier lists the contacts of one counterparty. Filter locally, never send a phone as a search term.
        phone = contact_phone({"Phones": request.query})
        matches = []
        if phone:
            async for rows, complete in contact_pages(ciphertext, request.parent):
                matches.extend(person for person in _entries(rows, request) if person.phone == phone)
                if complete:
                    return DirectoryPage(entries=matches, has_more=False)
            return DirectoryPage(entries=[], has_more=True)
    rows = await call(ciphertext, *request.request())
    if (
        not rows
        and request.kind == "recipients"
        and request.page == 1
        and len(request.query.split()) >= 2
        and _name(request.query) != "приватна особа"
    ):
        return DirectoryPage(entries=await _private_recipient(ciphertext, request.query), has_more=False)
    # Count provider rows before malformed records and wrong-city branches are discarded.
    return DirectoryPage(entries=_entries(rows, request), has_more=len(rows) >= 50)


async def lookup(ciphertext: str | None, request: DirectoryRequest) -> list[Entry]:
    return (await lookup_page(ciphertext, request)).entries


def _entries(rows, request):

    result = []
    # Contact pages may contain 100 people even with Limit=50.
    for row in rows:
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
                entry.phone = contact_phone(row)
            if request.kind == "branches" and entry.city != request.parent:
                continue
            result.append(entry)
        except (KeyError, ValueError, TypeError):
            continue
    return result


async def _all_pages(encrypted, request):
    result = []
    seen = set()
    for page in range(1, 1001):
        request.page = page
        rows = await call(encrypted, *request.request())
        entries = _entries(rows, request)
        result.extend(entries)
        if len(rows) < 50:
            return result
        refs = {row.ref for row in entries}
        if not refs - seen:
            raise Unavailable
        seen.update(refs)
    raise Unavailable


async def verify_replacement(encrypted: str, origins: list[Origin]) -> bool:
    """Verify before writing. An incomplete directory must not orphan saved origins."""
    senders = await _all_pages(encrypted, DirectoryRequest(kind="senders"))
    if not senders:
        return False
    contacts = {}
    addresses = {}
    for origin in origins:
        if not any(sender.ref == origin.sender for sender in senders):
            return False
        if origin.sender not in contacts:
            contacts[origin.sender] = await _all_pages(
                encrypted, DirectoryRequest(kind="contacts", parent=origin.sender)
            )
        if not any(
            c.ref == origin.contact and (not c.phone or c.phone == origin.phone) for c in contacts[origin.sender]
        ):
            return False
        # Public warehouses are independent of the sender. Door addresses belong to that account.
        if origin.kind == "Doors":
            if origin.sender not in addresses:
                addresses[origin.sender] = await _all_pages(
                    encrypted, DirectoryRequest(kind="addresses", parent=origin.sender)
                )
            if not any(a.ref == origin.address and a.city == origin.city for a in addresses[origin.sender]):
                return False
    return True


class ContactRefused(Unavailable):
    """An explicit refusal must not trigger a second save."""


class AmbiguousContact(Unavailable):
    """Manual selection is needed."""


def private_name(name: str | None) -> tuple[str, str, str] | None:
    parts = (name or "").split()
    if len(parts) not in (2, 3) or not all(
        len(p) <= 64 and re.fullmatch(r"[А-ЩЬЮЯЄІЇҐа-щьюяєіїґ]+(?:[-’ʼ'][А-ЩЬЮЯЄІЇҐа-щьюяєіїґ]+)*", p) for p in parts
    ):
        return None
    return parts[0], parts[1], parts[2] if len(parts) == 3 else ""


async def _find_private(credential, family, given, phone):
    """Only an unambiguous, fully read address book can establish a match or absence."""
    parents = await call(
        credential,
        "Counterparty",
        "getCounterparties",
        {"CounterpartyProperty": "Recipient", "FindByString": "Приватна особа", "Page": "1", "Limit": "50"},
    )
    if not parents:
        return None
    if len(parents) != 1 or parents[0].get("CounterpartyType") != "PrivatePerson":
        raise AmbiguousContact
    parent = _ref(parents[0])
    found = None
    async for rows, complete in contact_pages(credential, parent, limit=20):
        for row in rows:
            if contact_phone(row) != phone:
                continue
            if _name(str(row.get("FirstName") or "")) != _name(given) or _name(str(row.get("LastName") or "")) != _name(
                family
            ):
                continue
            if found:
                raise AmbiguousContact
            found = (parent, _ref(row))
        if complete:
            return found
    raise AmbiguousContact


def _ref(row):
    try:
        ref = UUID(str(row["Ref"]))
        if ref.int:
            return str(ref)
    except (TypeError, KeyError, ValueError):
        pass
    raise Unavailable


async def ensure_private(credential, name, phone):
    """Run only on explicit dispatch, outside a transaction. Never replay a write."""
    family, given, middle = name
    existing = await _find_private(credential, family, given, phone)
    if existing:
        return existing
    try:
        data = await call(
            credential,
            "CounterpartyGeneral",
            "save",
            {
                "CounterpartyType": "PrivatePerson",
                "CounterpartyProperty": "Recipient",
                "FirstName": given,
                "LastName": family,
                "MiddleName": middle,
                "Phone": phone,
            },
        )
    except Rejected:
        raise ContactRefused from None
    except Unavailable:
        data = []
    if len(data) == 1:
        child = data[0].get("ContactPerson")
        if isinstance(child, dict) and child.get("success") is False and not child.get("data"):
            raise ContactRefused
        if isinstance(child, dict) and child.get("success") is True and not child.get("errors"):
            people = child.get("data")
            if isinstance(people, list) and len(people) == 1:
                try:
                    pair = (_ref(data[0]), _ref(people[0]))
                    if pair[0] != pair[1]:
                        return pair
                except Unavailable:
                    pass
    # A timeout or incomplete success may still have created the person.
    found = await _find_private(credential, family, given, phone)
    if found:
        return found
    raise Unavailable
