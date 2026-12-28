"""A PrintArmy take and its order kept at one number (spec drukarmy-progress, §1 and §2).

BamDude looks once a minute at its own lines and every half an hour at PrintArmy; the order's page looks
at once. Whoever looks, one side's change goes to the other, and what only a person can decide waits for
them. PrintArmy is the fake of ``test_drukarmy_calls``. The same tests run on PostgreSQL
(``test_drukarmy_sync_postgres.py``).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyTake, DrukArmyVariant
from backend.app.models.group import Group
from backend.app.models.product import ProductPart
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import archive_defects, drukarmy_sync, drukarmy_takes, finished_stock, line_config
from backend.app.services.drukarmy_quantity import Move, decide
from backend.tests.integration.test_drukarmy_calls import TAKES, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL, file
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import Taken, one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, card, farm, ukrainian  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ROUND = 30  # minutes; the first one comes after five


class Kept(Taken):
    """A take with its order, and BamDude's own passes over it."""

    runtime: drukarmy_sync.SyncRuntime

    async def passes(self, minutes: int) -> None:
        for _ in range(minutes):
            self.there.clock.forward(60)
            await self.runtime.tick()

    async def lives(self, days: float) -> None:
        """So many days, a pass every half an hour, and PrintArmy's own check once a day."""
        for half_hour in range(1, round(days * 48) + 1):
            self.there.clock.forward(ROUND * 60)
            await self.runtime.tick()
            if half_hour % 48 == 0:
                self.there.daily()

    async def restarts(self) -> None:
        """BamDude goes and comes back: what it only remembered is gone."""
        await self.runtime.stop()
        self.runtime = started()

    async def opens(self) -> None:
        """Who took it opens the order's page."""
        self.farm.said(await self.farm.client.post(f"{API}/orders/{self.project}/read"))

    # --- the order ---
    async def lines(self) -> list[ProjectLine]:
        found = await self.farm.all(ProjectLine, ProjectLine.project_id == self.project)
        await self.db.commit()
        return found

    async def quantities(self) -> list[int]:
        return [line.quantity for line in await self.lines()]

    async def sets(self, quantity: int) -> None:
        """A person edits the first line."""
        (line, *_) = await self.lines()
        path = f"/api/v1/projects/{self.project}/lines/{line.id}"
        resp = await self.farm.client.patch(path, json={"quantity": quantity})
        assert resp.status_code == 200, resp.text

    async def adds(self, quantity: int, mode: str = "product", **configuration) -> None:
        """One more line of the same product."""
        (line, *_) = await self.lines()
        row = ProjectLine(project_id=self.project, product_id=line.product_id, quantity=quantity, mode=mode)
        self.db.add(row)
        await self.db.flush()
        how = {"choices": None, "counts": None, **configuration}
        await line_config.seed_line(self.db, row, unsliced_ok=True, **how)
        await self.db.commit()

    async def by_bamdude(self) -> list[list[int]]:
        """The changes of the quantity the journal puts down to PrintArmy."""
        events = await self.farm.all(ProjectEvent, ProjectEvent.project_id == self.project)
        await self.db.commit()
        ours = [e.payload for e in events if e.kind == "line_changed" and e.payload.get("source") == "drukarmy"]
        return [payload["changes"]["quantity"] for payload in ours]

    async def becomes(self, status: str) -> None:
        await self.db.execute(update(Project).where(Project.id == self.project).values(status=status))
        await self.db.commit()

    async def prints(self, quantity: int, status: str = "completed", line: int = 0) -> int:
        """A print for a line, the first unless said otherwise, with so many of the only part of its product."""
        line = (await self.lines())[line]
        (part, *_) = await self.farm.all(ProductPart, ProductPart.product_id == line.product_id)
        ended = drukarmy_takes._now() if status != "printing" else None
        row = PrintArchive(
            project_id=self.project, project_line_id=line.id, filename="п.3mf", file_path="", file_size=0
        )
        row.status, row.quantity, row.completed_at = status, 1, ended
        self.db.add(row)
        await self.db.flush()
        self.db.add(PrintArchivePart(archive_id=row.id, name=part.name, name_key=part.name_key, quantity=quantity))
        await self.db.commit()
        return row.id

    async def holds(self, quantity: int, issued: int = 0) -> None:
        """So many finished units are held for the first line, and some of them were issued."""
        (line, *_) = await self.lines()
        item = await finished_stock.item_for(self.db, line.product_id, {}, create=True)
        await finished_stock.receive(self.db, item, quantity)
        line = await self.db.get(ProjectLine, line.id, populate_existing=True)
        await finished_stock.reserve_for_line(self.db, line, quantity)
        line.issued = issued
        await self.db.commit()

    async def queues(self) -> None:
        self.db.add(AutoQueueItem(project_id=self.project))
        await self.db.commit()

    def touches(self) -> int:
        return self.there.puts.count({"touch": True})

    # --- the take ---
    async def asks(self) -> tuple[int | None, int | None] | None:
        """What is asked of the person: PrintArmy's number after «as here» and the line's after «as there»."""
        stand = await drukarmy_sync.standing(self.db, await self.row())
        await self.db.commit()
        decision = decide(stand.sides)
        return (decision.there, decision.here) if decision.move is Move.ASK else None

    def reads(self) -> list[str]:
        """What was asked of PrintArmy since the last call, writes left out."""
        paths = [path.removeprefix(TAKES) for path, _ in self.there.asked]
        self.there.asked.clear()
        return paths


