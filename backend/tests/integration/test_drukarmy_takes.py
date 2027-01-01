"""Taking a PrintArmy request, and the order made of it (spec drukarmy-orders, §3).

Nothing is sent twice: a press writes its intent before PrintArmy is asked, and a take whose answer
was lost is looked for among the person's takes. What is taken stays taken – when the order cannot be
made, the take waits in the strip above the requests. The same tests run on PostgreSQL
(``test_drukarmy_takes_postgres.py``).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select, update

from backend.app.i18n import set_language_cache
from backend.app.models.customer import Customer
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmySettings, DrukArmyTake
from backend.app.models.library import LibraryFolder
from backend.app.models.product import Product
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.services import drukarmy, drukarmy_catalog, drukarmy_takes, finished_stock
from backend.tests.integration.test_drukarmy_calls import TAKES, fulfillment, takes  # noqa: F401
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL, file, of
from backend.tests.integration.test_drukarmy_connection import _connect, clock  # noqa: F401
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.unit.test_drukarmy_reading import take as raw_take

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

API = "/api/v1/drukarmy"
REQUEST = 61719
RIGHTS = ["drukarmy:auth", "orders:create", "products:create", "products:update", "library:upload"]


@pytest.fixture(autouse=True)
def ukrainian():
    set_language_cache("uk")
    drukarmy_takes._RUNNING.clear()
    yield
    set_language_cache("en")


def card(number: int = REQUEST, variant: tuple[str, ...] | None = None, code: str = "W02453", **changes) -> dict:
    """A request as PrintArmy shows it, with whose it is."""
    return {
        **raw_take(options=of(variant) if variant else None, product={"code": code})["request"],
        "id": number,
        "request_key": f"key{number}",
        "quantity": 100,
        "reserved": 40,
        "minimal_fulfillment_quantity": 4,
        "address": "Львів, SECRET",
        "customer_address": {"phone": "SECRET"},
        **changes,
    }


class Farm:
    """A maker's BamDude in front of PrintArmy."""

    def __init__(self, client, db, fake):
        self.client, self.db, self.fake = client, db, fake

    def shows(self, request: dict, *files: dict) -> None:
        self.fake.requests_by_id[request["id"]] = request
        self.fake.specs[request["id"]] = list(files)

    def taken_there(self, quantity: int, request: int = REQUEST, **changes) -> int:
        """Taken on PrintArmy's own site."""
        self.fake.next_take += 1
        changes = {"updated_at": self.fake.clock.now.isoformat(), **changes}
        self.fake.takes.append(fulfillment(self.fake.next_take, self.fake.requests_by_id[request], quantity, **changes))
        return self.fake.next_take

    async def press(self, quantity: int = 20, request: int = REQUEST, **wish) -> httpx.Response:
        return await self.client.post(f"{API}/requests/{request}/take", json={"quantity": quantity, **wish})

    async def take(self, quantity: int = 20, request: int = REQUEST, **wish) -> dict:
        return self.said(await self.press(quantity, request, **wish))

    async def strip(self) -> list[dict]:
        return self.said(await self.client.get(f"{API}/takes"))

    async def order(self, take_id: int, **wish) -> dict:
        return self.said(await self.client.post(f"{API}/takes/{take_id}/order", json=wish))

    def there(self, take_id: int, **changes) -> None:
        """What becomes of a take on PrintArmy's own site."""
        next(take for take in self.fake.takes if take["id"] == take_id).update(changes)

    async def read(self, out: dict) -> tuple:
        """How the take of an order stands there now: state, taken, printed, shipped, and what it asks of the line."""
        return self.stands(self.said(await self.client.post(f"{API}/orders/{out['project_id']}/read")))

    async def kept(self, out: dict) -> tuple:
        """The same as it was last read: PrintArmy is not asked."""
        self.fake.asked.clear()
        block = self.said(await self.client.get(f"{API}/orders/{out['project_id']}"))
        assert self.fake.asked == []
        return self.stands(block)

    @staticmethod
    def stands(block: dict) -> tuple:
        take = block["take"]
        return take["state"], take["reserved"], take["printed"], take["shipped"], take["reserved"] + take["correction"]

    async def refuse(self, take_id: int) -> httpx.Response:
        return await self.client.post(f"{API}/takes/{take_id}/refuse")

    @staticmethod
    def said(resp: httpx.Response):
        assert resp.status_code == 200, resp.text
        assert "SECRET" not in resp.text
        return resp.json()

    async def all(self, model, *where):
        return list(
            await self.db.scalars(
                select(model).where(*where).order_by(model.id).execution_options(populate_existing=True)
            )
        )

    async def made(self, out: dict) -> tuple[Project, ProjectLine, DrukArmyTake]:
        """The order an answer names, its only line and its take."""
        assert (out["state"], out["reason"]) == ("ordered", None)
        (project,) = await self.all(Project, Project.id == out["project_id"])
        (line,) = await self.all(ProjectLine, ProjectLine.project_id == project.id)
        (row,) = await self.all(DrukArmyTake, DrukArmyTake.da_id == out["take_id"])
        assert (row.project_id, row.line_id) == (project.id, line.id)
        return project, line, row


@pytest.fixture
async def farm(committing_client, db_session, takes, clock):  # noqa: F811
    await _connect(committing_client, takes, clock)
    assert (await committing_client.get(f"{API}/account")).status_code == 200
    farm = Farm(committing_client, db_session, takes)
    farm.shows(card(), file("корпус.stl", 2, filament_type_ids=[2]), file("кришка.stl", at=1))
    takes.asked.clear()
    return farm


