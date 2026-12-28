"""What a reading of a PrintArmy take keeps (spec drukarmy-progress, §2–§4).

Two numbers: ``agreed`` -- what both sides last stood at, NULL when nobody can say any more, and then
BamDude asks instead of changing a line -- and ``correction``, what the order holds beside the taken
number: the recipient's defects, less what went out before the order. PrintArmy is the fake of
``test_drukarmy_calls``, which moves its numbers as theirs does. The same tests run on PostgreSQL
(``test_drukarmy_numbers_postgres.py``).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from backend.app.models.drukarmy import DrukArmyTake
from backend.app.models.project import Project
from backend.app.models.user import User
from backend.app.services import drukarmy_takes
from backend.app.services.drukarmy_reading import take_facts
from backend.tests.integration.test_drukarmy_calls import REPORTS, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import file
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, card, farm, ukrainian  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def one_clock(monkeypatch, clock):  # noqa: F811
    monkeypatch.setattr(drukarmy_takes, "_now", lambda: clock.now.replace(tzinfo=None))


class Taken:
    """A take of 20 with its order, unless said otherwise, and every reading of it."""

    def __init__(self, farm, user: User):  # noqa: F811
        self.farm, self.there, self.db, self.user = farm, farm.fake, farm.db, user
        self.number = self.project = 0

    async def of(self, quantity: int = 20, minimum: int | None = 100, ship: int = 0, **changes) -> Taken:
        """``ship`` goes out after the order was made, and is read."""
        self.farm.shows(card(minimal_fulfillment_quantity=minimum), file("корпус.stl"))
        self.number = self.farm.taken_there(quantity, **{"state": "accepted", **changes})
        self.project = (await self.farm.order(self.number))["project_id"]
        if ship:
            self.report = self.there.ship(self.number, ship)
            await self.read()
        return self

    async def read(self) -> tuple[int | None, int]:
        """A reading; the agreed number and the correction after it."""
        async with drukarmy_takes.lock(self.number):
            await drukarmy_takes.look(self.db, self.user, self.number)
        return await self.stand()

    async def row(self) -> DrukArmyTake:
        (row,) = await self.farm.all(DrukArmyTake, DrukArmyTake.da_id == self.number)
        await self.db.commit()
        return row

    async def stand(self) -> tuple[int | None, int]:
        row = await self.row()
        return row.agreed, row.correction

    async def whole(self) -> int:
        """What the take asks of the order: defects take nothing off it."""
        row = await self.row()
        return row.reserved + row.correction

    async def sends(self, reserved: int, printed: int | None = None, *, arrives: bool = True) -> None:
        """BamDude's own change, written down before it goes out; its answer never comes."""
        said = {"sent_reserved": reserved, "sent_at": drukarmy_takes._now()}
        if printed is not None:
            said["sent_printed"] = printed
        await drukarmy_takes.note(self.db, self.number, **said)
        if arrives:
            self.lands(reserved, printed)

    def lands(self, reserved: int, printed: int | None = None) -> None:
        self.there.put(self.number, reserved=reserved, **({} if printed is None else {"printed": printed}))


@pytest.fixture
async def taken(farm) -> Taken:  # noqa: F811
    return Taken(farm, await farm.db.scalar(select(User).where(User.username == "test_admin")))


# --- defects ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ratings", "corrections"),
    [
        ([("good", None)], [0]),
        ([("mediocre", 8)], [2]),
        ([("trash", None)], [10]),
        ([("mediocre", 8), ("trash", None)], [2, 10]),
    ],
)
async def test_what_a_rating_takes_off(taken, ratings, corrections):
    await taken.of(ship=10)
    for (quality, accepted), correction in zip(ratings, corrections, strict=True):
        taken.there.rate(taken.report, quality, accepted)
        agreed, found = await taken.read()
        assert (found, await taken.whole()) == (correction, 20)
        assert agreed == 20 - correction == taken.there.one(taken.number)["reserved"]


async def test_the_makers_typo_is_no_defect(taken):
    await taken.of(ship=10)
    taken.there.corrected(taken.report, 9)
    assert await taken.read() == (20, 0)
    taken.there.rate(taken.report, "mediocre", 8)
    assert (await taken.read(), await taken.whole()) == ((19, 1), 20)


async def test_two_parcels_and_what_is_not_read_again(taken):
    await taken.of(ship=6)
    other = taken.there.ship(taken.number, 6)
    await taken.read()
    taken.there.rate(taken.report, "mediocre", 4)
    taken.there.rate(other, "mediocre", 3)
    assert (await taken.read(), await taken.whole()) == ((15, 5), 20)
    taken.there.asked.clear()
    assert await taken.read() == (15, 5)
    assert [path for path, _ in taken.there.asked if path.startswith(REPORTS)] == []