def started() -> drukarmy_sync.SyncRuntime:
    drukarmy_sync._SEEN.clear()
    runtime = drukarmy_sync.SyncRuntime()
    runtime.start()
    return runtime


@pytest.fixture
async def kept(farm, clock, monkeypatch) -> Kept:  # noqa: F811
    monkeypatch.setattr(drukarmy_sync, "_monotonic", lambda: clock.mono)
    kept = Kept(farm, await farm.db.scalar(select(User).where(User.username == "test_admin")))
    kept.runtime = started()
    yield kept
    await kept.runtime.stop()


# --- the order's number changed -----------------------------------------------------------------


async def test_a_changed_line_reaches_drukarmy(kept):
    await kept.of()
    await kept.sets(25)
    await kept.passes(1)
    assert kept.there.puts == []
    await kept.passes(1)
    assert kept.there.puts == [{"reserved": 25}]
    assert (await kept.stand(), kept.there.one(kept.number)["reserved"]) == ((25, 0), 25)
    await kept.passes(10)
    assert len(kept.there.puts) == 1
    assert await kept.by_bamdude() == []


async def test_a_line_typed_in_steps_is_sent_once(kept):
    await kept.of()
    for quantity in (21, 22, 25):
        await kept.sets(quantity)
        await kept.passes(1)
    assert kept.there.puts == []
    await kept.passes(1)
    assert kept.there.puts == [{"reserved": 25}]


@pytest.mark.parametrize("variant", [False, True])
async def test_a_split_line_sends_nothing(kept, variant):
    choices = None
    if variant:
        kept.farm.shows(card(8, variant=BIG), file("довгий.stl", at=3))
        await kept.farm.order(kept.farm.taken_there(1, request=8, state="accepted"))
        kept.farm.shows(card(variant=SMALL), file("корпус.stl"))
        kept.number = kept.farm.taken_there(20, state="accepted")
        kept.project = (await kept.farm.order(kept.number))["project_id"]
        (product,) = await kept.farm.all(DrukArmyProduct)
        big, _ = await kept.farm.all(DrukArmyVariant)
        choices = {product.group_id: big.option_id}
    else:
        await kept.of()
    await kept.passes(6)
    await kept.sets(10)
    await kept.passes(1)
    await kept.opens()
    await kept.adds(10, choices=choices)
    await kept.passes(60)
    assert (kept.there.puts, await kept.quantities(), await kept.asks()) == ([], [10, 10], None)


async def test_spare_parts_of_the_product_are_no_units(kept):
    await kept.of()
    (line,) = await kept.lines()
    parts = (await kept.farm.client.get(f"/api/v1/products/{line.product_id}")).json()["parts"]
    await kept.adds(1, mode="parts", counts={parts[0]["id"]: 3})
    await kept.passes(ROUND)
    assert (kept.there.puts, await kept.asks()) == ([], None)


async def test_the_last_line_deleted(kept):
    await kept.of()
    (line,) = await kept.lines()
    resp = await kept.farm.client.delete(f"/api/v1/projects/{kept.project}/lines/{line.id}")
    assert resp.status_code == 200, resp.text
    await kept.passes(2 * ROUND)
    assert (kept.there.puts, await kept.asks()) == ([], None)
    assert kept.there.one(kept.number)["reserved"] == 20