def refused(resp: httpx.Response, status: int, code: str) -> None:
    assert (resp.status_code, resp.json()["detail"]["error"]) == (status, code), resp.text


# --- the order ----------------------------------------------------------------------------


async def test_a_take_gives_a_ready_order(farm):
    out = await farm.take(20, material="petg", material_name="PETG", color="чорний")
    order, line, row = await farm.made(out)
    assert farm.fake.posts == [{"request_id": REQUEST, "reserved_quantity": 20}]
    me = await farm.db.scalar(select(User.id).where(User.username == "test_admin"))
    assert (order.name, order.external_id, order.priority) == ("W02453 Корпус", "61719", "high")
    assert order.url == "https://app.drukarmy.org.ua/print-tasks/61719"
    assert (order.due_date, order.responsible_id, order.stage) == (datetime(2026, 12, 28), me, "prep")
    (customer,) = await farm.all(Customer)
    assert (order.customer_id, customer.name, customer.kind) == (customer.id, "ДрукАрмія", "company")
    assert (line.quantity, line.material, line.color) == (20, "PETG", "чорний")
    (product,) = await farm.all(Product)
    assert (line.product_id, product.status, product.sku) == (product.id, "draft", "W02453")
    assert (row.request_id, row.request_key, row.user_id, row.account_code) == (REQUEST, "key61719", me, "ab12")
    assert (row.da_state, row.reserved, row.printed, row.shipped) == ("application", 20, 0, 0)
    assert (row.asked, row.agreed, row.correction, row.notes) == (20, 20, 0, [])
    assert row.read_at is not None


async def test_the_order_is_in_the_journal_and_its_folder_is_there(farm):
    order, _, _ = await farm.made(await farm.take())
    events = await farm.all(ProjectEvent, ProjectEvent.project_id == order.id)
    assert [(e.kind, e.user_name) for e in events] == [("order_created", "test_admin"), ("line_added", "test_admin")]
    assert events[0].payload == {"source": "drukarmy", "request_id": REQUEST}
    assert [f.name for f in await farm.all(LibraryFolder)] == ["ДрукАрмія", "W02453 Корпус"]


async def test_the_variant_has_a_folder_and_a_place_in_the_line(farm):
    farm.shows(card(variant=SMALL), file("корпус.stl", 2))
    order, line, row = await farm.made(await farm.take())
    names = [f.name for f in await farm.all(LibraryFolder)]
    assert names == ["ДрукАрмія", "W02453 Корпус", "600, чорний"]
    resp = await farm.client.get(f"/api/v1/projects/{order.id}")
    (group,) = resp.json()["lines"][0]["configuration"]["choices"]
    assert "600, чорний" in str(group) and row.da_variant_id is not None


async def by_hand(farm, sku: str = "W02453") -> int:
    """A product made in the Workshop with PrintArmy's code as its SKU."""
    made = farm.said(await farm.client.post("/api/v1/products/", json={"name": "Свій корпус", "sku": sku}))
    return made["id"]


async def known(farm, code: str = "W02453"):
    return farm.said(await farm.client.get(f"{API}/product", params={"code": code}))


async def test_a_take_goes_into_the_product_that_has_the_code(farm):
    assert await known(farm) is None
    product = await by_hand(farm)
    assert await known(farm) == {"id": product, "name": "Свій корпус", "linked": False}
    farm.shows(card(variant=BIG), file("корпус.stl", 2))
    out = await farm.take()
    order, line, row = await farm.made(out)
    assert (line.product_id, [p.id for p in await farm.all(Product)]) == (product, [product])
    assert row.notes == [{"code": "product_joined", "theirs": "W02453"}]
    assert (await known(farm))["linked"] is True
    # The next take asks nothing, and its variant is there already.
    _, line, row = await farm.made(await farm.take(known=[out["take_id"]]))
    assert (line.product_id, row.notes) == (product, [])


async def test_a_take_makes_a_product_of_its_own_when_its_person_says_so(farm):
    product = await by_hand(farm)
    _, line, row = await farm.made(await farm.take(separate_product=True))
    assert line.product_id != product and row.notes == [{"code": "sku_taken", "theirs": "W02453"}]
    assert await known(farm) == {"id": line.product_id, "name": "Корпус", "linked": True}


async def test_a_take_from_the_strip_says_it_too(farm):
    product = await by_hand(farm)
    _, line, _ = await farm.made(await farm.order(farm.taken_there(6)))
    assert line.product_id == product
    farm.shows(card(7, code="W2"), file("інший.stl"))
    other = await by_hand(farm, "W2")
    _, line, _ = await farm.made(await farm.order(farm.taken_there(7, request=7), separate_product=True))
    assert line.product_id not in (product, other)


async def test_an_order_says_what_request_it_is_of(farm):
    out = await farm.take()
    by_hand = (await farm.client.post("/api/v1/projects/", json={"name": "Власне"})).json()
    one = (await farm.client.get(f"/api/v1/projects/{out['project_id']}")).json()
    assert (one["drukarmy_request_id"], by_hand["drukarmy_request_id"]) == (REQUEST, None)
    listed = (await farm.client.get("/api/v1/projects/")).json()
    rows = listed["items"] if isinstance(listed, dict) else listed
    assert {r["id"]: r["drukarmy_request_id"] for r in rows} == {out["project_id"]: REQUEST, by_hand["id"]: None}


