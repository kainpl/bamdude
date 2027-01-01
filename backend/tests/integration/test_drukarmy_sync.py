"""A PrintArmy take and its order kept at one number (spec drukarmy-progress, §1 and §2).

BamDude looks once a minute at its own lines and every half an hour at PrintArmy; the order's page looks
at once. Whoever looks, one side's change goes to the other, and what only a person can decide waits for
them. PrintArmy is the fake of ``test_drukarmy_calls``. The same tests run on PostgreSQL
(``test_drukarmy_sync_postgres.py``).
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from backend.app import main
from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.auto_queue import AutoQueueItem
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyTake, DrukArmyVariant
from backend.app.models.group import Group
from backend.app.models.product import ProductPart
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import (
    archive_defects,
    cloud_credentials,
    drukarmy_sync,
    drukarmy_takes,
    finished_stock,
    line_config,
)
from backend.app.services.drukarmy_quantity import Move, decide
from backend.tests.integration.test_drukarmy_calls import TAKES, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL, file
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_numbers import Taken, one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, REQUEST, card, farm, refused, ukrainian  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user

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

    async def shown(self, **headers) -> dict:
        """The take as the order's page is told of it, by what is kept."""
        path = f"{API}/orders/{self.project}"
        return self.farm.said(await self.farm.client.get(path, headers=headers))["take"]

    async def presses(self, side: str, headers: dict | None = None, **numbers) -> httpx.Response:
        """A button of the order's page, with the two numbers it shows."""
        take = await self.shown()
        body = {"side": side, "ours": take["ours"], "theirs": take["ask"]["theirs"], **numbers}
        return await self.farm.client.post(f"{API}/orders/{self.project}/quantity", json=body, headers=headers)

    async def prolongs(self) -> httpx.Response:
        return await self.farm.client.post(f"{API}/orders/{self.project}/prolong")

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


async def test_a_number_of_a_moment_is_not_the_agreed_one(kept):
    """PrintArmy took it down to 10, and a page is opened while the line of 20 is being split into 10 and 10."""
    await kept.of()
    await kept.passes(6)
    kept.lands(10)
    await kept.sets(10)
    await kept.opens()
    assert (await kept.row()).agreed == 20
    await kept.adds(10)
    await kept.passes(ROUND + 6)
    assert (kept.there.puts, await kept.quantities(), await kept.asks()) == ([], [10, 10], (20, None))


@pytest.mark.parametrize("typed", [10, 2], ids=["lower", "that would close it"])
async def test_the_printed_number_waits_for_the_line_too(kept, typed):
    """Of a line that is being typed or split its prints say no more than its number."""
    await kept.of()
    await kept.prints(15)
    kept.there.ship(kept.number, 3)
    await kept.passes(ROUND)
    assert kept.there.puts == [{"printed": 15}]
    await kept.sets(typed)
    await kept.opens()
    assert kept.there.puts == [{"printed": 15}]
    await kept.sets(20)
    await kept.passes(3)
    await kept.opens()
    assert (kept.there.puts, kept.there.one(kept.number)["printed"]) == ([{"printed": 15}], 15)


async def test_agreed_numbers_report_what_is_printed_at_once(kept):
    """Nothing is being edited here: BamDude has only just started."""
    await kept.of()
    await kept.restarts()
    await kept.prints(5)
    await kept.opens()
    assert kept.there.puts == [{"printed": 5}]


@pytest.mark.parametrize(("side", "agreed"), [("here", 25), ("there", 30)])
async def test_what_a_person_chose_is_agreed_at_once(kept, side, agreed):
    """The line was edited a moment ago, and the press says that its number is meant."""
    await kept.of()
    kept.lands(30)
    await kept.sets(25)
    await kept.opens()
    assert (await kept.presses(side)).status_code == 200
    assert ((await kept.row()).agreed, await kept.quantities()) == (agreed, [agreed])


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


