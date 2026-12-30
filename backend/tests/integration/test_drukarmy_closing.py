"""A take follows its order to the end (spec drukarmy-shipping, §5–§7): a report made on the site gets its note, a
finished take goes to PrintArmy's archive once, one that is not is a question, and a cancelled one comes back.

PrintArmy is the fake of ``test_drukarmy_calls``. The same tests run on PostgreSQL
(``test_drukarmy_closing_postgres.py``).
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import update

from backend.app.models.group import Group
from backend.app.models.project import Project
from backend.app.models.settings import Settings
from backend.app.models.stock_issue import StockIssue
from backend.app.services import drukarmy_restore, drukarmy_takes
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_reports import Ships, ships  # noqa: F401
from backend.tests.integration.test_drukarmy_sync import ROUND
from backend.tests.integration.test_drukarmy_takes import API, farm, refused, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

A, B = "20450012345678", "20450087654321"
LOST = httpx.ReadTimeout("SECRET")


def there(ships: Ships) -> tuple[str, int, int, bool]:
    """The take there: its state, taken, shipped, and whether it is in the archive."""
    take = ships.there.one(ships.number)
    return take["state"], take["reserved"], take["shipped"], take["archived"]


def archived(ships: Ships) -> list[dict]:
    """What was sent about the archive."""
    return [put for put in ships.there.puts if "archived" in put]


async def closing(ships: Ships) -> str | None:
    return (await ships.row()).closing


async def cancels(ships: Ships, refusing: bool) -> None:
    """The window that cancels an order: the take is given back first."""
    if refusing:
        resp = await ships.farm.client.post(f"{API}/takes/{ships.number}/refuse")
        assert resp.status_code == 204, resp.text
    resp = await ships.farm.client.patch(f"/api/v1/projects/{ships.project}", json={"status": "cancelled"})
    assert resp.status_code == 200, resp.text


async def presses(ships: Ships, what: str, headers: dict | None = None, **body) -> httpx.Response:
    return await ships.farm.client.post(f"{API}/orders/{ships.project}/{what}", json=body, headers=headers)


async def closes(ships: Ships, **numbers) -> httpx.Response:
    """«Close the take», with the two numbers the page shows."""
    take = await ships.shown()
    return await presses(ships, "close", **{"reserved": take["reserved"], "shipped": take["shipped"], **numbers})


async def asked(ships: Ships) -> tuple[str, str | None] | None:
    ask = (await ships.shown())["ask"]
    return ask and (ask["why"], ask["close"])


# --- finished, and into the archive ----------------------------------------------------------------


@pytest.mark.parametrize("when", ["with the last parcel", "a day later", "by the page"])
async def test_shipped_in_full_and_completed(ships, when):
    await ships.goes(20, waybill=A, complete=when == "with the last parcel")
    if when != "with the last parcel":
        await ships.passes(24 * 60 if when == "a day later" else 1)
        assert (there(ships), await closing(ships)) == (("fulfilled", 20, 20, False), None)
        await ships.becomes("completed")
        await (ships.opens() if when == "by the page" else ships.passes(2))
    assert there(ships) == ("fulfilled", 20, 20, True)
    assert (archived(ships), await closing(ships)) == ([{"reserved": 20, "archived": True}], "done")
    ships.reads()
    await ships.passes(2 * ROUND)
    assert (len(archived(ships)), ships.reads()) == (1, [])


async def test_the_archive_waits_for_the_parcels(ships):
    """PrintArmy would cancel a take that goes there with a parcel still to come."""
    report = ships.there.ship(ships.number, 20)  # one of as many, and nobody can say whose
    await ships.goes(20, waybill=A, complete=True)
    assert await ships.states() == ["asking", "there"]
    await ships.passes(ROUND + 1)
    assert (archived(ships), await closing(ships)) == ([], "due")
    await ships.done("answer", site_report=report, same=True)
    assert (there(ships), await closing(ships)) == (("fulfilled", 20, 20, True), "done")


async def test_it_waits_for_no_parcel_that_was_given_up(ships):
    ships.there.ship(ships.number, 20, ttn=A)
    await ships.goes(4, waybill=A)
    await ships.becomes("completed")
    await ships.passes(ROUND + 1)
    assert (await ships.states(), archived(ships)) == (["refused", "there"], [])
    await ships.done("drop")
    assert (there(ships)[3], await closing(ships)) == (True, "done")


async def test_offline_and_then_all_at_once(ships):
    with ships.offline():
        await ships.goes(20, complete=True)
        await ships.passes(ROUND)
    await ships.passes(6)
    assert (len(ships.sent()), there(ships)) == (1, ("fulfilled", 20, 20, True))


async def test_the_archive_is_sent_once(ships):
    await ships.goes(20, complete=True)
    ships.there.put(ships.number, archived=False)  # taken out on the site
    await ships.passes(2 * ROUND)
    assert not there(ships)[3]
    await ships.becomes("active")
    await ships.passes(ROUND)
    assert await closing(ships) is None
    await ships.becomes("completed")
    await ships.passes(2)
    assert (there(ships)[3], len(archived(ships))) == (True, 2)


@pytest.mark.parametrize("carried_out", [True, False])
async def test_an_answer_about_the_archive_was_lost(ships, carried_out):
    """The take is read before anything is said again."""
    await ships.goes(20)
    await ships.becomes("completed")
    ships.there.lost, ships.there.recorded = LOST, carried_out
    await ships.passes(1)
    assert (there(ships)[3], await closing(ships)) == (True, "done")
    assert len(archived(ships)) == (1 if carried_out else 2)


async def test_the_archive_is_refused(ships):
    """It waits for the next round, and nobody is asked about it."""
    await ships.goes(20)
    await ships.becomes("completed")
    with pytest.MonkeyPatch.context() as refusing:
        refusing.setattr(ships.there, "changed", lambda number, form: ships.there.error(422, "validation_error"))
        await ships.passes(10)  # the first round among them
        ships.reads()
        await ships.passes(10)
        assert (await closing(ships), ships.reads()) == ("due", [])
    await ships.passes(ROUND + 1)
    assert (there(ships)[3], await closing(ships)) == (True, "done")


async def test_the_archive_is_never_sent_after_an_old_list(ships):
    """A list may be minutes old, and what it says of the taken number would be put back."""
    await ships.goes(20)
    await ships.becomes("completed")
    changed, sent = ships.there.changed, []

    def told(number: int, form: dict) -> httpx.Response:
        sent.append([path for path, _ in ships.there.asked][-2:])
        return changed(number, form)

    with pytest.MonkeyPatch.context() as seen:
        seen.setattr(ships.there, "changed", told)
        with pytest.MonkeyPatch.context() as no_pass:  # the round comes first
            no_pass.setattr(type(ships.runtime), "_lines", lambda self: _followed(ships))
            await ships.passes(ROUND + 1)
    take = f"/api/fulfillment_requests/{ships.number}"
    assert sent == [[take, take]]  # read by its number, and written


async def _followed(ships: Ships) -> set[int]:
    return {ships.user.id}


async def test_the_order_is_gone_before_its_take_was_closed(ships):
    with ships.offline():
        await ships.goes(20, complete=True)
        gone = await ships.farm.client.delete(f"/api/v1/projects/{ships.project}")
        assert gone.status_code == 200, gone.text
    await ships.passes(6)
    assert (there(ships), await closing(ships)) == (("fulfilled", 20, 20, True), "done")


async def test_an_active_order_is_deleted(ships):
    await ships.goes(20)
    await ships.db.execute(StockIssue.__table__.delete())  # an order with a note cannot go
    await ships.db.commit()
    gone = await ships.farm.client.delete(f"/api/v1/projects/{ships.project}")
    assert gone.status_code == 200, gone.text
    await ships.passes(ROUND + 1)
    assert (archived(ships), await closing(ships)) == ([], None)


async def test_closed_before_this_was_there(ships):
    await ships.goes(20)
    await ships.becomes("completed")
    await drukarmy_takes.note(ships.db, ships.number, closing="left")
    ships.reads()
    await ships.passes(2 * ROUND)
    assert (ships.reads(), archived(ships), await closing(ships)) == ([], [], "left")


async def test_held_after_a_restore(ships):
    """Nothing goes there by itself; what is pressed does."""
    await ships.goes(12)
    await ships.becomes("completed")
    ships.db.add(Settings(key=drukarmy_restore.HELD, value="1"))
    await ships.db.commit()
    await ships.passes(ROUND)
    assert (await closing(ships), archived(ships)) == (None, [])
    ships.farm.said(await closes(ships))
    assert there(ships) == ("fulfilled", 12, 12, True)


# --- not all of it was shipped -----------------------------------------------------------------------


@pytest.mark.parametrize("how", ["the line was lowered", "a note without a report", "fulfilled there"])
async def test_twelve_of_twenty(ships, how):
    """Nothing is done by itself: a person closes the take, and it stays a fulfilled one."""
    await ships.goes(12)
    if how == "a note without a report":
        await ships.issues(8, report=False, complete=True)
    else:
        if how == "fulfilled there":
            ships.there.one(ships.number)["state"] = "fulfilled"
        else:
            await ships.sets(12)
        await ships.becomes("completed")
    await ships.passes(2)
    touches = ships.touches()
    await ships.passes(24 * 60)
    assert (there(ships)[1:], archived(ships), ships.touches()) == ((20, 12, False), [], touches)
    assert (await asked(ships), await closing(ships)) == (("left", "now"), "due")
    ships.farm.said(await closes(ships))
    assert there(ships) == ("fulfilled", 12, 12, True)
    assert archived(ships) == [{"reserved": 12, "archived": True}]
    assert (await asked(ships), await closing(ships)) == (None, "done")


async def test_a_parcel_goes_first(ships):
    """What is on its way may be all that is left; less than that waits with the button."""
    await ships.goes(8)
    with ships.offline():
        await ships.goes(4)
        await ships.goes(8)
        await ships.becomes("completed")
        assert await asked(ships) is None
        await ships.done("drop")
        assert await asked(ships) == ("left", "waits")
    refused(await closes(ships), 409, "drukarmy_report_waits")
    await ships.passes(6)
    assert (await asked(ships), archived(ships)) == (("left", "now"), [])


async def test_other_numbers_than_shown(ships):
    await ships.goes(12)
    await ships.becomes("completed")
    await ships.passes(2)
    refused(await closes(ships, shipped=11), 409, "drukarmy_numbers_changed")
    ships.there.ship(ships.number, 4)
    refused(await closes(ships), 409, "drukarmy_numbers_changed")
    assert archived(ships) == []


@pytest.mark.parametrize("why", ["nothing shipped", "to be made better"])
async def test_only_giving_it_back_closes_it(ships, why):
    if why == "to be made better":
        await ships.goes(12)
        ships.there.one(ships.number)["state"] = "rejected"
    await ships.becomes("completed")
    await ships.passes(2)
    assert await asked(ships) == ("left", None)
    refused(await closes(ships), 409, "drukarmy_numbers_changed")
    assert (await ships.shown())["can_refuse"]
    resp = await ships.farm.client.post(f"{API}/takes/{ships.number}/refuse")
    assert resp.status_code == 204, resp.text
    await ships.passes(1)
    assert (there(ships)[0], there(ships)[3], await closing(ships)) == ("cancelled", True, "done")


async def test_more_was_asked_for_after_it_was_completed(ships):
    """That is news, and the order may be opened for it."""
    await ships.goes(12)
    await ships.sets(12)
    await ships.passes(2)
    ships.farm.said(await ships.presses("here"))
    await ships.becomes("completed")
    ships.there.put(ships.number, archived=False, reserved=15)
    await ships.passes(ROUND + 1)
    assert await asked(ships) == ("reopen", "now")


# --- cancelled with the order, or not -------------------------------------------------------------------


@pytest.mark.parametrize("shipped", [0, 8])
async def test_cancelled_with_refusing(ships, shipped):
    if shipped:
        await ships.goes(shipped)
    await cancels(ships, refusing=True)
    assert (archived(ships), there(ships)) == ([], ("cancelled", shipped, shipped, False))
    await ships.passes(2)
    assert (there(ships), await closing(ships)) == (("cancelled", shipped, shipped, True), "done")


async def test_cancelled_without_refusing(ships):
    """It is its person's again: in the strip, and never archived for the cancelled order."""
    await ships.goes(8)
    await cancels(ships, refusing=False)
    await ships.passes(2)
    assert (await closing(ships), archived(ships)) == ("left", [])
    ships.reads()
    await ships.passes(ROUND)
    assert ships.reads() == []
    strip = ships.farm.said(await ships.farm.client.get(f"{API}/takes"))
    assert [(take["take_id"], take["shipped"]) for take in strip] == [(ships.number, 8)]
    again = await ships.farm.order(ships.number)
    ships.project = again["project_id"]
    assert await closing(ships) is None
    await ships.goes(12, complete=True)
    assert (there(ships), await closing(ships)) == (("fulfilled", 20, 20, True), "done")