async def test_a_line_made_anew_is_the_takes_too(kept):
    """The first one is gone; the product is known by what the take was made of."""
    await kept.of()
    (line,) = await kept.lines()
    await kept.adds(25)
    await kept.farm.client.delete(f"/api/v1/projects/{kept.project}/lines/{line.id}")
    assert (await kept.row()).line_id is None
    await kept.passes(2)
    assert kept.there.puts == [{"reserved": 25}]


# --- their number changed -------------------------------------------------------------------------


@pytest.mark.parametrize("way", ["round", "page"])
async def test_a_change_there_changes_the_line(kept, way):
    await kept.of()
    kept.lands(30)
    await (kept.passes(5) if way == "round" else kept.opens())
    assert (await kept.quantities(), await kept.by_bamdude()) == ([30], [[20, 30]])
    assert await kept.stand() == (30, 0)
    await kept.passes(ROUND)
    assert kept.there.puts == []


async def test_who_took_it_may_not_change_orders(kept):
    await kept.of()
    (admins,) = kept.user.groups
    kept.lands(30)
    kept.user.role = "user"
    kept.user.groups = [Group(name="Makers", permissions=["drukarmy:auth", "orders:read"])]
    await kept.db.commit()
    await kept.passes(5)
    assert (await kept.quantities(), (await kept.row()).trouble) == (
        [20],
        "Who took this request may not change orders.",
    )
    kept.user.groups = [admins]
    await kept.db.commit()
    await kept.passes(ROUND)
    assert (await kept.quantities(), (await kept.row()).trouble) == ([30], None)


async def test_a_line_that_cannot_shrink_says_why(kept):
    await kept.of()
    await kept.holds(8, issued=3)
    kept.lands(5)
    await kept.passes(5)
    said = "The quantity cannot go below what is issued and held for this order (8)"
    # What is held for the order is ready, so that much is told; the quantity itself is not.
    assert (await kept.quantities(), (await kept.row()).trouble, kept.there.puts) == ([20], said, [{"printed": 5}])
    await kept.passes(10)
    assert (await kept.row()).trouble == said
    await kept.db.execute(update(ProjectLine).values(issued=0))
    await kept.db.commit()
    await kept.passes(20)
    assert (await kept.quantities(), (await kept.row()).trouble) == ([5], None)
    assert await kept.by_bamdude() == [[20, 5]]


async def test_the_line_moved_under_the_decision(kept, monkeypatch):
    await kept.of()
    kept.lands(30)
    edit = drukarmy_sync.edit_line

    async def meanwhile(*args, **kwargs):
        monkeypatch.setattr(drukarmy_sync, "edit_line", edit)
        await kept.sets(22)
        await edit(*args, **kwargs)

    monkeypatch.setattr(drukarmy_sync, "edit_line", meanwhile)
    await kept.passes(5)
    assert (await kept.quantities(), await kept.by_bamdude(), await kept.stand()) == ([22], [], (20, 0))
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([22], [], (22, 30))


async def test_several_lines_are_the_persons_to_change(kept):
    await kept.of(quantity=20)
    await kept.sets(10)
    await kept.adds(10)
    kept.lands(30)
    await kept.passes(ROUND)
    assert (await kept.quantities(), await kept.asks()) == ([10, 10], (20, None))
    await kept.sets(20)
    await kept.passes(2)
    assert (await kept.stand(), kept.there.puts) == ((30, 0), [])


# --- a person decides --------------------------------------------------------------------------------


async def test_both_changed_changes_nothing(kept):
    await kept.of()
    await kept.sets(25)
    kept.lands(30)
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([25], [], (25, 30))


async def test_less_than_shipped_waits_for_a_press(kept):
    await kept.of(ship=8)
    await kept.sets(5)
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([5], [], (8, 20))


async def test_a_printed_number_typed_there_moves_no_line(kept):
    await kept.of()
    await kept.sets(25)
    await kept.passes(2)
    kept.there.type_printed(kept.number, 12, page=20)
    await kept.passes(ROUND)
    assert (await kept.quantities(), await kept.asks(), len(kept.there.puts)) == ([25], (25, 20), 1)