@pytest.mark.parametrize("known", ["by its files", "by nothing"])
async def test_a_line_made_anew_is_the_takes_too(kept, known):
    """The first one is gone; the product is known by what the take was made of, or, when PrintArmy
    showed no files and the product has no variants, by being the order's only one from there."""
    await kept.of()
    if known == "by nothing":  # a take older than m339, which could not tell either
        await kept.db.execute(update(DrukArmyTake).values(da_product_id=None))
        await kept.db.commit()
    (line,) = await kept.lines()
    await kept.adds(25)
    await kept.farm.client.delete(f"/api/v1/projects/{kept.project}/lines/{line.id}")
    assert (await kept.row()).line_id is None
    await kept.passes(2)
    assert kept.there.puts == [{"reserved": 25}]


async def test_of_two_products_from_there_neither_is_the_takes(kept):
    """Nothing says what the take was made of (it is older than m339), and its line is gone: no guess."""
    await kept.of()
    first, project = kept.number, kept.project
    kept.farm.shows(card(8, code="W3"), file("інший.stl"))
    await kept.farm.order(kept.farm.taken_there(1, request=8, state="accepted"))
    ours, other = await kept.farm.all(DrukArmyProduct)
    (line,) = await kept.farm.all(ProjectLine, ProjectLine.project_id == project)
    for product_id in (ours.product_id, other.product_id):
        row = ProjectLine(project_id=project, product_id=product_id, quantity=25)
        kept.db.add(row)
        await kept.db.flush()
        await line_config.seed_line(kept.db, row, unsliced_ok=True, choices=None, counts=None)
    await kept.db.execute(update(DrukArmyTake).where(DrukArmyTake.da_id == first).values(da_product_id=None))
    await kept.db.commit()
    await kept.farm.client.delete(f"/api/v1/projects/{project}/lines/{line.id}")
    await kept.passes(ROUND)
    assert kept.there.puts == []


async def test_a_take_keeps_to_its_own_product_without_its_line(kept):
    """PrintArmy showed no files and the product has no variants. The take's line is deleted while the order holds
    another product from there: that one's number is not the take's, and a line of its own made anew is."""
    kept.there.answers[f"/api/requests/{REQUEST}/print_specs"] = kept.there.error(404, "not_found")
    await kept.of()
    first, project = kept.number, kept.project
    assert not (await kept.row()).files
    kept.farm.shows(card(8, code="W3"), file("інший.stl"))
    await kept.farm.order(kept.farm.taken_there(1, request=8, state="accepted"))
    ours, other = [row.product_id for row in await kept.farm.all(DrukArmyProduct)]
    (line,) = await kept.farm.all(ProjectLine, ProjectLine.project_id == project)

    async def adds(product_id: int, quantity: int) -> None:
        row = ProjectLine(project_id=project, product_id=product_id, quantity=quantity)
        kept.db.add(row)
        await kept.db.flush()
        await line_config.seed_line(kept.db, row, unsliced_ok=True, choices=None, counts=None)
        await kept.db.commit()

    await adds(other, 25)
    gone = await kept.farm.client.delete(f"/api/v1/projects/{project}/lines/{line.id}")
    assert gone.status_code == 200, gone.text
    await kept.passes(2 * ROUND)
    assert (kept.there.puts, await kept.asks()) == ([], None)
    await adds(ours, 30)
    await kept.passes(2)
    assert kept.there.puts == [{"reserved": 30}] and kept.there.one(first)["reserved"] == 30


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


# --- what a person presses ------------------------------------------------------------------------------------


async def _both(kept):
    await kept.of()
    await kept.sets(25)
    kept.lands(30)


async def _lines(kept):
    await kept.of()
    await kept.sets(10)
    await kept.adds(10)
    kept.lands(30)


async def _unsure(kept):
    await kept.of()
    kept.there.put(kept.number, archived=True)
    kept.there.restore(kept.number, 100)


async def _closes(kept):
    await kept.of(ship=8)
    await kept.sets(5)


async def _finished(kept):
    await kept.of(ship=20)
    await kept.sets(25)


async def _archived(kept):
    await _finished(kept)
    kept.there.put(kept.number, archived=True)