async def test_there_is_one_customer_however_it_is_called(farm):
    await farm.take()
    (customer,) = await farm.all(Customer)
    customer.name = "ДА"
    await farm.db.commit()
    farm.shows(card(7, code="W2"), file("інший.stl"))
    order, _, _ = await farm.made(await farm.take(request=7))
    assert order.customer_id == customer.id
    # Deleted, it is made anew – and never another customer that got its number.
    assert (await farm.client.delete(f"/api/v1/customers/{customer.id}")).status_code == 200
    assert (await farm.client.post("/api/v1/customers/", json={"name": "Інший"})).status_code in (200, 201)
    farm.shows(card(8, code="W3"), file("третій.stl"))
    order, _, _ = await farm.made(await farm.take(request=8))
    assert {c.id: c.name for c in await farm.all(Customer)}[order.customer_id] == "ДрукАрмія"


async def test_a_customer_of_that_name_is_the_one(farm):
    made = await farm.client.post("/api/v1/customers/", json={"name": "друкармія", "kind": "regular"})
    order, _, _ = await farm.made(await farm.take())
    assert order.customer_id == made.json()["id"]
    assert await farm.db.scalar(select(Settings.value).where(Settings.key == "drukarmy_customer_id")) == str(
        order.customer_id
    )


async def test_files_that_need_different_materials_leave_the_line_without_one(farm):
    farm.shows(card(), file("корпус.stl", filament_type_ids=[2]), file("втулка.stl", at=1, filament_type_ids=[1]))
    _, line, row = await farm.made(await farm.take(material="PETG", material_name="PETG"))
    assert line.material is None
    assert row.notes == [{"code": "materials_differ", "ours": "PETG"}]


async def test_a_ready_3mf_is_remembered_as_the_order_has_it(farm):
    """The order is made before its files are here, so what the 3MF holds may be read later: at that version."""
    farm.shows(card(), file("набір.3mf"), file("кришка.stl", at=1))
    out = await farm.take()
    _, line, row = await farm.made(out)
    (ready,) = await farm.all(DrukArmyProductFile, DrukArmyProductFile.da_name == "набір.3mf")
    assert row.contents == {str(ready.id): {"at": "2026-05-02T10:00:00", "is": "waits"}}
    row.file_changes = {"seen": "of the order that was"}
    await farm.db.commit()
    assert (await farm.client.delete(f"/api/v1/projects/{line.project_id}")).status_code == 200
    farm.shows(card(), file("кришка.stl", at=1))
    _, _, row = await farm.made(await farm.order(out["take_id"]))
    assert (row.contents, row.file_changes) == ({}, None)


async def test_the_same_product_again_is_the_same_product(farm):
    await farm.take()
    farm.shows(card(7), file("корпус.stl", 2, filament_type_ids=[2]), file("кришка.stl", at=1))
    out = await farm.take(4, request=7)
    assert (await farm.made(out))[1].quantity == 4
    assert len(await farm.all(Product)) == 1 and len(await farm.all(LibraryFolder)) == 2


async def test_a_variant_without_sliced_files_is_ordered_here_and_refused_elsewhere(farm):
    farm.shows(card(variant=SMALL), file("корпус.stl"))
    order, line, _ = await farm.made(await farm.take())
    choices = await farm.db.scalar(select(func.count()).select_from(DrukArmyTake))
    assert choices == 1
    by_hand = await farm.client.post(
        "/api/v1/projects/", json={"name": "Власне", "lines": [{"product_id": line.product_id, "quantity": 1}]}
    )
    refused(by_hand, 409, "combination_unavailable")


async def test_ready_units_of_this_variant_are_taken_from_stock(farm):
    farm.shows(card(variant=SMALL), file("корпус.stl"))
    _, line, _ = await farm.made(await farm.take())
    farm.shows(card(7, variant=BIG), file("довгий.stl", at=3))
    _, other, _ = await farm.made(await farm.take(request=7))
    item = await finished_stock.position_for_line(farm.db, line, create=True)
    await finished_stock.receive(farm.db, item, 5)
    await farm.db.commit()
    farm.shows(card(8, variant=BIG), file("довгий.stl", at=3))
    _, big, _ = await farm.made(await farm.take(request=8))
    farm.shows(card(9, variant=SMALL), file("корпус.stl"))
    _, small, _ = await farm.made(await farm.take(request=9))
    held = [await finished_stock.held_for_line(farm.db, one.id) for one in (other, big, small)]
    assert held == [0, 0, 5]


async def test_a_begun_take_is_ordered_for_the_rest(farm):
    number = farm.taken_there(20, printed=9, shipped=8)
    _, line, row = await farm.made(await farm.order(number))
    assert line.quantity == 12
    assert (row.agreed, row.correction, row.reserved, row.shipped) == (20, -8, 20, 8)


async def test_the_card_is_gone_and_the_order_is_still_made(farm):
    """PrintArmy stops showing a request by its number once it needs nobody else."""
    number = farm.taken_there(60)
    farm.fake.answers[f"/api/requests/{REQUEST}"] = farm.fake.error(404, "not_found")
    farm.fake.answers["/api/requests/key61719"] = farm.fake.error(404, "not_found")
    order, _, _ = await farm.made(await farm.order(number))
    assert order.external_id == "61719"


async def test_a_closed_file_list_gives_an_order_without_files(farm):
    farm.fake.answers[f"/api/requests/{REQUEST}/print_specs"] = farm.fake.error(404, "not_found")
    order, line, row = await farm.made(await farm.order(farm.taken_there(20)))
    assert row.notes == [{"code": "files_closed"}] and line.quantity == 20
    assert await farm.all(LibraryFolder) == []


