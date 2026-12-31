"""The changes of a request's file list, applied to its order by ticks (spec drukarmy-files, §3 «Вікно»).

Its person opens the window, PrintArmy is asked for the list, and every change is told with what it does to the
order. Nothing is written before the press, and only what is ticked is: in the product, in the line, in the take's
list and in the journal. The same tests run on PostgreSQL (``test_drukarmy_file_changes_postgres.py``).
"""

from __future__ import annotations

import asyncio
from itertools import combinations

import httpx
import pytest
from sqlalchemy import event, func, select, update

from backend.app.core.auth import generate_api_key
from backend.app.core.database import Base
from backend.app.models.api_key import APIKey
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.drukarmy import DrukArmyProductFile, DrukArmyTake
from backend.app.models.library import LibraryFile
from backend.app.models.product import ProductPart
from backend.app.models.project import ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.services import drukarmy_changes, drukarmy_unpack, finished_stock, line_config, part_images
from backend.app.services.drukarmy_files import file_runtime
from backend.app.services.line_composition import standard_per
from backend.app.services.order_metrics import attribute, load_order_context
from backend.app.services.part_print_params import own
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_file_versions import (  # noqa: F401
    CASE,
    LID,
    NEW,
    SPECS,
    runtime,
    shelf as _shelf,
)
from backend.tests.integration.test_drukarmy_list_changes import (  # noqa: F401
    GONE,
    HOOK,
    SET,
    Lists,
    lists as _lists,
)
from backend.tests.integration.test_drukarmy_numbers import one_clock  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, REQUEST, refused
from backend.tests.integration.test_drukarmy_unpack import Bench, recounts
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.integration.test_product_merge_orders import line_kit
from backend.tests.unit.test_plate_objects import project

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

BUSH, PAPER = "втулка.stl", "опис.pdf"
V2 = "2026-12-20T10:00:00"
FOUR, SIX = [["кришка"] * 4 + ["корпус"]], [["кришка"] * 6 + ["корпус"], ["втулка"] * 2]


class Window(Lists):
    """The maker's farm with the window of an order open."""

    def bush(self, qty: int = 4, **changes) -> dict:
        return self.keeps(BUSH, qty=qty, at=4, **changes)

    def another(self, name: str, *plates, **changes) -> dict:
        """A second ready 3MF."""
        path = project(self.folder / "another.3mf", [list(plate) for plate in plates])
        return self.keeps(name, path.read_bytes(), **changes)

    async def heights(self) -> dict[str, float]:
        """How every part of the product is printed."""
        parts = await self.all(ProductPart)
        await self.db.commit()
        return {part.name: own(part.print_params).get("layer_height") for part in parts}

    async def door(self, out: dict, door: str = "", **choice) -> httpx.Response:
        """The answer, once what a press loads is there: the tests' SQLite is one connection for everybody."""
        self.answered.clear()
        resp = await self.client.post(f"{API}/orders/{out['project_id']}/file-changes{door}", json=choice)
        self.answered.set()
        await asyncio.wait_for(file_runtime.idle(), 20)
        return resp

    async def opens(self, out: dict) -> dict:
        return self.said(await self.door(out, "/read"))

    @staticmethod
    def choice(shown: dict, *names: str) -> dict:
        """The ticks that stand in the window, or those of these files."""
        ticked = [one["id"] for one in shown["changes"] if (one["name"] in names if names else one["ticked"])]
        return {"digest": shown["digest"], "base": shown["base"], "ticked": ticked}

    @staticmethod
    def none(shown: dict) -> dict:
        return {"digest": shown["digest"], "base": shown["base"], "ticked": []}

    async def applies(self, out: dict, *names: str) -> dict:
        """What the window offers, or the changes of these files; the order's block after it."""
        self.said(await self.door(out, **self.choice(await self.opens(out), *names)))
        return await self.come(out)

    # --- how it stands ---
    async def line(self, out: dict) -> ProjectLine:
        (line,) = await self.all(ProjectLine, ProjectLine.project_id == out["project_id"])
        await self.db.commit()
        return line

    async def kit(self, out: dict) -> dict[str, int]:
        kit = await line_kit(self.db, (await self.line(out)).id)
        await self.db.commit()
        return kit

    async def product(self) -> dict[str, int]:
        """How many of each part a unit takes by the product, in the option it is bound to."""
        parts = await self.all(ProductPart)
        await self.db.commit()
        return {part.name: standard_per(part, {link.option_id for link in part.option_links}) for part in parts}

    async def listed(self, out: dict) -> dict[str, int]:
        """What the take remembers of the list."""
        names = {row.id: row.da_name for row in await self.all(DrukArmyProductFile)}
        (row,) = await self.all(DrukArmyTake, DrukArmyTake.da_id == out["take_id"])
        await self.db.commit()
        return {names[number]: qty for number, qty in row.files}

    async def journal(self, out: dict) -> list[list[tuple]]:
        events = await self.all(ProjectEvent, ProjectEvent.project_id == out["project_id"])
        await self.db.commit()
        assert not {"line_configured", "line_changed"} & {event.kind for event in events}
        told = [event.payload["changes"] for event in events if event.kind == "drukarmy_files_changed"]
        return [[(one["kind"], one["name"], one["was"], one["now"]) for one in said] for said in told]

    async def figures(self, out: dict) -> tuple[int, dict[str, int]]:
        """The units ready and what is too many of the parts, as the order's page counts them."""
        ctx = await load_order_context(self.db, out["project_id"])
        (line,) = attribute(ctx)[0].values()
        await self.db.commit()
        return line.covered_units, {part.name: part.surplus for part in line.parts if part.surplus}

    # --- what somebody does meanwhile ---
    async def by_hand(self, out: dict, quantity: int = 5) -> dict:
        """An order of the same product and variant nobody took at PrintArmy."""
        return await Bench.by_hand(self, out, quantity)

    async def edits(self, out: dict, **counts: int) -> None:
        """A person changes counts of the order's line."""
        line = await self.line(out)
        parts = {part.name: part.id for part in await self.all(ProductPart, ProductPart.product_id == line.product_id)}
        line = await self.db.get(ProjectLine, line.id, populate_existing=True)
        edits = {parts[name]: count for name, count in counts.items()}
        await line_config.set_configuration(self.db, line, choices={}, counts={}, actor=None, edits=edits)
        await self.db.execute(ProjectEvent.__table__.delete().where(ProjectEvent.kind == "line_configured"))
        await self.db.commit()

    async def prints(self, out: dict, **pieces: int) -> None:
        row = PrintArchive(project_id=out["project_id"], filename="п.3mf", file_path="", file_size=0)
        row.project_line_id = (await self.line(out)).id
        row.status, row.quantity, row.completed_at = "completed", 1, self.fake.clock.now.replace(tzinfo=None)
        self.db.add(row)
        await self.db.flush()
        parts = {part.name: part for part in await self.all(ProductPart)}
        for name, quantity in pieces.items():
            key = parts[name].name_key
            self.db.add(PrintArchivePart(archive_id=row.id, name=name, name_key=key, quantity=quantity))
        await self.db.commit()

    async def ships(self, out: dict, quantity: int, issued: int | None = None) -> None:
        """So many ready units are held for the order, and all of them, or ``issued``, went out."""
        line = await self.line(out)
        item = await finished_stock.position_for_line(self.db, line, create=True)
        await finished_stock.receive(self.db, item, quantity)
        line = await self.db.get(ProjectLine, line.id, populate_existing=True)
        await finished_stock.reserve_for_line(self.db, line, quantity)
        line.issued = quantity if issued is None else issued
        await self.db.commit()

    async def rows(self) -> dict[str, list]:
        """Everything there is in the database."""
        tables = Base.metadata.sorted_tables
        found = {
            table.name: sorted(map(repr, (await self.db.execute(select(table))).tuples()))
            for table in tables
            if table.name != "drukarmy_pictures"
        }
        await self.db.commit()
        return found


