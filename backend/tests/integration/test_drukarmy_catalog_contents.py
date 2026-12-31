"""A ready 3MF of PrintArmy's in the Workshop's product: by its parts, not as one (spec drukarmy-files, §2).

Until somebody has loaded the file nobody knows what it holds, so a placeholder stands for it. What a take asks
for is still one kit, checked as one: the product's own count, the option's and what is left for the line give
PrintArmy's list together. The same tests run on PostgreSQL (``test_drukarmy_catalog_contents_postgres.py``).
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyFilePart, DrukArmyProductFile
from backend.app.models.library import LibraryFile
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.schemas.product import PartPrintParamsIn
from backend.app.services import drukarmy_catalog as catalog, line_config, part_stock
from backend.app.services.library_file_preparation import Held
from backend.app.services.part_print_params import by_person, own
from backend.app.services.product_composition import add_alias, merge_parts
from backend.app.services.product_sync import seed_parts_for_product
from backend.tests.integration.test_drukarmy_catalog import BIG, SMALL, Shop, codes, file
from backend.tests.integration.test_drukarmy_known_product import handmade

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

SET, KEY = "Набір.3mf", "набір.3mf"
V1, V2 = "2026-05-02T10:00:00", "2026-06-02T10:00:00"
NEWER = {"stl_file_updated_at": f"{V2}Z"}


class Sets(Shop):
    async def row(self, name: str = SET) -> DrukArmyProductFile:
        found = select(DrukArmyProductFile).where(DrukArmyProductFile.da_name == name)
        return await self.db.scalar(found.execution_options(populate_existing=True))

    async def read(self, name: str = SET, version: str = V1, **copies: int) -> None:
        """The file was loaded, and this is what stands on its plates; nothing – it does not say."""
        held = [Held(key, key, count) for key, count in copies.items()] or None
        await catalog.keep_contents(self.db, (await self.row(name)).id, version, held)
        await self.db.commit()

    async def open(self, name: str = SET, version: str = V1) -> catalog.OpenedUp | None:
        opened = await catalog.open_up(self.db, (await self.row(name)).id, version)
        await self.db.commit()
        return opened

    async def loaded(self, name: str = SET, version: str = V1, **copies: int) -> catalog.OpenedUp | None:
        await self.read(name, version, **copies)
        return await self.open(name, version)

    async def objects(self, name: str = SET) -> dict[str, tuple[str | None, dict]]:
        """What each object of a file is, and how many were last said of it."""
        found = select(DrukArmyFilePart).where(DrukArmyFilePart.file_id == (await self.row(name)).id)
        rows = (await self.db.scalars(found.execution_options(populate_existing=True))).all()
        keys = {part.id: part.name_key for part in await self.db.scalars(select(ProductPart))}
        return {row.key: (keys.get(row.part_id), row.counts) for row in rows}

    async def part(self, built, key: str) -> ProductPart:
        return (await self.parts(built))[key]

    async def order(self, built, status: str = "active", **line) -> ProjectLine:
        """An order of the product as it was taken."""
        project = Project(name="Замовлення", status="active")
        self.db.add(project)
        await self.db.flush()
        made = ProjectLine(project_id=project.id, product_id=built.product.id, quantity=1, mode="product", **line)
        self.db.add(made)
        await self.db.flush()
        await line_config.seed_line(self.db, made, choices=built.choices, counts=built.part_counts, unsliced_ok=True)
        project.status = status
        await self.db.commit()
        return made


@pytest.fixture
def sets(db_session):
    return Sets(db_session)


async def options_of(sets, built, key: str) -> set[str]:
    named = {o.id: o.name for g in await catalog.product_variants.groups(sets.db, built.product.id) for o in g.options}
    return {named[link.option_id] for link in (await sets.part(built, key)).option_links}


def says(built) -> dict:
    """What became of the only ready 3MF of a take."""
    ((_, entry),) = built.contents.items()
    return entry


# --- the take ------------------------------------------------------------------------


async def test_an_unknown_one_makes_a_placeholder(sets):
    built = await sets.take(file(SET, 2), file("гак.stl", at=1), variant=SMALL)
    assert built.contents == {(await sets.row()).id: {"at": V1, "is": "waits"}}
    assert await sets.standard(built) == {KEY: 2, "гак.stl": 1} and built.part_counts == {}
    assert await sets.objects() == {}

    await sets.read()  # it holds no plates
    again = await sets.take(file(SET, 2), file("гак.stl", at=1), variant=SMALL)
    assert says(again) == {"at": V1, "is": "unread"}
    assert await sets.standard(again) == {KEY: 2, "гак.stl": 1}
    assert await sets.open() is None  # there is nothing to put in its place


async def test_a_known_3mf_makes_its_parts_at_once(sets, db_session):
    first = await sets.take(file(SET), variant=SMALL)
    await sets.read(кришка=4, корпус=1)
    await catalog.detach_product(db_session, first.product.id)
    await db_session.delete(await db_session.get(Product, first.product.id))
    await db_session.commit()

    params = {"layer_height": 0.2, "print_weight": 35, "print_time": 130}
    built = await sets.take(file(SET, 2, **params), variant=SMALL)
    assert built.created and says(built) == {"at": V1, "is": "parts"}
    assert await sets.standard(built) == {"кришка": 8, "корпус": 2}
    assert (built.part_counts, built.notes) == ({}, [])
    lid = await sets.part(built, "кришка")
    assert (lid.name, lid.aliases, lid.auto, lid.kind) == ("кришка", ["кришка"], True, "printed")
    assert await options_of(sets, built, "кришка") == {"600, чорний"}
    # The estimate is of the whole file.
    assert lid.print_params["layer_height"] == 0.2 and not {"weight_g", "print_minutes"} & lid.print_params.keys()
    assert (await sets.row()).part_id is None
    assert await sets.objects() == {
        "кришка": ("кришка", {built.da_variant.set_key: 8}),
        "корпус": ("корпус", {built.da_variant.set_key: 2}),
    }


async def test_the_taker_has_an_older_copy(sets, db_session):
    person, other = User(username="one"), User(username="two")
    library = LibraryFile(filename=SET, file_path="library/x.3mf", file_type="3mf", file_size=1)
    db_session.add_all([person, other, library])
    await db_session.commit()
    built = await sets.take(file(SET), variant=SMALL)
    db_session.add(
        DrukArmyFileCopy(
            file_id=(await sets.row()).id,
            user_id=person.id,
            library_file_id=library.id,
            da_updated_at=datetime.fromisoformat(V1),
            state="ready",
        )
    )
    await db_session.commit()
    await sets.loaded(кришка=4)
    older = await sets.take(file(SET, **NEWER), variant=SMALL, user_id=person.id)
    assert says(older) == {"at": V1, "is": "parts"} and await sets.kit(older) == {KEY: 4}  # it became the lid
    newest = await sets.take(file(SET, **NEWER), variant=SMALL, user_id=other.id)
    assert says(newest) == {"at": V2, "is": "waits"} and newest.product.id == built.product.id


async def test_an_older_copy_leaves_the_product_as_it_is(sets, db_session):
    """The product is of the newest version anybody has loaded; an order of an older one says so in its line."""
    person = User(username="one")
    library = LibraryFile(filename=SET, file_path="library/x.3mf", file_type="3mf", file_size=1)
    db_session.add_all([person, library])
    await db_session.commit()
    built = await sets.take(file(SET), variant=SMALL)
    await sets.read(кришка=4, корпус=1)
    await sets.loaded(version=V2, кришка=6, шайба=1)
    standard, said = await sets.standard(built), await sets.objects()
    assert standard == {"кришка": 6, "шайба": 1}
    copy = {"user_id": person.id, "library_file_id": library.id, "state": "ready"}
    db_session.add(DrukArmyFileCopy(file_id=(await sets.row()).id, da_updated_at=datetime.fromisoformat(V1), **copy))
    await db_session.commit()
    older = await sets.take(file(SET, **NEWER), file("гак.stl", at=1), variant=SMALL, user_id=person.id)
    number = (await sets.row()).id
    assert older.contents == {number: {"at": V1, "is": "parts"}}
    assert await sets.kit(older) == {"кришка": 4, "корпус": 1, "гак.stl": 1}
    assert await sets.standard(older) == {**standard, "гак.stl": 1}
    now = await sets.objects()
    assert {key: now[key] for key in said} == said


async def test_a_newer_unread_version_beside_known_contents(sets):
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    built = await sets.take(file(SET, 2, **NEWER), variant=SMALL)
    assert says(built) == {"at": V2, "is": "waits"}
    assert await sets.standard(built) == {"кришка": 4, "корпус": 1}
    assert await sets.kit(built) == {KEY: 2}
    twice = await sets.take(file(SET, 2, **NEWER), variant=SMALL)  # and the placeholder is not filled by a retake
    assert (await sets.standard(twice), await sets.kit(twice)) == ({"кришка": 4, "корпус": 1}, {KEY: 2})

    await sets.loaded(version=V2, кришка=6, шайба=2)
    assert await sets.standard(built) == {"кришка": 12, "корпус": 1, "шайба": 4}  # what left stays in the product
    after = await sets.take(file(SET, 2, **NEWER), variant=SMALL)
    assert says(after) == {"at": V2, "is": "parts"}
    assert await sets.kit(after) == {"кришка": 12, "шайба": 4}


async def test_a_model_and_the_object_are_one_part(sets):
    listed = file("Кришка.stl", 4), file(SET, at=1)
    built = await sets.take(*listed, variant=SMALL)
    assert await sets.kit(built) == {"кришка.stl": 4, KEY: 1}
    await sets.loaded(кришка=4, корпус=1)
    assert await sets.standard(built) == {"кришка.stl": 4, "корпус": 1}
    key = built.da_variant.set_key
    assert await sets.objects() == {"кришка": ("кришка.stl", {key: 0}), "корпус": ("корпус", {key: 1})}
    assert "кришка" in (await sets.part(built, "кришка.stl")).aliases  # so a plate cut from the 3MF counts for it
    again = await sets.take(*listed, variant=SMALL)
    assert await sets.kit(again) == {"кришка.stl": 4, "корпус": 1} and again.notes == []


async def test_a_model_of_what_the_set_has_made_already(sets):
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    built = await sets.take(file(SET), file("кришка.stl", 6, at=1), variant=SMALL)
    assert await sets.kit(built) == await sets.standard(built) == {"кришка": 6, "корпус": 1}
    lid = await sets.part(built, "кришка")
    assert (await sets.row("кришка.stl")).part_id == lid.id and "кришка.stl" in lid.aliases


async def test_models_in_place_of_the_set_are_its_parts(sets):
    """The curator takes the 3MF off and gives the models of what it held."""
    before = await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    ids = {key: (await sets.part(before, key)).id for key in ("кришка", "корпус")}
    built = await sets.take(file("кришка.stl", 6, at=1), file("Корпус.STL", at=2), variant=SMALL)
    assert await sets.standard(built) == await sets.kit(built) == {"кришка": 6, "корпус": 1}
    assert {(await sets.row(name)).part_id for name in ("кришка.stl", "Корпус.STL")} == set(ids.values())
    # What is printed of the model counts for the part, as what was printed of the 3MF does.
    assert {"кришка", "кришка.stl"} <= set((await sets.part(built, "кришка")).aliases)
    assert codes(built) == ["file_new", "file_new", "file_left"]


async def test_each_variant_gives_models_in_place_of_its_own_set(sets):
    """Two 3MFs of one body for two variants share its parts; so do the models that come in their place."""
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    await sets.take(file("Більший.3mf", at=1), variant=BIG)
    await sets.loaded("Більший.3mf", кришка=8, корпус=1)
    small = await sets.take(file("кришка.stl", 4, at=2), file("корпус.stl", at=3), variant=SMALL)
    big = await sets.take(file("кришка.stl", 8, at=4), file("корпус.stl", at=5), variant=BIG)
    assert await sets.standard(small) == await sets.kit(small) == {"кришка": 4, "корпус": 1}
    assert await sets.standard(big) == await sets.kit(big) == {"кришка": 8, "корпус": 1}
    # Two files, so two names in the library; what is printed of either is of the part.
    names = [row.library_name.lower() for row in await sets.files() if row.da_name == "кришка.stl"]
    assert len(names) == len(set(names)) == 2
    assert set(names) <= set((await sets.part(big, "кришка")).aliases)


async def test_a_model_uploaded_anew_after_a_set_is_the_part_still(sets):
    """The file that was the part before has left the list, so it stands in nobody's way."""
    lid, body = file("кришка.stl", 4, at=1), file("корпус.stl", at=2)
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    await sets.take(lid, body, variant=SMALL)
    await sets.take(file("Новий.3mf", at=3), variant=SMALL)
    await sets.loaded("Новий.3mf", кришка=4, корпус=1)
    built = await sets.take(file("кришка.stl", 4, at=4), file("корпус.stl", at=5), variant=SMALL)
    assert await sets.standard(built) == await sets.kit(built) == {"кришка": 4, "корпус": 1}