async def _zero(kept):
    """5 of 20 went out before the order; the rest of the take is given up on the site."""
    kept.farm.shows(card(), file("корпус.stl"))
    kept.number = kept.farm.taken_there(20, state="accepted")
    kept.there.ship(kept.number, 5)
    kept.project = (await kept.farm.order(kept.number))["project_id"]
    kept.lands(5)


async def _refused_here(kept):
    await kept.of()
    await kept.holds(8, issued=3)
    kept.lands(5)


#: Why it is asked: how it comes to it, what the page is told, and what each side makes of the take and the lines.
_PRESSES = {
    "both": (_both, (30, True, 30), ("accepted", 25, [25]), ("accepted", 30, [30])),
    "lines": (_lines, (30, True, None), ("accepted", 20, [10, 10]), None),
    "unsure": (_unsure, (100, True, 100), ("accepted", 20, [20]), ("accepted", 100, [100])),
    "closes": (_closes, (20, True, 20), ("fulfilled", 8, [5]), ("accepted", 20, [20])),
    "finished": (_finished, (20, True, 20), ("accepted", 25, [25]), ("fulfilled", 20, [20])),
    "archived": (_archived, (20, True, 20), ("accepted", 25, [25]), ("fulfilled", 20, [20])),
    "zero": (_zero, (0, True, None), ("accepted", 20, [15]), None),
    "trouble": (_refused_here, (5, True, 5), ("accepted", 20, [20]), None),
}


@pytest.mark.parametrize("side", ["here", "there"])
@pytest.mark.parametrize("why", _PRESSES)
async def test_each_button_does_what_it_says(kept, why, side):
    comes, (theirs, keep, adopt), here, there = _PRESSES[why]
    await comes(kept)
    if side == "there" and there is None:
        pytest.skip("not offered, or refused: see below")
    await kept.passes(ROUND)
    ask = {"theirs": theirs, "keep": keep, "adopt": adopt, "stays_closed": False, "close": None}
    assert (await kept.shown())["ask"] == {"why": "finished" if why == "archived" else why, **ask}
    puts = len(kept.there.puts)
    shown = kept.farm.said(await kept.presses(side))["take"]
    state, reserved, lines = here if side == "here" else there
    take = kept.there.one(kept.number)
    assert (take["state"], take["reserved"], take["archived"], await kept.quantities()) == (
        state,
        reserved,
        why == "archived" and side == "there",
        lines,
    )
    assert (shown["ask"], shown["trouble"], shown["reserved"]) == (None, None, reserved)
    assert len([put for put in kept.there.puts[puts:] if "reserved" in put]) == (side == "here")
    puts = list(kept.there.puts)
    await kept.passes(2 * ROUND)
    assert (kept.there.puts, (await kept.shown())["ask"], await kept.quantities()) == (puts, None, lines)


async def test_adopting_is_refused_as_an_edit_by_hand_is(kept):
    await _refused_here(kept)
    await kept.passes(ROUND)
    resp = await kept.presses("there")
    assert (resp.status_code, await kept.quantities()) == (409, [20])
    assert "не може бути меншою" in resp.json()["detail"]


async def test_a_request_with_makers_enough_keeps_the_take_closed(kept):
    await _finished(kept)
    kept.there.one(kept.number)["request"]["state"] = "completed"
    await kept.passes(ROUND)
    assert (await kept.shown())["ask"]["stays_closed"] is True
    take = kept.farm.said(await kept.presses("here"))["take"]
    assert (take["state"], take["reserved"], take["ask"]) == ("fulfilled", 25, None)
    await kept.passes(2 * ROUND)
    assert (kept.there.puts, await kept.asks()) == ([{"reserved": 25}], None)


async def test_only_a_finished_take_can_stay_closed(kept):
    await _both(kept)
    kept.there.one(kept.number)["request"]["state"] = "completed"
    await kept.passes(ROUND)
    ask = (await kept.shown())["ask"]
    assert (ask["why"], ask["stays_closed"]) == ("both", False)


