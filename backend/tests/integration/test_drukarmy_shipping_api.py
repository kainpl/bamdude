"""What the order's page and the strip are told of the parcels (spec drukarmy-shipping, §3, §5, §10–§11): where each
stands, why it does not go, and what this person may do about it.

PrintArmy is the fake of ``test_drukarmy_calls``. The same tests run on PostgreSQL
(``test_drukarmy_shipping_api_postgres.py``).
"""

from __future__ import annotations

import pytest
from sqlalchemy import update

from backend.app.models.group import Group
from backend.app.models.settings import Settings
from backend.app.models.stock_issue import StockIssue, StockIssueLine
from backend.app.models.user import User
from backend.app.services import drukarmy_restore
from backend.app.services.entity_codes import code_for
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_reports import Ships, ships  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND
from backend.tests.integration.test_drukarmy_takes import API, farm, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

A, B, C = "20450012345678", "20450087654321", "59000012345678"
READ, UPDATE, MOVE = "orders:read", "orders:update", "stock:move"


async def told(ships: Ships, headers: dict | None = None) -> dict | None:
    """The order's block, as this person sees it."""
    return ships.farm.said(await ships.farm.client.get(f"{API}/orders/{ships.project}", headers=headers))


async def parcels(ships: Ships, headers: dict | None = None) -> list[dict]:
    return (await told(ships, headers))["shipments"]


async def parcel(ships: Ships) -> dict:
    (only,) = await parcels(ships)
    return only


async def somebody(ships: Ships, name: str, *permissions: str) -> dict:
    headers, _ = await _make_user(ships.farm.client, username=name, permissions=list(permissions))
    return headers


def product_code(ships: Ships) -> str:
    return ships.there.one(ships.number)["request"]["product"]["code"]


async def strip(ships: Ships, headers: dict | None = None) -> list[dict]:
    return ships.farm.said(await ships.farm.client.get(f"{API}/takes", headers=headers))


# --- where each stands ------------------------------------------------------------------------------


@pytest.mark.parametrize("note_number,report_number", [(A, A), ("20 4500 1234 5678", A), (A, "20 4500 1234 5678")])
async def test_sticker(ships, note_number, report_number):
    from pypdfium2 import PdfDocument

    recipient = {"name": "Тест Отримувач", "phone": "0000000000", "delivery_details": "Тестове відділення №12"}
    await ships.goes(8, waybill=note_number, recipient=recipient)
    (report,) = ships.there.reports()
    report["ttn"] = report_number
    await ships.passes(ROUND)
    before = (await ships.report_row()).da_waybill
    url = f"{API}/reports/{ships.report}/sticker.pdf"
    reader = await somebody(ships, "reader", READ)
    assert (await ships.farm.client.get(url, headers=reader)).status_code == 403
    assert (await ships.farm.client.get(url + "?dpi=0")).status_code == 422
    for dpi in (203, 300):
        result = await ships.farm.client.get(url, params={"dpi": dpi})
        assert result.status_code == 200, result.content[:200]
        assert result.headers["content-type"] == "application/pdf"
        assert "no-store" in result.headers["cache-control"]
        assert result.content.startswith(b"%PDF")
        with PdfDocument(result.content) as document:
            assert document[0].get_textpage().get_text_range().splitlines()[-1] == A
    assert (await ships.db.get(StockIssue, ships.issue, populate_existing=True)).waybill == note_number
    assert (await ships.report_row()).da_waybill == before
    assert report["ttn"] == report_number
    report["ttn"] = B
    refused = await ships.farm.client.get(url)
    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "drukarmy_sticker_conflict"
    assert len(ships.there.reports()) == 1