async def test_cancelled_when_it_was_over(ships):
    await ships.goes(20)
    await ships.becomes("cancelled")
    await ships.passes(2)
    assert (there(ships)[3], await closing(ships)) == (True, "done")


async def test_refused_in_the_strip(ships):
    """There is no order to close after it, so it goes to the archive at once."""
    await cancels(ships, refusing=False)
    await ships.passes(2)
    resp = await ships.farm.client.post(f"{API}/takes/{ships.number}/refuse")
    assert (resp.status_code, there(ships)) == (204, ("cancelled", 0, 0, True))
    never = ships.farm.taken_there(5, state="accepted")
    resp = await ships.farm.client.post(f"{API}/takes/{never}/refuse")
    assert (resp.status_code, ships.there.one(never)["archived"]) == (204, True)


# --- made on the site -----------------------------------------------------------------------------------


async def made_there(ships, quantity: int = 8, waybill: str = A) -> int:
    """A report of its own on the site, and the row BamDude keeps of it."""
    ships.there.ship(ships.number, quantity, ttn=waybill)
    await ships.passes(ROUND + 1)
    (*_, row) = await ships.rows()
    assert (row.state, row.issue_id, row.quantity, row.da_waybill) == ("there", None, quantity, waybill or None)
    return row.id


async def test_a_note_for_a_report_of_the_site(ships):
    row = await made_there(ships)
    out = await ships.issues(8, report=False, report_there=row, waybill=A, complete=False)
    assert out["report_id"] == row
    await ships.runs()
    bound = await ships.report_row(row)
    assert (bound.issue_id, bound.agreed_waybill) == (ships.issue, A)
    await ships.passes(ROUND)
    assert (ships.sent(), len(await ships.rows()), ships.quantities_there()) == ([], 1, [8])
    await ships.goes(12, complete=True)
    assert there(ships) == ("fulfilled", 20, 20, True)