@pytest.mark.parametrize(
    "numbers", [{"ours": 24}, {"theirs": 29}, {"side": "there", "ours": 24}, {"side": "there", "theirs": 29}]
)
async def test_other_numbers_than_shown_do_nothing(kept, numbers):
    await _both(kept)
    await kept.passes(ROUND)
    refused(await kept.presses(**{"side": "here", **numbers}), 409, "drukarmy_numbers_changed")
    assert (kept.there.puts, await kept.quantities(), kept.there.one(kept.number)["reserved"]) == ([], [25], 30)


async def test_the_numbers_moved_since_they_were_shown(kept):
    await _both(kept)
    await kept.passes(ROUND)
    take = await kept.shown()
    kept.lands(31)
    refused(await kept.presses("here"), 409, "drukarmy_numbers_changed")
    assert ((await kept.shown())["ask"]["theirs"], take["ask"]["theirs"]) == (31, 30)
    kept.lands(25)  # and there is nothing to decide any more
    refused(await kept.presses("there"), 409, "drukarmy_numbers_changed")
    assert (kept.there.puts, await kept.quantities()) == ([], [25])


async def test_a_side_that_is_not_offered(kept):
    await _lines(kept)
    await kept.passes(ROUND)
    refused(await kept.presses("there"), 409, "drukarmy_numbers_changed")
    await kept.farm.client.post(f"{API}/takes/{kept.number}/refuse")
    assert (await kept.shown())["ask"]["why"] == "nothing_left"
    refused(await kept.presses("here"), 409, "drukarmy_numbers_changed")
    assert (kept.there.puts, await kept.quantities()) == ([], [10, 10])


async def test_a_line_that_moves_under_the_press(kept, monkeypatch):
    await _both(kept)
    await kept.passes(ROUND)
    edit = drukarmy_sync.edit_line

    async def meanwhile(*args, **kwargs):
        monkeypatch.setattr(drukarmy_sync, "edit_line", edit)
        await kept.sets(22)
        await edit(*args, **kwargs)

    monkeypatch.setattr(drukarmy_sync, "edit_line", meanwhile)
    refused(await kept.presses("there"), 409, "drukarmy_numbers_changed")
    assert (await kept.quantities(), kept.there.puts) == ([22], [])


async def test_a_colleague_decides_with_the_takers_connection(kept):
    await _both(kept)
    await kept.passes(ROUND)
    headers, colleague = await _make_user(
        kept.farm.client, username="colleague", permissions=["orders:read", "orders:update"]
    )
    assert (await kept.presses("there", headers)).status_code == 200
    events = await kept.farm.all(ProjectEvent, ProjectEvent.project_id == kept.project)
    (change,) = [e for e in events if e.kind == "line_changed" and e.payload["changes"].get("quantity") == [25, 30]]
    assert (change.user_id, change.payload.get("source")) == (colleague, None)
    await kept.sets(28)
    kept.lands(33)
    await kept.passes(ROUND)
    assert (await kept.presses("here", headers)).status_code == 200
    assert kept.there.one(kept.number)["reserved"] == 28


async def test_who_may_not_decide(kept):
    await _both(kept)
    await kept.passes(ROUND)
    reader, _ = await _make_user(kept.farm.client, username="reader", permissions=["orders:read", "drukarmy:auth"])
    raw, hashed, prefix = generate_api_key()
    owner = {"user_id": kept.user.id, "owner_identity": kept.user.account_identity, "contract_version": 1}
    rights = {"can_access_cloud": True, "can_read_status": True, "can_control_printer": True}
    kept.db.add(APIKey(name="k", key_hash=hashed, key_prefix=prefix, enabled=True, **owner, **rights))
    await kept.db.commit()
    for path, body in (("quantity", {"side": "here", "ours": 25, "theirs": 30}), ("prolong", None)):
        for headers in (reader, {"X-API-Key": raw}):
            request = kept.farm.client.build_request("POST", f"{API}/orders/{kept.project}/{path}", json=body)
            request.headers.pop("Authorization", None)
            request.headers.update(headers)
            assert (await kept.farm.client.send(request)).status_code == 403, (path, headers)
    assert kept.there.puts == []


