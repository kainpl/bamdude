"""PrintArmy's codes of two products that became one (spec workshop-product-merge, «ДрукАрмія»).

The next take of either code goes into the first product and finds there what the last one left: its variant,
its parts, its combination. The numbers of the takes themselves are in ``test_product_merge_takes.py``. The
same tests run on PostgreSQL (``test_product_merge_drukarmy_postgres.py``).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.app.models.drukarmy import DrukArmyFilePart, DrukArmyProduct, DrukArmyProductFile, DrukArmyVariant
from backend.app.models.product import ProductPart
from backend.app.services import drukarmy_catalog, product_skus, product_variants
from backend.app.services.library_file_preparation import Held
from backend.tests.integration.test_drukarmy_catalog import codes, file, shop  # noqa: F401
from backend.tests.integration.test_drukarmy_known_product import (  # noqa: F401
    BOTTOM,
    FLASK_600,
    FLASK_1000,
    LID,
    farm,
    handmade,
    kit_of,
    weight,
)
from backend.tests.integration.test_product_merge import broken, merge
from backend.tests.integration.test_product_merge_api import FRAG, twins  # noqa: F401
from backend.tests.integration.test_product_merge_orders import line_kit

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

OTHER = "W9"  # a code of the first product


async def code_of(db, code: str) -> DrukArmyProduct:
    found = select(DrukArmyProduct).where(DrukArmyProduct.code == code)
    return await db.scalar(found.execution_options(populate_existing=True))


async def variant_of(db, code: str) -> DrukArmyVariant:
    """The only variant of a code."""
    found = select(DrukArmyVariant).where(DrukArmyVariant.da_product_id == (await code_of(db, code)).id)
    return (await db.scalars(found.execution_options(populate_existing=True))).one()


async def files_of(db, code: str) -> dict[str, int]:
    found = select(DrukArmyProductFile).where(DrukArmyProductFile.da_product_id == (await code_of(db, code)).id)
    return {row.da_name: row.part_id for row in await db.scalars(found.execution_options(populate_existing=True))}


async def test_the_next_take_goes_into_the_first(twins, shop):  # noqa: F811
    db, frag, ours = twins.db, twins.farm.frag, twins.farm.parts
    choices = twins.farm.product.id, {twins.kind: frag, twins.grams: twins.w1000}
    await merge(db, twins.first, twins.second)
    assert await broken(db) == []
    code = await code_of(db, "W1")
    assert (code.product_id, code.group_id, code.adopted, code.sku_options) == (twins.first, None, True, [frag])
    variant = await variant_of(db, "W1")
    assert (variant.option_id, variant.adopted) == (twins.w1000, False)  # it came with the code: still BamDude's
    assert await files_of(db, "W1") == {
        FLASK_1000: twins.theirs["flask"],
        LID: ours["lid"],
        BOTTOM: ours["bottom"],
    }

    before, was = await shop.rows(), await twins.farm.as_it_was()
    again = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    assert (again.product.id, again.choices, again.part_counts, again.notes) == (*choices, {}, [])
    assert await shop.rows() == before and await twins.farm.as_it_was() == was
    screws = {"purchased:гвинт м3": 4}  # what only the first had goes into the second's variant by default
    kit = await shop.kit(again)
    assert sorted((kit | screws).items()) == sorted(kit.items()) and sum(kit.values()) == 3 + 4
    assert sum((await line_kit(db, twins.line.id)).values()) == 3

    more = await shop.take(file("W1_DA_ur_800.stl", at=9), file(LID, at=1), file(BOTTOM, at=2), options=weight("800"))
    assert more.product.id == twins.first and more.part_counts == {}
    assert (await shop.groups(more))[1] == ("Вага", ["600", "1000", "800"], "600")
    w800 = await shop.option(more, "800")
    flask = (await shop.parts(more))["w1_da_ur_800.stl"]
    assert {link.option_id for link in flask.option_links} == {frag, w800}
    assert more.choices == {twins.kind: frag, twins.grams: w800} and codes(more) == ["part_new"]
    assert await twins.farm.as_it_was() == was


async def test_two_codes_in_one_product(twins, shop):  # noqa: F811
    db, blast = twins.db, twins.farm.blast
    await product_skus.create(db, twins.first, OTHER, [blast])
    await db.commit()
    six = {"options": weight("600"), "code": OTHER}
    was = await shop.take(*kit_of(FLASK_600), **six)
    assert was.product.id == twins.first and blast in was.choices.values()
    kit = await shop.kit(was)
    await merge(db, twins.first, twins.second)
    other = await code_of(db, OTHER)
    assert (other.product_id, other.adopted, other.sku_options) == (twins.first, True, [blast])

    before, parts = await shop.rows(), await twins.farm.as_it_was()
    for _ in range(2):  # one after the other, each as the last time
        theirs = await shop.take(*kit_of(FLASK_600), **six)
        assert (theirs.choices, theirs.part_counts) == (was.choices, was.part_counts)
        assert await shop.kit(theirs) == kit
        ours = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
        assert (ours.choices[twins.kind], ours.choices[twins.grams]) == (twins.farm.frag, twins.w1000)
        assert (ours.part_counts, ours.notes) == ({}, [])
    assert await shop.rows() == before and await twins.farm.as_it_was() == parts


@pytest.mark.parametrize("whose", ["a person's", "BamDude's"])
async def test_a_variant_that_was_the_firsts(twins, shop, whose):  # noqa: F811
    """A person's is not brought up to date; one BamDude made for another code of the first is nobody's."""
    db, option, flask = twins.db, twins.farm.w600, twins.farm.parts["flask"]
    if whose == "BamDude's":
        await product_skus.create(db, twins.first, OTHER, [twins.farm.blast])
        await db.commit()
        made = await shop.take(file("W1_DA_ur_1500.stl", at=9), file(LID, at=1), options=weight("1500"), code=OTHER)
        option, flask = await shop.option(made, "1500"), (await shop.parts(made))["w1_da_ur_1500.stl"].id
    same = {"options": {twins.w1000: {"to": option}}, "parts": {twins.theirs["flask"]: flask}}
    await merge(db, twins.first, twins.second, **same)
    assert await broken(db) == []
    variant = await variant_of(db, "W1")
    assert (variant.option_id, variant.adopted) == (option, whose == "a person's")
    assert (await files_of(db, "W1"))[FLASK_1000] == flask
    if whose != "a person's":
        return

    was = await twins.farm.as_it_was()
    listed = file(FLASK_1000, 2, at=5), file(LID, at=1), file(BOTTOM, at=2)
    built = await shop.take(*listed, options=weight("1000"))
    assert (built.product.id, built.choices[twins.grams]) == (twins.first, option)
    assert built.part_counts == {flask: 2} and codes(built) == ["count_kept"]
    assert await twins.farm.as_it_was() == was


async def test_a_group_that_moved_is_still_the_codes(shop, db_session):  # noqa: F811
    """A product without variants takes the second's own group, and the code goes on in it."""
    db = db_session
    first = await handmade(db, "case.stl")
    built = await shop.take(file("lid.stl", at=1), options=weight("600"), separate=True)
    group = (await product_variants.groups(db, built.product.id))[0]
    lid = (await shop.parts(built))["lid.stl"].id
    alone = {part.id: False for part in await db.scalars(select(ProductPart).where(ProductPart.product_id == first.id))}
    await merge(
        db, first.id, built.product.id, first_as={group.id: {"name": "без ваги"}}, parts={lid: None}, first_only=alone
    )
    code = await code_of(db, "W1")
    assert (code.product_id, code.group_id, code.sku_options) == (first.id, group.id, [])
    more = await shop.take(file("lid.stl", at=1), options=weight("800"))
    ((name, options, standard),) = await shop.groups(more)
    assert (more.product.id, name, sorted(options), standard) == (
        first.id,
        group.name,
        ["600", "800", "без ваги"],
        "без ваги",
    )
    assert more.part_counts == {} and await shop.kit(more) == {"lid.stl": 1}