@pytest.fixture
async def window(_lists):  # noqa: F811
    _lists.__class__ = Window
    drukarmy_changes.forget()
    return _lists


# --- what is applied ------------------------------------------------------------------------


async def test_every_kind_is_applied(window):
    first = window.ready(["вісь", "ручка"])
    out = await window.of(window.body(layer_height=0.2), window.lid(), window.bush(), first, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.kit(out) == {"корпус": 2, "кришка": 1, "втулка": 4, "вісь": 1, "ручка": 1}
    newer = window.ready(["вісь", "вісь", "ручка"], stl_file_updated_at=NEW)
    window.lists(
        window.body(layer_height=0.1), window.lid(**GONE), window.bush(6), newer, window.hook(qty=2), variant=SMALL
    )
    await window.renewed(out)
    shown = await window.opens(out)
    assert [(one["kind"], one["name"], one["ticked"], one["locked"], one["ours"]) for one in shown["changes"]] == [
        ("added", HOOK, True, None, None),
        ("removed", LID, True, None, None),
        ("count", BUSH, True, None, None),
        ("params", CASE, True, None, None),
        ("contents", SET, True, None, None),
    ]
    added, removed, count, params, contents = shown["changes"]
    assert [(one["was"], one["now"]) for one in (added, removed, count)] == [(None, 2), (1, None), (4, 6)]
    assert (params["params"]["was"]["layer_height"], params["params"]["now"]["layer_height"]) == (0.2, 0.1)
    assert (params["was"], params["now"], added["params"]["was"]) == (None, None, None)
    assert contents["contents"] == {"was": [["вісь", 1], ["ручка", 1]], "now": [["вісь", 2], ["ручка", 1]]}

    block = await window.applies(out)
    kit = {"корпус": 2, "втулка": 6, "вісь": 2, "ручка": 1, "гак": 2}
    assert await window.kit(out) == kit
    assert await window.product() == {**kit, "кришка": 1}
    (case,) = await window.all(ProductPart, ProductPart.name == "корпус")
    assert case.print_params["layer_height"] == 0.1
    assert await window.listed(out) == {CASE: 2, LID: 0, BUSH: 6, SET: 1, HOOK: 2}
    assert await window.journal(out) == [
        [
            ("added", HOOK, None, 2),
            ("removed", LID, 1, None),
            ("count", BUSH, 4, 6),
            ("params", CASE, {"layer_height": 0.2}, {"layer_height": 0.1}),
            ("contents", SET, [["вісь", 1], ["ручка", 1]], [["вісь", 2], ["ручка", 1]]),
        ]
    ]
    assert block["changes"] is None
    folders = dict(await window.files())
    assert folders[HOOK] == folders[BUSH]
    states = {entry["name"]: (entry["state"], entry["qty"], entry["left"]) for entry in block["files"]}
    assert states[HOOK] == ("ready", 2, False) and states[LID] == ("ready", 0, True)
    (take,) = await window.all(DrukArmyTake)
    assert list(take.contents.values()) == [{"at": V2, "is": "parts"}]


async def test_what_is_not_ticked_is_nowhere(window):
    out = await window.of(window.body(), window.lid(), variant=SMALL)
    before = await window.product()
    window.lists(window.body(), window.lid(qty=2), window.hook(), variant=SMALL)
    await window.day()
    assert window.heard() == [{"added": 1, "count": 1}]
    block = await window.applies(out, LID)
    assert await window.product() == {**before, "кришка": 2} == await window.kit(out)
    assert await window.listed(out) == {CASE: 2, LID: 2}
    assert await window.all(DrukArmyProductFile, DrukArmyProductFile.da_name == HOOK) == []
    assert (block["changes"]["added"], block["changes"]["count"], block["changes"]["settled"]) == (1, 0, True)
    await window.day()
    assert window.heard() == []
    window.lists(window.body(), window.lid(qty=3), window.hook(), variant=SMALL)
    await window.day()
    assert window.heard() == [{"added": 1, "count": 1}]
    assert (await window.block(out))["changes"]["settled"] is False


async def test_an_unticked_count_leaves_a_newer_one(window):
    """The product is of what another order's list said since."""
    first = await window.of(window.body(), window.lid(), variant=SMALL)
    await window.of(window.body(qty=6), window.lid(), request=7, variant=SMALL)
    assert await window.product() == {"корпус": 6, "кришка": 1}
    window.lists(window.body(qty=6), window.lid(), window.hook(), variant=SMALL)
    await window.applies(first, HOOK)
    assert await window.product() == {"корпус": 6, "кришка": 1, "гак": 1}
    assert await window.kit(first) == {"корпус": 2, "кришка": 1, "гак": 1}
    (case,) = await window.all(DrukArmyProductFile, DrukArmyProductFile.da_name == CASE)
    assert list(case.counts.values()) == [6]


async def test_what_another_list_brought_is_counted_too(window):
    """The same part in two 3MFs: a change of one leaves the other's pieces in the product."""
    out = await window.of(window.ready(["вісь", "ручка"]), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    path = project(window.folder / "other.3mf", [["вісь", "вісь"]])
    other = window.keeps("інший.3mf", path.read_bytes(), at=5)
    window.lists(window.ready(["вісь", "ручка"]), other, request=7, variant=SMALL)
    await window.come(await window.take(20, 7))
    await drukarmy_unpack.runtime.pass_once()
    assert await window.product() == {"вісь": 3, "ручка": 1}
    window.lists(window.ready(["вісь", "ручка"], qty=2), other, variant=SMALL)
    await window.applies(out, SET)
    assert await window.kit(out) == {"вісь": 2, "ручка": 2}
    assert await window.product() == {"вісь": 4, "ручка": 2}


async def test_without_a_variant(window):
    """Whether such a list is the whole product nobody says: its counts live in the line."""
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(qty=3), window.lid(), window.hook(qty=2))
    await window.applies(out)
    assert await window.product() == {"корпус": 2, "кришка": 1, "гак": 0}
    assert await window.kit(out) == {"корпус": 3, "кришка": 1, "гак": 2}


async def test_a_persons_count_is_unticked_and_stays(window):
    out = await window.of(window.body(), window.bush())
    await window.edits(out, втулка=5)
    window.lists(window.body(qty=3), window.bush(6))
    shown = await window.opens(out)
    assert [(one["name"], one["ours"], one["ticked"]) for one in shown["changes"]] == [
        (CASE, None, True),
        (BUSH, 5, False),
    ]
    block = await window.applies(out)
    assert await window.kit(out) == {"корпус": 3, "втулка": 5}
    assert (block["changes"]["count"], block["changes"]["settled"]) == (1, True)
    await window.applies(out, BUSH)  # and ticked, it is what the list asks for
    assert await window.kit(out) == {"корпус": 3, "втулка": 6}


async def test_other_changes_of_the_line_stay(window):
    out = await window.of(window.body(), window.lid())
    await window.edits(out, кришка=3)
    window.lists(window.body(), window.lid(), window.hook())
    await window.applies(out)
    assert await window.kit(out) == {"корпус": 2, "кришка": 3, "гак": 1}


async def test_a_removed_file_stays_everywhere(window):
    out = await window.of(window.body(), window.lid(), variant=SMALL)
    await window.edits(out, кришка=3)
    window.lists(window.body(), window.lid(**GONE), variant=SMALL)
    block = await window.applies(out)
    assert await window.kit(out) == {"корпус": 2}
    assert await window.product() == {"корпус": 2, "кришка": 1}
    assert {name for name, _ in await window.files()} == {CASE, LID} and await window.tagged() == {LID}
    assert await window.listed(out) == {CASE: 2, LID: 0}
    (entry,) = [entry for entry in block["files"] if entry["name"] == LID]
    assert entry["left"] and entry["library_file_id"] is not None and block["changes"] is None
    assert not block["can_retry"] and not block["can_update"]
    await window.day()
    assert window.heard() == [] and await window.says(out) is None


async def test_it_comes_back_as_added(window):
    out = await window.of(window.body(), window.lid(), variant=SMALL)
    window.lists(window.body(), window.lid(**GONE), variant=SMALL)
    await window.applies(out)
    window.lists(window.body(), window.lid(), variant=SMALL)
    await window.day()
    assert window.heard() == [{"added": 1}]
    block = await window.applies(out)
    assert await window.kit(out) == {"корпус": 2, "кришка": 1} == await window.product()
    assert block["changes"] is None and await window.tagged() == set() and len(await window.files()) == 2


async def test_new_contents(window):
    out = await window.of(window.ready(*FOUR), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    window.lists(window.ready(*SIX, stl_file_updated_at=NEW), variant=SMALL)
    await window.renewed(out)
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 6, "корпус": 1, "втулка": 2} == await window.product()


async def test_a_new_3mf_is_taken_apart_when_it_has_come(window):
    out = await window.of(window.body(), variant=SMALL)
    window.lists(window.body(), window.ready(["вісь", "вісь", "ручка"], qty=2), variant=SMALL)
    await window.applies(out)
    assert await window.kit(out) == {"корпус": 2, "набір": 2}
    await drukarmy_unpack.runtime.pass_once()
    assert await window.kit(out) == {"корпус": 2, "вісь": 4, "ручка": 2} == await window.product()


async def test_a_model_that_a_3mf_holds_already(window):
    """The curator puts the model beside the 3MF: its count is theirs, and the 3MF adds no more of it."""
    out = await window.of(window.ready(*FOUR), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    window.lists(window.ready(*FOUR), window.lid(qty=3), variant=SMALL)
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 3, "корпус": 1} == await window.product()
    window.lists(window.ready(*FOUR), variant=SMALL)  # and takes it off again
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 4, "корпус": 1} == await window.product()