async def test_a_rating_corrected_upwards(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)
    await taken.read()
    taken.there.rate(taken.report, "mediocre", 9)
    assert await taken.read() == (None, 1)
    taken.there.rate(taken.report, "mediocre", 8)
    assert await taken.read() == (None, 2)


async def test_trash_taken_back(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "trash")
    assert await taken.read() == (10, 10)
    taken.there.rate(taken.report, "good", 10)
    assert await taken.read() == (None, 0)


async def test_the_makers_own_number_in_a_rated_report_is_no_withdrawal(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "good")
    await taken.read()
    taken.there.corrected(taken.report, 12)
    assert await taken.read() == (20, 0)


async def test_a_whole_take_with_defects_taken_back(taken):
    await taken.of(100, ship=100)
    taken.there.rate(taken.report, "mediocre", 90)
    assert await taken.read() == (90, 10)
    taken.there.rate(taken.report, "mediocre", 95)
    assert (await taken.read(), await taken.whole()) == ((None, 5), 100)


@pytest.mark.parametrize(
    "steps", [[("mediocre", 8), ("trash", None)], [("bad", 6), ("bad", 8)], [("trash", None), ("good", 10)]]
)
async def test_two_steps_between_two_readings_ask(taken, steps):
    await taken.of(ship=10)
    for quality, accepted in steps:
        taken.there.rate(taken.report, quality, accepted)
    assert (await taken.read())[0] is None


async def test_a_report_not_shown_counts_the_whole_difference(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)
    taken.there.hidden.add(taken.report)
    assert await taken.read() == (18, 2)


async def test_a_report_that_changes_while_it_is_read_keeps_nothing(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)

    async def meanwhile():
        del taken.there.before[f"{REPORTS}/{taken.report}"]
        taken.there.rate(taken.report, "trash")

    taken.there.before[f"{REPORTS}/{taken.report}"] = meanwhile
    with pytest.raises(Exception, match="drukarmy_unreachable"):
        await taken.read()
    await taken.db.rollback()
    assert await taken.stand() == (20, 0)


@pytest.mark.parametrize("lost", [httpx.ReadTimeout("SECRET"), httpx.Response(502, text="<html>")])
async def test_a_report_without_an_answer_keeps_nothing(taken, lost):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)
    taken.there.answers[f"{REPORTS}/{taken.report}"] = lost
    with pytest.raises(Exception, match="drukarmy_unreachable"):
        await taken.read()
    await taken.db.rollback()
    row = await taken.row()
    assert (row.agreed, row.correction, row.reserved, row.shipped) == (20, 0, 20, 10)
    del taken.there.answers[f"{REPORTS}/{taken.report}"]
    assert await taken.read() == (18, 2)


async def test_a_take_older_than_the_reports(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)
    await taken.db.execute(update(DrukArmyTake).values(reports=None, reserved=18, shipped=8))
    await taken.db.commit()
    assert await taken.read() == (None, 0)
    assert await taken.read() == (None, 0)
    taken.there.rate(taken.report, "mediocre", 7)
    assert await taken.read() == (None, 1)


async def test_defects_before_the_order_are_not_counted_twice(taken):
    taken.farm.shows(card(), file("корпус.stl"))
    taken.number = taken.farm.taken_there(20, state="accepted")
    report = taken.there.ship(taken.number, 10)
    taken.there.rate(report, "mediocre", 8)
    await taken.farm.order(taken.number)
    assert await taken.stand() == await taken.read() == (18, -8)


@pytest.mark.parametrize("status", ["completed", "cancelled"])
async def test_a_completed_or_cancelled_order_counts_them_too(taken, status):
    await taken.of(ship=10)
    await taken.db.execute(update(Project).values(status=status))
    await taken.db.commit()
    taken.there.rate(taken.report, "mediocre", 8)
    assert await taken.read() == (18, 2)


async def test_no_note_of_a_recipient_is_kept(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)
    await taken.read()
    row = await taken.row()
    assert row.reports[str(taken.report)][0] == 8
    assert "SECRET" not in repr({c.name: getattr(row, c.name) for c in DrukArmyTake.__table__.columns})


# --- whose change it was --------------------------------------------------------------------------


async def test_only_the_number_changed(taken):
    await taken.of()
    taken.lands(30)
    assert await taken.read() == (20, 0)