@pytest.mark.parametrize("seen", [True, False])
async def test_a_restored_take_is_asked_about(kept, seen):
    await kept.of()
    kept.there.put(kept.number, printed=12)
    await kept.passes(ROUND)
    kept.there.put(kept.number, archived=True)
    if seen:
        await kept.passes(ROUND)
        assert (await kept.row()).da_state == "cancelled"
    kept.there.restore(kept.number, 100)
    await kept.passes(ROUND)
    assert (await kept.quantities(), await kept.asks()) == ([20], (20, 100))
    await kept.passes(5 * ROUND)
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([20], [], (20, 100))


async def test_a_question_a_line_edit_makes_comes_with_the_minute(kept):
    await kept.of()
    await kept.sets(18)
    kept.lands(16)
    await kept.passes(ROUND)
    assert await kept.asks() == (18, 16)
    kept.reads()
    await kept.sets(25)
    assert await kept.asks() == (25, 16)
    await kept.passes(1)
    assert kept.reads() == []
    await kept.passes(1)
    assert kept.reads() == [f"/{kept.number}"]
    await kept.passes(2)
    assert (kept.reads(), kept.there.puts) == ([], [])


async def test_a_question_answered_by_the_line_itself(kept):
    await kept.of()
    await kept.sets(18)
    kept.lands(16)
    await kept.passes(ROUND)
    await kept.sets(16)
    await kept.passes(2)
    assert (await kept.stand(), kept.there.puts) == ((16, 0), [])
    await kept.sets(18)
    await kept.passes(2)
    assert kept.there.puts == [{"reserved": 18}]


# --- a take that is over ----------------------------------------------------------------------------------


async def test_a_take_drukarmy_closed_is_followed(kept):
    await kept.of(ship=8)
    kept.farm.there(kept.number, state="fulfilled")
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([20], [], None)
    kept.lands(30)
    await kept.passes(ROUND)
    assert await kept.quantities() == [30]
    kept.there.ship(kept.number, 22)
    await kept.becomes("completed")
    await kept.passes(ROUND)
    kept.reads()
    await kept.passes(2 * ROUND)
    assert kept.reads() == []


async def test_nothing_goes_to_an_archived_take(kept):
    await kept.of(ship=20)
    kept.there.put(kept.number, archived=True)
    await kept.sets(25)
    await kept.passes(ROUND)
    assert (kept.there.puts, await kept.asks()) == ([], (25, 20))


async def test_a_curator_adds_a_batch_to_a_fulfilled_take(kept):
    await kept.of(ship=20)
    kept.lands(120)
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.puts) == ([120], [])


# --- a recipient's defects -----------------------------------------------------------------------------------


async def test_a_defect_is_nobodys_change(kept):
    await kept.of(ship=10)
    kept.there.rate(kept.report, "mediocre", 8)
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([20], [], None)
    await kept.sets(25)
    await kept.passes(2)
    assert kept.there.puts == [{"reserved": 23}]


@pytest.mark.parametrize("together", [False, True])
async def test_a_good_rating_hides_no_change(kept, together):
    await kept.of(50, ship=10)
    kept.there.rate(kept.report, "good")
    if not together:
        await kept.passes(ROUND)
    kept.lands(40)
    await kept.passes(ROUND)
    assert (await kept.quantities(), await kept.asks()) == (([50], (50, 40)) if together else ([40], None))


async def test_a_withdrawn_defect_asks(kept):
    await kept.of(ship=10)
    kept.there.rate(kept.report, "mediocre", 8)
    await kept.passes(ROUND)
    kept.there.rate(kept.report, "good", 10)
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([20], [], (20, 18))


async def test_all_of_it_defective(kept):
    await kept.of(100, ship=100)
    await kept.becomes("completed")
    kept.there.rate(kept.report, "trash")
    await kept.opens()
    assert (await kept.quantities(), kept.there.puts, await kept.asks()) == ([100], [], None)


# --- what is sent, and its answer ------------------------------------------------------------------------------


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("recorded", [True, False])
async def test_a_lost_answer_is_settled_by_the_next_reading(kept, recorded, restarts):
    await kept.of()
    await kept.sets(25)
    kept.there.lost, kept.there.recorded = httpx.ReadTimeout("SECRET"), recorded
    await kept.passes(2)
    if restarts:
        await kept.restarts()
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.one(kept.number)["reserved"]) == ([25], 25)
    assert (await kept.stand(), (await kept.row()).sent_reserved) == ((25, 0), None)
    assert kept.there.puts == [{"reserved": 25}] * (1 if recorded else 2)


