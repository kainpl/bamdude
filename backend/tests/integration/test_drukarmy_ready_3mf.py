"""A ready 3MF of PrintArmy's after it was taken apart (spec drukarmy-files, §2 «Далі»): it is a plate that is there
and waits to be sliced, its sliced copy counts by itself, and the order's block says what was counted of it. The same
tests run on PostgreSQL (``test_drukarmy_ready_3mf_postgres.py``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyProductFile
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.product import Product, ProductPart
from backend.app.services.plan_engine import plan_for_order
from backend.app.services.product_sync import apply_folder_products, join_products, resync_file_products
from backend.tests.integration.test_drukarmy_calls import takes  # noqa: F401
from backend.tests.integration.test_drukarmy_connection import clock  # noqa: F401
from backend.tests.integration.test_drukarmy_takes import API, card
from backend.tests.integration.test_drukarmy_unpack import (  # noqa: F401
    BODY,
    FOUR,
    KIT,
    LID,
    NEWER,
    SET,
    Bench as Loaded,
    bench_of,
    printed,
    recounts,
    runtime,
)
from backend.tests.integration.test_library_folder_ownership import _make_user
from backend.tests.integration.test_sliced_joins_project_products import in_products, slicing

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class Bench(Loaded):
    """The same farm, looking at the order's groups and its block."""

    async def line_groups(self, out: dict) -> dict:
        answer = await self.client.get(f"/api/v1/projects/{out['project_id']}/print-groups")
        assert answer.status_code == 200, answer.text
        (line,) = answer.json()["lines"]
        return line

    async def group(self, out: dict) -> dict:
        (group,) = (await self.line_groups(out))["groups"]
        return group

    async def plates(self, out: dict) -> list[tuple]:
        """Name, state, and what it makes by the parts' names."""
        group = await self.group(out)
        names = {str(part["part_id"]): part["name"] for part in group["parts"]}
        return [
            (one["name"], one["state"], {names[part]: count for part, count in one["counts"].items()})
            for one in group["plates"]
        ]

    async def opened(self, *files: dict, **how) -> dict:
        out = await self.taken(*files, **how)
        assert await self.opens() >= 1
        return out

    async def file(self, name: str = SET) -> LibraryFile:
        (file,) = await self.all(LibraryFile, LibraryFile.filename == name)
        return file

    async def product(self) -> Product:
        return await self.db.scalar(select(Product).options(selectinload(Product.parts)))

    async def plan(self, out: dict):
        await self.db.commit()
        async with AsyncSession(self.db.bind) as db:
            return (await plan_for_order(db, out["project_id"])).lines[0]

    async def says(self, out: dict, name: str = SET) -> tuple:
        """Of the file in the block: how it became parts, what is counted, and the file it is the same as."""
        block = self.said(await self.client.get(f"{API}/orders/{out['project_id']}"))
        (file,) = (file for file in block["files"] if file["name"] == name)
        held = file["contents"]
        return (
            file["parts"],
            held and [(one["name"], one["count"], one["by_model"]) for one in held],
            file["same_as"],
        )


@pytest.fixture
async def orders(committing_client, db_session, takes, clock, monkeypatch, tmp_path):  # noqa: F811
    return await bench_of(Bench, committing_client, db_session, takes, clock, monkeypatch, tmp_path)


@pytest.fixture
def slices(orders, monkeypatch):
    return slicing(orders.db, monkeypatch)


# --- the product's parts ----------------------------------------------------------------------


async def test_their_3mf_seeds_no_parts(orders):
    await orders.taken(orders.ready(*FOUR))
    assert await orders.parts() == {"набір": 1}  # not at the load
    file, product = await orders.file(), await orders.product()
    await resync_file_products(orders.db, file.id)  # not when it is read again
    await apply_folder_products(orders.db, folder_id=file.folder_id, product_ids=[])
    await apply_folder_products(orders.db, folder_id=file.folder_id, product_ids=[product.id])  # nor by its folder
    await orders.db.commit()
    assert await orders.parts() == {"набір": 1}
    await orders.opens()
    await resync_file_products(orders.db, file.id)
    await orders.db.commit()
    assert await orders.parts() == KIT