async def test_who_took_it_has_no_connection(kept):
    await _both(kept)
    await kept.passes(ROUND)
    assert (await kept.shown())["connected"] is True
    await kept.db.execute(update(User).values(drukarmy_refresh_token=None, drukarmy_token=None))
    await kept.db.commit()
    kept.there.requests.clear()
    kept.reads()
    take = await kept.shown()
    assert (take["connected"], take["ask"]["why"]) == (False, "both")
    refused(await kept.presses("here"), 409, "drukarmy_taker_disconnected")
    refused(await kept.prolongs(), 409, "drukarmy_taker_disconnected")
    assert (kept.reads(), kept.there.requests, kept.there.puts) == ([], [], [])


async def test_the_connection_ends_under_a_colleagues_press(kept):
    await _both(kept)
    await kept.passes(ROUND)
    headers, _ = await _make_user(kept.farm.client, username="colleague", permissions=["orders:read", "orders:update"])
    kept.there.close_connection()
    refused(await kept.presses("here", headers), 409, "drukarmy_taker_disconnected")
    assert ((await kept.shown())["connected"], kept.there.puts) == (False, [])


async def test_drukarmy_does_not_take_the_press(kept):
    await _both(kept)
    await kept.passes(ROUND)
    kept.there.changed = lambda number, form: kept.there.error(422, "validation_error")
    refused(await kept.presses("here"), 409, "drukarmy_change_refused")
    assert ((await kept.shown())["ask"]["why"], (await kept.row()).sent_reserved) == ("both", None)
    with pytest.MonkeyPatch.context() as down:
        down.setattr(kept.there, "fulfillment", lambda request: httpx.Response(502))
        refused(await kept.presses("here"), 502, "drukarmy_unreachable")
    del kept.there.changed
    assert (await kept.presses("here")).status_code == 200
    assert kept.there.one(kept.number)["reserved"] == 25


async def test_an_ordinary_order_has_nothing_to_press(kept):
    order = Project(name="п", status="active", customer_id=None)
    kept.db.add(order)
    await kept.db.commit()
    body = {"side": "here", "ours": 1, "theirs": 1}
    for path, sent in (("quantity", body), ("prolong", None)):
        resp = await kept.farm.client.post(f"{API}/orders/{order.id}/{path}", json=sent)
        assert resp.status_code == 404, resp.text


async def test_prolonging_puts_the_cancellation_off(kept):
    await kept.of(print_details={"print_weight": 200})
    await kept.lives(1.5)
    day = f"{kept.there.clock.now + timedelta(days=0.5):%Y-%m-%d}"
    assert ((await kept.shown())["cancels_on"], kept.there.puts) == (day, [])
    take = kept.farm.said(await kept.prolongs())["take"]
    assert (take["cancels_on"], kept.there.puts) == (None, [{"touch": True}])
    await kept.lives(0.5)
    assert (await kept.shown())["cancels_on"] is None
    await kept.lives(1)
    later = f"{kept.there.clock.now + timedelta(days=0.5):%Y-%m-%d}"
    assert (await kept.shown())["cancels_on"] == later


async def test_the_day_is_the_farms_own(kept, monkeypatch):
    # A zone where it is another day than in UTC, whatever the hour of this run: it ends two days from now.
    zone, hours = ("Pacific/Kiritimati", 14) if kept.there.clock.now.hour >= 10 else ("Pacific/Pago_Pago", -11)
    monkeypatch.setenv("TZ", zone)
    await kept.of(print_details={"print_weight": 200})
    await kept.lives(1.5)
    ends = kept.there.clock.now + timedelta(days=0.5)
    day = f"{ends + timedelta(hours=hours):%Y-%m-%d}"
    assert (await kept.shown())["cancels_on"] == day != f"{ends:%Y-%m-%d}"


# --- what the page is told --------------------------------------------------------------------------------------