@pytest.mark.parametrize("lands", ["at once", "after a reading"])
async def test_a_lost_answer_and_the_line_put_back(kept, lands, monkeypatch):
    await kept.of()
    await kept.sets(25)

    asked = kept.there.fulfillment

    def slow(request: httpx.Request) -> httpx.Response:
        """One reading, and then no answer to anything."""
        if request.method == "GET" and not kept.there.puts:
            return asked(request)
        if request.method == "PUT":
            kept.there.puts.append({})
            if lands == "at once":
                kept.lands(25)
        return httpx.Response(504, text="<html>")

    with monkeypatch.context() as late:
        late.setattr(kept.there, "fulfillment", slow)
        await kept.passes(2)
    assert (await kept.row()).sent_reserved == 25
    await kept.sets(20)
    if lands == "after a reading":
        await kept.opens()
        kept.lands(25)
    await kept.passes(ROUND)
    assert (await kept.quantities(), kept.there.one(kept.number)["reserved"]) == ([20], 20)
    assert (await kept.stand(), await kept.by_bamdude()) == ((20, 0), [])


async def test_a_refused_number_is_not_sent_every_minute(kept):
    await kept.of()
    await kept.passes(5)
    kept.there.changed = lambda number, form: kept.there.puts.append(form) or kept.there.error(422, "validation_error")
    await kept.sets(25)
    await kept.passes(ROUND - 1)
    row = await kept.row()
    assert (kept.there.puts, row.trouble) == ([{"reserved": 25}], "PrintArmy did not accept this change.")
    assert (row.sent_reserved, row.sent_at, row.agreed) == (None, None, 20)
    await kept.passes(ROUND + 1)
    assert len(kept.there.puts) == 3
    del kept.there.changed
    await kept.passes(ROUND)
    assert (await kept.stand(), (await kept.row()).trouble) == ((25, 0), None)


async def test_a_connection_that_may_only_read(kept):
    await kept.of()
    kept.there.scope = "user read:requests"
    await kept.sets(25)
    await kept.passes(2)
    assert "does not let BamDude take requests" in (await kept.row()).trouble


# --- what is printed --------------------------------------------------------------------------------------------


async def test_printed_units_are_reported(kept):
    await kept.of()
    await kept.prints(12)
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 12}]
    assert (kept.there.one(kept.number)["printed"], (await kept.row()).sent_printed) == (12, 12)
    await kept.passes(2 * ROUND)
    assert len(kept.there.puts) == 1


async def test_a_line_of_parts_is_not_the_requests(kept):
    await kept.of()
    (part,) = await kept.farm.all(ProductPart)
    await kept.adds(30, mode="parts", counts={part.id: 1})
    await kept.prints(12, line=1)
    await kept.passes(ROUND)
    assert kept.there.puts == []
    await kept.prints(5)
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 5}]


async def test_a_new_quantity_and_what_is_printed_go_together(kept):
    await kept.of()
    await kept.prints(12)
    await kept.sets(25)
    await kept.passes(2)
    assert kept.there.puts == [{"reserved": 25, "printed": 12}]


async def test_more_is_printed_than_was_taken_until_now(kept):
    await kept.of()
    await kept.sets(25)
    await kept.prints(23)
    await kept.passes(2)
    assert kept.there.puts == [{"reserved": 25, "printed": 23}]


async def test_a_line_that_followed_them_reports_at_once(kept):
    await kept.of()
    await kept.prints(25)
    kept.lands(30)
    await kept.passes(5)
    assert (await kept.quantities(), kept.there.puts) == ([30], [{"printed": 25}])


@pytest.mark.parametrize("state", ["application", "rejected"])
async def test_before_the_verdict_nothing_is_reported(kept, state):
    await kept.of(state=state)
    await kept.prints(12)
    await kept.passes(ROUND)
    assert kept.there.puts == []
    kept.farm.there(kept.number, state="accepted")
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 12}]


async def test_a_larger_number_typed_there_stays(kept):
    await kept.of()
    await kept.prints(5)
    await kept.passes(5)
    kept.there.type_printed(kept.number, 8, page=20)
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 5}]
    await kept.prints(4)
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 5}, {"printed": 9}]