async def test_the_codes_of_the_first_stand_on_what_it_became(shop, db_session):  # noqa: F811
    """The first had only PrintArmy's take without a variant; now it is an option of a group of the second."""
    db = db_session
    first = await shop.take(file("case.stl", at=1), code=OTHER)
    second = await shop.take(file("lid.stl", at=1), options=weight("600"))
    group = (await product_variants.groups(db, second.product.id))[0]
    lid = (await shop.parts(second))["lid.stl"].id
    case = (await shop.parts(first))["case.stl"].id
    await merge(
        db,
        first.product.id,
        second.product.id,
        first_as={group.id: {"name": "без ваги"}},
        parts={lid: None},
        first_only={case: False},
    )
    (now,) = await product_variants.groups(db, first.product.id)
    plain = next(option.id for option in now.options if option.name == "без ваги")
    code = await code_of(db, OTHER)
    assert (code.adopted, code.group_id, code.sku_options) == (True, None, [plain])
    again = await shop.take(file("case.stl", at=1), code=OTHER)
    assert (again.product.id, again.part_counts, again.notes) == (first.product.id, {}, [])
    assert await shop.kit(again) == {"case.stl": 1}
    theirs = await shop.take(file("lid.stl", at=1), options=weight("600"))
    assert (theirs.product.id, theirs.part_counts, theirs.notes) == (first.product.id, {}, [])
    assert await shop.kit(theirs) == {"lid.stl": 1}


async def test_two_products_merged_carry_the_objects(shop, db_session):  # noqa: F811
    """What stands on the plates of a ready 3MF is said of the first's parts from then on."""
    db, ready = db_session, file("набір.3mf", at=1)
    first = await handmade(db, "кришка", "case.stl")
    kinds = await product_variants.create_group(db, first.id, "Вага", ["600"])
    await db.commit()
    built = await shop.take(ready, options=weight("600"), separate=True)
    row = (await db.scalars(select(DrukArmyProductFile))).one()
    held = [Held("кришка", "Кришка", 4), Held("корпус", "Корпус", 1)]
    await drukarmy_catalog.keep_contents(db, row.id, "2026-05-02T10:00:00", held)
    await drukarmy_catalog.open_up(db, row.id, "2026-05-02T10:00:00")
    await db.commit()
    theirs = await shop.parts(built)
    ours = {
        part.name_key: part.id
        for part in await db.scalars(select(ProductPart).where(ProductPart.product_id == first.id))
    }
    (group,) = await product_variants.groups(db, built.product.id)
    await merge(
        db,
        first.id,
        built.product.id,
        groups={group.id: {"to": kinds.id}},
        parts={theirs["кришка"].id: ours["кришка"], theirs["корпус"].id: None, theirs["набір.3mf"].id: None},
    )
    assert await broken(db) == []
    objects = await db.scalars(select(DrukArmyFilePart).execution_options(populate_existing=True))
    assert {one.key: one.part_id for one in objects} == {"кришка": ours["кришка"], "корпус": theirs["корпус"].id}
    again = await shop.take(ready, options=weight("600"))
    assert again.product.id == first.id
    assert {key: qty for key, qty in (await shop.kit(again)).items() if key != "case.stl"} == {"кришка": 4, "корпус": 1}