async def test_a_number_on_its_way(kept):
    await kept.of()
    assert (await kept.shown())["sending"] is None
    await kept.sets(25)
    kept.reads()
    shown = await kept.shown()
    assert (shown["ours"], shown["sending"], shown["ask"], kept.reads()) == (25, 25, None, [])
    await kept.passes(2)
    assert (await kept.shown())["sending"] is None
    kept.there.changed = lambda number, form: kept.there.error(422, "validation_error")
    await kept.sets(30)
    await kept.passes(2)
    shown = await kept.shown()
    assert (shown["sending"], shown["trouble"]) == (None, "ДрукАрмія не прийняла цю зміну.")


async def test_a_change_the_line_will_follow_asks_nobody(kept):
    await kept.of()
    kept.lands(30)
    await kept.read()
    shown = await kept.shown()
    assert (shown["reserved"], shown["ours"], shown["ask"], shown["trouble"]) == (30, 20, None, None)


async def test_nothing_is_on_its_way_without_a_connection(kept):
    await kept.of()
    await kept.sets(25)
    assert (await kept.shown())["sending"] == 25
    await kept.db.execute(update(User).values(drukarmy_refresh_token=None, drukarmy_token=None))
    await kept.db.commit()
    take = await kept.shown()
    assert (take["ours"], take["reserved"], take["sending"], take["connected"]) == (25, 20, None, False)


async def test_the_trouble_is_said_in_the_readers_language(kept):
    await kept.of()
    kept.user.role = "user"
    kept.user.groups = [Group(name="Makers", permissions=["drukarmy:auth", "orders:read"])]
    await kept.db.commit()
    kept.lands(30)
    await kept.passes(5)
    said = [(await kept.shown(**{"X-BamDude-Language": lang}))["trouble"] for lang in ("uk", "en")]
    assert said == [
        "Той, хто взяв цей запит, не має права змінювати замовлення.",
        "Who took this request may not change orders.",
    ]
    take = await kept.shown()
    assert (take["ask"]["why"], take["ask"]["adopt"], take["ours"]) == ("trouble", 30, 20)


@pytest.mark.parametrize(
    ("shipped", "issued", "ask"),
    [
        (0, 0, ("nothing_left", 0, None)),
        (5, 0, ("cancelled", 5, 5)),
        (5, 7, ("cancelled", 7, 7)),
        (0, 20, None),
    ],
)
async def test_a_take_given_back(kept, shipped, issued, ask):
    await kept.of(ship=shipped)
    await kept.db.execute(update(ProjectLine).values(issued=issued))
    await kept.db.commit()
    assert (await kept.farm.refuse(kept.number)).status_code == 204
    shown = (await kept.shown())["ask"]
    assert (shown and (shown["why"], shown["theirs"], shown["adopt"])) == ask
    assert not (shown and shown["keep"])
    if ask and ask[2]:
        assert (await kept.presses("there")).status_code == 200
        assert (await kept.quantities(), (await kept.shown())["ask"]) == ([ask[2]], None)
    await kept.becomes("completed")
    assert (await kept.shown())["ask"] is None


async def test_a_take_given_back_whose_line_is_gone(kept):
    await kept.of()
    (line,) = await kept.lines()
    await kept.farm.client.delete(f"/api/v1/projects/{kept.project}/lines/{line.id}")
    assert ((await kept.shown())["ours"], (await kept.shown())["ask"]) == (None, None)
    await kept.farm.refuse(kept.number)
    assert (await kept.shown())["ask"]["why"] == "nothing_left"


async def test_a_completed_order_is_asked_for_more(kept):
    await kept.of(ship=5)
    await kept.becomes("completed")
    kept.lands(30)
    await kept.opens()
    ask = (await kept.shown())["ask"]
    assert (ask["why"], ask["theirs"], ask["keep"], ask["adopt"]) == ("reopen", 30, False, None)
    refused(await kept.presses("there"), 409, "drukarmy_numbers_changed")
    kept.there.ship(kept.number, 25)
    await kept.opens()
    assert (await kept.shown())["ask"] is None


async def test_why_the_two_numbers_differ(kept):
    await kept.of(ship=10)
    assert (await kept.shown())["correction"] == 0
    kept.there.rate(kept.report, "mediocre", 8)
    await kept.opens()
    take = await kept.shown()
    assert (take["reserved"], take["correction"], take["ours"], take["ask"]) == (18, 2, 20, None)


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