async def test_our_own_number_comes_down_after_a_defect(kept):
    await kept.of()
    print_id = await kept.prints(12)
    await kept.passes(5)
    part = await kept.db.scalar(select(PrintArchivePart.id).where(PrintArchivePart.archive_id == print_id))
    archive = await kept.db.get(PrintArchive, print_id, populate_existing=True)
    await archive_defects.record_defects(kept.db, archive, archive_defects.DefectsWrite(parts=((part, 3),)))
    await kept.db.commit()
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 12}, {"printed": 9}]


async def test_an_order_for_the_rest_adds_what_was_shipped(kept):
    kept.farm.shows(card(minimal_fulfillment_quantity=100), file("корпус.stl"))
    kept.number = kept.farm.taken_there(20, state="accepted")
    kept.there.ship(kept.number, 5)
    kept.project = (await kept.farm.order(kept.number))["project_id"]
    assert await kept.quantities() == [15]
    await kept.prints(3)
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 8}]


async def test_issued_units_still_count(kept):
    await kept.of()
    await kept.prints(12)
    (line,) = await kept.lines()
    body = {"lines": [{"line_id": line.id, "receive": 12, "issue": 7}]}
    resp = await kept.farm.client.post(f"/api/v1/projects/{kept.project}/fulfilment", json=body)
    assert resp.status_code == 200, resp.text
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 12}]


async def test_a_completed_order_reports_its_last_prints(kept):
    await kept.of()
    await kept.prints(20)
    await kept.becomes("completed")
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 20}]
    kept.reads()
    await kept.passes(ROUND)
    assert kept.reads() == [""]  # nothing is shipped yet


async def test_a_cancelled_order_reports_nothing(kept):
    await kept.of()
    await kept.prints(12)
    await kept.becomes("cancelled")
    await kept.opens()
    assert kept.there.puts == []


async def test_a_printed_number_whose_answer_was_lost(kept):
    await kept.of()
    await kept.prints(12)
    kept.there.lost, kept.there.recorded = httpx.ReadTimeout("SECRET"), False
    await kept.passes(5)
    assert kept.there.puts == [{"printed": 12}] * 2
    assert kept.there.one(kept.number)["printed"] == 12


async def test_a_refused_printed_number_is_forgotten(kept):
    await kept.of()
    await kept.prints(12)
    kept.there.changed = lambda number, form: kept.there.error(422, "validation_error")
    await kept.passes(5)
    row = await kept.row()
    assert (row.sent_printed, row.trouble) == (None, "PrintArmy did not accept this change.")


# --- a take in work ---------------------------------------------------------------------------------------------


async def test_a_long_print_keeps_the_take(kept):
    await kept.of(print_details={"print_weight": 200})
    await kept.prints(1, "printing")
    await kept.lives(4)
    assert (kept.there.one(kept.number)["state"], kept.there.warned) == ("accepted", [])
    assert kept.there.puts == [{"touch": True}] * 4


async def test_waiting_for_the_verdict_keeps_it(kept):
    await kept.of(state="application", quality_checks=[{"id": 1}])
    await kept.lives(8)
    assert (kept.there.one(kept.number)["state"], kept.touches()) == ("application", 9)


async def test_a_forgotten_queue_keeps_it_for_three_days(kept):
    await kept.of(print_details={"print_weight": 200})
    await kept.queues()
    await kept.lives(3)
    assert (kept.touches(), kept.there.warned) == (3, [])
    await kept.lives(1)
    assert kept.touches() == 3
    await kept.prints(2)
    await kept.lives(3)
    assert (kept.there.one(kept.number)["state"], kept.there.one(kept.number)["printed"]) == ("accepted", 2)
    assert kept.touches() == 6
    await kept.lives(3)
    assert (kept.touches(), kept.there.one(kept.number)["state"]) == (6, "cancelled")


@pytest.mark.parametrize("status", ["active", "completed", "photos of an accepted one"])
async def test_an_idle_take_is_not_kept(kept, status):
    photos = [{"id": 1}] if status.startswith("photos") else []
    await kept.of(state="application" if status == "active" else "accepted", quality_checks=photos)
    if status == "completed":  # a print running on is none of the request's any more
        await kept.prints(1, "printing")
        await kept.becomes("completed")
    await kept.lives(8)
    assert (kept.touches(), kept.there.one(kept.number)["state"]) == (0, "cancelled")


async def test_a_take_of_no_known_time_is_not_touched(kept):
    await kept.of(updated_at=None)
    await kept.prints(1, "printing")
    await kept.lives(2)
    assert kept.there.puts == []