async def test_document_snapshot(ships):
    from backend.tests.integration.test_drukarmy_waybills import writes

    recipient = {"name": "Тест Отримувач", "phone": "0000000000", "delivery_details": "Тестове відділення №12"}
    await ships.goes(8, waybill="20 4500 1234 5678", recipient=recipient)
    path = f"{API}/reports/{ships.report}/documents"
    client = ships.farm.client
    create = path + "/sticker"
    assert (await client.get(path)).json() == []
    assert (await client.post(create, json={"waybill": B})).status_code == 409
    stored = await client.post(create, json={"waybill": A})
    assert stored.status_code == 200, stored.text
    url = f"{path}/{stored.json()['id']}"
    pdf = (await client.get(url)).content
    assert pdf.startswith(b"%PDF")
    reader = await somebody(ships, "reader", READ)
    for resource in [path, url]:
        assert (await client.get(resource, headers=reader)).status_code == 403
    assert (await client.post(create, headers=reader, json={"waybill": A})).status_code == 403
    with ships.offline():
        assert (await client.post(create, json={"waybill": A})).json() == stored.json()
        (saved,) = (await client.get(path)).json()
        assert saved["current"] and saved["version"] == 1 and saved["place"] is None
        assert (await client.get(url)).content == pdf
    await writes(ships, A)
    with ships.offline():
        assert (await client.get(path)).json()[0]["current"]
        assert (await client.post(create, json={"waybill": A})).json() == stored.json()
    await writes(ships, B)
    assert not (await client.get(path)).json()[0]["current"]
    assert (await client.get(url)).content == pdf
    assert (await client.post(create, json={"waybill": A})).status_code == 409
    await writes(ships, A)
    assert not (await client.get(path)).json()[0]["current"]
    second = await client.post(create, json={"waybill": A})
    assert second.status_code == 200 and second.json() != stored.json()
    snapshots = (await client.get(path)).json()
    assert [(doc["version"], doc["current"]) for doc in snapshots] == [(2, True), (1, False)]
    assert (await client.get(url)).content == pdf


async def test_no_sticker_without_the_notes_address(ships):
    await ships.goes(8, waybill=A)
    result = await ships.farm.client.get(f"{API}/reports/{ships.report}/sticker.pdf")
    assert result.status_code == 409
    assert result.json()["detail"]["error"] == "drukarmy_sticker_address"


async def test_there(ships):
    await ships.goes(8, waybill=A, comment="Одна коробка")
    (report,) = ships.there.reports()
    report["ttn_status"] = "received"
    ships.there.rate(report["id"], "good", 7)
    await ships.passes(ROUND)
    shown = await parcel(ships)
    (photo,) = shown.pop("photos")
    assert (photo["report_id"], photo["removable"]) == (ships.report, True)
    assert shown == {
        "report_id": ships.report,
        "issue_id": ships.issue,
        "issue_code": code_for("dispatch_note", ships.issue),
        "quantity": 8,
        "quantity_there": None,
        "code": report["code"],
        "method": "np",
        "comment": "Одна коробка",
        "waybill": A,
        "waybill_there": None,
        "parcel": "received",
        "quality": "good",
        "rejected": 1,
        "state": "there",
        "waiting_for_waybill": False,
        "reason": None,
        "asks": None,
        "may_be": [],
        "actions": [],
    }


async def test_without_a_waybill(ships):
    await ships.goes(4)
    shown = await parcel(ships)
    assert (shown["state"], shown["waybill"], shown["actions"]) == ("there", None, ["waybill"])


async def test_two_waybills(ships):
    """Both were changed: nothing is written over, and both are shown."""
    await ships.goes(4, waybill=A)
    (report,) = ships.there.reports()
    await ships.farm.client.patch(f"/api/v1/stock-issues/{ships.issue}", json={"waybill": B})
    ships.there.waybill(report, C)
    await ships.passes(ROUND)
    shown = await parcel(ships)
    assert (shown["waybill"], shown["waybill_there"], shown["actions"]) == (B, C, ["waybill"])


async def test_a_waybill_that_was_not_accepted(ships):
    ships.there.ship(ships.number, 1, ttn=B)
    await ships.goes(4, waybill=A)
    await ships.farm.client.patch(f"/api/v1/stock-issues/{ships.issue}", json={"waybill": B})
    await ships.passes(1)
    shown = next(one for one in await parcels(ships) if one["issue_id"])
    assert (shown["state"], shown["waybill"], shown["waybill_there"]) == ("there", B, None)
    assert "вже має цю ТТН" in shown["reason"]
    assert shown["actions"] == ["waybill"]