async def test_the_note_is_made_for_as_many(ships):
    row = await made_there(ships)
    await ships.ready(4)
    refused(await ships.presses_issue(4, report=False, report_there=row), 409, "drukarmy_other_quantity")
    assert await ships.farm.all(StockIssue) == []
    await ships.ready(4)
    both = await ships.presses_issue(8, report=True, report_there=row)
    assert both.status_code == 422, both.text


async def test_the_note_that_was_there_already(ships):
    """Its waybill was written only on the site."""
    await ships.issues(8, report=False)
    row, note = await made_there(ships), ships.issue
    await ships.done("note", report=row, issue_id=note)
    bound = await ships.report_row(row)
    (issue,) = await ships.farm.all(StockIssue)
    assert (bound.issue_id, bound.agreed_waybill, issue.waybill, ships.sent()) == (note, A, A, [])


async def test_a_note_that_cannot_be_it(ships):
    row = await made_there(ships)
    await ships.issues(4, report=False)
    refused(await ships.does("note", report=row, issue_id=ships.issue), 409, "drukarmy_other_quantity")
    await ships.goes(8, waybill=B)
    refused(await ships.does("note", report=row, issue_id=ships.issue), 409, "drukarmy_report_changed")
    refused(await ships.does("note", report=ships.report, issue_id=ships.issue), 409, "drukarmy_report_changed")
    assert (await ships.does("note", report=row, issue_id=999)).status_code == 404
    headers, _ = await _make_user(ships.farm.client, username="reader", permissions=["orders:read", "orders:update"])
    assert (await ships.does("note", report=row, issue_id=ships.issue, headers=headers)).status_code == 403