@pytest.mark.parametrize("beside", ["verdict", "parcel", "good", "defects"])
async def test_the_number_changed_with_something_else(taken, beside):
    await taken.of(state="application" if beside == "verdict" else "accepted")
    if beside in ("good", "defects"):
        report = taken.there.ship(taken.number, 10)
        assert await taken.read() == (20, 0)
        taken.there.rate(report, *(("good",) if beside == "good" else ("mediocre", 8)))
    elif beside == "parcel":
        taken.there.ship(taken.number, 5)
    else:
        taken.farm.there(taken.number, state="accepted")
    taken.lands(30)
    assert await taken.read() == (None, 2 if beside == "defects" else 0)


async def test_fewer_with_defects_among_them(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)
    taken.lands(10)
    assert await taken.read() == (None, 2)


async def test_the_state_alone_takes_nothing_back(taken):
    """The number was followed, or refused by the line, at the reading before."""
    await taken.of(state="application")
    taken.lands(5)
    assert await taken.read() == (20, 0)
    taken.farm.there(taken.number, state="accepted")
    assert await taken.read() == (20, 0)


# --- a page of the site opened before the change ----------------------------------------------------


@pytest.mark.parametrize("ours", [25, 15])
async def test_a_page_opened_before_the_change(taken, ours):
    await taken.of()
    await taken.sends(ours)
    assert await taken.read() == (ours, 0)
    taken.there.type_printed(taken.number, 12, page=20)
    assert await taken.read() == (None, 0)


async def test_a_page_older_than_two_changes(taken):
    await taken.of()
    for ours in (25, 30):
        await taken.sends(ours)
        assert await taken.read() == (ours, 0)
    taken.there.type_printed(taken.number, 12, page=20)
    assert await taken.read() == (None, 0)


async def test_a_page_opened_before_the_rating(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)
    assert await taken.read() == (18, 2)
    taken.there.type_printed(taken.number, 12, page=20)
    assert await taken.read() == (None, 2)


@pytest.mark.parametrize("ours", [25, 18])
async def test_a_page_with_the_printed_number_we_sent(taken, ours):
    await taken.of()
    await taken.sends(ours, 12)
    assert await taken.read() == (ours, 0)
    taken.there.type_printed(taken.number, 12, page=20)
    assert await taken.read() == (None, 0)
    # Pressed again, and typed on that page again.
    await taken.sends(ours)
    assert await taken.read() == (ours, 0)
    taken.there.type_printed(taken.number, 12, page=20)
    assert await taken.read() == (None, 0)


async def test_a_printed_number_on_a_fresh_page(taken):
    await taken.of()
    taken.there.type_printed(taken.number, 12, page=20)
    assert await taken.read() == (20, 0)
    assert (await taken.row()).printed == 12


async def test_our_printed_number_beside_their_change(taken):
    await taken.of()
    await drukarmy_takes.note(taken.db, taken.number, sent_printed=12)
    taken.there.put(taken.number, printed=12)
    taken.lands(30)
    assert await taken.read() == (20, 0)


async def test_our_printed_number_follows_a_defect(taken):
    await taken.of(ship=10)
    await taken.sends(20, 15)
    await taken.read()
    taken.there.rate(taken.report, "mediocre", 8)
    assert await taken.read() == (18, 2)
    assert (await taken.row()).sent_printed == 13 == taken.there.one(taken.number)["printed"]
    taken.lands(28)
    assert await taken.read() == (18, 2)


# --- one more batch, and a take brought back -----------------------------------------------------------


@pytest.mark.parametrize("rated", [False, True])
async def test_a_fulfilled_take_added_to(taken, rated):
    await taken.of(ship=20)
    assert (await taken.row()).da_state == "fulfilled"
    if rated:
        taken.there.rate(taken.report, "good")
    taken.lands(120)
    assert await taken.read() == (None if rated else 20, 0)
    assert taken.there.one(taken.number)["state"] == "accepted"


@pytest.mark.parametrize("printed", [8, 12])
async def test_a_restored_take_has_no_agreed_number(taken, printed):
    await taken.of(ship=8)
    taken.there.put(taken.number, printed=printed)
    await taken.read()
    taken.there.put(taken.number, archived=True)
    assert taken.there.one(taken.number)["state"] == "cancelled"
    taken.there.restore(taken.number, 100)
    assert await taken.read() == (None, 0)
    assert (await taken.row()).reserved == 108
    assert await taken.read() == (None, 0)


@pytest.mark.parametrize("reserved", [100, 107])
async def test_a_large_number_is_no_restored_take(taken, reserved):
    await taken.of(ship=8)
    taken.lands(reserved)
    assert await taken.read() == (20, 0)


async def test_a_whole_batch_left_as_it_is(taken):
    await taken.of(10, minimum=10)
    assert await taken.read() == (10, 0)


async def test_without_a_smallest_batch_nothing_is_guessed(taken):
    await taken.of(minimum=None, ship=8)
    taken.lands(108)
    assert await taken.read() == (20, 0)