async def test_an_object_named_as_the_models_file(sets):
    """Bambu Studio names an object by the file it was made of: the model keeps its own name."""
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(**{"кришка.stl": 4, "корпус.stl": 1})
    built = await sets.take(file("кришка.stl", 4, at=1), file("корпус.stl", at=2), variant=SMALL)
    assert await sets.standard(built) == {"кришка.stl": 4, "корпус.stl": 1}
    assert {(await sets.row(name)).library_name for name in ("кришка.stl", "корпус.stl")} == {
        "кришка.stl",
        "корпус.stl",
    }


async def test_a_model_of_another_variant_is_a_part_of_its_own(sets):
    """A body of another variant may be another body: what is printed of it must not count for this one."""
    small = await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    big = await sets.take(file("кришка.stl", 2, at=1), variant=BIG)
    assert await sets.standard(small) == {"кришка": 4, "корпус": 1}
    assert await sets.standard(big) == {"кришка.stl": 2}


async def test_two_models_are_two_parts(sets):
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4)
    built = await sets.take(file("кришка.stl", 4, at=1), file("кришка.step", 2, at=2), variant=SMALL)
    assert sorted((await sets.standard(built)).values()) == [2, 4]


async def test_a_part_made_again_by_hand_is_the_models(sets, db_session):
    """Under the model's own name it is nearer than what a 3MF calls so."""
    listed = file("кришка.stl", 4, at=1), file("корпус.stl", at=2)
    built = await sets.take(*listed, variant=SMALL)
    lid = await sets.part(built, "кришка.stl")
    await catalog.detach_part(db_session, lid.id)
    await db_session.delete(lid)
    await db_session.commit()
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    made = ProductPart(product_id=built.product.id, kind="printed", name="кришка.stl", name_key="кришка.stl")
    made.qty_per_unit = 1
    db_session.add(made)
    await db_session.commit()
    again = await sets.take(*listed, variant=SMALL)
    assert (await sets.row("кришка.stl")).part_id == made.id
    assert "кришка.stl" not in (await sets.part(again, "кришка")).aliases