async def test_a_note_that_was_not_to_be_reported(ships):
    with ships.offline():
        await ships.goes(8)
        await ships.done("drop")
    note = ships.issue
    row = await made_there(ships)
    await ships.done("note", report=row, issue_id=note)
    assert [(found.id, found.issue_id) for found in await ships.rows()] == [(row, note)]


async def test_an_older_one_asks_for_no_note(ships):
    """What went before the order was made is counted in its quantity."""
    ships.there.one(ships.number)["fulfillment_reports"].clear()
    number = ships.farm.taken_there(20, state="accepted")
    ships.there.ship(number, 5)
    ships.number, ships.project = number, (await ships.farm.order(number))["project_id"]
    await ships.passes(ROUND + 1)
    assert await ships.rows() == []


async def test_rated_before_it_was_seen(ships):
    """How many were sent says only the report itself."""
    report = ships.there.ship(ships.number, 20)
    ships.there.rate(report, "mediocre", 18)
    await ships.passes(ROUND + 1)
    (row,) = await ships.rows()
    assert (row.quantity, row.accepted, row.quality) == (20, 18, "mediocre")


async def test_corrected_on_the_site(ships):
    row = await made_there(ships)
    ships.there.corrected(ships.there.reports()[0]["id"], 6)
    await ships.passes(ROUND)
    assert (await ships.report_row(row)).quantity == 6
    await ships.issues(6, report=False, report_there=row)
    ships.there.corrected(ships.there.reports()[0]["id"], 7)
    await ships.passes(ROUND)
    bound = await ships.report_row(row)
    assert (bound.quantity, bound.da_quantity) == (6, 7)  # the note's, and theirs beside it