async def test_a_closed_file_list_leaves_a_known_product_as_it_is(farm):
    await farm.take()
    farm.fake.answers[f"/api/requests/{REQUEST}/print_specs"] = farm.fake.error(404, "not_found")
    order, _, row = await farm.made(await farm.order(farm.taken_there(10)))
    assert row.notes == [{"code": "files_closed"}]
    parts = (await farm.client.get(f"/api/v1/projects/{order.id}")).json()["lines"][0]["parts"]
    assert {part["name"]: part["qty_per_unit"] for part in parts} == {"корпус": 2, "кришка": 1}


async def nothing(*_args) -> list:
    return []


# --- one press, one take ---------------------------------------------------------------------------


async def test_the_answer_is_lost_after_drukarmy_wrote_it(farm):
    farm.fake.lost = httpx.ReadTimeout("SECRET")
    _, line, row = await farm.made(await farm.take())
    assert (len(farm.fake.posts), line.quantity, row.da_id) == (1, 20, 901)


async def test_an_older_take_is_never_accepted_for_a_lost_one(farm):
    older = farm.taken_there(20)
    farm.fake.lost, farm.fake.recorded = httpx.ReadTimeout("SECRET"), False
    out = await farm.take(known=[older])
    assert out == {"state": "lost", "take_id": None, "project_id": None, "reason": None, "own": []}
    assert [t["take_id"] for t in await farm.strip()] == [older]


async def test_lost_and_not_there_is_sent_again_only_after_reading(farm):
    farm.fake.lost, farm.fake.recorded = httpx.ReadTimeout("SECRET"), False
    assert (await farm.take())["state"] == "lost"
    assert [row.da_id for row in await farm.all(DrukArmyTake)] == [None]
    farm.fake.recorded = True
    farm.fake.asked.clear()
    _, _, row = await farm.made(await farm.take(12))
    assert [path for path, _ in farm.fake.asked][0] == TAKES and len(farm.fake.posts) == 2
    assert row.asked == 12 and len(await farm.all(DrukArmyTake)) == 1


async def test_a_lost_take_that_was_made_is_used_and_nothing_is_sent(farm):
    """PrintArmy finished it after BamDude had looked."""
    farm.fake.lost, farm.fake.recorded = httpx.ReadTimeout("SECRET"), False
    await farm.take(20)
    late = farm.taken_there(20)
    farm.taken_there(5)
    out = await farm.take(12)
    assert out["take_id"] == late and len(farm.fake.posts) == 1
    assert (await farm.made(out))[1].quantity == 20


@pytest.mark.parametrize("seen", [True, False], ids=["there", "not-there-yet"])
async def test_the_strip_leaves_a_lost_take_to_the_next_press(farm, seen):
    """The page reads the strip as soon as a press is answered, a lost one too."""
    farm.fake.lost, farm.fake.recorded = httpx.ReadTimeout("SECRET"), seen
    farm.fake.unread = int(seen)
    assert (await farm.take(20))["state"] == "lost"
    assert [t["take_id"] for t in await farm.strip()] == ([901] if seen else [])
    if not seen:
        assert farm.taken_there(20) == 901
    out = await farm.take(20)
    assert out["take_id"] == 901 and len(farm.fake.posts) == 1
    await farm.made(out)


def own(out: dict) -> list[tuple]:
    """The takes an answer names instead of taking."""
    assert (out["state"], out["take_id"], out["project_id"], out["reason"]) == ("already", None, None, None)
    assert all(take["shipped"] == 0 for take in out["own"])
    return [(take["take_id"], take["reserved"], take["project_id"]) for take in out["own"]]


async def test_what_the_person_has_is_said_before_more_is_taken(farm):
    """The page got no answer and was loaded anew, or another device asks: it does not know of the take."""
    first = await farm.take(20)
    assert own(await farm.take(12)) == [(901, 20, first["project_id"])]
    assert len(farm.fake.posts) == 1 and len(await farm.all(DrukArmyTake)) == 1
    more = await farm.take(12, known=[901])
    assert (await farm.made(more))[1].quantity == 12 and more["take_id"] == 902
    # Told of one of them only, the answer to the second was lost as well.
    both = [(902, 12, more["project_id"]), (901, 20, first["project_id"])]
    assert own(await farm.take(5, known=[901])) == both and len(farm.fake.posts) == 2


@pytest.mark.parametrize("by", ["another-window", "the-strip"])
async def test_a_lost_take_ordered_elsewhere_is_not_taken_again(farm, by):
    """The first window still offers «Retry»."""
    farm.fake.lost, farm.fake.recorded = httpx.ReadTimeout("SECRET"), False
    assert (await farm.take(20))["state"] == "lost"
    late = farm.taken_there(20)
    out = await (farm.take(20) if by == "another-window" else farm.order(late))
    await farm.made(out)
    assert own(await farm.take(20)) == [(late, 20, out["project_id"])] and len(farm.fake.posts) == 1
    assert [row.da_id for row in await farm.all(DrukArmyTake)] == [late]


async def test_a_take_without_an_order_here_is_named_without_one(farm):
    there = farm.taken_there(20)
    assert own(await farm.take(4)) == [(there, 20, None)] and farm.fake.posts == []
    out = await farm.order(there)
    url = f"/api/v1/projects/{out['project_id']}"
    assert (await farm.client.patch(url, json={"status": "cancelled"})).status_code == 200
    assert own(await farm.take(4)) == [(there, 20, None)] and farm.fake.posts == []


async def test_what_is_over_or_shipped_asks_nothing(farm):
    farm.taken_there(20, archived=True)
    farm.taken_there(20, state="cancelled")
    farm.taken_there(20, state="fulfilled")
    farm.taken_there(20, shipped=20)
    await farm.made(await farm.take(4))


