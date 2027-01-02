"""The waybill of a dispatch note and of its report at PrintArmy is one, wherever it was written (spec
drukarmy-shipping, §4).

It goes to the side that did not change it. PrintArmy keeps a number a report once had, and it is of no use to
another one, so it is taken off there before the new ones are written. PrintArmy is the fake of
``test_drukarmy_calls``. The same tests run on PostgreSQL (``test_drukarmy_waybills_postgres.py``).
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi import HTTPException

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.group import Group
from backend.app.models.stock_issue import StockIssue
from backend.app.services import drukarmy_sync, drukarmy_takes
from backend.app.services.drukarmy_reading import take_facts
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_reports import Ships, ships  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND
from backend.tests.integration.test_drukarmy_takes import API, farm, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

A, B, C = "20450012345678", "20450087654321", "59000000000001"
TAKEN = "PrintArmy already has this waybill in another report of the same print request."


async def writes(ships: Ships, waybill: str | None, issue: int | None = None, headers: dict | None = None) -> None:
    """The number in the dispatch note is edited."""
    path = f"/api/v1/stock-issues/{issue or ships.issue}"
    request = ships.farm.client.build_request("PATCH", path, json={"waybill": waybill})
    if headers is not None:
        request.headers.pop("Authorization", None)
        request.headers.update(headers)
    resp = await ships.farm.client.send(request)
    assert resp.status_code == 200, resp.text


async def noted(ships: Ships) -> list[str | None]:
    found = [issue.waybill for issue in await ships.farm.all(StockIssue)]
    await ships.db.commit()
    return found


def there(ships: Ships) -> list[tuple[str | None, list[str]]]:
    """Every report there: its number, and the list of what it has had."""
    return [(row["ttn"] or None, list(ships.there.lists[row["id"]].values())) for row in ships.there.reports()]


def on_the_site(ships: Ships, waybill: str, report: int = -1) -> None:
    ships.there.waybill(ships.there.reports()[report], waybill)


# --- one side changed it --------------------------------------------------------------------------


@pytest.mark.parametrize("by", ["a person", "a key", "the page"])
async def test_written_here(ships, by):
    await ships.goes(8)
    headers = None
    if by == "a key":
        raw, hashed, prefix = generate_api_key()
        owner = {"user_id": ships.user.id, "owner_identity": ships.user.account_identity, "contract_version": 1}
        rights = {"can_read_status": True, "can_control_printer": True}
        ships.db.add(APIKey(name="k", key_hash=hashed, key_prefix=prefix, enabled=True, **owner, **rights))
        await ships.db.commit()
        headers = {"X-API-Key": raw}
    await writes(ships, "20 4500 1234 5678", headers=headers)
    await (ships.opens() if by == "the page" else ships.passes(1))
    assert (there(ships), await noted(ships)) == ([(A, [A])], ["20 4500 1234 5678"])
    await ships.passes(ROUND + 1)
    assert len(ships.there.report_puts) == 1


async def test_corrected_and_erased_here(ships):
    await ships.goes(8, waybill=A)
    await writes(ships, B)
    await ships.passes(1)
    assert there(ships) == [(B, [B])]
    await writes(ships, None)
    await ships.passes(1)
    assert (there(ships), await noted(ships)) == ([(None, [])], [None])


async def test_carrier_link_does_not_lock_corrections_from_the_site(ships):
    from uuid import uuid4

    from backend.app.models.stock_issue import NpBooking

    await ships.goes(8, waybill=A)
    ships.db.add(
        NpBooking(
            issue_id=ships.issue,
            owner=ships.user.account_identity,
            operation=str(uuid4()),
            waybill=A,
            places=1,
            request_data={"attached": True},
        )
    )
    await ships.db.commit()
    on_the_site(ships, B)
    await ships.passes(ROUND)
    assert await noted(ships) == [B]
    assert (await ships.report_row()).agreed_waybill == B


async def test_written_and_erased_there(ships):
    await ships.goes(8)
    on_the_site(ships, A)
    await ships.passes(ROUND)
    assert await noted(ships) == [A]
    on_the_site(ships, "")
    await ships.passes(ROUND)
    assert (await noted(ships), ships.there.report_puts) == ([None], [])


@pytest.mark.parametrize("why", ["too long", "no right"])
async def test_what_the_note_cannot_have_is_only_shown(ships, why):
    await ships.goes(8)
    number = "A1" * 15 if why == "too long" else A
    if why == "no right":
        ships.user.role = "user"
        ships.user.groups = [Group(name="Makers", permissions=["orders:read", "orders:update", "drukarmy:auth"])]
        await ships.db.commit()
    on_the_site(ships, number)
    await ships.passes(ROUND)
    row = await ships.report_row()
    assert (await noted(ships), row.da_waybill, row.agreed_waybill) == ([None], number, "")
    assert ships.there.report_puts == []


async def test_the_way_it_is_typed_is_no_change(ships):
    await ships.goes(8, waybill=A)
    await writes(ships, "20-4500-1234-5678")
    await ships.passes(ROUND)
    assert (await noted(ships), ships.there.report_puts) == (["20-4500-1234-5678"], [])
    assert not await drukarmy_sync.drukarmy_reports.due(ships.db)


async def test_other_way_gets_the_code(ships):
    await ships.goes(4, method="datn")
    code = ships.there.reports()[0]["code"]
    assert (await noted(ships), there(ships)) == ([code], [(code, [code])])


async def test_a_number_takes_the_place_of_the_code(ships):
    """Its waybill was in another report, so it went without, and then the right one is written here."""
    ships.there.ship(ships.number, 1, ttn=A, method="datn")
    await ships.goes(8, waybill=A, method="datn")
    await ships.done("without-waybill")
    code = ships.there.reports()[1]["code"]
    await ships.passes(ROUND)
    assert (await noted(ships), there(ships)[1]) == ([A], (code, [code]))
    with ships.offline():
        await writes(ships, B)
        page = ships.farm.said(await ships.farm.client.get(f"{API}/orders/{ships.project}"))
        (shown,) = [found for found in page["shipments"] if found["issue_id"] == ships.issue]
        assert shown["waybill_there"] is None  # it is on its way there
    await ships.passes(ROUND)
    assert (await noted(ships), there(ships)[1]) == ([B], (B, [B]))


async def test_a_number_added_where_the_code_could_not_be_written(ships):
    """Whoever took the take may not change dispatch notes; a colleague adds the number."""
    with ships.offline():
        await ships.goes(8, method="datn")
    headers, _ = await _make_user(ships.farm.client, username="keeper", permissions=["stock:read", "stock:move"])
    ships.user.role = "user"
    ships.user.groups = [Group(name="Makers", permissions=["orders:read", "orders:update", "drukarmy:auth"])]
    await ships.db.commit()
    await ships.passes(ROUND)
    code = ships.there.reports()[0]["code"]
    assert (await noted(ships), there(ships)) == ([None], [(code, [code])])
    await writes(ships, B, headers=headers)
    await ships.passes(ROUND)
    assert (await noted(ships), there(ships)) == ([B], [(B, [B])])


# --- both did ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("ours", [B, None])
async def test_changed_in_both(ships, ours):
    await ships.goes(8, waybill=A)
    with ships.offline():
        await writes(ships, ours)
        on_the_site(ships, C)
    await ships.passes(ROUND)
    await ships.passes(ROUND)
    assert (await noted(ships), there(ships)[0][0], ships.there.report_puts) == ([ours], C, [])
    await writes(ships, "59000000000002")
    await ships.passes(1)
    assert there(ships)[0][0] == "59000000000002"


async def test_a_number_that_stays_here(ships):
    """It went only as a comment; what somebody writes there leaves it alone, and the next one is sent."""
    ships.there.ship(ships.number, 1, ttn=A)
    await ships.goes(8, waybill=A)
    await ships.done("without-waybill")
    await ships.passes(ROUND)
    assert (await noted(ships), there(ships)[1][0], ships.there.report_puts) == ([A], None, [])
    await writes(ships, B)
    await ships.passes(1)
    assert there(ships)[1][0] == B


# --- numbers in the wrong notes -----------------------------------------------------------------------


async def test_a_number_in_the_wrong_note(ships):
    await ships.goes(4, waybill=A)
    first = ships.issue
    await ships.goes(3)
    await writes(ships, B, first)
    await ships.passes(1)
    await writes(ships, A)
    await ships.passes(1)
    assert there(ships) == [(B, [B]), (A, [A])]


async def two(ships) -> tuple[int, int]:
    """Two parcels whose numbers were mixed up, and it was noticed."""
    await ships.goes(4, waybill=A)
    first = ships.issue
    await ships.goes(3, waybill=B)
    await writes(ships, B, first)
    await writes(ships, A)
    return first, ships.issue


async def test_two_swapped(ships):
    await two(ships)
    await ships.passes(1)
    assert there(ships) == [(B, [B]), (A, [A])]
    assert [row.freeing for row in await ships.rows()] == [None, None]


@pytest.mark.parametrize("carried_out", [True, False])
async def test_two_swapped_with_a_restart_at_every_write(ships, carried_out):
    """Whatever was done of it when BamDude went – right after a write there, or before the next one – the
    next one finishes it."""
    await two(ships)
    parcel, cut = ships.there.parcel, 0
    for _ in range(12):
        written = 0

        def once(request: httpx.Request, parts: list[str]) -> httpx.Response:
            nonlocal written
            if request.method == "GET":
                return parcel(request, parts)
            written += 1
            if carried_out:
                parcel(request, parts)
            if carried_out or written == 2:
                raise asyncio.CancelledError
            return parcel(request, parts)

        with pytest.MonkeyPatch.context() as dies:
            dies.setattr(ships.there, "parcel", once)
            try:
                await ships.passes(1)
            except asyncio.CancelledError:
                cut += 1
        await ships.restarts()
    assert cut > 2
    await ships.passes(ROUND)
    assert there(ships) == [(B, [B]), (A, [A])]
    assert [row.freeing for row in await ships.rows()] == [None, None]
    assert await noted(ships) == [B, A]


# --- not accepted, not answered -----------------------------------------------------------------------


async def test_not_accepted(ships):
    """The reason stands beside the note until its number is edited, and holds nobody up."""
    ships.there.ship(ships.number, 1, ttn=B)
    await ships.goes(4, waybill=A)
    note, report = ships.issue, ships.report
    await writes(ships, B, note)
    await ships.passes(1)
    tried = len(ships.there.report_puts)
    assert (await ships.report_row(report)).reason == TAKEN
    await ships.goes(3)
    await ships.passes(2 * ROUND)
    assert (await ships.states(), len(ships.there.report_puts)) == (["there"] * 3, tried)
    assert (await noted(ships))[0] == B
    await writes(ships, C, note)
    await ships.passes(1)
    assert (there(ships)[1], (await ships.report_row(report)).reason) == ((C, [C]), None)


async def test_an_older_one_goes_before_a_new_report(ships):
    """The number the new one has was the older one's by mistake."""
    await ships.goes(4, waybill=A)
    await writes(ships, B)
    await ships.goes(3, waybill=A)
    assert (there(ships), await ships.states()) == ([(B, [B]), (A, [A])], ["there", "there"])