async def test_a_persons_3mf_in_that_folder_still_does(orders):
    await orders.opened(orders.ready(*FOUR))
    file = await orders.file()
    own = {"file": ("моє.3mf", orders.project_bytes(["шайба"]), "application/octet-stream")}
    answer = await orders.client.post("/api/v1/library/files", params={"folder_id": file.folder_id}, files=own)
    assert answer.status_code == 200, answer.text
    assert await orders.parts() == {**KIT, "шайба": 1}


async def test_a_persons_product_made_of_their_file_has_its_parts(orders):
    """The list says what its own product is made of; of another one it knows nothing."""
    await orders.opened(orders.ready(*FOUR))
    other = Product(name="Інший")
    orders.db.add(other)
    await orders.db.flush()
    await join_products(orders.db, (await orders.file()).id, [other.id])
    made = select(ProductPart.name).where(ProductPart.product_id == other.id)
    assert set(await orders.db.scalars(made)) == {LID, BODY}


async def test_the_sliced_copy_joins_and_finds_its_parts(orders, slices):
    out = await orders.opened(orders.ready(*FOUR))
    product = await orders.product()
    # Out of the folder the product is linked by: the copy joins what its source is in.
    elsewhere = LibraryFolder(name="деінде")
    orders.db.add(elsewhere)
    await orders.db.flush()
    await orders.db.execute(update(LibraryFile).values(folder_id=elsewhere.id))
    said = await slices(await orders.file(), [LID] * 4 + [BODY])
    assert await in_products(orders, said.library_file_id) == {product.id}
    assert await orders.parts() == KIT
    assert (await orders.group(out))["state"] == "sliced"
    assert [(state, counts) for _, state, counts in await orders.plates(out)] == [("sliced", KIT), ("assembled", KIT)]
    plan = await orders.plan(out)
    assert (plan.unsatisfiable, plan.not_sliced, [row.count for row in plan.rows]) == ([], [], [20])


async def test_what_is_sliced_of_an_unread_one_gives_the_product_its_parts(orders, slices):
    out = await orders.taken(orders.unread())
    await orders.opens()
    await slices(await orders.file(), [LID, LID, BODY])
    assert await orders.parts() == {"набір": 1, LID: 2, BODY: 1}
    assert await orders.kit(out) == {"набір": 1}


# --- the groups and the plan --------------------------------------------------------------------


async def test_a_part_only_in_a_3mf_is_assembled_not_sliced(orders):
    out = await orders.opened(orders.ready(*FOUR))
    line = await orders.line_groups(out)
    (group,) = line["groups"]
    assert line["no_model"] == [] and group["state"] == "assembled"
    assert {part["name"]: (part["per"], part["state"], part["files"]) for part in group["parts"]} == {
        LID: (4, "assembled", []),
        BODY: (1, "assembled", []),
    }
    assert await orders.plates(out) == [(SET, "assembled", KIT)]  # both tables together, and once
    assert group["plates"][0]["library_file_id"] == (await orders.file()).id


async def test_before_it_is_read_there_is_nothing_to_print(orders):
    out = await orders.taken(orders.ready(*FOUR))
    line = await orders.line_groups(out)
    assert line["groups"] == [] and len(line["no_model"]) == 1


async def test_the_model_shows_the_3mf_as_a_plate_beside(orders):
    out = await orders.opened(orders.keeps("Кришка.stl", qty=4), orders.ready(*FOUR, at=1))
    group = await orders.group(out)
    assert {part["name"]: [file["name"] for file in part["files"]] for part in group["parts"]} == {
        "Кришка": ["Кришка.stl"],
        BODY: [],
    }
    assert await orders.plates(out) == [(SET, "assembled", {"Кришка": 4, BODY: 1})]