async def test_another_quantity_there(ships):
    await ships.goes(4, waybill=A)
    ships.there.corrected(ships.there.reports()[0]["id"], 3)
    await ships.passes(ROUND)
    shown = await parcel(ships)
    assert (shown["quantity"], shown["quantity_there"], shown["rejected"]) == (4, 3, 0)


async def test_not_sent_yet(ships):
    await ships.issues(4)
    shown = await parcel(ships)
    assert (shown["state"], shown["reason"], shown["code"]) == ("waiting", None, None)
    assert shown["actions"] == ["change", "drop"]
    assert [photo["removable"] for photo in shown["photos"]] == [False]


async def test_tried_and_not_sent(ships):
    with ships.offline():
        await ships.goes(4)
        shown = await parcel(ships)
    assert (shown["state"], shown["actions"]) == ("waiting", ["change", "retry", "drop"])
    assert shown["reason"].startswith("ДрукАрмія не відповіла")


async def test_its_waybill_is_in_another_report(ships):
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    shown = next(one for one in await parcels(ships) if one["issue_id"])
    assert shown["state"] == "refused"
    assert shown["reason"] == "ДрукАрмія вже має цю ТТН в іншому звіті того самого запиту на друк."
    assert shown["actions"] == ["change", "retry", "without_waybill", "drop"]


async def test_refused_for_something_else(ships):
    ships.there.report_answers = [(ships.there.refused_field("images", "invalid", "Фото пошкоджене"), False)]
    await ships.goes(4, waybill=A)
    shown = await parcel(ships)
    assert (shown["state"], shown["actions"]) == ("refused", ["change", "retry", "drop"])
    assert "Фото пошкоджене" in shown["reason"]


async def test_is_it_this_one(ships):
    """The report the question is about has no buttons of its own meanwhile."""
    report = ships.there.ship(ships.number, 4, ttn=C)
    code, made = ships.there.reports()[0]["code"], ships.there.reports()[0]["created_at"]
    await ships.goes(4)
    shown = await parcel(ships)
    assert (shown["state"], shown["actions"]) == ("asking", ["answer", "change", "drop"])
    asks = shown["asks"]
    assert (asks["number"], asks["code"], asks["waybill"]) == (report, code, C)
    assert asks["made_at"][:19] == made[:19]


async def test_asked_about_one_that_is_shown(ships):
    report = ships.there.ship(ships.number, 4)
    await ships.passes(ROUND)
    await ships.issues(4, report=False)
    note, site = await parcels(ships)
    assert (note["actions"], site["actions"]) == (["report", "waybill"], ["issue", "note"])
    photos = await ships.photos()
    body = {"issue_id": ships.issue, "method": "np", "photos": photos}
    ships.farm.said(await ships.pressed("POST", f"{API}/orders/{ships.project}/reports", body))
    await ships.runs()
    note = await parcel(ships)  # the question names the other one
    assert (note["state"], note["asks"]["number"]) == ("asking", report)


async def test_a_note_without_a_report(ships):
    await ships.issues(4, report=False, waybill=A)
    shown = await parcel(ships)
    assert (shown["report_id"], shown["issue_id"], shown["quantity"]) == (None, ships.issue, 4)
    assert (shown["state"], shown["waybill"], shown["actions"]) == ("none", A, ["report"])


async def test_a_report_given_up(ships):
    with ships.offline():
        await ships.goes(4, waybill=A)
    await ships.done("drop")
    shown = await parcel(ships)
    assert (shown["report_id"], shown["state"], shown["actions"]) == (None, "none", ["report"])
    assert shown["reason"] is None