async def test_offline(ships):
    await ships.goes(8, waybill=A)
    await writes(ships, B)
    asked = []

    def nothing(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        raise httpx.ConnectError("SECRET")

    with pytest.MonkeyPatch.context() as down:
        down.setattr(ships.there, "fulfillment", nothing)
        await ships.passes(15)
    assert 2 <= len(asked) <= 6  # once in five minutes, and the round
    await ships.passes(6)
    assert there(ships) == [(B, [B])]


@pytest.mark.parametrize("carried_out", [True, False])
async def test_a_lost_answer_to_a_number(ships, carried_out):
    await ships.goes(8, waybill=A)
    await writes(ships, B)
    parcel = ships.there.parcel

    def lost(request: httpx.Request, parts: list[str]) -> httpx.Response:
        if request.method == "GET":
            return parcel(request, parts)
        if carried_out:
            parcel(request, parts)
        raise httpx.ReadTimeout("SECRET")

    for _ in range(3):
        with pytest.MonkeyPatch.context() as down:
            down.setattr(ships.there, "parcel", lost)
            await ships.passes(6)
    await ships.passes(6)
    assert (there(ships), await noted(ships)) == ([(B, [B])], [B])
    assert [row.freeing for row in await ships.rows()] == [None]


async def test_an_old_list_brings_no_old_number_back(ships):
    """A round asked for its list just before a page wrote the number there, and the reading after it failed."""
    await ships.goes(8, waybill=A)
    await writes(ships, B)
    answers, listed = ships.there.fulfillment, None

    def until_it_is_written(request: httpx.Request) -> httpx.Response:
        nonlocal listed
        if there(ships)[0][0] == B:
            raise httpx.ConnectError("SECRET")
        if request.method != "GET" and listed is None:
            ships.there.clock.forward(1)
            listed = take_facts(ships.there.one(ships.number)), drukarmy_takes._now()
            ships.there.clock.forward(1)
        return answers(request)

    with pytest.MonkeyPatch.context() as down:
        down.setattr(ships.there, "fulfillment", until_it_is_written)
        with pytest.raises(HTTPException):
            await drukarmy_sync.settle(ships.db, ships.number)
    await drukarmy_sync.settle(ships.db, ships.number, facts=listed)
    assert (there(ships)[0][0], await noted(ships)) == (B, [B])


# --- whatever became of the order -----------------------------------------------------------------------


@pytest.mark.parametrize("status", ["completed", "cancelled", "deleted"])
async def test_after_the_order(ships, status):
    await ships.goes(20)
    if status == "deleted":
        gone = await ships.farm.client.delete(f"/api/v1/projects/{ships.project}")
        assert gone.status_code == 200, gone.text
    else:
        await ships.becomes(status)
    puts = list(ships.there.puts)
    if status != "deleted":
        puts.append({"reserved": 20, "archived": True})  # it is over, and so is its order
    await writes(ships, A)
    await ships.passes(1)
    assert (there(ships), ships.there.puts) == ([(A, [A])], puts)
    ships.reads()
    await ships.passes(5)
    assert ships.reads() == []  # nothing left to say