async def test_the_plan_asks_for_slicing(orders):
    out = await orders.opened(orders.ready(*FOUR))
    plan = await orders.plan(out)
    assert set(plan.unsatisfiable_reasons.values()) == {"needs_slicing"} and len(plan.unsatisfiable) == 2
    assert len(plan.not_sliced) == 2 and plan.rows == []  # its two tables


async def test_another_layer_than_asked_is_said(orders):
    out = await orders.opened(orders.ready(*FOUR, settings={"layer_height": "0.28"}, layer_height="0.2"))
    (plate,) = (await orders.group(out))["plates"]
    assert plate["layer"] == 0.28


async def test_a_line_of_another_material_is_sliced_of_it_all_the_same(orders):
    """The material in a project is what it was saved with: another is picked when it is sliced."""
    out = await orders.opened(orders.ready(*FOUR, settings={"filament_type": ["PLA"]}))
    line = await orders.line(out)
    line.material = "PETG"
    await orders.db.commit()
    group = await orders.group(out)
    assert group["state"] == "assembled" and [part["wrong_material"] for part in group["parts"]] == [[], []]
    assert [plate["materials"] for plate in group["plates"]] == [["PLA"]]


async def test_a_plate_of_an_earlier_version_is_said(orders, slices):
    out = await orders.opened(orders.ready(*FOUR))
    await slices(await orders.file(), [LID] * 4 + [BODY])
    assert [plate["outdated"] for plate in (await orders.group(out))["plates"]] == [False, False]
    # Cut a minute ago: a database's clock may count in whole seconds.
    ago = update(LibraryFile).where(LibraryFile.id != (await orders.file()).id)
    await orders.db.execute(ago.values(created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)))
    await orders.db.commit()
    await orders.renews(out, orders.ready([LID] * 6, [BODY], **NEWER))
    plates = (await orders.group(out))["plates"]
    assert {plate["state"]: plate["outdated"] for plate in plates} == {"sliced": True, "assembled": False}
    # The order is of the first version still, and the file in the library is what can be sliced.
    assert (await orders.kit(out), (await orders.plates(out))[-1]) == (KIT, (SET, "assembled", {LID: 6, BODY: 1}))


async def test_each_order_shows_the_file_of_its_version(orders):
    first = await orders.taken(orders.ready(*FOUR))
    await orders.joins("da_maker", "library:read_own")
    second = await orders.taken(orders.ready([LID] * 6, [BODY], **NEWER), request=7)
    assert await orders.opens() == 2
    by_hand = await orders.by_hand(second)
    newer = (SET, "assembled", {LID: 6, BODY: 1})
    # The first one's file is another person's.
    assert [await orders.plates(out) for out in (first, second, by_hand)] == [
        [(None, "assembled", KIT)],
        [newer],
        [newer],
    ]


async def test_a_hidden_file_is_not_named(orders):
    out = await orders.opened(orders.ready(*FOUR))
    auth, _ = await _make_user(orders.client, username="reader", permissions=["orders:read"])
    orders.client.headers.update(auth)
    (plate,) = (await orders.group(out))["plates"]
    assert (plate["hidden"], plate["name"], plate["library_file_id"]) == (True, None, None)
    assert list(plate["counts"].values()) == [4, 1]
    block = orders.said(await orders.client.get(f"{API}/orders/{out['project_id']}"))
    assert [file["library_file_id"] for file in block["files"]] == [None]


# --- what the block says --------------------------------------------------------------------------


async def test_the_block_says_what_is_counted(orders):
    files = orders.ready(*FOUR, qty=2), orders.ready(*FOUR, name="набір mini.3mf", qty=2, at=1)
    out = await orders.taken(*files, orders.keeps("гак.stl", at=2))
    assert await orders.says(out) == ("waits", None, None)
    assert await orders.opens() == 2
    whole = [(LID, 8, False), (BODY, 2, False)]
    assert await orders.says(out) == ("parts", whole, None)
    assert await orders.says(out, "набір mini.3mf") == ("parts", whole, SET)
    assert await orders.says(out, "гак.stl") == (None, None, None)


