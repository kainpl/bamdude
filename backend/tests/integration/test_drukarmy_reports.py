"""An issue of goods reports itself to PrintArmy (spec drukarmy-shipping, §3).

The dispatch note and the intent of its report are written together; the report goes afterwards, by itself, and
once: what became of a sending nobody answered is read before anything is sent again. PrintArmy is the fake of
``test_drukarmy_calls``. The same tests run on PostgreSQL (``test_drukarmy_reports_postgres.py``).
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.drukarmy import DrukArmyPhoto, DrukArmyReport
from backend.app.models.group import Group
from backend.app.models.product import ProductPart
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.stock_issue import StockIssue
from backend.app.models.user import User
from backend.app.services import (
    drukarmy_photos,
    drukarmy_reports,
    drukarmy_restore,
    drukarmy_sync,
    drukarmy_takes,
    finished_stock,
)
from backend.app.services.drukarmy_reading import take_facts
from backend.tests.integration.test_drukarmy_calls import REPORTS, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_photos import left, picture
from backend.tests.integration.test_drukarmy_sync import ROUND, Kept, started
from backend.tests.integration.test_drukarmy_takes import API, farm, refused, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

WAYBILL, THERE = "20 4500 1234 5678", "20450012345678"
SHIPS = ["orders:read", "orders:update", "stock:move"]
LOST = httpx.ReadTimeout("SECRET")


class Ships(Kept):
    """A take with its order, what is printed for it, and the window that issues it."""

    issue = 0  # the last dispatch note
    report = 0  # and its report

    # --- the window ---
    async def ready(self, quantity: int) -> None:
        """So many finished units more are held for the first line."""
        (line, *_) = await self.lines()
        item = await finished_stock.item_for(self.db, line.product_id, {}, create=True)
        await finished_stock.receive(self.db, item, quantity)
        line = await self.db.get(ProjectLine, line.id, populate_existing=True)
        await finished_stock.reserve_for_line(self.db, line, line.from_finished + quantity)
        await self.db.commit()

    async def photos(self, count: int = 1) -> list[int]:
        found = []
        for _ in range(count):
            files = {"file": ("фото.jpg", picture(), "image/jpeg")}
            resp = await self.farm.client.post(f"{API}/orders/{self.project}/photos", files=files)
            assert resp.status_code == 201, resp.text
            found.append(resp.json()["id"])
        return found

    async def presses_issue(
        self,
        quantity: int,
        *,
        waybill: str | None = None,
        photos: int | list[int] = 1,
        report: bool = True,
        report_there: int | None = None,
        complete: bool = False,
        recipient: dict | None = None,
        headers: dict | None = None,
        **said,
    ) -> httpx.Response:
        (line, *_) = await self.lines()
        body = {"lines": [{"line_id": line.id, "issue": quantity}], "waybill": waybill, "complete": complete}
        body |= {"recipient": recipient or {}, "report_there": report_there}
        if report:
            photos = await self.photos(photos) if isinstance(photos, int) else photos
            body["report"] = {"method": "np", "photos": photos, **said}
        return await self.pressed("POST", f"/api/v1/projects/{self.project}/fulfilment", body, headers)

    async def issues(self, quantity: int, **how) -> dict:
        """The window's «Execute», with the goods there; the report is not looked after yet."""
        await self.ready(quantity)
        out = self.farm.said(await self.presses_issue(quantity, **how))
        self.issue, self.report = out["issue_id"], out["report_id"]
        return out

    async def pressed(self, method: str, path: str, body: dict | None, headers: dict | None = None) -> httpx.Response:
        """A door that hurries the runtime: in the tests' one connection it waits until the answer is out."""
        self.answered.clear()
        try:
            request = self.farm.client.build_request(method, path, json=body)
            if headers is not None:
                request.headers.pop("Authorization", None)
                request.headers.update(headers)
            return await self.farm.client.send(request)
        finally:
            self.answered.set()

    async def does(self, what: str, report: int | None = None, headers: dict | None = None, **body) -> httpx.Response:
        return await self.pressed("POST", f"{API}/reports/{report or self.report}/{what}", body, headers)

    async def done(self, what: str, **how) -> None:
        resp = await self.does(what, **how)
        assert resp.status_code == 204, resp.text
        await self.runs()

    # --- what follows ---
    async def runs(self) -> None:
        """What was pressed is carried out."""
        for task in list(self.runtime.hurried):
            await asyncio.wait_for(asyncio.wait({task}), 30)

    async def goes(self, quantity: int, **how) -> dict:
        out = await self.issues(quantity, **how)
        await self.runs()
        return out

    async def rows(self) -> list[DrukArmyReport]:
        found = await self.farm.all(DrukArmyReport)
        await self.db.commit()
        return found

    async def report_row(self, report: int | None = None) -> DrukArmyReport:
        return next(row for row in await self.rows() if row.id == (report or self.report))

    async def reports(self) -> list[tuple[str, str | None]]:
        return [(row.state, row.da_code) for row in await self.rows()]

    async def states(self) -> list[str]:
        return [row.state for row in await self.rows()]

    def sent(self) -> list[dict[str, str]]:
        """What was sent as reports, each without the numbers of its take."""
        return [fields for fields, _ in self.there.report_posts]

    def quantities_there(self) -> list[int]:
        return [report["quantity_sent"] for report in self.there.reports()]

    @contextmanager
    def offline(self):
        """PrintArmy cannot be reached: nothing leaves."""

        def nothing(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("SECRET")

        with pytest.MonkeyPatch.context() as down:
            down.setattr(self.there, "fulfillment", nothing)
            yield


@pytest.fixture
async def ships(farm, clock, tmp_path, monkeypatch) -> Ships:  # noqa: F811
    monkeypatch.setattr(drukarmy_sync, "_monotonic", lambda: clock.mono)
    ships = Ships(farm, await farm.db.scalar(select(User).where(User.username == "test_admin")))
    ships.answered = asyncio.Event()
    ships.answered.set()
    settled = drukarmy_sync.SyncRuntime._settled

    async def once_answered(self, *said, **how):
        await ships.answered.wait()
        return await settled(self, *said, **how)

    monkeypatch.setattr(drukarmy_sync.SyncRuntime, "_settled", once_answered)
    ships.runtime = started()
    monkeypatch.setattr(drukarmy_sync, "sync_runtime", ships.runtime)
    restarts = ships.restarts

    async def restarts_whole():
        await restarts()
        monkeypatch.setattr(drukarmy_sync, "sync_runtime", ships.runtime)

    ships.restarts = restarts_whole
    await ships.of()
    monkeypatch.setattr(drukarmy_photos.settings, "base_dir", tmp_path)
    drukarmy_photos.photo_writes.closed = False
    yield ships
    await ships.runtime.stop()
    await drukarmy_photos.drain()


# --- one note, one report -------------------------------------------------------------------------


@pytest.mark.parametrize("held", [False, True])
async def test_unknown_booking_holds_photos_even_on_refresh(ships, held):
    from uuid import uuid4

    from backend.app.models.stock_issue import NpBooking, StockIssue
    from backend.app.services import drukarmy_reports

    await ships.issues(12, photos=2)
    booking = NpBooking(issue_id=ships.issue, owner=str(uuid4()), operation=str(uuid4()), places=2, request_data={})
    ships.db.add(booking)
    await ships.db.commit()
    assert ships.number not in await drukarmy_reports.due(ships.db)
    block = ships.farm.said(await ships.farm.client.get(f"{API}/orders/{ships.project}"))
    assert block["shipments"][0]["waiting_for_waybill"] is True
    await ships.runs()
    await ships.passes(2 * ROUND)
    assert await ships.states() == ["waiting"]
    assert ships.sent() == []
    if held:
        await drukarmy_reports.hold_for_waybill(ships.db, ships.issue)
        await ships.db.delete(booking)
        await ships.db.commit()
        await ships.passes(2 * ROUND)
        assert await ships.states() == ["refused"]
        assert ships.sent() == []
        return
    note = await ships.db.get(StockIssue, ships.issue)
    # Confirmed carrier bookings store the canonical 14 digits, without display spacing.
    booking.waybill = note.waybill = THERE
    await ships.db.commit()
    await ships.passes(2 * ROUND)
    assert [r["ttn"] for r in ships.sent()] == [THERE]


@pytest.mark.parametrize("method", ["np", "datn"])
async def test_retry_report_after_refusal_leaves_without_number(ships, method):
    from uuid import uuid4

    from backend.app.i18n.api_errors import translate_sentence
    from backend.app.models.stock_issue import NpBooking
    from backend.app.services import drukarmy_reports

    await ships.issues(12, photos=1)
    ships.db.add(
        NpBooking(
            issue_id=ships.issue, owner=str(uuid4()), operation=str(uuid4()), places=1, request_data={"refused": True}
        )
    )
    await drukarmy_reports.hold_for_waybill(ships.db, ships.issue)
    await ships.db.commit()
    await ships.runs()
    assert ships.sent() == []
    assert translate_sentence((await ships.report_row()).reason, "uk").startswith("Перевірте ТТН")
    if method == "np":
        await ships.done("retry")
    else:
        (photo,) = await ships.photos()
        await ships.done("change", method="datn", photos=[photo])
    await ships.passes(2 * ROUND)
    assert await ships.states() == ["there"]
    (sent,) = ships.sent()
    assert sent["shipping_method"] == method and not sent.get("ttn")


async def test_one_note_one_report(ships):
    await ships.goes(20, waybill=WAYBILL, photos=2, comment="Дякуємо")
    (report,) = ships.there.reports()
    assert (report["quantity_sent"], report["ttn"], report["images_count"]) == (20, THERE, 2)
    assert await ships.reports() == [("there", report["code"])]
    assert ships.sent() == [
        {
            "fulfillment_request_id": str(ships.number),
            "quantity_sent": "20",
            "shipping_method": "np",
            "ttn": WAYBILL,
            "fulfillment_request_comment": "Дякуємо",
        }
    ]
    await ships.passes(2 * ROUND)
    assert len(ships.sent()) == 1
    row = await ships.report_row()
    assert (row.issue_id, row.da_id, row.da_quantity, row.agreed_waybill) == (ships.issue, report["id"], 20, WAYBILL)


async def test_the_other_way(ships):
    await ships.goes(20, method="datn")
    (report,) = ships.there.reports()
    assert (report["shipping_method"], report["ttn"]) == ("datn", report["code"])
    row = await ships.report_row()
    assert (row.state, row.da_waybill, row.agreed_waybill) == ("there", report["code"], report["code"])


async def test_what_happened_to_the_parcel(ships):
    await ships.goes(20)
    (report,) = ships.there.reports()
    report["ttn_status"] = "received"
    ships.there.rate(report["id"], "mediocre", 17)
    await ships.passes(ROUND)
    row = await ships.report_row()
    assert (row.parcel, row.quality, row.accepted, row.da_quantity) == ("received", "mediocre", 17, 20)


async def test_only_the_units_of_the_take_are_reported(ships):
    """Loose parts that go out with the same note are not theirs to count."""
    (part, *_) = await ships.farm.all(ProductPart)
    await ships.adds(1, mode="parts", counts={part.id: 1})
    await ships.prints(1, line=1)
    await ships.ready(20)
    order = f"/api/v1/projects/{ships.project}/fulfilment"
    units, loose = ships.farm.said(await ships.farm.client.get(order))["lines"]
    parts = [{"part_id": part.id, "receive": 1, "issue": 1}]
    lines = [{"line_id": units["line_id"], "issue": 20}, {"line_id": loose["line_id"], "parts": parts}]
    body = {"lines": lines, "report": {"method": "np", "photos": await ships.photos()}}
    out = ships.farm.said(await ships.pressed("POST", order, body))
    await ships.runs()
    assert (out["issue_units"], ships.quantities_there()) == (21, [20])


async def test_another_product_of_the_order_is_not_theirs_to_count(ships):
    product = ships.farm.said(await ships.farm.client.post("/api/v1/products/", json={"name": "Подарунок"}))["id"]
    order = f"/api/v1/projects/{ships.project}"
    ships.farm.said(await ships.farm.client.post(f"{order}/lines", json={"product_id": product, "quantity": 2}))
    await ships.ready(20)
    ours, gift = await ships.lines()
    item = await finished_stock.item_for(ships.db, product, {}, create=True)
    await finished_stock.receive(ships.db, item, 2)
    await finished_stock.reserve_for_line(ships.db, await ships.db.get(ProjectLine, gift.id), 2)
    await ships.db.commit()
    lines = [{"line_id": ours.id, "issue": 20}, {"line_id": gift.id, "issue": 2}]
    body = {"lines": lines, "report": {"method": "np", "photos": await ships.photos()}}
    out = ships.farm.said(await ships.pressed("POST", f"{order}/fulfilment", body))
    await ships.runs()
    assert (out["issue_units"], ships.quantities_there()) == (22, [20])


# --- a lost answer ------------------------------------------------------------------------------------


@pytest.mark.parametrize("waybill", [WAYBILL, None])
@pytest.mark.parametrize("recorded", [True, False])
async def test_a_lost_answer(ships, recorded, waybill):
    ships.there.report_answers = [(LOST, recorded)]
    await ships.goes(20, waybill=waybill)
    assert (len(ships.sent()), await ships.states()) == (1, ["there"] if recorded else ["waiting"])
    await ships.passes(4)
    assert len(ships.sent()) == 1
    await ships.passes(2)
    assert len(ships.sent()) == (1 if recorded else 2)
    assert (ships.quantities_there(), await ships.states()) == ([20], ["there"])


async def test_a_waybill_changed_before_the_lost_answer_was_read(ships):
    """What is looked for is what the report went with, not what the note says now."""
    posted = ships.there.posted
    with pytest.MonkeyPatch.context() as down:

        def unreachable(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("SECRET")

        def lost(fields, files):
            posted(fields, files)
            down.setattr(ships.there, "fulfillment", unreachable)
            raise LOST

        down.setattr(ships.there, "posted", lost)
        await ships.goes(20, waybill=WAYBILL)
        note = await ships.farm.client.patch(f"/api/v1/stock-issues/{ships.issue}", json={"waybill": "59000000000001"})
        assert (note.status_code, await ships.states()) == (200, ["waiting"])
    await ships.passes(6)
    assert (ships.quantities_there(), len(ships.sent())) == ([20], 1)
    row, (report,) = await ships.report_row(), ships.there.reports()
    assert (row.state, row.agreed_waybill, report["ttn"]) == ("there", "59000000000001", "59000000000001")


@pytest.mark.parametrize("recorded", [True, False])
async def test_a_restart_in_the_middle(ships, recorded):
    """The process ends while the photos go; the next one knows that it was sending."""
    posted = ships.there.posted

    def cut(fields, files):
        ships.there.posted = posted
        if recorded:
            posted(fields, files)
        raise asyncio.CancelledError

    ships.there.posted = cut
    await ships.goes(20)
    await ships.restarts()
    assert (await ships.report_row()).sent_at is not None
    await ships.passes(6)
    assert (ships.quantities_there(), await ships.states()) == ([20], ["there"])


@pytest.mark.parametrize("answer", [httpx.Response(500), httpx.Response(408), httpx.Response(201, json={})])
async def test_an_answer_that_says_nothing_is_a_lost_one(ships, answer):
    ships.there.report_answers = [(answer, True)]
    await ships.goes(20)
    assert (ships.quantities_there(), await ships.states()) == ([20], ["there"])


async def test_two_alike_without_a_waybill(ships):
    """Two parcels of four, and the answer to the first is lost: two reports, and nobody is asked."""
    ships.there.report_answers = [(LOST, True)]
    await ships.goes(4)
    await ships.goes(4)
    assert (ships.quantities_there(), await ships.states()) == ([4, 4], ["there", "there"])


async def test_two_alike_and_the_first_never_came(ships):
    ships.there.report_answers = [(LOST, False)]
    await ships.goes(4)
    await ships.goes(4)
    assert (len(ships.sent()), await ships.states()) == (1, ["waiting", "waiting"])  # one after another
    await ships.passes(6)
    assert (ships.quantities_there(), await ships.states()) == ([4, 4], ["there", "there"])


async def test_two_alike_issued_offline(ships):
    with ships.offline():
        await ships.goes(4)
        await ships.goes(4)
        assert (ships.sent(), await ships.states()) == ([], ["waiting", "waiting"])
    await ships.passes(6)
    assert (ships.quantities_there(), await ships.states()) == ([4, 4], ["there", "there"])


async def test_what_never_left_is_no_lost_answer(ships):
    """Reached for the reading and not for the report: nothing is there, and the pause is short all the same."""
    ships.there.report_answers = [(httpx.ConnectError("SECRET"), False)]
    await ships.goes(20)
    row = await ships.report_row()
    assert (row.state, row.sent_at, row.reason) == ("waiting", None, "PrintArmy did not answer. Try again later.")
    await ships.passes(4)
    assert len(ships.sent()) == 1
    await ships.passes(2)
    assert (ships.quantities_there(), await ships.states()) == ([20], ["there"])
    assert (await ships.report_row()).reason is None


async def test_a_list_is_no_reading_for_a_report(ships):
    """A round's list may be minutes old when a take's turn comes."""
    with ships.offline():
        await ships.goes(8, waybill=WAYBILL)
    listed = take_facts(ships.there.one(ships.number)), drukarmy_takes._now()
    ships.there.ship(ships.number, 8, ttn=THERE)
    ships.there.clock.forward(600)
    await drukarmy_sync.settle(ships.db, ships.number, facts=listed)
    assert (ships.sent(), await ships.states()) == ([], ["there"])


async def test_offline_costs_one_question_in_five_minutes(ships):
    """For all the takes of a person together, whatever waits for them."""
    asked = []

    def nothing(request: httpx.Request) -> httpx.Response:
        asked.append(ships.there.clock.mono)
        raise httpx.ConnectError("SECRET")

    with pytest.MonkeyPatch.context() as down:
        down.setattr(ships.there, "fulfillment", nothing)
        await ships.goes(4)
        await ships.passes(4)
        assert len(asked) == 1
        await ships.passes(21)
    assert len(asked) <= 8  # its own pace and the rounds'


async def test_offline_one_parcel_a_minute_for_all_of_a_person(ships):
    """An answer that does not come may take half a minute, and the next parcel would wait as long again."""
    asked = []

    def nothing(request: httpx.Request) -> httpx.Response:
        if (take := request.url.path.rpartition("/")[2]).isdigit():
            asked.append((ships.there.clock.mono, int(take)))
        raise httpx.ConnectError("SECRET")

    first = ships.number
    await ships.issues(4)
    await ships.of()
    await ships.issues(4)
    with pytest.MonkeyPatch.context() as down:
        down.setattr(ships.there, "fulfillment", nothing)
        await ships.runs()
        asked.clear()
        await ships.passes(6)
    assert ships.number != first
    assert len(asked) == len({when for when, _ in asked}) >= 1
    await ships.passes(7)
    assert await ships.states() == ["there", "there"]


# --- is it that one -----------------------------------------------------------------------------------


async def test_the_same_waybill_there_is_ours(ships):
    report = ships.there.ship(ships.number, 20, ttn=THERE)
    await ships.goes(20, waybill=WAYBILL)
    row = await ships.report_row()
    assert (ships.sent(), row.state, row.da_id) == ([], "there", report)


async def test_one_known_before_is_asked_about_too(ships):
    """Its person may have reported on the site first and issued the goods here afterwards."""
    report = ships.there.ship(ships.number, 4)
    await ships.passes(ROUND + 1)
    assert await ships.states() == ["there"]
    await ships.goes(4)
    row = await ships.report_row()
    assert (ships.sent(), row.state, row.asks) == ([], "asking", report)
    await ships.done("answer", site_report=report, same=False)
    assert (ships.quantities_there(), await ships.states()) == ([4, 4], ["there", "there"])


async def test_one_counted_when_the_order_was_made_is_not_asked_about(ships):
    """Its units are not in the order's quantity, so no note of the order can be it."""
    number = ships.farm.taken_there(20, state="accepted")
    ships.there.ship(number, 4)
    ships.number, ships.project = number, (await ships.farm.order(number))["project_id"]
    await ships.goes(4)
    assert (ships.quantities_there(), await ships.states()) == ([4, 4], ["there"])


async def clock_ahead(ships) -> None:
    """This computer's clock was hours ahead of PrintArmy's when the order was made."""
    made = drukarmy_takes._now() + timedelta(hours=3)
    await ships.db.execute(update(Project).where(Project.id == ships.project).values(created_at=made))
    await ships.db.commit()


async def test_a_clock_ahead_hides_no_report_of_the_site(ships):
    await clock_ahead(ships)
    report = ships.there.ship(ships.number, 4)
    await ships.goes(4)
    row = await ships.report_row()
    assert (ships.sent(), row.state, row.asks) == ([], "asking", report)
    assert report in [found.da_id for found in await ships.rows()]


@pytest.mark.parametrize("waybill", [None, WAYBILL])
async def test_a_clock_ahead_hides_no_report_of_our_own(ships, waybill):
    await clock_ahead(ships)
    ships.there.report_answers.append((LOST, True))
    await ships.goes(8, waybill=waybill)
    await ships.passes(6)
    assert (len(ships.sent()), ships.quantities_there(), await ships.states()) == (1, [8], ["there"])


async def asked(ships) -> int:
    """A report of as many was made on the site meanwhile, and nothing tells whose it is."""
    report = ships.there.ship(ships.number, 4)
    await ships.goes(4, waybill=WAYBILL)
    row = await ships.report_row()
    assert (ships.sent(), row.state, row.asks) == ([], "asking", report)
    return report


async def test_it_is_the_one(ships):
    report = await asked(ships)
    await ships.done("answer", site_report=report, same=True)
    row = await ships.report_row()
    assert (ships.sent(), row.state, row.da_id, row.asks) == ([], "there", report, None)
    assert (row.agreed_waybill, ships.there.reports()[0]["ttn"]) == (WAYBILL, "20450012345678")


async def test_it_is_another_one(ships):
    report = await asked(ships)
    await ships.done("answer", site_report=report, same=False)
    assert (ships.quantities_there(), await ships.states()) == ([4, 4], ["there", "there"])
    assert (await ships.report_row()).da_id != report


async def test_the_one_asked_about_is_gone(ships):
    report = await asked(ships)
    ships.there.one(ships.number)["fulfillment_reports"].clear()
    refused(await ships.does("answer", site_report=report + 1, same=True), 409, "drukarmy_report_changed")
    await ships.passes(ROUND)
    assert (ships.quantities_there(), await ships.states()) == ([4], ["there"])


async def test_a_question_holds_no_other(ships):
    await asked(ships)
    await ships.goes(3)
    # the one it is asked about has its own row too: nobody has said that it is the note's
    assert (ships.quantities_there(), await ships.states()) == ([4, 3], ["asking", "there", "there"])


async def test_rated_before_it_was_read(ships):
    """What was sent is compared, not what is left of it."""
    report = ships.there.ship(ships.number, 20, ttn=THERE)
    ships.there.rate(report, "mediocre", 17)
    await ships.goes(20, waybill=WAYBILL)
    row = await ships.report_row()
    assert (ships.sent(), row.state, row.da_id) == ([], "there", report)
    assert (row.da_quantity, row.accepted, row.quality) == (20, 17, "mediocre")


async def test_a_rated_one_that_is_hidden_there(ships):
    """How many it was nobody says: the number that is left is all there is to compare."""
    ships.there.hidden.add(report := ships.there.ship(ships.number, 20, ttn=THERE))
    ships.there.rate(report, "mediocre", 17)
    await ships.goes(20, waybill="59000000000001")
    assert (len(ships.sent()), await ships.states()) == (1, ["there", "there"])


# --- beside the numbers ---------------------------------------------------------------------------------


async def test_the_larger_number_goes_first(ships):
    await ships.sets(25)
    await ships.goes(25)
    take = ships.there.one(ships.number)
    assert ships.there.puts[0]["reserved"] == 25
    assert (take["state"], take["reserved"], take["shipped"]) == ("fulfilled", 25, 25)
    await ships.passes(2)
    assert await ships.asks() is None


async def test_a_smaller_one_does_not_hold_it(ships):
    await ships.sets(12)
    await ships.goes(12, complete=True)
    take = ships.there.one(ships.number)
    assert (take["reserved"], take["shipped"], await ships.states()) == (20, 12, ["there"])
    await ships.passes(ROUND)
    assert [put for put in ships.there.puts if "reserved" in put] == []


async def test_a_question_of_the_numbers_does_not_hold_it(ships):
    await ships.sets(25)
    ships.lands(30)
    await ships.goes(8)
    assert (ships.quantities_there(), [put for put in ships.there.puts if "reserved" in put]) == ([8], [])


async def test_a_finished_take_gets_no_number(ships):
    """It would be cancelled by one: it is in the archive, and the report alone adds to it."""
    await ships.goes(20)
    ships.there.put(ships.number, archived=True)
    await ships.sets(25)
    await ships.goes(5)
    take = ships.there.one(ships.number)
    assert (take["state"], take["reserved"], take["shipped"]) == ("fulfilled", 25, 25)
    assert [put for put in ships.there.puts if "reserved" in put] == []


# --- refused ----------------------------------------------------------------------------------------------


async def not_accepted(ships) -> None:
    """The waybill is in another report of the request."""
    ships.there.ship(ships.number, 4, ttn=THERE)
    await ships.goes(8, waybill=WAYBILL)
    row = await ships.report_row()
    assert (len(ships.sent()), row.state, row.sent_at) == (1, "refused", None)
    assert row.reason == "PrintArmy already has this waybill in another report of the same print request."


async def test_refused_once(ships):
    await not_accepted(ships)
    await ships.passes(2 * ROUND)
    assert len(ships.sent()) == 1
    await ships.goes(3)
    assert (ships.quantities_there(), await ships.states()) == ([4, 3], ["refused", "there", "there"])


async def test_a_refused_one_asks_nothing(ships):
    """One like it without a waybill is no answer to it: what to do with it is asked already."""
    await not_accepted(ships)
    ships.there.ship(ships.number, 8)
    await ships.passes(ROUND)
    row = await ships.report_row()
    assert (row.state, row.asks, row.reason is None) == ("refused", None, False)
    # The one on the site is seen meanwhile, and is asked about when the refused one is to go again.
    (report,) = [found["id"] for found in ships.there.reports() if found["quantity_sent"] == 8]
    assert report in [found.da_id for found in await ships.rows()]
    await ships.done("without-waybill")
    row = await ships.report_row()
    assert (row.state, row.asks, len(ships.sent())) == ("asking", report, 1)


async def test_their_own_words_are_kept_for_the_person(ships, caplog):
    said = ships.there.refused_field("images", "invalid", "Фото пошкоджене")
    ships.there.report_answers = [(said, False)]
    await ships.goes(8)
    row = await ships.report_row()
    assert (row.state, row.reason) == ("refused", "PrintArmy did not accept this report: Фото пошкоджене")
    assert "пошкоджене" not in caplog.text


async def test_the_report_of_a_refused_one_is_found(ships):
    """Its person has made it on the site instead."""
    await not_accepted(ships)
    ships.there.one(ships.number)["fulfillment_reports"].clear()
    report = ships.there.ship(ships.number, 8, ttn=THERE)
    await ships.passes(ROUND)
    row = await ships.report_row()
    assert (row.state, row.da_id, len(ships.sent())) == ("there", report, 1)


async def test_tried_again(ships):
    await not_accepted(ships)
    ships.there.one(ships.number)["fulfillment_reports"].clear()
    await ships.done("retry")
    assert (ships.quantities_there(), await ships.states()) == ([8], ["there"])


async def test_pending_carrier_reservation_explains_why_change_is_blocked(ships):
    from uuid import uuid4

    from backend.app.models.stock_issue import NpBooking

    await not_accepted(ships)
    ships.db.add(
        NpBooking(
            issue_id=ships.issue, owner=ships.user.account_identity, operation=str(uuid4()), places=1, request_data={}
        )
    )
    await ships.db.commit()
    (photo,) = await ships.photos()
    refused(await ships.does("change", method="np", photos=[photo], waybill="59000000000001"), 409, "np_pending")


async def test_changed(ships):
    await not_accepted(ships)
    before = (await ships.report_row()).id
    (photo,) = await ships.photos()
    await ships.done("change", method="datn", comment="Інша коробка", photos=[photo], waybill="AB 12")
    fields, files = ships.there.report_posts[-1]
    assert (fields["shipping_method"], fields["ttn"]) == ("datn", "AB 12")
    assert (fields["fulfillment_request_comment"], len(files)) == ("Інша коробка", 1)
    assert (ships.quantities_there(), await ships.states()) == ([4, 8], ["there", "there"])
    assert await ships.db.scalar(select(StockIssue.waybill).where(StockIssue.id == ships.issue)) == "AB 12"
    of_report = await ships.farm.all(DrukArmyPhoto, DrukArmyPhoto.report_id == before)
    assert [row.id for row in of_report] == [photo]
    await ships.db.commit()


async def test_given_up(ships):
    await not_accepted(ships)
    await ships.done("drop")
    (photo,) = await ships.farm.all(DrukArmyPhoto)
    assert (await ships.states(), photo.report_id) == (["dropped", "there"], None)
    await ships.passes(ROUND)
    assert len(ships.sent()) == 1
    # The note may be told of after all, by the same door as one that never was.
    body = {"issue_id": ships.issue, "method": "datn", "photos": [photo.id]}
    await ships.db.commit()
    out = ships.farm.said(await ships.pressed("POST", f"{API}/orders/{ships.project}/reports", body))
    await ships.runs()
    assert (out["report_id"], len(await ships.rows())) == (ships.report, 2)
    # By another way of delivery the same letters are another number there.
    assert (ships.quantities_there(), await ships.states()) == ([4, 8], ["there", "there"])


async def test_without_the_waybill(ships):
    await not_accepted(ships)
    ships.there.report_answers.append((httpx.Response(400, json={"message": "no"}), False))
    await ships.done("without-waybill")
    assert await ships.states() == ["refused", "there"]
    (photo,) = await ships.farm.all(DrukArmyPhoto)
    await ships.db.commit()
    # Said once: a report refused for something else and changed goes without it as well.
    await ships.done("change", method="np", comment="Одна коробка", photos=[photo.id])
    fields, files = ships.there.report_posts[-1]
    assert "ttn" not in fields and len(files) == 1
    assert fields["fulfillment_request_comment"] == f"ТТН {WAYBILL}\nОдна коробка"
    row = await ships.report_row()
    assert (row.state, row.unshared, row.agreed_waybill) == ("there", WAYBILL, "")
    assert await ships.db.scalar(select(StockIssue.waybill).where(StockIssue.id == ships.issue)) == WAYBILL


async def test_a_photo_that_cannot_be_read(ships):
    with ships.offline():
        await ships.goes(8)
    (photo,) = await ships.farm.all(DrukArmyPhoto)
    await ships.db.commit()
    drukarmy_photos.file_of(photo).unlink()
    await ships.passes(6)
    row = await ships.report_row()
    assert (ships.sent(), row.state) == ([], "refused")
    assert row.reason == "A photo of this parcel cannot be read. Choose its photos again."


async def test_what_is_there_cannot_be_changed(ships):
    await ships.goes(20)
    (photo,) = await ships.farm.all(DrukArmyPhoto)
    await ships.db.commit()
    changed = {"method": "np", "photos": [photo.id]}
    answers = [
        await ships.does("retry"),
        await ships.does("without-waybill"),
        await ships.does("drop"),
        await ships.does("change", **changed),
        await ships.does("answer", site_report=1, same=True),
    ]
    for answer in answers:
        refused(answer, 409, "drukarmy_report_changed")
    assert (await ships.does("retry", report=10**6)).status_code == 404


# --- what may become of the take and of the order ---------------------------------------------------------


@pytest.mark.parametrize("whose", ["theirs", "ours"])
async def test_the_take_was_cancelled(ships, whose):
    with ships.offline():
        await ships.goes(12)
    if whose == "ours":
        assert (await ships.farm.refuse(ships.number)).status_code == 204
        await ships.becomes("cancelled")
    else:
        ships.there.one(ships.number).update(state="cancelled", reserved=0, printed=0)
    await ships.passes(6)
    take = ships.there.one(ships.number)
    assert (take["state"], take["shipped"], await ships.states()) == ("cancelled", 12, ["there"])


async def test_the_order_is_gone(ships):
    with ships.offline():
        await ships.goes(12)
    order = f"/api/v1/projects/{ships.project}"
    assert (await ships.farm.client.delete(order)).status_code == 200
    await drukarmy_photos.drain()
    assert len(left()) == 2  # the picture and its small copy: they still have to go there
    refused(await ships.farm.client.post(f"{API}/takes/{ships.number}/order", json={}), 409, "drukarmy_report_waits")
    await ships.passes(6)
    await drukarmy_photos.drain()
    assert (ships.quantities_there(), await ships.states(), left()) == ([12], ["there"], [])
    assert (await ships.farm.order(ships.number))["state"] == "ordered"


async def test_an_order_that_is_gone_moves_no_number(ships):
    with ships.offline():
        await ships.goes(12)
    await ships.farm.client.delete(f"/api/v1/projects/{ships.project}")
    ships.lands(30)
    await ships.passes(ROUND)
    assert (ships.there.puts, ships.quantities_there()) == ([], [12])


async def test_a_completed_order_is_followed_until_it_went(ships):
    with ships.offline():
        await ships.goes(20, complete=True)
    await ships.passes(6)
    assert (ships.quantities_there(), await ships.states()) == ([20], ["there"])


# --- who ----------------------------------------------------------------------------------------------------


async def test_a_colleague_ships_in_the_takers_name(ships):
    await ships.ready(20)
    photos = await ships.photos()
    headers, colleague = await _make_user(ships.farm.client, username="colleague", permissions=SHIPS)
    out = ships.farm.said(await ships.presses_issue(20, photos=photos, headers=headers))
    await ships.runs()
    ships.report = out["report_id"]
    row = await ships.report_row()
    assert (ships.quantities_there(), row.state, row.created_by_id) == ([20], "there", colleague)


async def test_who_may(ships):
    await ships.ready(20)
    photos = await ships.photos()
    reader, _ = await _make_user(ships.farm.client, username="reader", permissions=["orders:read", "orders:update"])
    assert (await ships.presses_issue(20, photos=photos, headers=reader)).status_code == 403
    raw, hashed, prefix = generate_api_key()
    owner = {"user_id": ships.user.id, "owner_identity": ships.user.account_identity, "contract_version": 1}
    rights = {"can_access_cloud": True, "can_read_status": True, "can_control_printer": True}
    ships.db.add(APIKey(name="k", key_hash=hashed, key_prefix=prefix, enabled=True, **owner, **rights))
    await ships.db.commit()
    key = {"X-API-Key": raw}
    assert (await ships.presses_issue(20, photos=photos, headers=key)).status_code == 403
    assert await ships.rows() == []
    out = await ships.presses_issue(8, report=False, headers=key)
    assert (out.status_code, out.json().get("report_id")) == (200, None), out.text
    with ships.offline():
        await ships.goes(8)
    for headers in (reader, key):
        for what in ("retry", "drop", "without-waybill", "change", "answer"):
            assert (await ships.does(what, headers=headers)).status_code == 403, what
        path = f"{API}/orders/{ships.project}/reports"
        assert (await ships.pressed("POST", path, {"issue_id": ships.issue}, headers)).status_code == 403


@pytest.mark.parametrize("why", ["disconnected", "another account", "no right"])
async def test_nobody_to_ask_for(ships, why):
    await ships.passes(5)
    if why == "disconnected":
        values = {"drukarmy_refresh_token": None, "drukarmy_token": None}
    elif why == "another account":
        values = {"drukarmy_code": "zz99"}
    else:
        values = {}
        ships.user.role = "user"
        ships.user.groups = [Group(name="Shippers", permissions=SHIPS)]
    if values:
        await ships.db.execute(update(User).where(User.id == ships.user.id).values(**values))
    await ships.db.commit()
    ships.reads()
    ships.there.requests.clear()
    await ships.goes(8)
    await ships.passes(ROUND)
    assert (ships.reads(), ships.there.requests, ships.sent()) == ([], [], [])
    assert (await ships.states(), (await ships.shown())["connected"]) == (["waiting"], False)


# --- what the window may ask for -------------------------------------------------------------------------


async def nothing_was_issued(ships) -> bool:
    issues = await ships.farm.all(StockIssue)
    await ships.db.commit()
    return issues == [] and await ships.rows() == []


async def test_nothing_of_the_take_in_the_note(ships):
    await ships.issues(20, report=False)
    refused(await ships.presses_issue(0, complete=True), 409, "drukarmy_nothing_to_report")
    assert await ships.rows() == []
    state = f"/api/v1/projects/{ships.project}"
    assert ships.farm.said(await ships.farm.client.get(state))["status"] == "active"


async def test_photos_that_are_not_free(ships):
    await ships.ready(8)
    assert (await ships.presses_issue(8, photos=[10**6])).status_code == 404
    assert await nothing_was_issued(ships)
    assert (await ships.presses_issue(8, photos=[])).status_code == 422


@pytest.mark.parametrize("state", ["application", "rejected"])
async def test_before_the_test_print_is_accepted(ships, state):
    ships.farm.there(ships.number, state=state)
    await ships.passes(5)
    await ships.ready(8)
    refused(await ships.presses_issue(8), 409, "drukarmy_not_accepted")
    assert await nothing_was_issued(ships)


async def test_an_ordinary_order_has_nothing_to_report(ships):
    customer = (await ships.farm.client.post("/api/v1/customers", json={"name": "Сусід"})).json()["id"]
    order = (await ships.farm.client.post("/api/v1/projects", json={"name": "П", "customer_id": customer})).json()
    ships.project = order["id"]
    body = {"issue_id": 1, "method": "np", "photos": [1]}
    assert (await ships.pressed("POST", f"{API}/orders/{ships.project}/reports", body)).status_code == 404


async def test_a_linked_order_reports_only_the_next_dispatch_once(ships):
    from backend.tests.integration.test_drukarmy_takes import REQUEST

    # The maker issued five here and reported those five on PrintArmy before linking.
    (source,) = await ships.lines()
    original = await ships.db.get(Project, ships.project)
    existing = Project(name="Existing", customer_id=original.customer_id)
    ships.db.add(existing)
    await ships.db.flush()
    line = ProjectLine(project_id=existing.id, product_id=source.product_id, quantity=20)
    ships.db.add(line)
    await ships.db.commit()
    ships.project = existing.id
    await ships.issues(5, report=False)
    old_issue = ships.issue
    ships.number = ships.farm.taken_there(20, state="accepted")
    ships.there.ship(ships.number, 5)
    link = {
        "project_id": existing.id,
        "line_id": line.id,
        "product_id": source.product_id,
        "quantity": 20,
        "issued": 5,
        "request_id": REQUEST,
        "reserved": 20,
        "shipped": 5,
    }
    ships.farm.said(await ships.pressed("POST", f"{API}/takes/{ships.number}/link", link))
    await ships.passes(ROUND)
    assert ships.sent() == [] and await ships.rows() == []
    body = {"issue_id": old_issue, "method": "np", "photos": await ships.photos()}
    refused(
        await ships.pressed("POST", f"{API}/orders/{ships.project}/reports", body), 409, "drukarmy_nothing_to_report"
    )
    await ships.goes(3, waybill=WAYBILL)
    await ships.passes(2 * ROUND)
    assert [post["quantity_sent"] for post in ships.sent()] == ["3"]
    assert await ships.states() == ["there"]


async def test_a_note_without_a_report_gets_one(ships):
    out = await ships.issues(20, waybill=WAYBILL, report=False, complete=True)
    assert (out["report_id"], await ships.rows()) == (None, [])
    path, photos = f"{API}/orders/{ships.project}/reports", await ships.photos()
    body = {"issue_id": ships.issue, "method": "np", "photos": photos}
    assert (await ships.pressed("POST", path, {**body, "issue_id": 10**6})).status_code == 404
    ships.farm.said(await ships.pressed("POST", path, body))
    await ships.runs()
    assert (ships.sent()[0]["ttn"], await ships.states()) == (WAYBILL, ["there"])
    refused(await ships.pressed("POST", path, body), 409, "drukarmy_report_changed")


# --- by itself -------------------------------------------------------------------------------------------


async def test_held_after_a_restore_only_what_is_pressed_goes(ships):
    with ships.offline():
        await ships.goes(4)
    ships.db.add(Settings(key=drukarmy_restore.HELD, value="true"))
    await ships.db.commit()
    await ships.sets(25)
    first = ships.report
    await ships.passes(ROUND)
    assert ships.sent() == []
    await ships.goes(8)
    assert (ships.quantities_there(), await ships.states(), ships.there.puts) == ([8], ["waiting", "there"], [])
    await ships.done("retry", report=first)
    assert (ships.quantities_there(), ships.there.puts) == ([8, 4], [])


async def test_a_long_upload_holds_no_page(ships, monkeypatch):
    """The photos go for minutes, and the take is in one pair of hands meanwhile."""
    monkeypatch.setattr(drukarmy_takes, "_PATIENCE", 0.05)
    inside, go = asyncio.Event(), asyncio.Event()

    async def uploads():
        inside.set()
        await go.wait()

    ships.there.before[f"POST {REPORTS}"] = uploads
    await ships.issues(20)
    await asyncio.wait_for(inside.wait(), 10)
    await ships.opens()  # what is kept
    resp = await ships.prolongs()
    refused(resp, 409, "drukarmy_busy")
    assert "посилку або зразок" in resp.json()["detail"]["message"]
    refused(await ships.farm.refuse(ships.number), 409, "drukarmy_busy")
    refused(await ships.does("retry"), 409, "drukarmy_busy")
    assert await ships.runtime.quiesce_for_restore(0.05) is False
    go.set()
    await ships.runs()
    assert (await ships.states(), await ships.runtime.quiesce_for_restore(5)) == (["there"], True)


async def test_the_page_sends_no_parcel(ships):
    with ships.offline():
        await ships.goes(20)
    ships.there.clock.forward(600)
    await ships.opens()
    assert ships.sent() == []
    await ships.passes(1)
    assert ships.quantities_there() == [20]


async def test_a_list_read_before_the_note_decides_nothing(ships):
    """The round's list was asked for a moment before; the report is judged by a reading of its own."""
    with ships.offline():
        await ships.goes(4)
    ships.there.clock.forward(600)
    ships.reads()
    await ships.passes(ROUND)
    reads = ships.reads()
    assert f"/{ships.number}" in reads[: reads.index(REPORTS)]
    assert ships.quantities_there() == [4]


async def test_no_secret_in_the_log(ships, caplog):
    ships.there.report_answers = [(LOST, False), (httpx.ConnectError("SECRET"), False)]
    await ships.goes(20, comment="SECRET", waybill="SECRET 1")
    await ships.passes(12)
    assert (await ships.states(), "SECRET" in caplog.text) == (["there"], False)


async def test_a_clock_that_was_set_back_holds_nothing():
    now = drukarmy_takes._now()
    row = DrukArmyReport(sent_at=now + timedelta(days=1), try_after=now + timedelta(days=1))
    assert drukarmy_reports.is_due(row, now)
    row = DrukArmyReport(sent_at=None, try_after=now + timedelta(minutes=1))
    assert not drukarmy_reports.is_due(row, now)