async def test_what_is_kept_of_the_check(kept):
    """The words stay there for good: which ones stood while the curator had it last is what tells new ones."""

    async def read() -> tuple:
        await kept.passes(ROUND)
        said = (await kept.row()).quality
        return [name for _, name, _ in said["files"]], len(said["reasons"]), said["words"], said["words_before"]

    await kept.of(state="application")
    assert await read() == ([], 0, None, None)
    kept.there.hand_in(kept.number, "one.jpg")
    kept.there.answer(kept.number, "rejected", words="Перше")
    assert await read() == (["one.jpg"], 1, "Перше", None)
    kept.there.hand_in(kept.number, "two.jpg")
    assert await read() == (["one.jpg", "two.jpg"], 1, "Перше", "Перше")
    kept.there.answer(kept.number, "rejected")
    assert await read() == (["one.jpg", "two.jpg"], 1, "Перше", "Перше")
    kept.there.answer(kept.number, "accepted", words="Друге")
    assert await read() == (["one.jpg", "two.jpg"], 1, "Друге", "Перше")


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
    kept.reads()
    await kept.passes(1)  # looked at once more as it is closed: one that is over would go into the archive
    assert kept.reads() == (["/901"] if status else [])
    kept.there.requests.clear()
    await kept.passes(2 * ROUND)
    assert (kept.reads(), kept.there.requests, kept.there.puts) == ([], [], [])


async def test_a_completed_order_is_followed_until_the_take_is_over(kept):
    await kept.of(ship=5)
    await kept.becomes("completed")
    kept.lands(30)
    kept.reads()
    await kept.passes(ROUND)
    assert (kept.reads(), await kept.quantities()) == (["/901", ""], [20])  # once as it was closed, then the round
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


async def test_a_number_that_waits_for_an_answer(kept):
    """The page does not say «sending» for hours while PrintArmy is down."""
    await kept.of()
    await kept.passes(5)
    assert (await kept.shown())["no_answer"] is False
    await kept.sets(25)
    with pytest.MonkeyPatch.context() as down:
        down.setattr(kept.there, "fulfillment", lambda request: httpx.Response(502))
        await kept.passes(2)
        take = await kept.shown()
        assert (take["sending"], take["no_answer"], take["trouble"]) == (25, True, None)
    await kept.passes(5)
    take = await kept.shown()
    assert (take["sending"], take["no_answer"], kept.there.puts) == (None, False, [{"reserved": 25}])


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


async def test_a_pair_bought_while_bamdude_stops_is_kept(kept):
    """The refresh token that bought it is spent, so a pair that is not stored is a lost connection."""
    await kept.of()
    ending = []

    async def ends():  # as main.lifespan does
        await kept.runtime.stop()
        cloud_credentials.close_admission()

    async def stopped_now():
        ending.append(asyncio.create_task(ends()))
        await asyncio.sleep(0)

    kept.there.before["/api/oauth/token"] = stopped_now
    try:
        await kept.passes(2 * ROUND)
        await asyncio.wait_for(ending[0], 20)
    finally:
        cloud_credentials.open_admission()
    stored = await kept.db.scalar(select(User.drukarmy_refresh_token).where(User.id == kept.user.id))
    assert (len(ending), stored) == (1, kept.there.refresh)


async def test_the_sync_ends_before_the_credentials_close():
    _, ending = inspect.getsource(main.lifespan).split("yield\n            finally:\n", 1)
    assert ending.index("drukarmy_sync_runtime.stop()") < ending.index("auth_runtime.close_admission()")


async def test_a_restore_that_does_not_wait_leaves_the_sync_going(kept):
    running, go = await two_changed_lines(kept)
    assert await kept.runtime.quiesce_for_restore(0.05) is False
    go.set()
    await running
    assert len(kept.there.puts) == 2


async def test_a_restore_waits_for_the_round(kept):
    running, go = await two_changed_lines(kept)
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