async def test_a_part_the_model_counts_is_said(orders):
    out = await orders.opened(orders.keeps("Кришка.stl", qty=3), orders.ready(*FOUR, at=1))
    assert await orders.says(out) == ("parts", [("Кришка", 4, True), (BODY, 1, False)], None)


async def test_a_part_is_named_as_the_product_knows_it(orders):
    out = await orders.opened(orders.ready(*FOUR))
    await orders.db.execute(update(ProductPart).where(ProductPart.name == LID).values(name="Дашок"))
    await orders.db.commit()
    assert (await orders.says(out))[1] == [("Дашок", 4, False), (BODY, 1, False)]


async def test_what_was_not_taken_apart_says_why(orders):
    out = await orders.taken(orders.ready(*FOUR), orders.keeps("гак.stl", at=1))
    await orders.edits(out, "набір", 2)
    await orders.opens()
    held = [(LID, 4, False), (BODY, 1, False)]
    assert await orders.says(out) == ("changed", held, None)
    # Its line is where a person sets it right.
    block = orders.said(await orders.client.get(f"{API}/orders/{out['project_id']}"))
    assert block["line_id"] == (await orders.line(out)).id


async def test_a_line_with_issued_units_says_so(orders):
    out = await orders.taken(orders.ready(*FOUR))
    line = await orders.line(out)
    line.assembled = 1
    await orders.db.commit()
    await orders.opens()
    assert await orders.says(out) == ("moved", [(LID, 4, False), (BODY, 1, False)], None)


async def test_a_line_that_cannot_change_now_says_so(orders):
    """The file is here, and still its parts do not come: not because of the file."""
    out = await orders.taken(orders.keeps("гак.stl"), orders.ready(*FOUR, at=1))
    line = await orders.line(out)
    await printed(orders, out, **{"гак.stl": 10})
    await recounts(orders.client, line, гак=8)
    for _ in range(2):
        assert await orders.opens() == 0
        assert await orders.says(out) == ("held", [(LID, 4, False), (BODY, 1, False)], None)
    assert await orders.kit(out) == {"гак": 1, "набір": 1}
    await recounts(orders.client, line, гак=10)
    assert await orders.opens() == 1
    assert await orders.says(out) == ("parts", [(LID, 4, False), (BODY, 1, False)], None)


async def test_a_new_version_nobody_can_read_says_so(orders):
    """The order stays as it was made, and what the old version held is not said of the new one."""
    out = await orders.opened(orders.ready(*FOUR))
    await orders.renews(out, {**orders.unread(), **NEWER})
    await orders.opens()
    assert await orders.says(out) == ("unread", None, None) and await orders.kit(out) == KIT


async def test_a_new_version_nobody_can_read_of_a_moved_line(orders):
    out = await orders.taken(orders.ready(*FOUR))
    line = await orders.line(out)
    line.assembled = 1
    await orders.db.commit()
    await orders.opens()
    await orders.renews(out, {**orders.unread(), **NEWER})
    assert await orders.says(out) == ("moved", None, None)


@pytest.mark.parametrize("why", ["no plates", "no link", "a person's own"])
async def test_a_file_that_was_not_read_says_so(orders, why):
    if why == "no plates":
        out = await orders.taken(orders.unread())
    else:
        out = await orders.taken(orders.ready(*FOUR, **({"stl_file_url": None} if why == "no link" else {})))
    if why == "a person's own":
        await orders.db.execute(update(DrukArmyProductFile).values(contents=None))
        await orders.db.execute(update(DrukArmyFileCopy).values(da_updated_at=None))
        await orders.db.commit()
    await orders.opens()
    assert await orders.says(out) == ("unread", None, None)


async def test_a_completed_order_waits_for_no_parts(orders):
    out = await orders.taken(orders.ready(*FOUR))
    await orders.becomes(out, "completed")
    await orders.opens()
    assert await orders.says(out) == (None, None, None)