async def test_a_cancelled_take_has_no_agreed_number(taken):
    await taken.of(ship=8)
    taken.there.put(taken.number, archived=True)
    assert await taken.read() == (None, 0)
    row = await taken.row()
    assert (row.da_state, row.reserved, row.archived) == ("cancelled", 8, True)


# --- what BamDude sent itself ---------------------------------------------------------------------------


async def test_our_own_number_is_not_theirs(taken):
    await taken.of()
    await taken.sends(25)
    assert await taken.read() == (25, 0)
    assert (await taken.row()).sent_reserved is None


async def test_our_own_number_less_the_defects(taken):
    await taken.of(ship=10)
    await taken.sends(25)
    taken.there.rate(taken.report, "mediocre", 8)
    assert (await taken.read(), await taken.whole()) == ((23, 2), 25)


async def test_our_own_number_lands_late(taken):
    await taken.of()
    await taken.sends(25, arrives=False)
    assert await taken.read() == (20, 0)
    taken.there.clock.forward(5 * 60)
    taken.lands(25)
    assert await taken.read() == (25, 0)


async def test_our_own_number_that_never_landed(taken):
    await taken.of()
    await taken.sends(25, arrives=False)
    taken.there.clock.forward(3600)
    assert await taken.read() == (20, 0)
    taken.there.clock.forward(24 * 3600)
    taken.lands(25)
    assert await taken.read() == (20, 0)  # somebody's change there


async def test_a_press_over_their_number_lands_late(taken):
    await taken.of()
    taken.lands(16)
    assert await taken.read() == (20, 0)
    await taken.sends(25, arrives=False)
    assert await taken.read() == (20, 0)
    taken.lands(25)
    assert await taken.read() == (25, 0)


async def test_another_number_forgets_ours_at_once(taken):
    await taken.of()
    await taken.sends(25, arrives=False)
    taken.lands(22)
    assert await taken.read() == (20, 0)
    assert (await taken.row()).sent_reserved is None


async def test_bamdude_was_stopped_meanwhile(taken):
    await taken.of()
    await taken.sends(25)
    taken.there.clock.forward(3 * 3600)
    assert await taken.read() == (25, 0)


# --- one reading at a time -----------------------------------------------------------------------------------


async def test_two_readings_at_once_wait_for_each_other(taken):
    await taken.of(ship=10)
    taken.there.rate(taken.report, "mediocre", 8)

    async def slowly():
        await asyncio.sleep(0.05)

    taken.there.before[f"{REPORTS}/{taken.report}"] = slowly
    path = f"{API}/orders/{taken.project}/read"
    both = await asyncio.gather(*(taken.farm.client.post(path) for _ in range(2)))
    said = [taken.farm.said(resp)["take"] for resp in both]
    assert [take["reserved"] + take["correction"] for take in said] == [20, 20]
    assert await taken.stand() == (18, 2)


async def test_a_late_answer_replaces_nothing(taken):
    await taken.of()
    asked_at, late = drukarmy_takes._now(), take_facts(taken.there.one(taken.number))
    taken.there.clock.forward(1)
    taken.lands(30)
    await taken.read()
    async with drukarmy_takes.lock(taken.number):
        reading = await drukarmy_takes.keep(taken.db, taken.number, late, asked_at, drukarmy_takes.Defects())
    assert (reading.facts.reserved, (await taken.row()).reserved) == (30, 30)
    assert (await taken.row()).read_at == asked_at + timedelta(seconds=1)


async def test_a_reading_says_what_was_known_before_it(taken):
    await taken.of(state="application")
    taken.farm.there(taken.number, state="rejected")
    async with drukarmy_takes.lock(taken.number):
        first = await drukarmy_takes.look(taken.db, taken.user, taken.number)
        second = await drukarmy_takes.look(taken.db, taken.user, taken.number)
    assert [(r.before, r.facts.state) for r in (first, second)] == [
        ("application", "rejected"),
        ("rejected", "rejected"),
    ]


async def test_a_new_order_of_a_take_starts_anew(taken):
    await taken.of(ship=5)
    await taken.sends(25, 7, arrives=False)
    await drukarmy_takes.note(taken.db, taken.number, trouble="no", told={"asks": [1, 2]})
    await taken.db.execute(update(Project).values(status="cancelled"))
    await taken.db.commit()
    again = await taken.farm.order(taken.number)
    row = await taken.row()
    assert (row.project_id, row.agreed, row.correction) == (again["project_id"], 20, -5)
    left = (row.sent_reserved, row.sent_at, row.sent_printed, row.reserved_before, row.trouble, row.told)
    assert left == (None,) * 6
    assert list(row.reports) == [str(taken.report)]