async def test_a_number_sent_is_a_sign_of_work_too(kept):
    await kept.of()
    await kept.prints(1, "printing")
    await kept.lives(0.5)
    await kept.sets(25)
    await kept.lives(0.5)
    assert kept.there.puts == [{"reserved": 25}]
    await kept.lives(0.5)
    assert kept.there.puts == [{"reserved": 25}, {"touch": True}]


async def test_a_number_goes_without_a_touch(kept):
    await kept.of()
    await kept.prints(1, "printing")
    await kept.sets(25)
    await kept.passes(1)
    kept.there.one(kept.number)["updated_at"] = (kept.there.clock.now - timedelta(days=1)).isoformat()
    await kept.passes(1)
    assert kept.there.puts == [{"reserved": 25}]


# --- whom BamDude asks, and when --------------------------------------------------------------------------------


async def test_a_take_hidden_on_the_site_is_read_by_its_number(kept):
    await kept.of()
    kept.lands(30)
    page = kept.there.page
    kept.there.page = lambda request, rows: page(request, [row for row in rows if row["id"] != kept.number])
    kept.reads()
    await kept.passes(5)
    assert (kept.reads(), await kept.quantities()) == (["", f"/{kept.number}"], [30])


async def test_fifty_takes_are_one_request(kept):
    for _ in range(20):  # of long ago
        kept.farm.taken_there(1, state="accepted")
    await kept.of()
    numbers = [kept.farm.taken_there(1, state="accepted") for _ in range(49)]
    row = await kept.row()
    for number in numbers:
        order = Project(name=str(number), status="active", customer_id=None)
        kept.db.add(order)
        await kept.db.flush()
        values = {c.name: getattr(row, c.name) for c in DrukArmyTake.__table__.columns if c.name != "id"}
        values.update(da_id=number, project_id=order.id, line_id=None, reserved=1, agreed=1, asked=1)
        kept.db.add(DrukArmyTake(**values))
    await kept.db.commit()
    kept.reads()
    await kept.passes(ROUND)
    assert kept.reads() == [""]


@pytest.mark.parametrize("who", ["inactive", "without the right", "not connected", "another account", "deleted"])
async def test_nobody_to_ask_for_asks_nothing(kept, who):
    await kept.of()
    users, takes_ = update(User).where(User.id == kept.user.id), update(DrukArmyTake)
    if who == "without the right":
        kept.user.role, kept.user.groups = "user", []
    await kept.db.commit()
    if who == "inactive":
        await kept.db.execute(users.values(is_active=False))
    elif who == "not connected":
        await kept.db.execute(users.values(drukarmy_refresh_token=None, drukarmy_token=None))
    elif who == "another account":
        await kept.db.execute(users.values(drukarmy_code="zz99"))
    elif who == "deleted":
        await kept.db.execute(takes_.values(user_id=None))
    await kept.db.execute(update(ProjectLine).values(quantity=25))
    await kept.db.commit()
    kept.there.requests.clear()
    kept.reads()
    await kept.passes(2 * ROUND)
    assert (kept.reads(), kept.there.requests, kept.there.puts) == ([], [], [])


@pytest.mark.parametrize("status", ["cancelled", None])
async def test_without_followed_takes_nothing_is_asked(kept, status):
    await kept.of()
    if status is None:
        assert (await kept.farm.client.delete(f"/api/v1/projects/{kept.project}")).status_code == 200
    else:
        await kept.becomes(status)
    kept.there.requests.clear()
    kept.reads()
    await kept.passes(2 * ROUND)
    assert (kept.reads(), kept.there.requests) == ([], [])


async def test_a_completed_order_is_followed_until_the_take_is_over(kept):
    await kept.of(ship=5)
    await kept.becomes("completed")
    kept.lands(30)
    kept.reads()
    await kept.passes(ROUND)
    assert (kept.reads(), await kept.quantities()) == ([""], [20])
    assert (await kept.row()).reserved == 30
    kept.farm.there(kept.number, state="cancelled")
    await kept.passes(ROUND)
    kept.reads()
    await kept.passes(ROUND)
    assert kept.reads() == []