async def test_what_was_shipped_is_taken_anew_without_a_question(farm):
    """Taken, printed, shipped – and the same request once more: a take of its own and an order of its own."""
    first = await farm.take(20)
    farm.there(901, state="fulfilled", printed=20, shipped=20)
    second = await farm.take(12)
    order, line, row = await farm.made(second)
    assert (row.da_id, line.quantity, order.external_id) == (902, 12, "61719")
    assert order.id != first["project_id"] and len(farm.fake.posts) == 2
    assert len(await farm.all(Product)) == 1
    assert [f.name for f in await farm.all(LibraryFolder)] == ["ДрукАрмія", "W02453 Корпус"]
    assert await farm.strip() == []


async def test_a_begun_take_is_named_with_what_went_out(farm):
    out = await farm.take(20)
    farm.there(901, state="accepted", printed=15, shipped=10)
    (take,) = (await farm.take(4))["own"]
    assert take == {"take_id": 901, "reserved": 20, "shipped": 10, "project_id": out["project_id"]}


async def test_an_intent_left_by_a_crash_is_ordered_from_the_strip(farm):
    me = await farm.db.scalar(select(User.id).where(User.username == "test_admin"))
    old = farm.taken_there(20)
    number = farm.taken_there(30)
    farm.db.add(DrukArmyTake(request_id=REQUEST, user_id=me, asked=20, known_ids=[old], account_code="ab12"))
    await farm.db.commit()
    assert [t["take_id"] for t in await farm.strip()] == [number, old]
    await farm.made(await farm.order(number))
    # What it made has its order now: the next press is a take of its own, and nothing is left open.
    out = await farm.take(12, known=[number, old])
    assert out["take_id"] == number + 1 and len(farm.fake.posts) == 1
    assert sorted(row.da_id for row in await farm.all(DrukArmyTake)) == [number, number + 1]


async def test_an_intent_of_another_account_takes_nothing_of_this_one(farm):
    me = await farm.db.scalar(select(User.id).where(User.username == "test_admin"))
    farm.db.add(DrukArmyTake(request_id=REQUEST, user_id=me, asked=20, known_ids=[], account_code="zz99"))
    await farm.db.commit()
    here = farm.taken_there(20)
    assert own(await farm.take(12)) == [(here, 20, None)]
    assert (await farm.take(12, known=[here]))["take_id"] == here + 1 and len(farm.fake.posts) == 1
    assert [row.da_id for row in await farm.all(DrukArmyTake)] == [here + 1]


async def test_a_second_press_waits_for_the_first(farm):
    asked, answer = asyncio.Event(), asyncio.Event()  # the first one's request is at PrintArmy

    async def hold():
        asked.set()
        await answer.wait()

    farm.fake.before[TAKES] = hold
    first = asyncio.create_task(farm.press())
    await asyncio.wait_for(asked.wait(), 10)
    refused(await farm.press(), 409, "drukarmy_take_running")
    assert len(await farm.strip()) == 0  # and opening the tab leaves the first one alone
    assert [row.da_id for row in await farm.all(DrukArmyTake)] == [None]
    answer.set()
    await farm.made(farm.said(await first))
    assert len(farm.fake.posts) == 1


async def test_another_process_pressing_is_told_by_the_database(farm, monkeypatch):
    me = await farm.db.scalar(select(User.id).where(User.username == "test_admin"))
    shown = drukarmy_takes._shown

    async def read(*args, **kwargs):
        found = await shown(*args, **kwargs)
        farm.db.add(DrukArmyTake(request_id=REQUEST, user_id=me, asked=4, known_ids=[]))
        await farm.db.commit()
        return found

    monkeypatch.setattr(drukarmy_takes, "_shown", read)
    monkeypatch.setattr(drukarmy_takes, "_intents", nothing)
    refused(await farm.press(), 409, "drukarmy_take_running")
    assert farm.fake.posts == []


# --- refusals ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        ((422, "total_fulfilled"), 409, "drukarmy_request_full"),
        ((422, "printer_size_error"), 409, "drukarmy_printer_too_small"),
        ((422, "validation_error"), 409, "drukarmy_take_limit"),
        ((404, "not_found"), 409, "drukarmy_request_not_allowed"),
        ((429, "too_many"), 502, "drukarmy_unreachable"),
    ],
)
async def test_a_refused_take_leaves_nothing(farm, answer, status, code):
    farm.fake.lost, farm.fake.recorded = farm.fake.error(*answer), False
    refused(await farm.press(), status, code)
    assert await farm.all(DrukArmyTake) == []
    assert (await farm.take())["state"] == "ordered"  # and the next press is a new one


async def test_less_than_the_smallest_batch_is_taken(farm):
    """The smallest batch is what the requester would like, and PrintArmy takes less: 10 of a batch of 100."""
    farm.shows(card(minimal_fulfillment_quantity=100, quantity=500), file("корпус.stl", 2))
    _, line, _ = await farm.made(await farm.take(10))
    assert (line.quantity, farm.fake.posts) == (10, [{"request_id": REQUEST, "reserved_quantity": 10}])


async def test_a_folder_that_cannot_be_written_to_stops_it_before_drukarmy(farm):
    me = await farm.db.scalar(select(User.id).where(User.username == "test_admin"))
    farm.db.add(DrukArmySettings(user_id=me, folder_kind="picked", folder_id=None))
    await farm.db.commit()
    refused(await farm.press(), 409, "drukarmy_folder_unwritable")
    assert farm.fake.asked == []


async def test_without_a_connection_nothing_is_written(farm):
    farm.said(await farm.client.post(f"{API}/disconnect"))
    refused(await farm.press(), 409, "drukarmy_not_connected")
    assert await farm.all(DrukArmyTake) == []