async def test_made_on_the_site(ships):
    ships.there.ship(ships.number, 4, ttn=C)
    await ships.passes(ROUND)
    (site,) = await parcels(ships)
    assert (site["issue_id"], site["issue_code"], site["state"], site["quantity"]) == (None, None, "there", 4)
    assert (site["waybill"], site["waybill_there"], site["actions"]) == (None, C, ["issue"])
    await ships.issues(3, report=False)
    three = ships.issue
    await ships.issues(4, report=False)
    site = (await parcels(ships))[-1]
    assert site["actions"] == ["issue", "note"]
    assert site["may_be"] == [{"issue_id": ships.issue, "issue_code": code_for("dispatch_note", ships.issue)}]
    assert ships.issue != three
    await ships.becomes("cancelled")
    assert (await parcels(ships))[-1]["actions"] == ["note"]  # nothing is issued of an order that is closed


async def test_goods_of_another_product_are_no_parcel(ships):
    """A note without a unit of what was taken has nothing to report."""
    await ships.issues(4, report=False)
    await ships.db.execute(update(StockIssueLine).values(product_id=None))
    await ships.db.commit()
    assert await parcels(ships) == []


# --- who asks --------------------------------------------------------------------------------------


async def test_what_each_may_do(ships):
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    await ships.passes(ROUND)
    await ships.goes(3)
    mine = [one["actions"] for one in await parcels(ships)]
    assert mine == [["change", "retry", "without_waybill", "drop"], ["waybill"], ["issue"]]
    colleague = await somebody(ships, "colleague", READ, UPDATE, MOVE)
    assert [one["actions"] for one in await parcels(ships, colleague)] == mine
    storekeeper = await somebody(ships, "storekeeper", READ, MOVE)
    assert [one["actions"] for one in await parcels(ships, storekeeper)] == [[], ["waybill"], []]
    for name, permissions in (("reader", [READ]), ("manager", [READ, UPDATE])):
        block = await told(ships, await somebody(ships, name, *permissions))
        assert [one["actions"] for one in block["shipments"]] == [[], [], []]
        assert (block["shipping"], len(block["shipments"][0]["photos"])) == (None, 1)


async def test_an_order_of_nobody_elses(ships):
    resp = await ships.farm.client.post("/api/v1/projects/", json={"name": "Своє"})
    other = ships.farm.said(resp)["id"]
    assert ships.farm.said(await ships.farm.client.get(f"{API}/orders/{other}")) is None


# --- the window -------------------------------------------------------------------------------------


async def test_what_the_window_starts_from(ships):
    (line, *_) = await ships.lines()
    shipping = (await told(ships))["shipping"]
    assert shipping == {
        "why_not": None,
        "cancelled": False,
        "method": "np",
        "product_id": line.product_id,
        "product_code": product_code(ships),
    }
    await ships.goes(4, method="datn")
    assert (await told(ships))["shipping"]["method"] == "datn"
    colleague = await somebody(ships, "colleague", READ, UPDATE, MOVE)
    assert (await told(ships, colleague))["shipping"]["method"] == "np"  # each has their own way


@pytest.mark.parametrize("state", ["application", "rejected"])
async def test_the_test_print_is_not_accepted_yet(ships, state):
    ships.farm.there(ships.number, state=state)
    await ships.passes(ROUND)
    await ships.issues(4, report=False)
    block = await told(ships)
    assert block["shipping"]["why_not"] == "not_accepted"
    assert block["shipments"][0]["actions"] == ["waybill"]


async def test_who_took_it_is_not_connected(ships):
    await ships.issues(4, report=False)
    await ships.db.execute(update(User).where(User.id == ships.user.id).values(drukarmy_refresh_token=None))
    await ships.db.commit()
    block = await told(ships)
    assert block["shipping"]["why_not"] == "not_connected"
    assert block["shipments"][0]["actions"] == ["waybill"]


async def test_of_a_cancelled_take(ships):
    """It may be reported all the same; only nobody expects it."""
    await ships.issues(4, report=False)
    ships.farm.there(ships.number, state="cancelled")
    await ships.passes(ROUND)
    block = await told(ships)
    assert (block["shipping"]["why_not"], block["shipping"]["cancelled"]) == (None, True)
    assert block["shipments"][0]["actions"] == ["report", "waybill"]