async def reports_note(ships, note: int) -> None:
    """«Send a report…» on a dispatch note that has none."""
    how = {"method": "np", "photos": await ships.photos()}
    resp = await ships.pressed("POST", f"{API}/orders/{ships.project}/reports", {"issue_id": note, **how})
    ships.report = ships.farm.said(resp)["report_id"]
    await ships.runs()


@pytest.mark.parametrize("seen", ["beside a refused one", "by a door that refused", "after it was left"])
async def test_the_one_a_later_report_would_double_without_a_row(ships, seen):
    """BamDude has read of the site's report, and keeps no row of it."""
    note = (await ships.issues(8, report=False))["issue_id"]
    if seen == "beside a refused one":
        ships.there.ship(ships.number, 4, ttn=A)
        await ships.goes(8, waybill=A)
        assert (await ships.report_row()).state == "refused"
        report = ships.there.ship(ships.number, 8)
        await ships.passes(ROUND + 1)
    else:
        await ships.becomes("completed")
        await ships.passes(2)
        report = ships.there.ship(ships.number, 8)
        if seen == "by a door that refused":
            refused(await closes(ships), 409, "drukarmy_numbers_changed")
        else:
            await drukarmy_takes.note(ships.db, ships.number, closing="left", reports={str(report): [8, ""]})
            await ships.db.commit()
    sent = len(ships.sent())
    await reports_note(ships, note)
    row = await ships.report_row()
    assert (len(ships.sent()), row.state, row.asks) == (sent, "asking", report)