async def test_a_model_that_left_after_its_part_counts_nothing(sets, db_session):
    """Its person deleted the part, then the curator put a 3MF in the models' place."""
    listed = file("кришка.stl", 4, at=1), file("корпус.stl", at=2)
    built = await sets.take(*listed, variant=SMALL)
    lid = await sets.part(built, "кришка.stl")
    await catalog.detach_part(db_session, lid.id)
    await db_session.delete(lid)
    await db_session.commit()
    await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    assert (await sets.standard(built))["кришка"] == 4


async def test_the_sets_parameters_are_no_persons(sets):
    """What the 3MF said of the part was PrintArmy's word, so the model's takes its place."""
    await sets.take(file(SET, layer_height=0.2), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    built = await sets.take(file("кришка.stl", 4, at=1, layer_height=0.1), file("корпус.stl", at=2), variant=SMALL)
    assert own((await sets.part(built, "кришка")).print_params)["layer_height"] == 0.1
    assert "params_kept" not in codes(built)


@pytest.mark.parametrize("known", [False, True])
async def test_a_set_in_place_of_another_brings_its_parameters(sets, db_session, known):
    """What the first 3MF said was PrintArmy's word too. What a person typed since stays, and is told."""
    await sets.take(file(SET, layer_height=0.2), variant=SMALL)
    first = await sets.loaded(кришка=4, корпус=1)
    lid = await db_session.get(ProductPart, first.parts["кришка"])
    lid.print_params = by_person(lid.print_params, PartPrintParamsIn(layer_height=0.28))
    await db_session.commit()
    listed = file("Новий.3mf", at=1, layer_height=0.1)
    if known:  # another order had it, so its parts are there with the take
        await sets.take(listed, variant=BIG)
        await sets.read("Новий.3mf", кришка=4, корпус=1)
        built = await sets.take(listed, variant=SMALL)
        notes = built.notes
    else:
        built = await sets.take(listed, variant=SMALL)
        opened = await sets.loaded("Новий.3mf", кришка=4, корпус=1)
        notes = opened.notes[built.da_variant.set_key]
        assert await sets.standard(built) == {"кришка": 4, "корпус": 1}
    heights = {key: own((await sets.part(built, key)).print_params)["layer_height"] for key in ("кришка", "корпус")}
    assert heights == {"кришка": 0.28, "корпус": 0.1}
    (kept,) = [note for note in notes if note["code"] == "params_kept"]
    assert (kept["ours"]["layer_height"], kept["theirs"]["layer_height"]) == (0.28, 0.1)

    models = file("кришка.stl", 4, at=2, layer_height=0.3), file("корпус.stl", at=3, layer_height=0.3)
    built = await sets.take(*models, variant=SMALL)
    heights = {key: own((await sets.part(built, key)).print_params)["layer_height"] for key in ("кришка", "корпус")}
    assert heights == {"кришка": 0.28, "корпус": 0.3}


def models(height: float, at: int = 1) -> tuple:
    return file("кришка.stl", 4, at=at, layer_height=height), file("корпус.stl", at=at + 1, layer_height=height)


def a_set(height: float, name: str = SET, at: int = 9) -> tuple:
    return (file(name, at=at, layer_height=height),)


@pytest.mark.parametrize(
    "lists",
    [
        (a_set(0.1), models(0.2), models(0.3, at=5)),  # the models uploaded anew
        (models(0.2), a_set(0.1), models(0.2)),  # the very same files are back
        (a_set(0.2), a_set(0.1, "Новий.3mf", at=8), a_set(0.2)),
        (models(0.2) + a_set(0.1), a_set(0.1)),  # a model beside the 3MF leaves the list
        (a_set(0.2), a_set(0.1), models(0.3), a_set(0.1)),  # a word of the same file, then another
    ],
)
async def test_a_part_is_printed_as_its_file_of_now_says(sets, lists):
    """Whatever file the part was before. Nobody typed anything, so nobody is told that something was kept."""
    for listed in lists:
        built = await sets.take(*listed, variant=SMALL)
        for name in (entry["stl_filename"] for entry in listed if entry["stl_filename"].endswith(".3mf")):
            await sets.loaded(name, кришка=4, корпус=1)
        again = await sets.take(*listed, variant=SMALL)
        assert "params_kept" not in codes(built) + codes(again)
        kit = await sets.standard(again)
        assert sorted(kit.values()) == [1, 4]
        for key in kit:
            said = own((await sets.part(again, key)).print_params)["layer_height"]
            assert said == listed[0]["layer_height"], (key, listed)


async def heights(sets, built) -> dict[str, float]:
    return {key: own((await sets.part(built, key)).print_params).get("layer_height") for key in await sets.kit(built)}


@pytest.mark.parametrize("beside", [(), a_set(0.1)])
async def test_another_variant_gives_a_part_other_parameters(sets, beside):
    """The curator changed the models, and the first to take them so is of another variant."""
    await sets.take(*a_set(0.1), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    await sets.take(*models(0.2), *beside, variant=SMALL)
    big = await sets.take(*models(0.3), *beside, variant=BIG)
    small = await sets.take(*models(0.3), *beside, variant=SMALL)
    assert "params_kept" not in codes(big) + codes(small)
    assert set((await heights(sets, big)).values()) == {0.3} == set((await heights(sets, small)).values())


@pytest.mark.parametrize(
    ("before", "now", "after"),
    [
        (models(0.2), a_set(0.1), models(0.3, at=5)),
        (models(0.2), a_set(0.1), models(0.3)),
        (a_set(0.2), a_set(0.1, "Інший.3mf", at=8), a_set(0.3, "Новий.3mf", at=7)),
    ],
)
async def test_a_person_types_what_was_said_once(sets, db_session, before, now, after):
    """What PrintArmy said of another file long ago is a person's word when they type it now."""

    async def taken(listed):
        built = await sets.take(*listed, variant=SMALL)
        name = listed[0]["stl_filename"]
        if not name.endswith(".3mf"):
            return built, built.notes
        opened = await sets.loaded(name, кришка=4, корпус=1)
        return built, opened.notes.get(built.da_variant.set_key, [])

    await taken(before)
    built, _ = await taken(now)
    lid = next(part for part in (await sets.parts(built)).values() if "кришка" in part.name)
    as_it_was = {**own(lid.print_params), "layer_height": 0.2}
    lid.print_params = by_person(lid.print_params, PartPrintParamsIn(**as_it_was))
    await db_session.commit()
    built, notes = await taken(after)
    said = {part.id: own(part.print_params)["layer_height"] for part in (await sets.parts(built)).values()}
    assert said[lid.id] == 0.2
    (kept,) = [note for note in notes if note["code"] == "params_kept"]
    assert (kept["ours"]["layer_height"], kept["theirs"]["layer_height"]) == (0.2, 0.3)


@pytest.mark.parametrize("now", ["listed", "left", "opened again"])
async def test_a_late_3mf_does_not_talk_over_a_newer_list(sets, now):
    """The other variant's order was taken after it, and its model asks for something else."""
    await sets.take(*a_set(0.1), variant=SMALL)
    if now == "opened again":
        await sets.loaded(кришка=4, корпус=1)
    elif now == "left":
        await sets.take(file("гак.stl", at=5), variant=SMALL)
    big = await sets.take(file("кришка.stl", 4, at=1, layer_height=0.3), variant=BIG)
    await sets.loaded(кришка=4, корпус=1)
    assert set((await heights(sets, big)).values()) == {0.3}


async def test_a_newer_3mf_is_heard_when_it_opens(sets):
    await sets.take(*models(0.2), variant=SMALL)
    big = await sets.take(*a_set(0.1), variant=BIG)
    await sets.loaded(кришка=4, корпус=1)
    assert set((await heights(sets, big)).values()) == {0.1}


async def test_of_two_3mfs_of_one_list_the_first_says_how(sets):
    listed = *a_set(0.1, "а.3mf", at=1), *a_set(0.3, "б.3mf", at=2)
    built = await sets.take(*listed, variant=SMALL)
    await sets.read("а.3mf", кришка=4)
    await sets.read("б.3mf", кришка=2, корпус=1)
    await sets.open("б.3mf")
    await sets.open("а.3mf")
    await sets.open("б.3mf")
    opened = {part.id: own(part.print_params).get("layer_height") for part in (await sets.parts(built)).values()}
    again = await sets.take(*listed, variant=SMALL)
    taken = {part.id: own(part.print_params).get("layer_height") for part in (await sets.parts(again)).values()}
    assert opened == taken and set((await heights(sets, again)).values()) == {0.1, 0.3}


async def test_a_new_version_brings_its_parameters(sets, db_session):
    built = await sets.take(*a_set(0.2), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    lid = await sets.part(built, "кришка")
    lid.print_params = by_person(lid.print_params, PartPrintParamsIn(layer_height=0.28))
    await db_session.commit()
    listed = file(SET, at=9, layer_height=0.3, **NEWER)
    built = await sets.take(listed, variant=SMALL)  # before it is loaded
    opened = await sets.loaded(version=V2, кришка=4, корпус=1)
    assert await heights(sets, await sets.take(listed, variant=SMALL)) == {"кришка": 0.28, "корпус": 0.3}
    assert [note["code"] for note in opened.notes[built.da_variant.set_key]] == ["params_kept"]
    assert codes(await sets.take(listed, variant=SMALL)) == []  # it is said once


async def test_a_file_that_says_none_of_a_part_answers_for_nothing(sets):
    """The second 3MF's case is the first model by the other variant's list, and another model by this one's. A 3MF
    that has left opens: this variant still has as many of the first model as was said of it, and that is known."""
    case, another = file("корпус.stl", 3, at=1), file("корпус.stl", at=7)
    left, there = file("Набір а.3mf", at=20), file("Набір б.3mf", at=21)
    await sets.take(case, left, variant=SMALL)
    await sets.take(file("корпус.stl", at=1), there, variant=BIG)
    built = await sets.take(another, there, variant=SMALL)
    await sets.loaded("Набір б.3mf", корпус=1)
    await sets.loaded("Набір а.3mf", кришка=2)
    assert (await sets.standard(built))["корпус.stl"] == 3
    built = await sets.take(file("корпус.stl", 2, at=1), variant=SMALL)
    assert (await sets.standard(built))["корпус.stl"] == 2 and "count_kept" not in codes(built)


@pytest.mark.parametrize("last", ["the model", "the 3MF"])
async def test_a_model_and_a_3mf_have_both_left(sets, last):
    """The part is as the one listed later said, though the 3MF is read when neither is in the list."""
    listed = [a_set(0.1), (file("кришка.stl", 4, at=1, layer_height=0.3),)]
    for rows in listed if last == "the model" else reversed(listed):
        await sets.take(*rows, variant=SMALL)
    built = await sets.take(file("гак.stl", at=3), variant=SMALL)
    await sets.loaded(кришка=2, корпус=1)
    count, height = (4, 0.3) if last == "the model" else (2, 0.1)
    assert await sets.standard(built) == {"кришка.stl": count, "гак.stl": 1, "корпус": 1}
    assert own((await sets.part(built, "кришка.stl")).print_params)["layer_height"] == height


async def test_the_first_of_a_list_is_not_the_first_ever_seen(sets):
    await sets.take(*a_set(0.3, "б.3mf", at=2), variant=SMALL)
    listed = *a_set(0.1, "а.3mf", at=1), *a_set(0.3, "б.3mf", at=2)
    built = await sets.take(*listed, variant=SMALL)
    await sets.loaded("а.3mf", кришка=4, вісь=1)
    await sets.loaded("б.3mf", кришка=2, корпус=1)
    asked = {"кришка": 0.1, "вісь": 0.1, "корпус": 0.3}
    assert await heights(sets, built) == asked
    assert await heights(sets, await sets.take(*listed, variant=SMALL)) == asked


@pytest.mark.parametrize(
    "later",
    [
        (file("кришка.stl", 3, at=1), file(SET)),
        (file("кришка.stl", 3, at=1), file("корпус.stl", 3, at=2)),
        (file(SET, 5),),
    ],
)
async def test_a_later_list_is_not_the_products_kit(sets, later):
    """Of a product without variants the first list says what it is made of, also when its 3MF is read after the
    next one has come."""
    await sets.take(file("вісь.stl", 2, at=4), file(SET, 2))
    await sets.take(file("вісь.stl", 7, at=4), *later)
    await sets.loaded(кришка=4, корпус=1)
    built = await sets.take(file("вісь.stl", 2, at=4), file(SET, 2))
    assert {key.removesuffix(".stl"): n for key, n in (await sets.standard(built)).items()} == {
        "вісь": 2,
        "кришка": 8,
        "корпус": 2,
    }


@pytest.mark.parametrize("at", [0, 9])
@pytest.mark.parametrize("left", [False, True])
async def test_the_model_of_a_list_says_how_its_part_is_printed(sets, at, left):
    """Wherever the 3MF stands in it."""
    await sets.take(*a_set(0.1, at=at))
    built = await sets.take(file("кришка.stl", 3, at=1, layer_height=0.3), *a_set(0.1, at=at))
    if left:
        await sets.take(file("вісь.stl", at=4))
    await sets.loaded(кришка=4, корпус=1)
    assert await heights(sets, built) == {"кришка.stl": 0.3, "корпус": 0.1}
    assert await sets.standard(built) == {"кришка.stl": 4, "корпус": 1}


async def test_a_later_word_stands_however_often_the_3mf_opens(sets):
    """Every copy that is loaded opens it, and by then the product counts the lid by it, not by the model."""
    built = await sets.take(*a_set(0.1))
    await sets.take(file("кришка.stl", 3, at=1, layer_height=0.3))
    await sets.take(file("вісь.stl", at=4))
    for _ in range(2):
        await sets.loaded(кришка=4, корпус=1)
        assert own((await sets.part(built, "кришка.stl")).print_params)["layer_height"] == 0.3
    assert await sets.standard(built) == {"кришка.stl": 4, "корпус": 1}


@pytest.mark.parametrize("whose", ["theirs", "DrukArmy's"])
async def test_a_part_a_person_priced_is_no_kit_of_theirs(sets, db_session, whose):
    """A variant came before the first list's 3MF was read: the kit of no variant is still made of that list."""
    if whose == "theirs":
        await handmade(db_session)
    listed = file("гак.stl", at=5), file(SET)
    built = await sets.take(*listed)
    (await sets.part(built, "гак.stl")).auto = False  # as an edit in the part's window leaves it
    await db_session.commit()
    await sets.take(*listed, variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    again = await sets.take(*listed)
    assert await sets.standard(again) == {"гак.stl": 1, "кришка": 4, "корпус": 1} and "count_kept" not in codes(again)


async def test_what_a_new_version_dropped_is_counted_no_more(sets):
    other = file("Інший.3mf", at=2)
    await sets.take(other, variant=SMALL)
    await sets.loaded("Інший.3mf", кришка=2, вісь=1)
    await sets.take(other | NEWER, variant=SMALL)
    await sets.loaded("Інший.3mf", version=V2, вісь=1)
    built = await sets.take(other | NEWER, file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    assert await sets.standard(built) == {"кришка": 4, "корпус": 1, "вісь": 1}


async def test_a_part_this_variant_has_had_by_its_model_alone(sets):
    """The 3MF's own part stood in the other variant only: that this list counted it by the model is no count of
    it, so the next 3MF brings it into this variant."""
    await sets.take(file(SET), variant=BIG)
    await sets.loaded(SET, корпус=2, вісь=1)
    await sets.take(file("корпус.stl", 2, at=1), variant=SMALL)
    await sets.take(file("корпус.stl", 2, at=1), file(SET), variant=SMALL)
    await sets.take(file("Новий.3mf", at=8), variant=SMALL)
    await sets.read("Новий.3mf", корпус=6, шайба=1)
    built = await sets.take(file("Новий.3mf", at=8), variant=SMALL)
    assert "count_kept" not in codes(built)
    assert (await sets.standard(built))["корпус"] == 6
    big = await sets.take(file(SET), variant=BIG)
    assert await sets.standard(big) == {"корпус": 2, "вісь": 1}


async def test_two_sets_of_the_same_and_two_different(sets):
    mini = "набір mini.3mf"
    built = await sets.take(file(SET), file(mini, at=1), variant=SMALL)
    await sets.read(кришка=4, корпус=1)
    await sets.read(mini, кришка=4, корпус=1)
    await sets.open(mini)
    assert await sets.standard(built) == {KEY: 1, "кришка": 4, "корпус": 1}
    await sets.open()
    assert await sets.standard(built) == {"кришка": 4, "корпус": 1}
    assert await sets.kit(await sets.take(file(SET), file(mini, at=1), variant=SMALL)) == {"кришка": 4, "корпус": 1}

    more = file("додаток.3mf", at=2)
    await sets.take(file(SET), file(mini, at=1), more, variant=SMALL)
    await sets.loaded("додаток.3mf", кришка=1, гак=2)
    assert await sets.standard(built) == {"кришка": 5, "корпус": 1, "гак": 2}


async def test_a_part_of_a_file_and_of_an_object_adds_up(sets, db_session):
    listed = file("покришка.stl", 2), file(SET, at=1)
    built = await sets.take(*listed, variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    target, source = await sets.part(built, "покришка.stl"), await sets.part(built, "кришка")
    merge_parts(target, source)  # their person says the two are one
    await catalog.repoint_part(db_session, source.id, target.id)
    target.qty_per_unit = 6
    await db_session.delete(source)
    await db_session.commit()

    again = await sets.take(*listed, variant=SMALL)
    assert again.part_counts == {} and await sets.standard(again) == {"покришка.stl": 6, "корпус": 1}
    more = await sets.take(file("покришка.stl", 3), file(SET, at=1), variant=SMALL)
    assert await sets.standard(more) == {"покришка.stl": 7, "корпус": 1}


async def test_a_persons_product_gets_no_new_part(sets, db_session):
    """What it has is theirs, with its counts; what it lacks stands in it with 0."""
    product = await handmade(db_session, "Кришка", "корпус.stl", "прокладка")
    built = await sets.take(file(SET))
    assert built.product.id == product.id and await sets.kit(built) == {KEY: 1}
    assert codes(built) == ["product_joined", "part_new_zero"]
    opened = await sets.loaded(кришка=4, корпус=1, гак=2)
    assert [(note["code"], note["file"]) for note in opened.notes[""]] == [
        ("part_new_zero", "гак"),
        ("count_kept", "кришка"),
        ("part_unlisted", "прокладка"),
    ]
    assert await sets.standard(built) == {"кришка": 1, "корпус.stl": 1, "прокладка": 1}

    known = await sets.take(file(SET))
    assert await sets.kit(known) == {"кришка": 4, "корпус.stl": 1, "гак": 2}
    assert known.notes == [
        {"code": "count_kept", "file": "кришка", "ours": 1, "theirs": 4},
        {"code": "count_kept", "file": "гак", "ours": 0, "theirs": 2},
        {"code": "part_unlisted", "file": "прокладка"},
    ]
    assert await sets.standard(known) == {"кришка": 1, "корпус.stl": 1, "прокладка": 1}


async def test_two_variants_share_an_object(sets):
    small = await sets.take(file(SET), variant=SMALL)
    big = await sets.take(file(SET, 2), variant=BIG)
    await sets.loaded(кришка=4, корпус=1)
    lid = await sets.part(big, "кришка")
    assert lid.qty_per_unit == 4 and list(lid.own_counts.values()) == [8]
    assert await sets.standard(small) == {"кришка": 4, "корпус": 1}
    assert await sets.standard(big) == {"кришка": 8, "корпус": 2}
    third = await sets.take(file(SET, 3), variant=("900", "чорний"))
    assert await sets.standard(third) == {"кришка": 12, "корпус": 3} and third.part_counts == {}


async def test_a_part_its_own_3mf_had_seeded(sets, db_session):
    """Parts BamDude itself made of the plates before it could read them: one each, in every variant."""
    built = await sets.take(file(SET), variant=SMALL)
    of_a_person = LibraryFile(filename="моє.3mf", file_path="library/m.3mf", file_type="3mf", file_size=1)
    of_a_person.file_metadata = {"plates": [{"index": 1, "objects": ["гак", "корпус"]}]}
    db_session.add(of_a_person)
    await db_session.flush()
    db_session.add(ProductPlate(product_id=built.product.id, library_file_id=of_a_person.id, plate_index=0))
    for names in (["кришка", "корпус"], ["гак"]):
        meta = {"plates": [{"index": 1, "objects": names}]}
        await seed_parts_for_product(db_session, product_id=built.product.id, meta=meta, plate_indices=[0])
    await db_session.commit()

    await sets.loaded(кришка=4, корпус=3)
    assert (await sets.part(built, "кришка")).qty_per_unit == 4
    assert await options_of(sets, built, "кришка") == {"600, чорний"}
    for key in ("корпус", "гак"):  # their own 3MF has it, so whose it is nobody can tell
        assert ((await sets.part(built, key)).qty_per_unit, await options_of(sets, built, key)) == (1, set())


# --- what stood for the file ---------------------------------------------------------


async def test_opening_up_makes_the_parts_in_its_place(sets):
    small = await sets.take(file(SET, print_weight=35), variant=SMALL)
    big = await sets.take(file(SET, 2, print_weight=35), variant=BIG)
    placeholder = await sets.part(big, KEY)
    assert "weight_g" in placeholder.print_params
    opened = await sets.loaded(кришка=4, корпус=1)
    lid, body = await sets.part(big, "кришка"), await sets.part(big, "корпус")
    assert opened == catalog.OpenedUp(
        product_id=big.product.id,
        placeholder_id=placeholder.id,
        became=None,
        parts={"кришка": lid.id, "корпус": body.id},
        changed=False,
        notes={},
    )
    assert await options_of(sets, big, "кришка") == {"600, чорний", "1200, чорний"}
    assert "weight_g" not in lid.print_params and lid.print_params["source"]["from"] == "drukarmy"
    assert (await sets.part(big, KEY)).qty_per_unit == 0 and (await sets.row()).part_id is None
    assert await sets.standard(small) == {"кришка": 4, "корпус": 1}


async def test_a_list_without_a_variant_is_opened_as_it_stood(sets):
    built = await sets.take(file(SET), file("гак.stl", at=1))
    later = await sets.take(file(SET), file("гак.stl", at=1), file("додаток.3mf", at=2))  # not surely the whole
    assert await sets.standard(later) == {KEY: 1, "гак.stl": 1}
    await sets.loaded(кришка=4)
    await sets.loaded("додаток.3mf", шайба=2, болт=1)
    assert await sets.standard(built) == {KEY: 4, "гак.stl": 1}
    assert (await sets.part(built, "шайба")).qty_per_unit == 0


async def test_one_kind_becomes_the_part(sets):
    built = await sets.take(file(SET, title="Верхня кришка", print_weight=35), variant=SMALL)
    big = await sets.take(file(SET, 2, title="Верхня кришка", print_weight=35), variant=BIG)
    placeholder = await sets.part(built, KEY)
    opened = await sets.loaded(кришка=4)
    assert (opened.placeholder_id, opened.became) == (None, placeholder.id)
    assert opened.parts == {"кришка": placeholder.id}
    part = await sets.part(built, KEY)
    assert (part.id, part.name, part.aliases, part.qty_per_unit) == (
        placeholder.id,
        "Верхня кришка",
        [KEY, "кришка"],
        4,
    )
    assert "weight_g" not in part.print_params
    assert await sets.standard(built) == {KEY: 4} and await sets.standard(big) == {KEY: 8}
    assert len(await sets.parts(built)) == 1


@pytest.mark.parametrize("status", ["completed", "cancelled"])
async def test_one_kind_held_by_a_closed_order_does_not(sets, status):
    built = await sets.take(file(SET), variant=SMALL)
    await sets.order(built, status)
    placeholder = await sets.part(built, KEY)
    opened = await sets.loaded(кришка=4)
    assert (opened.placeholder_id, opened.became) == (placeholder.id, None)
    assert await sets.standard(built) == {"кришка": 4}
    assert (await sets.part(built, KEY)).qty_per_unit == 0


async def test_one_kind_of_an_order_that_can_change_does(sets):
    built = await sets.take(file(SET), variant=SMALL)
    await sets.order(built)
    assert (await sets.loaded(кришка=4)).became is not None


async def test_an_order_with_goods_on_the_move_keeps_it(sets):
    built = await sets.take(file(SET), variant=SMALL)
    await sets.order(built, assembled=1)
    assert (await sets.loaded(кришка=4)).became is None


async def test_a_typed_parameter_goes_to_the_new_parts(sets, db_session):
    built = await sets.take(file(SET, layer_height=0.2, print_weight=35), variant=SMALL)
    placeholder = await sets.part(built, KEY)
    typed = PartPrintParamsIn(layer_height=0.3)
    placeholder.print_params = by_person(placeholder.print_params, typed)
    await db_session.commit()
    opened = await sets.loaded(кришка=4, корпус=1)
    assert not opened.changed
    for key in ("кришка", "корпус"):
        assert own((await sets.part(built, key)).print_params) == {"layer_height": 0.3}
    # And they stay when PrintArmy says its own again.
    await sets.take(file(SET, layer_height=0.2, print_weight=35), variant=SMALL)
    assert own((await sets.part(built, "кришка")).print_params) == {"layer_height": 0.3}


@pytest.mark.parametrize("change", ["renamed", "aliased", "recounted", "stocked"])
async def test_a_changed_placeholder_is_the_persons(sets, db_session, change):
    built = await sets.take(file(SET), variant=SMALL)
    part = await sets.part(built, KEY)
    if change == "stocked":
        await part_stock.move(db_session, part_id=part.id, delta=2, reason="manual", created_by=None)
    elif change == "aliased":
        add_alias([part], part, "мій набір")
    else:
        part.name, part.qty_per_unit = ("Мій", 1) if change == "renamed" else (part.name, 3)
        part.auto = False
    await db_session.commit()
    before = await sets.rows()

    opened = await sets.loaded(кришка=4, корпус=1)
    assert (opened.changed, opened.placeholder_id, opened.parts) == (True, part.id, {})
    assert await sets.rows() == before and await sets.objects() == {}
    assert await sets.standard(built) == {KEY: 3 if change == "recounted" else 1}
    again = await sets.take(file(SET), variant=SMALL)
    assert says(again) == {"at": V1, "is": "changed"} and await sets.kit(again) == {KEY: 1}


async def test_opened_twice_is_opened_once(sets):
    """Another person's copy of the same version comes later: their order asks the same, and gets the same."""
    built = await sets.take(file(SET), variant=SMALL)
    first = await sets.loaded(кришка=4, корпус=1)
    before, kit = await sets.rows(), await sets.standard(built)
    again = await sets.open()
    assert (again.placeholder_id, again.parts, again.changed) == (first.placeholder_id, first.parts, False)
    assert await sets.rows() == before and await sets.standard(built) == kit
    await sets.read(кришка=9)  # a version is read once
    assert (await sets.row()).contents == {V1: [["кришка", "кришка", 4], ["корпус", "корпус", 1]]}


@pytest.mark.parametrize("variant", [SMALL, None])
async def test_a_take_between_the_load_and_the_opening(sets, variant):
    """The contents are known, and an order still has the placeholder: the next one is made of the parts."""
    await sets.take(file(SET), variant=variant)
    await sets.read(кришка=4, корпус=1)
    built = await sets.take(file(SET), variant=variant)
    assert says(built) == {"at": V1, "is": "parts"}
    assert await sets.kit(built) == await sets.standard(built) == {"кришка": 4, "корпус": 1}
    opened = await sets.open()
    assert opened.placeholder_id == (await sets.part(built, KEY)).id
    assert await sets.standard(built) == {"кришка": 4, "корпус": 1}


async def test_a_persons_product_without_parts(sets, db_session):
    """There was nothing to compare with, so its first kit is the list's, whoever opens the file."""
    await handmade(db_session)
    await sets.take(file(SET))
    await sets.read(кришка=4, корпус=1)
    built = await sets.take(file(SET))
    assert "part_new_zero" not in codes(built)
    assert await sets.kit(built) == await sets.standard(built) == {"кришка": 4, "корпус": 1}
    await sets.open()
    assert await sets.standard(built) == {"кришка": 4, "корпус": 1}


async def test_a_persons_product_without_parts_and_one_kind_of_object(sets, db_session):
    """The part for the file becomes the part itself, with its count."""
    await handmade(db_session)
    built = await sets.take(file(SET))
    await sets.loaded(кришка=4)
    assert list((await sets.standard(built)).values()) == [4]
    again = await sets.take(file(SET))
    assert list((await sets.standard(again)).values()) == [4] and again.part_counts == {}


async def test_a_persons_parts_are_theirs_under_a_files_name_too(sets, db_session):
    """Both were known by the files' names, then a variant came: what the list adds is not in their kit, and it is
    said so."""
    await handmade(db_session, "кришка.stl", "корпус.stl")
    listed = file("кришка.stl", at=1), file("корпус.stl", at=2)
    await sets.take(*listed)
    await sets.take(*listed, variant=SMALL)
    built = await sets.take(*listed, file("гак.stl", 2, at=3))
    assert [note for note in built.notes if note["code"].startswith("part_new")] == [
        {"code": "part_new_zero", "file": "гак.stl", "theirs": 2}
    ]


@pytest.mark.parametrize("read", ["before", "after"])
@pytest.mark.parametrize("persons", [False, True])
async def test_a_variant_is_taken_before_the_first_one_opens(sets, db_session, persons, read):
    """The first order named none, so the part for the file went to «no variant»: its parts go there too."""
    if persons:
        await handmade(db_session)
    await sets.take(file(SET))
    if read == "before":  # the variant's own take has the parts already
        await sets.read(кришка=4, корпус=1)
    small = await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    none = await sets.take(file(SET))
    assert await sets.standard(none) == await sets.standard(small) == {"кришка": 4, "корпус": 1}
    assert "count_kept" not in codes(none)


async def test_an_older_version_after_the_newest(sets, db_session):
    """The product is of the newest one; what only an older one holds is a part that stands in no kit."""
    built = await sets.take(file(SET), variant=SMALL)
    await sets.read(кришка=4, корпус=1)
    await sets.loaded(version=V2, кришка=6, шайба=1)
    assert await sets.standard(built) == {"кришка": 6, "шайба": 1}
    opened = await sets.open()
    case = await sets.part(built, "корпус")
    assert opened.parts == {"кришка": (await sets.part(built, "кришка")).id, "корпус": case.id}
    assert await sets.standard(built) == {"кришка": 6, "шайба": 1} and case.qty_per_unit == 0
    number = (await sets.row()).id
    known = await catalog.known(db_session, built.da_product.id)
    lists = {version: known.asked([(number, 2)], {number: version}) for version in (V1, V2)}
    parts = opened.parts
    washer = (await sets.part(built, "шайба")).id
    assert lists == {V1: {parts["кришка"]: 8, parts["корпус"]: 2}, V2: {parts["кришка"]: 12, washer: 2}}
    assert known.asked([(number, 2)], {}) == {opened.placeholder_id: 2}


async def test_the_part_it_became_stands_for_a_newer_one(sets):
    """Until the newer one is read nobody knows better, whoever takes it then."""
    await sets.take(file(SET), variant=SMALL)
    became = (await sets.loaded(кришка=4)).became
    for _ in range(2):
        built = await sets.take(file(SET, **NEWER), variant=SMALL)
        assert says(built) == {"at": V2, "is": "waits"} and await sets.kit(built) == {KEY: 1}
    opened = await sets.loaded(version=V2, кришка=6, шайба=1)
    assert (opened.placeholder_id, opened.became) == (None, became)
    assert await sets.standard(built) == {KEY: 6, "шайба": 1}


async def test_a_deleted_placeholder_is_not_made_again(sets, db_session):
    built = await sets.take(file(SET), variant=SMALL)
    part = await sets.part(built, KEY)
    await catalog.detach_part(db_session, part.id)
    await db_session.delete(part)
    await db_session.commit()
    opened = await sets.loaded(кришка=4, корпус=1)
    assert opened.changed and opened.placeholder_id is None and await sets.parts(built) == {}


# --- what is said later --------------------------------------------------------------


async def test_a_file_that_left_is_said_no_more(sets, db_session):
    listed = file("гак.stl"), file("гачок.stl", at=1)
    built = await sets.take(*listed, variant=SMALL)
    target, source = await sets.part(built, "гак.stl"), await sets.part(built, "гачок.stl")
    merge_parts(target, source)
    await catalog.repoint_part(db_session, source.id, target.id)
    target.qty_per_unit = 2
    await db_session.delete(source)
    await db_session.commit()

    left = await sets.take(listed[1], variant=SMALL)
    assert codes(left) == ["file_left"] and await sets.standard(left) == {"гак.stl": 1}
    more = await sets.take(file("гачок.stl", 2, at=1), variant=SMALL)
    assert await sets.standard(more) == await sets.kit(more) == {"гак.stl": 2}


async def test_a_file_that_left_and_came_back_is_still_ours(sets):
    await sets.take(file("гак.stl", 2), file("корпус.stl", at=1), variant=SMALL)
    await sets.take(file("корпус.stl", at=1), variant=SMALL)
    built = await sets.take(file("гак.stl", 3), file("корпус.stl", at=1), variant=SMALL)
    assert await sets.standard(built) == {"гак.stl": 3, "корпус.stl": 1} and codes(built) == []


async def test_a_deleted_part_comes_back_and_a_merged_one_is_the_target(sets, db_session):
    built = await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    lid, body = await sets.part(built, "кришка"), await sets.part(built, "корпус")
    await catalog.detach_part(db_session, lid.id)
    await db_session.delete(lid)
    await db_session.commit()
    again = await sets.take(file(SET), variant=SMALL)
    assert await sets.standard(again) == {"кришка": 4, "корпус": 1}
    assert (await sets.objects())["корпус"][0] == "корпус" and (await sets.part(again, "корпус")).id == body.id

    lid = await sets.part(again, "кришка")
    merge_parts(body, lid)
    await catalog.repoint_part(db_session, lid.id, body.id)
    await db_session.delete(lid)
    await db_session.commit()
    assert (await sets.objects())["кришка"][0] == "корпус"
    merged = await sets.take(file(SET), variant=SMALL)
    assert await sets.kit(merged) == {"корпус": 5} and list(await sets.parts(merged)) == [KEY, "корпус"]


async def test_a_deleted_product_is_made_of_the_parts_again(sets, db_session):
    first = await sets.take(file(SET), variant=SMALL)
    await sets.loaded(кришка=4, корпус=1)
    await catalog.detach_product(db_session, first.product.id)
    await db_session.delete(await db_session.get(Product, first.product.id))
    await db_session.commit()
    assert await sets.objects() == {} and (await sets.row()).contents
    built = await sets.take(file(SET), variant=SMALL)
    assert built.created and await sets.standard(built) == {"кришка": 4, "корпус": 1}