@pytest.mark.parametrize("wish", [{"quantity": 0}, {"quantity": 100001}, {"quantity": 5, "color": "x" * 65}])
async def test_what_an_order_could_not_hold_is_refused_before_it_is_taken(farm, wish):
    assert (await farm.client.post(f"{API}/requests/{REQUEST}/take", json=wish)).status_code == 422
    assert farm.fake.asked == []


@pytest.mark.parametrize("missing", RIGHTS)
async def test_each_right_is_needed(farm, missing):
    auth, _ = await _make_user(
        farm.client, username="da_maker", permissions=[right for right in RIGHTS if right != missing]
    )
    for path in (f"requests/{REQUEST}/take", "takes/901/order"):
        resp = await farm.client.post(f"{API}/{path}", json={"quantity": 20}, headers=auth)
        assert resp.status_code == 403, resp.text
    # What the Workshop has is said to who may take only: the name is a product's.
    resp = await farm.client.get(f"{API}/product", params={"code": "W02453"}, headers=auth)
    assert resp.status_code == 403, resp.text
    assert farm.fake.asked == []


async def test_a_maker_without_the_stock_right_takes_nothing_from_the_shelf(farm):
    _, line, _ = await farm.made(await farm.take())
    await finished_stock.receive(farm.db, await finished_stock.position_for_line(farm.db, line, create=True), 5)
    await farm.db.commit()
    auth, user_id = await _make_user(farm.client, username="da_maker", permissions=RIGHTS)
    farm.client.headers.update(auth)
    await _connect(farm.client, farm.fake, farm.fake.clock)
    order, line, row = await farm.made(await farm.order(farm.taken_there(10)))
    assert (order.responsible_id, row.user_id) == (user_id, user_id)
    assert await finished_stock.held_for_line(farm.db, line.id) == 0


# --- what is taken stays taken ----------------------------------------------------------------------


async def test_a_failure_after_the_take_keeps_it(farm, monkeypatch):
    build = drukarmy_catalog.build

    async def broken(db, *args):
        await build(db, *args)
        raise RuntimeError("SECRET")

    monkeypatch.setattr(drukarmy_catalog, "build", broken)
    out = await farm.take()
    assert (out["state"], out["take_id"], out["project_id"]) == ("taken", 901, None) and out["reason"]
    assert await farm.all(Product) == [] and await farm.all(Project) == []
    monkeypatch.setattr(drukarmy_catalog, "build", build)
    assert [t["take_id"] for t in await farm.strip()] == [901]
    await farm.made(await farm.order(901))
    assert await farm.strip() == [] and len(farm.fake.posts) == 1


async def test_a_take_that_could_not_be_read_waits(farm):
    farm.fake.answers[f"/api/requests/{REQUEST}/print_specs"] = httpx.ReadTimeout("SECRET")
    out = await farm.take()
    assert out["state"] == "taken" and "ДрукАрмія не відповіла" in out["reason"]
    del farm.fake.answers[f"/api/requests/{REQUEST}/print_specs"]
    await farm.made(await farm.order(out["take_id"]))


async def test_the_strip_shows_what_has_no_order(farm):
    farm.shows(card(8, variant=BIG), file("довгий.stl"))
    shown = farm.taken_there(20, request=8, shipped=5)
    farm.taken_there(20, archived=True)
    farm.taken_there(20, state="cancelled")
    farm.taken_there(20, state="fulfilled")
    farm.taken_there(20, shipped=20)
    farm.shows(card(9, type="soldering"))
    farm.taken_there(20, request=9)
    (take,) = await farm.strip()
    assert (take["take_id"], take["request_id"], take["code"]) == (shown, 8, "W02453")
    assert take["name"] == {"uk": "Корпус", "en": "Case"}
    assert [option["value"]["uk"] for option in take["options"]] == list(BIG)
    assert (take["reserved"], take["shipped"], take["minimum"], take["deadline"]) == (20, 5, 4, "2026-12-28")
    assert take["materials"] == ["PLA", "PETG"]


async def test_a_cancelled_or_deleted_order_returns_the_take_to_the_strip(farm):
    out = await farm.take()
    assert await farm.strip() == []
    url = f"/api/v1/projects/{out['project_id']}"
    assert (await farm.client.patch(url, json={"status": "cancelled"})).status_code == 200
    assert [t["take_id"] for t in await farm.strip()] == [out["take_id"]]
    again = await farm.order(out["take_id"])
    assert again["project_id"] != out["project_id"]
    assert (await farm.client.delete(f"/api/v1/projects/{again['project_id']}")).status_code == 200
    assert [t["take_id"] for t in await farm.strip()] == [out["take_id"]]
    assert len(farm.fake.posts) == 1


async def test_a_take_is_ordered_once(farm):
    number = farm.taken_there(20)
    first, second = await farm.order(number), await farm.order(number)
    assert first == second and len(await farm.all(Project)) == 1


async def test_what_is_not_there_to_order(farm):
    refused(await farm.client.post(f"{API}/takes/5/order", json={}), 404, "drukarmy_request_gone")
    sent = farm.taken_there(20, shipped=20)
    refused(await farm.client.post(f"{API}/takes/{sent}/order", json={}), 409, "drukarmy_nothing_left")
    assert await farm.all(DrukArmyTake) == []


# --- what becomes of it there -----------------------------------------------------------------------


