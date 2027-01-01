"""Who a parcel goes to is read at PrintArmy when the window opens, and kept nowhere (spec drukarmy-shipping, §1)."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from backend.app.i18n import set_language_cache
from backend.app.models.customer import DeliveryMethod
from backend.app.models.settings import Settings
from backend.app.models.stock_issue import StockIssue
from backend.app.services import drukarmy_restore
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_reports import SHIPS, WAYBILL, ships  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND
from backend.tests.integration.test_drukarmy_takes import API, farm, refused, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

NAME, PHONE, CITY = "Петренко Іван", "+380501234567", "Стрий"
ADDRESS = {
    "recipient_first_name": "Іван",
    "recipient_last_name": "Петренко",
    "phone_number": PHONE,
    "delivery_method": "np",
    "address": f"{NAME} {PHONE} Львівська {CITY} Відділення №1",
    "locality": CITY,
    "region": "Львівська",
    "np_branch": "Відділення №1",
}
FILLED = {
    "name": NAME,
    "phone": PHONE,
    "delivery_method": "Нова пошта",
    "delivery_details": f"{CITY}, Львівська, Відділення №1",
    "rest": None,
    "locality": CITY,
    "region": "Львівська",
    "np_branch": "Відділення №1",
}


def expected(ships):  # noqa: F811
    request = ships.there.one(ships.number)["request"]
    return {**FILLED, "request_id": request["id"], "product_code": request["product"]["code"]}


def lives(ships, **changes) -> None:  # noqa: F811
    request = ships.there.one(ships.number)["request"]
    request.update({"address": ADDRESS["address"], "customer_address": ADDRESS, **changes})


async def asks(ships, headers: dict | None = None, **said):  # noqa: F811
    client = ships.farm.client
    return await client.get(f"{API}/orders/{ships.project}/recipient", params=said, headers=headers)


async def test_the_window_reads_it(ships):  # noqa: F811
    lives(ships)
    resp = await asks(ships)
    assert ships.farm.said(resp) == expected(ships)
    assert resp.headers["Cache-Control"] == "no-store"


async def test_no_prefill_from_a_different_request(ships):  # noqa: F811
    lives(ships)
    ships.there.one(ships.number)["request"]["id"] += 1
    assert ships.farm.said(await asks(ships)) is None


async def test_the_way_is_called_as_here(ships):  # noqa: F811
    lives(ships)
    for method in await ships.farm.all(DeliveryMethod):
        if method.name == "Нова пошта":
            await ships.db.delete(method)
    await ships.db.commit()
    set_language_cache("en")
    assert ships.farm.said(await asks(ships))["delivery_method"] == "Nova Post"
    ships.db.add(DeliveryMethod(name="НОВА ПОШТА", name_key="нова пошта", position=9))
    await ships.db.commit()
    assert ships.farm.said(await asks(ships))["delivery_method"] == "НОВА ПОШТА"


async def test_none_there(ships):  # noqa: F811
    lives(ships, address="<hidden>", customer_address=None)
    assert ships.farm.said(await asks(ships)) is None


async def test_who_may(ships):  # noqa: F811
    """Whoever may issue the goods, with the connection of who took the request."""
    lives(ships)
    may, _ = await _make_user(ships.farm.client, username="colleague", permissions=SHIPS)
    reads, _ = await _make_user(ships.farm.client, username="reader", permissions=["orders:read"])
    assert ships.farm.said(await asks(ships, may)) == expected(ships)
    assert (await asks(ships, reads)).status_code == 403
    resp = await ships.farm.client.post("/api/v1/projects/", json={"name": "Звичайне"})
    ordinary = resp.json()["id"]
    assert (await ships.farm.client.get(f"{API}/orders/{ordinary}/recipient")).status_code == 404


async def test_not_answered(ships):  # noqa: F811
    lives(ships)
    with ships.offline():
        resp = await asks(ships)
    refused(resp, 502, "drukarmy_unreachable")
    assert "SECRET" not in resp.text


async def test_not_connected(ships):  # noqa: F811
    lives(ships)
    await ships.farm.client.post(f"{API}/disconnect")
    refused(await asks(ships), 409, "drukarmy_taker_disconnected")


async def test_after_a_restore_only_by_a_press(ships):  # noqa: F811
    lives(ships)
    ships.db.add(Settings(key=drukarmy_restore.HELD, value="true"))
    await ships.db.commit()
    asked = len(ships.there.asked)
    refused(await asks(ships), 409, "drukarmy_sync_held")
    assert len(ships.there.asked) == asked
    assert ships.farm.said(await asks(ships, pressed=True)) == expected(ships)


async def test_it_is_kept_in_the_note_alone(ships, caplog):  # noqa: F811
    """After the window, the note, its report and a day of readings."""
    caplog.set_level(logging.DEBUG, logger="backend")
    caplog.set_level(logging.DEBUG, logger="httpx")
    lives(ships)
    found = ships.farm.said(await asks(ships))
    found.pop("rest")
    await ships.goes(8, waybill=WAYBILL, recipient=found)
    await ships.passes(ROUND)
    await ships.opens()
    note = await ships.db.get(StockIssue, ships.issue)
    assert (note.recipient_name, note.recipient_phone) == (NAME, PHONE)
    assert await ships.states() == ["there"]
    tables = await ships.db.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))
    for table in [name for (name,) in tables if name != "stock_issues" and "fts" not in name]:
        for row in await ships.db.execute(text(f'SELECT * FROM "{table}"')):  # noqa: S608
            assert not any(word in str(row) for word in ("Петренко", PHONE, CITY)), table
    assert not any(word in caplog.text for word in ("Петренко", PHONE, CITY, "Відділення"))