async def test_the_photos_of_the_next_parcel(ships):
    first, second = await ships.photos(2)
    block = await told(ships)
    assert ([photo["id"] for photo in block["photos"]], block["shipments"]) == ([first, second], [])
    await ships.goes(4, photos=[first])
    block = await told(ships)
    assert [photo["id"] for photo in block["photos"]] == [second]
    assert [photo["id"] for photo in block["shipments"][0]["photos"]] == [first]


async def test_where_the_take_is_on_the_site(ships):
    assert (await told(ships))["take_url"].endswith(f"/my-tasks/details/{ships.number}")
    colleague = await somebody(ships, "colleague", READ, UPDATE, MOVE)
    assert (await told(ships, colleague))["take_url"] is None  # their site shows a take to its maker only


async def test_held_after_a_restore(ships):
    with ships.offline():
        await ships.goes(4)
    ships.db.add(Settings(key=drukarmy_restore.HELD, value="true"))
    await ships.db.commit()
    block = await told(ships)
    assert (block["sync_held"], block["shipments"][0]["actions"]) == (True, ["change", "retry", "drop"])


# --- a take without its order -------------------------------------------------------------------------


async def deleted(ships: Ships) -> None:
    resp = await ships.farm.client.delete(f"/api/v1/projects/{ships.project}")
    assert resp.status_code == 200, resp.text


async def test_the_strip_has_the_report_that_waits(ships):
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    assert await strip(ships) == []
    await deleted(ships)
    (take,) = await strip(ships)
    assert (take["take_id"], take["can_order"], take["can_refuse"]) == (ships.number, False, True)
    (shown,) = take["shipments"]
    assert (shown["report_id"], shown["quantity"], shown["state"]) == (ships.report, 4, "refused")
    assert shown["actions"] == ["retry", "without_waybill", "drop"]
    await ships.done("drop")
    (take,) = await strip(ships)
    assert (take["shipments"], take["can_order"]) == ([], True)


async def test_the_strip_sends_it_without_its_waybill(ships):
    """The order's page is gone, and its photos with it: the report still has its own."""
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    await deleted(ships)
    await ships.done("without-waybill")
    fields, files = ships.there.report_posts[-1]
    assert ("ttn" in fields, A in fields["fulfillment_request_comment"], len(files)) == (False, True, 1)
    ((take),) = await strip(ships)
    assert (take["shipments"], take["can_order"]) == ([], True)


async def test_the_strip_asks_too(ships):
    report = ships.there.ship(ships.number, 4, ttn=C)
    await ships.goes(4)
    await ships.becomes("cancelled")
    ((shown,),) = [take["shipments"] for take in await strip(ships)]
    assert (shown["asks"]["number"], shown["asks"]["waybill"]) == (report, C)
    assert shown["actions"] == ["answer", "drop"]
    await ships.done("answer", site_report=report, same=True)
    ((take),) = await strip(ships)
    assert (take["shipments"], take["can_order"]) == ([], True)


@pytest.mark.parametrize("listed", [True, False])
async def test_the_strip_shows_a_take_that_is_over(ships, listed):
    """Given back with a parcel on its way: there is nothing to print, and still something to see to."""
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    await deleted(ships)
    ships.farm.there(ships.number, state="cancelled", archived=not listed)
    (take,) = await strip(ships)
    assert (take["take_id"], take["can_order"], take["can_refuse"]) == (ships.number, False, False)
    assert len(take["shipments"]) == 1
    assert (take["request_id"], take["code"]) == (
        ships.farm.fake.one(ships.number)["request"]["id"],
        product_code(ships),
    )
    assert take["name"]["uk"]
    await ships.done("drop")
    assert await strip(ships) == []


async def test_the_strip_without_the_right_to_ship(ships):
    """Who took it sees why the take is no order yet, and somebody else has to see to its parcel."""
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(4, waybill=A)
    await deleted(ships)
    ships.user.role = "user"
    ships.user.groups = [Group(name="Makers", permissions=[READ, "drukarmy:auth"])]
    await ships.db.commit()
    (take,) = await strip(ships)
    assert (take["can_order"], [one["actions"] for one in take["shipments"]]) == (False, [[]])