async def test_an_order_says_how_its_take_stands(farm):
    out = await farm.take(20)
    assert await farm.kept(out) == ("application", 20, 0, 0, 20)
    # The batch is 100, and 10 were agreed: corrected by hand on the site.
    farm.there(901, state="accepted", reserved=10, printed=4)
    assert await farm.kept(out) == ("application", 20, 0, 0, 20)
    assert await farm.read(out) == ("accepted", 10, 4, 0, 10)
    assert await farm.kept(out) == ("accepted", 10, 4, 0, 10)
    farm.there(901, state="fulfilled", printed=10, shipped=10, archived=True)
    assert await farm.read(out) == ("fulfilled", 10, 10, 10, 10)
    block = farm.said(await farm.client.get(f"{API}/orders/{out['project_id']}"))
    (line,) = await farm.all(ProjectLine)
    assert (block["take"]["take_id"], block["take"]["ours"], line.quantity) == (901, 20, 20)
    assert block["take"]["can_refuse"] is False


async def test_what_went_out_before_the_order_is_not_asked_of_it(farm):
    out = await farm.order(farm.taken_there(20, shipped=8, printed=8))
    assert await farm.kept(out) == ("application", 20, 8, 8, 12)
    farm.there(901, reserved=30)
    assert (await farm.read(out))[-1] == 22
    farm.there(901, state="cancelled", reserved=8)
    assert (await farm.read(out))[-1] == 0


async def test_defects_leave_the_order_as_it_is(farm):
    out = await farm.take(20)
    report = farm.fake.ship(901, 20)
    assert await farm.read(out) == ("fulfilled", 20, 20, 20, 20)
    # PrintArmy takes what was found defective off all of its numbers; nobody prints it again.
    farm.fake.rate(report, "mediocre", 14)
    assert await farm.read(out) == ("fulfilled", 14, 14, 14, 20)


async def test_a_refused_take_leaves_its_order_with_nothing_to_print(farm):
    out = await farm.take(20)
    assert (await farm.refuse(901)).status_code == 204
    assert farm.fake.refusals == [901] and await farm.kept(out) == ("cancelled", 0, 0, 0, 0)
    (order,) = await farm.all(Project)
    assert order.status == "active"  # a person's to cancel
    assert await farm.strip() == []
    # What did not work out once may be taken again: nothing of the old take stands in the way.
    again = await farm.take(12)
    assert (await farm.made(again))[2].da_id == 902


async def test_what_was_shipped_stays_with_a_refused_take(farm):
    out = await farm.take(20)
    farm.there(901, state="accepted", printed=9, shipped=5)
    assert (await farm.refuse(901)).status_code == 204
    assert await farm.kept(out) == ("cancelled", 5, 5, 5, 5)


async def test_a_take_without_an_order_is_refused_too(farm):
    number = farm.taken_there(20)
    assert (await farm.refuse(number)).status_code == 204
    assert (await farm.strip(), await farm.all(DrukArmyTake)) == ([], [])


@pytest.mark.parametrize("recorded", [True, False])
async def test_a_lost_answer_to_a_refusal_is_looked_up(farm, recorded):
    out = await farm.take(20)
    farm.fake.lost, farm.fake.recorded = httpx.ReadTimeout("SECRET"), recorded
    resp = await farm.refuse(901)
    if not recorded:
        refused(resp, 502, "drukarmy_unreachable")
        assert (await farm.kept(out))[0] == "application"
        resp = await farm.refuse(901)
    assert resp.status_code == 204 and (await farm.kept(out))[0] == "cancelled"


async def test_what_is_over_there_is_said_so(farm):
    out = await farm.take(20)
    farm.there(901, state="cancelled", reserved=0)  # refused on the site, or by PrintArmy itself
    assert (await farm.refuse(901)).status_code == 204
    farm.there(901, state="fulfilled", reserved=20, printed=20, shipped=20)
    refused(await farm.refuse(901), 409, "drukarmy_nothing_left")
    assert await farm.kept(out) == ("fulfilled", 20, 20, 20, 20)
    refused(await farm.refuse(5), 404, "drukarmy_request_gone")


async def test_a_refusal_waits_for_the_reading_that_began_before_it(farm, monkeypatch):
    out = await farm.take(20)
    real, begun, held = drukarmy.take_by_id, asyncio.Event(), asyncio.Event()

    async def first_is_slow(token, take_id):
        answer = dict(await real(token, take_id))
        if not begun.is_set():
            begun.set()
            await held.wait()
        return answer

    monkeypatch.setattr(drukarmy, "take_by_id", first_is_slow)
    first = asyncio.create_task(farm.read(out))
    await asyncio.wait_for(begun.wait(), 10)
    refusal = asyncio.create_task(farm.refuse(901))
    await asyncio.sleep(0.2)
    assert farm.fake.refusals == []
    held.set()
    assert (await refusal).status_code == 204
    await first
    assert await farm.kept(out) == ("cancelled", 0, 0, 0, 0)


async def test_a_clock_set_back_does_not_stop_the_readings(farm):
    out = await farm.take(20)
    ahead = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=2)
    await farm.db.execute(update(DrukArmyTake).values(read_at=ahead))
    await farm.db.commit()
    assert (await farm.refuse(901)).status_code == 204
    assert await farm.kept(out) == ("cancelled", 0, 0, 0, 0)


async def test_a_refusal_needs_the_right_to_take(farm):
    out = await farm.take(20)
    farm.fake.scope = "user read:requests"
    refused(await farm.refuse(901), 409, "drukarmy_take_scope_missing")
    assert (await farm.kept(out))[0] == "application"


async def test_a_take_restored_there_is_offered_again(farm):
    out = await farm.take(20)
    await farm.refuse(901)
    url = f"/api/v1/projects/{out['project_id']}"
    assert (await farm.client.patch(url, json={"status": "cancelled"})).status_code == 200
    assert await farm.strip() == []
    farm.there(901, state="accepted", reserved=4)
    assert [(t["take_id"], t["reserved"]) for t in await farm.strip()] == [(901, 4)]
    _, line, _ = await farm.made(await farm.order(901))
    assert line.quantity == 4