@pytest.mark.parametrize("same", [True, False])
async def test_the_one_a_later_report_would_double(ships, same):
    """The note was there first, then the report on the site, and only then somebody reports the note."""
    await ships.issues(8, report=False)
    note, row = ships.issue, await made_there(ships, waybill="")
    await reports_note(ships, note)
    assert (await ships.report_row()).state == "asking"
    await ships.done("answer", site_report=ships.there.reports()[0]["id"], same=same)
    rows = {found.id: found.issue_id for found in await ships.rows()}
    assert rows == ({ships.report: note} if same else {row: None, ships.report: note})
    assert ships.quantities_there() == ([8] if same else [8, 8])


async def test_one_that_may_be_a_note_s_is_nobody_else_s(ships):
    """While a person is asked whether it is their parcel, no other note is offered it."""
    report = ships.there.ship(ships.number, 8)
    await ships.goes(8, waybill=A)
    await ships.passes(ROUND)
    assert await ships.states() == ["asking", "there"]
    (shown,) = ships.farm.said(await ships.farm.client.get(f"{API}/orders/{ships.project}"))["shipments"]
    assert (shown["issue_id"], shown["asks"]["number"]) == (ships.issue, report)
    await ships.done("answer", site_report=report, same=False)
    assert [(row.issue_id, row.da_id == report) for row in await ships.rows()] == [(ships.issue, False), (None, True)]
    page = ships.farm.said(await ships.farm.client.get(f"{API}/orders/{ships.project}"))
    assert [found["issue_id"] for found in page["shipments"]] == [ships.issue, None]


# --- gone from the take --------------------------------------------------------------------------------


async def test_deleted_there(ships):
    """The note is without a report again, and may have another one."""
    await ships.goes(8, waybill=A)
    ships.there.erased(ships.there.reports()[0]["id"])
    await ships.passes(ROUND)
    row = await ships.report_row()
    assert (row.state, row.da_id, row.da_code, row.agreed_waybill, row.sent_at) == ("dropped", None, None, None, None)
    (photo,) = ships.farm.said(await ships.farm.client.get(f"{API}/orders/{ships.project}/photos"))
    body = {"issue_id": ships.issue, "method": "np", "photos": [photo["id"]]}
    ships.farm.said(await ships.pressed("POST", f"{API}/orders/{ships.project}/reports", body))
    await ships.runs()
    assert (await ships.states(), ships.quantities_there(), len(ships.sent())) == (["there"], [8], 2)


async def test_hidden_there(ships):
    """Out of the take's list, and still there."""
    await ships.goes(8, waybill=A)
    before = await ships.report_row()
    ships.there.unlisted.add(before.da_id)
    await ships.passes(ROUND)
    after = await ships.report_row()
    assert (after.state, after.da_id, after.da_code) == ("there", before.da_id, before.da_code)


@pytest.mark.parametrize("how", ["deleted", "hidden"])
async def test_one_without_a_note_is_gone(ships, how):
    row = await made_there(ships)
    report = ships.there.reports()[0]["id"]
    if how == "deleted":
        ships.there.erased(report)
    else:
        ships.there.unlisted.add(report)
    await ships.passes(ROUND)
    assert [found.id for found in await ships.rows()] == ([] if how == "deleted" else [row])


# --- brought back ----------------------------------------------------------------------------------------


async def given_back(ships) -> dict | None:
    resp = await ships.farm.client.post(f"{API}/takes/{ships.number}/refuse")
    assert resp.status_code == 204, resp.text
    return (await ships.shown())["restore"]


async def restores(ships, headers: dict | None = None, **numbers) -> httpx.Response:
    return await presses(ships, "restore", headers, **{"ours": (await ships.shown())["ours"], **numbers})


@pytest.mark.parametrize("shipped", [0, 12])
async def test_restored(ships, shipped):
    if shipped:
        await ships.goes(shipped)
    assert (await ships.shown())["restore"] is None
    assert await given_back(ships) == {"quantity": 20, "then": "work"}
    ships.farm.said(await restores(ships))
    assert there(ships) == ("accepted", 20, shipped, False)
    take = await ships.shown()
    assert (take["ask"], take["restore"], (await ships.row()).agreed) == (None, None, 20)
    await ships.passes(ROUND + 1)
    assert (there(ships)[1], ships.there.restored) == (20, [ships.number])