async def test_models_come_in_place_of_a_3mf(window):
    """The order keeps what is printed: the models are the parts the 3MF had."""
    out = await window.of(window.ready(["кришка", "корпус"]), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    await window.prints(out, кришка=20, корпус=20)
    window.lists(window.lid(), window.body(qty=1), variant=SMALL)
    shown = await window.opens(out)
    assert (shown["result"]["before"], shown["result"]["after"], shown["result"]["surplus"]) == (20, 20, [])
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 1, "корпус": 1} == await window.product()
    assert await window.figures(out) == (20, {})


async def test_a_3mf_comes_in_place_of_the_models(window):
    """The product is of the newest list, though nobody had read the 3MF when the models left."""
    before = await window.of(window.lid(qty=4), window.body(qty=1), variant=SMALL)
    out = await window.of(window.ready(["кришка"] * 6, ["корпус"]), request=7, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.product() == {"кришка": 6, "корпус": 1} == await window.kit(out)
    assert await window.kit(before) == {"кришка": 4, "корпус": 1}

    window.lists(window.lid(qty=2), window.body(qty=1), request=7, variant=SMALL)  # the models are there again
    await window.applies(out)
    assert await window.product() == {"кришка": 2, "корпус": 1} == await window.kit(out)


async def test_an_older_order_opens_a_3mf_the_newest_list_has_not(window):
    """It gets the parts of its own 3MF, and the product stays as the newest list has it."""
    out = await window.of(window.ready(["кришка"] * 6, ["корпус"]), variant=SMALL)
    await window.of(window.lid(qty=4), window.body(qty=1), request=7, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.kit(out) == {"кришка": 6, "корпус": 1}
    assert await window.product() == {"кришка": 4, "корпус": 1}


async def test_two_orders_with_a_3mf_of_their_own_each(window):
    """The curator gave another 3MF before the first one had loaded: the product is of the newest alone."""
    first = window.ready(["кришка"] * 4, ["корпус"])
    one = await window.of(first, variant=SMALL)
    other = project(window.folder / "other.3mf", [["кришка"] * 6, ["корпус"]]).read_bytes()
    two = await window.of(window.keeps("інший.3mf", other, at=6), request=7, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.kit(one) == {"кришка": 4, "корпус": 1}
    assert await window.kit(two) == {"кришка": 6, "корпус": 1} == await window.product()


async def test_a_3mf_ticked_in_the_older_order(window):
    """The newest order still has the list without it. The product is of the list that was written last."""
    one = await window.of(window.body(), variant=SMALL)
    two = await window.of(window.body(), request=7, variant=SMALL)
    listed = window.body(), window.ready(["вісь", "вісь", "ручка"])
    window.lists(*listed, variant=SMALL)
    await window.applies(one)
    hand = await window.by_hand(one)
    await drukarmy_unpack.runtime.pass_once()
    kit = {"корпус": 2, "вісь": 2, "ручка": 1}
    assert await window.kit(one) == await window.kit(hand) == await window.product() == kit
    assert await window.kit(two) == {"корпус": 2}
    window.lists(*listed, request=7, variant=SMALL)
    await window.applies(two)
    assert await window.kit(two) == await window.product() == kit


async def test_an_unticked_removal_brings_nothing_back(window):
    """The newer order has a 3MF in the lid's place. In the older one its person takes the hooks alone."""
    one = await window.of(window.lid(qty=4), window.hook(), variant=SMALL)
    now = window.hook(qty=2), window.ready(["кришка"] * 6, ["корпус"])
    two = await window.of(*now, request=7, variant=SMALL)
    window.lists(*now, variant=SMALL)
    await window.applies(one, HOOK)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.kit(one) == {"гак": 2, "кришка": 4}
    assert await window.kit(two) == await window.product() == {"гак": 2, "кришка": 6, "корпус": 1}


async def test_a_lid_leaves_the_3mf_and_comes_back_as_a_model(window):
    out = await window.of(window.ready(["кришка"] * 2 + ["корпус"]), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    newer = window.ready(["корпус"], stl_file_updated_at=NEW)
    window.lists(newer, variant=SMALL)
    await window.renewed(out)
    await window.applies(out)
    for qty in (4, 5):
        window.lists(newer, window.lid(qty=qty), variant=SMALL)
        block = await window.applies(out)
        assert await window.kit(out) == await window.product() == {"корпус": 1, "кришка": qty}
    assert not block["notes"]


async def test_a_3mf_comes_back_beside_a_model_of_its_lid(window):
    listed = window.ready(["кришка"] * 3 + ["корпус"]), window.hook()
    out = await window.of(*listed, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    window.lists(window.hook(), variant=SMALL)
    await window.applies(out)
    window.lists(*listed, window.lid(qty=4), variant=SMALL)
    await window.applies(out)
    assert await window.kit(out) == await window.product() == {"гак": 1, "кришка": 4, "корпус": 1}


async def test_the_model_goes_where_the_3mf_has_its_part_now(window):
    """The 3MF got the lid while the model counted it, so the model is not the last thing to print."""
    out = await window.of(window.lid(), window.ready(["корпус"]), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    newer = window.ready(["кришка"] * 3, stl_file_updated_at=NEW)
    window.lists(window.lid(), newer, variant=SMALL)
    await window.renewed(out)
    await window.applies(out)
    window.lists(newer, variant=SMALL)
    assert [(one["name"], one["ticked"]) for one in (await window.opens(out))["changes"]] == [(LID, True)]
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 3}


async def test_a_count_alone_says_nothing_of_the_printing(window):
    """The other variant's 3MF was listed after the lid, and what it says of the lid's printing is the last word."""
    one = await window.of(window.lid(qty=4, layer_height=0.3), variant=BIG)
    await window.of(window.ready(["кришка"], ["корпус"], layer_height=0.1), request=7, variant=SMALL)
    window.lists(window.lid(qty=5, layer_height=0.3), variant=BIG)
    await window.applies(one)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.heights() == {"кришка": 0.1, "корпус": 0.1}


async def test_a_press_leaves_alone_what_it_is_not_about(window):
    """The product counts the lids by the other of two 3MFs that hold the same: an order that follows a third says
    nothing of them."""
    first = window.ready(["кришка"] * 4 + ["корпус"])
    same = window.another("А1.3mf", ["кришка"] * 4 + ["корпус"], at=0)
    third = window.another("вісь.3mf", ["кришка"] * 2 + ["вісь"], at=9)
    out = await window.of(first, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    window.lists(same, first, third, window.hook(), variant=SMALL)
    await window.applies(out)
    await drukarmy_unpack.runtime.pass_once()
    await window.of(same, first, third, window.hook(), request=7, variant=SMALL)
    window.lists(same, first, third, window.hook(qty=2), variant=SMALL)
    await window.applies(out)
    assert await window.product() == {"кришка": 6, "корпус": 1, "вісь": 1, "гак": 2}
    third = window.another("вісь.3mf", ["кришка"] * 2 + ["вісь"], at=9, qty=2)
    window.lists(same, first, third, window.hook(qty=2), variant=SMALL)
    block = await window.applies(out)
    assert await window.kit(out) == await window.product() == {"кришка": 8, "корпус": 1, "вісь": 2, "гак": 2}
    assert not block["notes"]


@pytest.mark.parametrize("came", ["the model", "the 3MF"])
async def test_in_the_product_too_a_model_counts_its_part_alone(window, came):
    """An order follows its list while the product is of a newer one: each has the lid by another file."""
    listed = {"the model": window.lid(qty=4), "the 3MF": window.ready(["кришка"] * 2 + ["корпус"])}
    out = await window.of(window.hook(), variant=SMALL)
    await window.of(window.hook(), *(one for name, one in listed.items() if name != came), request=7, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    window.lists(window.hook(), listed[came], variant=SMALL)
    await window.applies(out)
    await drukarmy_unpack.runtime.pass_once()
    assert (await window.kit(out))["кришка"] == (4 if came == "the model" else 2)
    assert await window.product() == {"гак": 1, "кришка": 4, "корпус": 1}
    window.lists(window.hook(qty=2), listed[came], variant=SMALL)
    block = await window.applies(out)
    assert await window.product() == {"гак": 2, "кришка": 4, "корпус": 1}
    assert not block["notes"]


async def test_a_press_says_nothing_of_a_file_the_product_let_go(window):
    """The model leaves an older order, and its lids are the 3MF's there. The product has neither any more."""
    ready = window.ready(["кришка"] * 2 + ["корпус"])
    out = await window.of(ready, window.lid(qty=4), window.hook(), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    await window.of(window.hook(), request=7, variant=SMALL)
    window.lists(ready, window.hook(), variant=SMALL)
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 2, "корпус": 1, "гак": 1}
    assert await window.product() == {"кришка": 4, "корпус": 1, "гак": 1}
    three = await window.of(window.lid(qty=5), window.hook(), request=8, variant=SMALL)
    assert await window.product() == {"кришка": 5, "корпус": 1, "гак": 1}
    assert "count_kept" not in [one["code"] for one in (await window.come(three))["notes"]]


@pytest.mark.parametrize("pressed", ["the 3MF", "its parameters"])
async def test_a_model_counts_its_part_beside_an_unread_3mf(window, pressed):
    """Both leave at once, and only then is the 3MF read: what the press said of it is no word on the lid."""
    model, sets = window.lid(qty=4, layer_height=0.3), ["кришка"] * 2 + ["корпус"]
    before = [model] if pressed == "the 3MF" else [model, window.ready(sets, layer_height=0.2)]
    out = await window.of(*before, variant=SMALL)
    window.lists(model, window.ready(sets, layer_height=0.1), variant=SMALL)
    await window.applies(out)
    await window.of(window.hook(), request=7, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.product() == {"кришка": 4, "корпус": 1, "гак": 1}
    assert (await window.heights())["кришка"] == 0.3


async def test_a_3mf_says_nothing_of_what_a_model_counts(window):
    """The other variant's 3MF is the last to say how the lid is printed: the ticked parameters are of the body."""
    model, sets = window.lid(qty=4, layer_height=0.3), ["кришка"] * 2 + ["корпус"]
    one = await window.of(model, window.ready(sets, layer_height=0.2), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    await window.of(window.another("вісь.3mf", ["кришка"], ["вісь"], at=9, layer_height=0.1), request=7, variant=BIG)
    window.lists(model, window.ready(sets, layer_height=0.25), variant=SMALL)
    await window.applies(one)
    await drukarmy_unpack.runtime.pass_once()
    assert await window.heights() == {"кришка": 0.1, "корпус": 0.25, "вісь": 0.1}


async def test_a_3mf_uploaded_anew_is_no_newer_one(window):
    """It holds the same, so the order is of the version the product has, and its changes are the product's."""
    out = await window.of(window.ready(["кришка"] * 4, ["корпус"]), variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    window.lists(window.ready(["кришка"] * 4, ["корпус"], stl_file_updated_at=NEW), variant=SMALL)
    await window.renewed(out)
    await drukarmy_unpack.runtime.pass_once()
    window.lists(window.ready(["кришка"] * 4, ["корпус"], qty=2, stl_file_updated_at=NEW), variant=SMALL)
    await window.applies(out)
    assert await window.kit(out) == await window.product() == {"кришка": 8, "корпус": 2}


@pytest.mark.parametrize("there", ["models", "another 3MF", "nothing"])
async def test_an_order_made_by_hand_gets_the_parts_of_a_3mf_that_left(window, there):
    """It was made while the 3MF was one part; a newer list came without it before it had loaded."""
    one = await window.of(window.ready(["кришка"] * 4, ["корпус"]), window.hook(), variant=SMALL)
    hand = await window.by_hand(one)
    mine = await window.by_hand(one)
    await window.edits(mine, гак=3)
    other = project(window.folder / "other.3mf", [["кришка"] * 6, ["вісь"]]).read_bytes()
    now = {
        "models": [window.lid(qty=5), window.body(qty=1)],
        "another 3MF": [window.keeps("інший.3mf", other, at=6)],
        "nothing": [],
    }[there]
    two = await window.of(*now, window.hook(), request=7, variant=SMALL)
    await drukarmy_unpack.runtime.pass_once()
    kit = {"кришка": 4, "корпус": 1, "гак": 1}
    assert await window.kit(one) == await window.kit(hand) == kit
    assert await window.kit(mine) == {**kit, "гак": 3}
    newer = {"models": {"кришка": 5, "корпус": 1}, "another 3MF": {"кришка": 6, "вісь": 1}, "nothing": {}}[there]
    assert await window.kit(two) == {**newer, "гак": 1}
    # What only the 3MF had stays in the product, as everything that has left the list does.
    lids = {"models": 5, "another 3MF": 6, "nothing": 4}[there]
    axle = {"вісь": 1} if there == "another 3MF" else {}
    assert await window.product() == {"гак": 1, "кришка": lids, "корпус": 1, **axle}


async def test_an_object_leaves_the_3mf_for_a_model(window):
    out = await window.of(window.ready(["кришка", "корпус"]))
    await drukarmy_unpack.runtime.pass_once()
    window.lists(window.ready(["кришка", "вісь"], stl_file_updated_at=NEW), window.body(qty=1))
    await window.renewed(out)
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 1, "корпус": 1, "вісь": 1}
    assert len(await window.all(ProductPart)) == 3


async def test_a_part_taken_out_by_hand_stays_out(window):
    """Its person has another lid in the line: PrintArmy's new version brings the first one back to nobody."""
    out = await window.of(window.ready(["кришка", "корпус"]))
    await drukarmy_unpack.runtime.pass_once()
    await window.edits(out, кришка=0)
    window.lists(window.ready(["кришка", "кришка", "корпус", "вісь"], stl_file_updated_at=NEW))
    await window.renewed(out)
    await window.applies(out)
    assert await window.kit(out) == {"корпус": 1, "вісь": 1}


@pytest.mark.parametrize("beside", [False, True])
async def test_a_model_of_a_part_taken_out_by_hand(window, beside):
    """It is said so and has no tick; its person ticks it, and has as many as PrintArmy asks for."""
    out = await window.of(window.ready(["кришка", "корпус"]))
    await drukarmy_unpack.runtime.pass_once()
    await window.edits(out, кришка=0)
    now = (window.lid(), window.ready(["кришка", "корпус"])) if beside else (window.lid(), window.body(qty=1))
    window.lists(*now)
    shown = await window.opens(out)
    offered = {one["name"]: (one["ticked"], one["ours"]) for one in shown["changes"]}
    assert offered == {LID: (False, 0)} | ({} if beside else {CASE: (True, None), SET: (True, None)})
    if not beside:
        await window.applies(out)
        assert await window.kit(out) == {"корпус": 1}
    await window.applies(out, LID)
    assert await window.kit(out) == {"кришка": 1, "корпус": 1}


async def test_a_part_deleted_here_is_not_made_again_by_its_parameters(window):
    out = await window.of(window.body(), window.lid(), variant=SMALL)
    await window.edits(out, кришка=0)
    (lid,) = await window.all(ProductPart, ProductPart.name == "кришка")
    answer = await window.client.delete(f"/api/v1/products/{lid.product_id}/parts/{lid.id}")
    assert answer.status_code in (200, 204), answer.text
    window.lists(window.body(), window.lid(layer_height=0.1), variant=SMALL)
    await window.applies(out)
    assert await window.product() == {"корпус": 2} == await window.kit(out)


# --- what the window says before it ----------------------------------------------------------


async def test_was_and_will_be_are_the_plans(window):
    """For every choice of ticks the preview's numbers are the order's after it."""
    both = (window.body(), window.lid(), window.bush())
    new = (window.body(), window.bush(6), window.keeps("кришка_v2.stl", at=6))
    names = ("кришка_v2.stl", LID, BUSH)
    for number, ticked in enumerate([pick for size in range(4) for pick in combinations(names, size)], start=100):
        out = await window.of(*both, request=number)
        await window.prints(out, корпус=24, кришка=12, втулка=48)
        window.lists(*new, request=number)
        shown = await window.opens(out)
        choice = window.choice(shown, *ticked) if ticked else window.none(shown)
        before, _ = await window.figures(out)
        said = window.said(await window.door(out, "/preview", **choice))
        window.said(await window.door(out, **choice))
        after, surplus = await window.figures(out)
        assert (said["before"], said["after"]) == (before, after), ticked
        assert {one["name"]: one["count"] for one in said["surplus"]} == surplus, ticked
        short = [*(["кришка_v2"] if names[0] in ticked else []), *(["втулка"] if BUSH in ticked else [])]
        assert (before, sorted(said["missing"])) == (12, sorted(short)), ticked
        assert set(ticked) == {name for change in await window.journal(out) for _, name, _, _ in change}


async def test_the_window_opens_with_what_its_ticks_do(window):
    out = await window.of(window.body(), window.lid())
    await window.prints(out, корпус=24, кришка=12)
    window.lists(window.body(), window.lid(**GONE), window.keeps("кришка_v2.stl", at=6))
    shown = await window.opens(out)
    assert shown["moved"] is None
    assert shown["result"] == {
        "before": 12,
        "after": 0,
        "printed": None,
        "missing": ["кришка_v2"],
        "surplus": [{"name": "кришка", "count": 12}],
    }
    assert shown["result"] == window.said(await window.door(out, "/preview", **window.choice(shown)))


async def test_a_preview_writes_nothing(window, monkeypatch):
    out = await window.of(window.body(), window.lid(), window.bush(), variant=SMALL)
    await window.prints(out, корпус=24, кришка=12, втулка=48)
    window.lists(window.body(), window.lid(**GONE), window.bush(6), window.hook(), variant=SMALL)
    shown = await window.opens(out)
    before, told = await window.rows(), []

    async def broadcast(product_ids, images_only):
        told.append(product_ids)

    monkeypatch.setattr(part_images, "_broadcast", broadcast)
    window.fake.asked.clear()
    said = window.said(await window.door(out, "/preview", **window.choice(shown)))
    assert (said["before"], said["after"]) == (12, 0)
    assert await window.rows() == before
    assert (told, window.fake.asked) == ([], [])


async def test_the_number_there_never_under_the_shipped(window):
    out = await window.of(window.body(), window.lid())
    await window.prints(out, корпус=24, кришка=12)
    window.lists(window.body(), window.lid(**GONE), window.hook())
    how = update(DrukArmyTake).where(DrukArmyTake.da_id == out["take_id"])
    for kept, says in (
        ({"printed": 12, "sent_printed": 12}, 0),
        ({"printed": 12, "sent_printed": 12, "shipped": 3}, 3),
        ({"printed": 12, "sent_printed": None, "shipped": 0}, None),  # somebody said it there
        ({"printed": 0, "sent_printed": None}, None),
    ):
        there = {name: count for name, count in kept.items() if name != "sent_printed"}
        window.there(out["take_id"], state="accepted", **there)
        await window.db.execute(how.values(da_state="accepted", **kept))
        await window.db.commit()
        assert (await window.opens(out))["result"]["printed"] == says, kept


async def test_the_last_part_cannot_go(window):
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(**GONE), window.lid(**GONE), window.keeps(PAPER, b"%PDF", at=7))
    shown = await window.opens(out)
    assert [(one["kind"], one["name"], one["ticked"], one["locked"]) for one in shown["changes"]] == [
        ("added", PAPER, True, None),
        ("removed", CASE, True, None),
        ("removed", LID, False, "last_part"),
    ]
    choice = window.choice(shown, CASE, LID)
    refused(await window.door(out, "/preview", **choice), 409, "drukarmy_last_part")
    refused(await window.door(out, **choice), 409, "drukarmy_last_part")
    assert await window.kit(out) == {"корпус": 2, "кришка": 1}
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 1}


async def test_the_only_file_replaced_by_another(window):
    out = await window.of(window.body())
    window.lists(window.body(**GONE), window.lid())
    shown = await window.opens(out)
    assert [(one["ticked"], one["locked"]) for one in shown["changes"]] == [(True, None), (True, None)]
    refused(await window.door(out, "/preview", **window.choice(shown, CASE)), 409, "drukarmy_last_part")
    await window.applies(out)
    assert await window.kit(out) == {"кришка": 1}


# --- when it is another by then ----------------------------------------------------------------


async def test_a_list_changed_meanwhile_is_refused(window):
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(qty=3), window.lid())
    shown = await window.opens(out)
    window.lists(window.body(qty=4), window.lid())
    refused(await window.door(out, **window.choice(shown)), 409, "drukarmy_files_changed")
    assert await window.kit(out) == {"корпус": 2, "кришка": 1} and await window.journal(out) == []
    refused(await window.door(out, **{**window.choice(shown), "ticked": ["чуже"]}), 409, "drukarmy_files_changed")
    assert [(one["was"], one["now"]) for one in (await window.opens(out))["changes"]] == [(2, 4)]


async def test_a_line_or_a_product_changed_meanwhile_is_refused(window):
    async def line(out):
        await window.edits(out, кришка=3)

    async def product(_out):
        (part,) = await window.all(ProductPart, ProductPart.name == "кришка")
        part.qty_per_unit = 7
        await window.db.commit()

    async def unpacked(_out):
        assert await drukarmy_unpack.runtime.pass_once() == 1

    for number, meanwhile in enumerate((line, product, unpacked), start=100):
        out = await window.of(window.body(), window.lid(), window.ready(["вісь", "ручка"]), request=number)
        window.lists(window.body(qty=3), window.lid(), window.ready(["вісь", "ручка"]), request=number)
        shown = await window.opens(out)
        await meanwhile(out)
        kit = await window.kit(out)
        for door in ("/preview", ""):
            refused(await window.door(out, door, **window.choice(shown)), 409, "drukarmy_files_changed")
        assert await window.kit(out) == kit and await window.journal(out) == [], meanwhile.__name__


async def test_a_window_open_for_long_is_read_again(window):
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(qty=3), window.lid())
    shown = await window.opens(out)
    window.fake.clock.forward(11 * 60)
    window.fake.access["ACCESS"] = window.fake.clock.now
    refused(await window.door(out, "/preview", **window.choice(shown)), 409, "drukarmy_files_changed")
    window.said(await window.door(out, **window.choice(shown)))  # the press reads the list itself
    assert await window.kit(out) == {"корпус": 3, "кришка": 1}


# --- when nothing is applied ----------------------------------------------------------------------


async def test_a_line_with_issued_units(window):
    out = await window.of(window.body(), window.lid())
    await window.db.execute(update(ProjectLine).values(quantity=10))
    await window.ships(out, 3)
    window.lists(window.body(), window.hook())
    shown = await window.opens(out)
    assert shown["moved"] == {"issued": 3, "ready": 0, "left": 7, "open": True} and shown["result"] is None
    assert {one["ticked"] for one in shown["changes"]} == {False}
    names = [one["name"] for one in shown["changes"]]
    for door in ("/preview", ""):
        refused(await window.door(out, door, **window.choice(shown, *names)), 409, "drukarmy_line_moved")
    window.said(await window.door(out, **window.none(shown)))
    assert (await window.block(out))["changes"]["settled"] is True
    assert await window.kit(out) == {"корпус": 2, "кришка": 1}
    # The rest is taken once more, and that order is of the new files.
    path = f"/api/v1/projects/{out['project_id']}/lines/{(await window.line(out)).id}"
    assert (await window.client.patch(path, json={"quantity": 3})).status_code == 200
    again = await window.take(7)
    assert await window.kit(again) == {"корпус": 2, "гак": 1}


async def test_what_is_ready_goes_out_first(window):
    out = await window.of(window.body(), window.lid())
    await window.db.execute(update(ProjectLine).values(quantity=10))
    await window.ships(out, 5, issued=3)
    window.fake.requests_by_id[REQUEST]["state"] = "in_progress"
    window.lists(window.body(), window.hook())
    window.fake.requests_by_id[REQUEST]["state"] = "in_progress"
    window.there(out["take_id"], request=window.fake.requests_by_id[REQUEST])
    assert (await window.opens(out))["moved"] == {"issued": 3, "ready": 2, "left": 5, "open": False}


async def test_a_line_that_refuses_opens_the_window_all_the_same(window):
    """Its person sees what changed there and why it cannot be made now, and may leave the order as it is."""
    out = await window.of(window.body(), window.lid())
    await window.prints(out, корпус=10, кришка=5)
    await recounts(window.client, await window.line(out), корпус=8)
    window.lists(window.body(), window.lid(), window.hook())
    shown = await window.opens(out)
    assert [(one["kind"], one["name"], one["ticked"]) for one in shown["changes"]] == [("added", HOOK, True)]
    assert (shown["result"], shown["moved"]) == (None, None)
    choice = window.choice(shown)
    for door in ("/preview", ""):
        answer = await window.door(out, door, **choice)
        assert (answer.status_code, "коригування перерахунку" in answer.text) == (409, True)
    none = window.none(shown)
    assert window.said(await window.door(out, "/preview", **none))["after"] == 4
    assert window.said(await window.door(out, **none))["changes"]["settled"] is True
    assert await window.kit(out) == {"корпус": 2, "кришка": 1}


async def test_an_empty_choice_settles(window):
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(), window.lid(), window.hook())
    await window.day()
    assert window.heard() == [{"added": 1}]
    window.said(await window.door(out, **window.none(await window.opens(out))))
    assert (await window.block(out))["changes"] == {
        "added": 1,
        "removed": 0,
        "count": 0,
        "params": 0,
        "contents": 0,
        "files": 1,
        "settled": True,
        "can_open": True,
    }
    assert await window.journal(out) == []
    await window.day()
    assert window.heard() == [] and (await window.block(out))["changes"]["settled"] is True


async def test_nothing_is_another(window):
    out = await window.of(window.body(), window.lid())
    shown = await window.opens(out)
    assert (shown["changes"], shown["result"], shown["moved"]) == ([], None, None)


async def test_the_list_is_closed(window):
    out = await window.of(window.body(), window.lid())
    window.fake.answers[SPECS] = window.fake.error(404, "not_found")
    window.fake.access["ACCESS"] = window.fake.clock.now
    refused(await window.door(out, "/read"), 409, "drukarmy_files_closed")
    del window.fake.answers[SPECS]
    window.lists()  # an empty one says nothing either
    refused(await window.door(out, "/read"), 409, "drukarmy_files_closed")
    assert await window.kit(out) == {"корпус": 2, "кришка": 1}


async def test_an_order_that_follows_no_list(window):
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(), window.lid(), window.hook())
    shown = await window.opens(out)
    await window.becomes(out, "completed")
    refused(await window.door(out, "/read"), 409, "drukarmy_nothing_left")
    for door in ("/preview", ""):
        refused(await window.door(out, door, **window.choice(shown)), 409, "drukarmy_nothing_left")
    await window.becomes(out, "active")
    window.there(out["take_id"], state="cancelled")
    refused(await window.door(out, "/read"), 409, "drukarmy_nothing_left")
    refused(await window.door(out, **window.choice(shown)), 409, "drukarmy_nothing_left")
    assert await window.kit(out) == {"корпус": 2, "кришка": 1}


async def test_who_may(window):
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(), window.lid(), window.hook())
    choice = window.choice(await window.opens(out))
    path = f"{API}/orders/{out['project_id']}/file-changes"
    owner = await window.db.scalar(select(User).where(User.username == "test_admin"))
    raw, hashed, prefix = generate_api_key()
    whose = {"user_id": owner.id, "owner_identity": owner.account_identity, "contract_version": 1}
    rights = {"can_access_cloud": True, "can_read_status": True, "can_control_printer": True}
    window.db.add(APIKey(name="k", key_hash=hashed, key_prefix=prefix, enabled=True, **whose, **rights))
    await window.db.commit()
    needed = ["drukarmy:auth", "orders:update", "products:create", "products:update", "library:upload"]
    callers = [({"X-API-Key": raw}, "a key")]
    for number, missing in enumerate(needed):
        some = [right for right in needed if right != missing]
        auth, _ = await _make_user(window.client, username=f"without{number}", permissions=[*some, "orders:read"])
        callers.append((auth, missing))
    for headers, who in callers:
        for door in ("/read", "/preview", ""):
            request = window.client.build_request("POST", f"{path}{door}", json=choice)
            request.headers.pop("Authorization", None)
            request.headers.update(headers)
            assert (await window.client.send(request)).status_code == 403, (who, door)
    await window.joins("colleague", *needed)
    for door in ("/read", "/preview", ""):
        refused(await window.door(out, door, **choice), 403, "drukarmy_not_yours")
    assert await window.db.scalar(select(func.count()).select_from(LibraryFile)) == 2


async def test_a_line_that_holds_stock_asks_the_stock_right(window, monkeypatch):
    """Its reserved units move with its counts, as they do when a person edits the line."""
    out = await window.of(window.body(), window.lid())
    line = await window.line(out)
    item = await finished_stock.position_for_line(window.db, line, create=True)
    await finished_stock.receive(window.db, item, 2)
    line = await window.db.get(ProjectLine, line.id, populate_existing=True)
    await finished_stock.reserve_for_line(window.db, line, 2)
    await window.db.commit()
    window.lists(window.body(), window.lid(layer_height=0.1), window.hook())
    shown = await window.opens(out)
    assert shown["moved"] is None and (shown["result"]["before"], shown["result"]["after"]) == (2, 0)

    async def denied(*_args, **_how):
        return False

    with monkeypatch.context() as patch:
        patch.setattr("backend.app.core.auth.RequestCredentials.allows", denied)
        answer = await window.door(out, **window.choice(shown))
        assert answer.status_code == 403 and "stock:move" in answer.text
        assert await window.kit(out) == {"корпус": 2, "кришка": 1}
        window.said(
            await window.door(out, **window.choice(shown, LID))
        )  # the line's counts stay, and so does the stock
    await window.applies(out)
    line = await window.line(out)
    assert await window.kit(out) == {"корпус": 2, "кришка": 1, "гак": 1} and line.from_finished == 0


async def test_no_link_is_kept_or_answered(window):
    out = await window.of(window.body(), window.lid())
    window.lists(window.body(), window.lid(layer_height=0.1), window.hook())
    shown = await window.opens(out)  # every answer is looked through for it (``Farm.said``)
    window.said(await window.door(out, "/preview", **window.choice(shown)))
    await window.applies(out)
    assert [name for name, rows in (await window.rows()).items() if "Signature" in str(rows)] == []


async def test_a_press_that_is_not_kept_changes_nothing(window, monkeypatch):
    """Whatever fails after the first write, the order, the product and the list are as they were."""
    out = await window.of(window.body(), window.lid(), variant=SMALL)
    window.lists(window.body(qty=3), window.lid(), window.hook(), variant=SMALL)
    choice = window.choice(await window.opens(out))
    kit, product = await window.kit(out), await window.product()

    async def cut_off(*_args, **_how):
        raise line_config.LineConfigError("Хтось саме міняє це замовлення", 409)

    monkeypatch.setattr(line_config, "set_configuration", cut_off)
    answer = await window.door(out, **choice)
    assert answer.status_code == 409 and "Хтось саме" in answer.text
    assert (await window.kit(out), await window.product()) == (kit, product)
    assert await window.listed(out) == {CASE: 2, LID: 1} and len(await window.files()) == 2


async def test_the_journal_has_one_entry(window):
    out = await window.of(window.body(layer_height=0.2), window.lid())
    statements: list[str] = []
    window.lists(window.body(layer_height=0.1), window.lid())
    choice = window.choice(await window.opens(out))
    engine = window.db.bind.sync_engine if hasattr(window.db.bind, "sync_engine") else window.db.bind
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    window.said(await window.door(out, **choice))  # the line itself does not change by it
    assert await window.journal(out) == [[("params", CASE, {"layer_height": 0.2}, {"layer_height": 0.1})]]
    assert sum("INSERT INTO project_events" in one for one in statements) == 1