async def test_only_who_took_it_reads_and_refuses(farm):
    out = await farm.take(20)
    read = f"{API}/orders/{out['project_id']}/read"
    by_hand = (await farm.client.post("/api/v1/projects/", json={"name": "Власне"})).json()
    assert (await farm.client.post(f"{API}/orders/{by_hand['id']}/read")).status_code == 404
    auth, _ = await _make_user(farm.client, username="reader", permissions=["orders:read"])
    for path in (read, f"{API}/takes/901/refuse"):
        assert (await farm.client.post(path, headers=auth)).status_code == 403
    assert (
        farm.said(await farm.client.get(f"{API}/orders/{out['project_id']}", headers=auth))["take"]["can_refuse"]
        is False
    )
    auth, _ = await _make_user(farm.client, username="colleague", permissions=["orders:read", "drukarmy:auth"])
    refused(await farm.client.post(read, headers=auth), 403, "drukarmy_not_yours")
    (row,) = await farm.all(DrukArmyTake)
    row.account_code = "zz99"
    await farm.db.commit()
    refused(await farm.client.post(read), 409, "drukarmy_other_account")
    refused(await farm.refuse(901), 409, "drukarmy_other_account")
    assert farm.fake.refusals == []


async def test_no_address_reaches_the_log_or_an_answer(farm, caplog):
    """Every answer of the other tests is checked where it is read (``Farm.said``)."""
    caplog.set_level(logging.DEBUG)
    farm.fake.lost = httpx.ReadTimeout("SECRET")
    await farm.take()
    await farm.order(farm.taken_there(6))
    await farm.strip()
    farm.fake.answers["/api/requests/key61719"] = httpx.Response(200, text="SECRET")
    await farm.read(await farm.order(farm.taken_there(7)))
    farm.fake.lost = httpx.ReadTimeout("SECRET")
    assert (await farm.refuse(901)).status_code == 204
    assert farm.fake.posts and "SECRET" not in caplog.text
    for row in await farm.all(DrukArmyTake):
        assert "SECRET" not in str(vars(row))


@pytest.mark.parametrize(
    "codes,previous",
    [
        ((), None),
        ((), "Earlier feedback"),
        (("W02453", "W00001"), None),
        (("W00001", "W02453"), None),
        (("W00001",), None),
    ],
)
async def test_link_existing_order_with_prior_shipments(farm, codes, previous):
    from backend.app.services import drukarmy_sync

    farm.shows(card())
    take = farm.taken_there(20, shipped=5, state="accepted", curator_comment="New feedback")
    if previous:
        # An unlinked take already read here can have an earlier answer to a different test print.
        farm.db.add(
            DrukArmyTake(
                da_id=take,
                request_id=REQUEST,
                asked=20,
                user_id=await farm.db.scalar(select(User.id).where(User.username == "test_admin")),
                account_code="ab12",
                quality={"words_before": previous},
            )
        )
    project = Project(name="Existing")
    product = Product(name="Example")
    farm.db.add_all([project, product])
    await farm.db.flush()
    line = ProjectLine(project_id=project.id, product_id=product.id, quantity=22, issued=5)
    products = {code: DrukArmyProduct(product_id=product.id, code=code) for code in codes}
    farm.db.add_all([line, *products.values()])
    await farm.db.commit()
    path = f"{API}/takes/{take}/link"
    body = {
        "project_id": project.id,
        "line_id": line.id,
        "product_id": product.id,
        "quantity": 22,
        "issued": 5,
        "request_id": REQUEST,
        "reserved": 20,
        "shipped": 5,
    }
    options = await farm.client.get(f"{API}/takes/link-options")
    assert options.is_success and any(x["line_id"] == line.id for x in options.json())
    for key in ("quantity", "shipped", "issued", "product_id", "line_id", "reserved"):
        assert (await farm.client.post(path, json={**body, key: 33})).status_code == 409
    result = await farm.client.post(path, json=body)
    if codes and "W02453" not in codes:
        assert result.status_code == 409
        assert await drukarmy_takes.of_take(farm.db, take) is None
        return
    assert result.status_code == 200, result.text
    assert result.json()["project_id"] == project.id
    assert farm.said(await farm.client.post(path, json=body)) == result.json()
    for key in ("project_id", "line_id", "request_id"):
        assert (await farm.client.post(path, json={**body, key: 33})).status_code == 409
    (event,) = await farm.all(ProjectEvent, ProjectEvent.project_id == project.id)
    assert event.kind == "drukarmy_linked"
    assert (await farm.client.get(f"{API}/takes/link-options")).json() == []
    row = await drukarmy_takes.of_take(farm.db, take)
    assert row.da_product_id == (products["W02453"].id if codes else None)
    assert row.quality["passed"] is True
    assert (row.quality["words"], row.quality["words_before"]) == ("New feedback", previous)
    assert row.files is None
    assert row.project_id == project.id and row.line_id == line.id and row.correction == 0 and row.agreed is None
    stand = await drukarmy_sync.standing(farm.db, row)
    choice = await drukarmy_sync._asked(farm.db, row, stand)
    assert choice.keep and choice.adopt == 20
    assert (await farm.db.scalar(select(func.count()).select_from(Project))) == 1
    await farm.db.refresh(line)
    assert (line.quantity, line.issued) == (22, 5)
    assert (await farm.client.get(f"{API}/orders/{project.id}")).status_code == 200