async def test_restored_with_the_request_full(ships):
    """It is "fulfilled" there with our number, and the rest may still go."""
    await ships.goes(12)
    ships.there.one(ships.number)["request"]["state"] = "fulfilled"
    assert await given_back(ships) == {"quantity": 20, "then": "closed"}
    ships.farm.said(await restores(ships))
    assert there(ships) == ("fulfilled", 20, 12, False)
    assert await asked(ships) is None
    await ships.goes(8, complete=True)
    assert there(ships) == ("fulfilled", 20, 20, True)


async def test_nothing_to_restore(ships):
    await ships.goes(12)
    await ships.sets(12)
    assert await given_back(ships) is None
    refused(await restores(ships), 409, "drukarmy_numbers_changed")
    assert ships.there.restored == []


async def test_the_order_has_changed_since(ships):
    await given_back(ships)
    refused(await restores(ships, ours=19), 409, "drukarmy_numbers_changed")
    assert ships.there.restored == []


async def test_only_who_took_it_brings_it_back(ships):
    rights = ["orders:read", "orders:update", "stock:move", "drukarmy:auth"]
    headers, _ = await _make_user(ships.farm.client, username="colleague", permissions=rights)
    await given_back(ships)
    assert (await ships.shown(**headers))["restore"] is None
    refused(await restores(ships, headers), 403, "drukarmy_not_yours")
    assert ships.there.restored == []


async def test_a_right_is_needed_to_close(ships):
    await ships.goes(12)
    await ships.becomes("completed")
    headers, _ = await _make_user(ships.farm.client, username="reader", permissions=["orders:read"])
    boss, _ = await _make_user(ships.farm.client, username="boss", permissions=["orders:read", "orders:update"])
    assert (await presses(ships, "close", headers, reserved=20, shipped=12)).status_code == 403
    ships.user.role = "user"
    ships.user.groups = [Group(name="Makers", permissions=["orders:read", "drukarmy:auth"])]
    await ships.db.commit()
    ships.farm.said(await presses(ships, "close", boss, reserved=20, shipped=12))
    assert there(ships) == ("fulfilled", 12, 12, True)


@pytest.mark.parametrize("shipped", [0, 12])
async def test_restored_and_cut_off(ships, shipped):
    """Between the two writes: the taken number is the shipped one, and a person is asked."""
    if shipped:
        await ships.goes(shipped)
    await given_back(ships)
    with pytest.MonkeyPatch.context() as down:

        def nothing(number: int, form: dict) -> httpx.Response:
            raise httpx.ConnectError("SECRET")

        down.setattr(ships.there, "changed", nothing)
        refused(await restores(ships), 502, "drukarmy_unreachable")
    await ships.passes(ROUND + 1)
    ask = (await ships.shown())["ask"]
    assert (there(ships)[1], ask["keep"]) == (shipped, True)
    ships.farm.said(await ships.presses("here"))
    assert there(ships) == ("accepted", 20, shipped, False)


@pytest.mark.parametrize("carried_out", [True, False])
async def test_the_answer_to_a_restore_was_lost(ships, carried_out):
    await given_back(ships)
    ships.there.lost, ships.there.recorded = LOST, carried_out
    if carried_out:
        ships.farm.said(await restores(ships))
        assert there(ships) == ("accepted", 20, 0, False)
    else:
        refused(await restores(ships), 502, "drukarmy_unreachable")
        assert there(ships)[0] == "cancelled"


async def test_restored_on_the_site_meanwhile(ships):
    """What BamDude was about to ask for is there; only the number is ours to set."""
    await given_back(ships)
    ships.there.brought_back(ships.number)
    refused(await restores(ships), 409, "drukarmy_numbers_changed")