async def test_drukarmy_does_not_answer(kept):
    await kept.of()
    began, asked = kept.there.clock.mono, []

    def nothing(request: httpx.Request) -> httpx.Response:
        asked.append((kept.there.clock.mono - began) / 60)
        return httpx.Response(502)

    with pytest.MonkeyPatch.context() as down:
        down.setattr(kept.there, "fulfillment", nothing)
        await kept.passes(79)
    assert asked == [5, 10, 40, 70]
    assert (await kept.row()).trouble is None


async def test_a_line_that_could_not_be_sent_is_tried_after_five_minutes(kept):
    await kept.of()
    await kept.passes(5)
    await kept.sets(25)
    with pytest.MonkeyPatch.context() as down:
        down.setattr(kept.there, "fulfillment", lambda request: httpx.Response(502))
        await kept.passes(6)
    assert kept.there.puts == []
    await kept.passes(1)
    assert kept.there.puts == [{"reserved": 25}]


async def test_one_take_that_fails_does_not_hold_the_others(kept):
    await kept.of()
    first = kept.number
    kept.farm.shows(card(8, code="W3"), file("інший.stl"))
    kept.number = kept.farm.taken_there(20, request=8, state="accepted")
    kept.project = (await kept.farm.order(kept.number))["project_id"]
    kept.lands(30)
    kept.farm.there(first, reserved="багато")
    await kept.passes(ROUND)
    assert await kept.quantities() == [30]


# --- the runtime -----------------------------------------------------------------------------------------------


async def two_changed_lines(kept) -> tuple[asyncio.Task, asyncio.Event]:
    """A pass that stands still inside the first of two writes; the event lets it go on."""
    await kept.of()
    await kept.sets(25)
    first = kept.number
    kept.farm.shows(card(8, code="W3"), file("інший.stl"))
    kept.number = kept.farm.taken_there(20, request=8, state="accepted")
    kept.project = (await kept.farm.order(kept.number))["project_id"]
    await kept.sets(25)
    await kept.passes(1)
    inside, go = asyncio.Event(), asyncio.Event()

    async def stands():
        inside.set()
        await go.wait()

    kept.there.before[f"PUT {TAKES}/{first}"] = stands
    running = asyncio.create_task(kept.passes(1))
    await asyncio.wait_for(inside.wait(), 10)
    return running, go


async def test_a_stop_in_the_middle_ends_the_call_and_no_more(kept):
    running, go = await two_changed_lines(kept)
    stopping = asyncio.create_task(kept.runtime.stop())
    await asyncio.sleep(0.05)
    assert not stopping.done()
    go.set()
    await asyncio.wait_for(asyncio.gather(running, stopping), 10)
    assert len(kept.there.puts) == 1


async def test_a_restore_waits_for_the_round(kept):
    running, go = await two_changed_lines(kept)
    assert await kept.runtime.quiesce_for_restore(0.05) is False
    go.set()
    assert await kept.runtime.quiesce_for_restore(10) is True
    await running
    assert len(kept.there.puts) == 1


async def test_a_restore_in_the_middle_of_a_round(kept):
    await kept.of()
    first = kept.number
    kept.farm.shows(card(8, code="W3"), file("інший.stl"))
    kept.number = kept.farm.taken_there(20, request=8, state="accepted")
    await kept.farm.order(kept.number)
    page, closing = kept.there.page, []
    kept.there.page = lambda request, rows: page(request, [])  # both are read by their numbers

    async def restore():
        closing.append(asyncio.create_task(kept.runtime.quiesce_for_restore(10)))
        await asyncio.sleep(0)

    kept.there.before[f"GET {TAKES}/{first}"] = restore
    kept.reads()
    await kept.passes(5)
    assert (kept.reads(), await closing[0]) == (["", f"/{first}"], True)


async def test_a_closed_runtime_asks_nothing(kept):
    await kept.of()
    await kept.sets(25)
    kept.reads()
    kept.runtime.close_admission()
    await kept.passes(ROUND)
    assert (kept.reads(), kept.there.puts) == ([], [])


async def test_the_page_and_a_pass_at_once(kept):
    await kept.of()
    await kept.sets(25)
    await kept.passes(1)
    await asyncio.gather(kept.passes(1), kept.opens())
    assert kept.there.puts == [{"reserved": 25}]


async def test_no_secret_reaches_the_log(kept, caplog):
    await kept.of()
    await kept.sets(25)
    kept.there.lost = httpx.ReadTimeout("SECRET")
    await kept.passes(ROUND)
    assert "SECRET" not in caplog.text
