"""A take of a product the Workshop has already: it goes into that one (spec drukarmy-orders, «Виріб, який уже є»).

PrintArmy's code is a SKU here, so the product it stands in is the one that was taken. What its person
made of it stays theirs: a new variant is added, a part under PrintArmy's file is the same part, and any
difference with a kit that was here before goes into the order's line. The same tests run on PostgreSQL
(``test_drukarmy_known_product_postgres.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy import select

from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyVariant
from backend.app.models.product import Product, ProductPart
from backend.app.models.product_variant import ProductVariantGroup
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.services import (
    drukarmy_catalog as catalog,
    line_composition,
    line_config,
    product_skus,
    product_variants,
)
from backend.app.services.part_print_params import own
from backend.app.services.product_gate import ProductBusy
from backend.tests.integration.test_drukarmy_catalog import Shop, codes, file, shop  # noqa: F401
from backend.tests.unit.test_drukarmy_reading import raw_option

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

LID, BOTTOM = "W1_DA_lid.stl", "W1_DA_bottom.stl"
FLASK_600, FLASK_1000 = "W1_DA_ur_600.stl", "W1_DA_ur_1000.stl"


def weight(value: str) -> list[dict]:
    return [raw_option("Вага (г)", value)]


def kit_of(flask: str) -> list[dict]:
    """What PrintArmy lists for a variant."""
    return [file(flask, at=5), file(LID, at=1), file(BOTTOM, at=2)]


@dataclass
class Farm:
    """A product its person made of the same files, saved from PrintArmy's site by hand."""

    db: object
    product: Product
    frag: int
    blast: int
    w600: int
    parts: dict[str, int]
    line: ProjectLine

    async def ordered(self) -> dict[str, int]:
        """What the order made before all this is printed from."""
        await self.db.refresh(self.line)
        parts = list(
            await self.db.scalars(
                select(ProductPart)
                .where(ProductPart.product_id == self.product.id)
                .execution_options(populate_existing=True)
            )
        )
        found = await line_composition.compositions_for_lines(self.db, [self.line], {self.product.id: parts})
        return {part.name: per for part, per in found[self.line.id]}

    async def as_it_was(self) -> dict[str, tuple]:
        """Every part its person made: its count and what it is bound to."""
        parts = await self.db.scalars(
            select(ProductPart)
            .where(ProductPart.id.in_(self.parts.values()))
            .order_by(ProductPart.id)
            .execution_options(populate_existing=True)
        )
        return {
            part.name: (part.qty_per_unit, sorted(link.option_id for link in part.option_links), part.own_counts)
            for part in parts
        }


async def part(db, product: Product, name: str, options=(), qty: int = 1, **more) -> ProductPart:
    key = name.lower()
    made = ProductPart(product_id=product.id, name=name, name_key=key, aliases=[key], qty_per_unit=qty, option_links=[])
    for field, value in more.items():
        setattr(made, field, value)
    db.add(made)
    await db.flush()
    if options:
        await product_variants.set_part_options(db, made, list(options))
    return made


async def handmade(db, *names: str, sku: str | None = "W1") -> Product:
    product = Product(name="Свій", description="мій опис", status="ready")
    db.add(product)
    await db.flush()
    for name in names:
        await part(db, product, name)
    if sku:
        await product_skus.set_base(db, product, sku)
    await db.commit()
    return product


@pytest.fixture
async def farm(db_session) -> Farm:
    db = db_session
    product = await handmade(db, sku=None)
    kind = await product_variants.create_group(db, product.id, "Тип", ["Уламково-фугасний", "Фугасний"])
    grams = await product_variants.create_group(db, product.id, "Вага", ["600"])
    frag, blast, w600 = kind.options[0].id, kind.options[1].id, grams.options[0].id
    parts = {
        "bottom": await part(db, product, f"3261585_{BOTTOM}", [frag]),
        "lid": await part(db, product, f"3388267_{LID}"),
        "flask": await part(db, product, f"3261565_{FLASK_600}", [frag, w600]),
    }
    await product_skus.create(db, product.id, "W1", [frag])
    order = Project(name="240 штук")
    db.add(order)
    await db.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=240)
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=None, counts=None, unsliced_ok=True)
    await db.commit()
    return Farm(db, product, frag, blast, w600, {name: made.id for name, made in parts.items()}, line)


def names(built) -> list[str]:
    return [known.library_name for known, _ in built.files]


# --- the farm's own case ---------------------------------------------------------------


async def test_a_new_variant_goes_into_the_product_that_has_the_sku(shop, farm, db_session):  # noqa: F811
    was, ordered = await farm.as_it_was(), await farm.ordered()
    built = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))

    assert built.product.id == farm.product.id and not built.created
    assert (built.product.name, built.product.description, built.product.status) == ("Свій", "мій опис", "ready")
    assert await shop.groups(built) == [
        ("Тип", ["Уламково-фугасний", "Фугасний"], "Уламково-фугасний"),
        ("Вага", ["600", "1000"], "600"),
    ]
    big = await shop.option(built, "1000")
    assert set(built.choices.values()) == {farm.frag, big}
    # The lids are the parts there were, and only the flask is new.
    parts = await shop.parts(built)
    assert len(parts) == 4
    flask = parts[FLASK_1000.lower()]
    assert sorted(link.option_id for link in flask.option_links) == sorted([farm.frag, big])
    assert {row.library_name: row.part_id for row, _ in built.files} == {
        FLASK_1000: flask.id,
        LID: farm.parts["lid"],
        BOTTOM: farm.parts["bottom"],
    }
    assert parts[f"3388267_{LID}".lower()].aliases == [f"3388267_{LID}".lower(), LID.lower()]
    assert await shop.kit(built) == {
        f"3261585_{BOTTOM}".lower(): 1,
        f"3388267_{LID}".lower(): 1,
        FLASK_1000.lower(): 1,
    }
    assert built.part_counts == {}
    assert built.notes == [{"code": "product_joined", "theirs": "W1"}, {"code": "part_new", "file": FLASK_1000}]
    assert await farm.as_it_was() == was and await farm.ordered() == ordered
    skus = (await product_skus.load(db_session, [farm.product.id]))[farm.product.id]
    assert [(row.sku, set(row.options)) for row in skus] == [("W1", {farm.frag})]


async def test_the_next_take_of_it_changes_nothing(shop, farm):  # noqa: F811
    first = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    before = await shop.rows()
    again = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    assert await shop.rows() == before
    assert (again.product.id, again.choices, again.part_counts, again.notes) == (
        first.product.id,
        first.choices,
        {},
        [],
    )


async def test_a_new_variant_is_brought_up_to_date_as_ours(shop, farm):  # noqa: F811
    await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    was = await farm.as_it_was()
    built = await shop.take(file(FLASK_1000, 2, at=5), file(LID, at=1), file(BOTTOM, at=2), options=weight("1000"))
    big = await shop.option(built, "1000")
    assert (await shop.parts(built))[FLASK_1000.lower()].own_counts == {big: 2}
    assert built.part_counts == {} and built.notes == []
    assert await farm.as_it_was() == was


# --- a variant its person has ------------------------------------------------------------


async def test_a_variant_that_is_there_is_taken_as_it_is(shop, farm):  # noqa: F811
    built = await shop.take(*kit_of(FLASK_600), options=weight("600"))
    assert (await shop.groups(built))[1] == ("Вага", ["600"], "600")
    assert set(built.choices.values()) == {farm.frag, farm.w600}
    assert len(await shop.parts(built)) == 3
    assert built.part_counts == {} and codes(built) == ["product_joined"]


async def test_a_difference_with_a_persons_variant_is_the_lines(shop, farm):  # noqa: F811
    was, ordered = await farm.as_it_was(), await farm.ordered()
    for screws in (4, 5):  # the second time PrintArmy changed its mind
        built = await shop.take(
            file(FLASK_600, 2, at=5), file(LID, at=1), file("screw.stl", screws, at=7), options=weight("600")
        )
        parts = await shop.parts(built)
        assert parts["screw.stl"].qty_per_unit == 0 and parts["screw.stl"].bound == {}
        assert built.part_counts == {
            farm.parts["flask"]: 2,
            farm.parts["bottom"]: 0,
            parts["screw.stl"].id: screws,
        }
        assert await shop.kit(built) == {
            f"3261565_{FLASK_600}".lower(): 2,
            f"3388267_{LID}".lower(): 1,
            "screw.stl": screws,
        }
        assert await farm.as_it_was() == was and await farm.ordered() == ordered
        if screws == 4:
            assert built.notes == [
                {"code": "product_joined", "theirs": "W1"},
                {"code": "part_new_zero", "file": "screw.stl", "theirs": 4},
                {"code": "count_kept", "file": FLASK_600, "ours": 1, "theirs": 2},
                {"code": "part_unlisted", "file": f"3261585_{BOTTOM}"},
            ]
        else:
            assert codes(built) == ["count_kept", "count_kept", "part_unlisted"]


async def test_a_new_file_of_a_persons_variant_is_the_part_of_the_next_new_one(shop, farm):  # noqa: F811
    """A part with 0 in the product is ours, and a variant of ours that has the file fills it."""
    await shop.take(*kit_of(FLASK_600), file("screw.stl", 4, at=7), options=weight("600"))
    built = await shop.take(*kit_of(FLASK_1000), file("screw.stl", 6, at=7), options=weight("1000"))
    screw = (await shop.parts(built))["screw.stl"]
    big = await shop.option(built, "1000")
    assert screw.qty_per_unit == 6 and big in {link.option_id for link in screw.option_links}
    assert (await shop.kit(built))["screw.stl"] == 6
    assert "screw.stl" not in await farm.ordered()


async def test_a_request_without_a_variant_takes_the_standard_ones(shop, farm):  # noqa: F811
    was = await farm.as_it_was()
    built = await shop.take(*kit_of(FLASK_600))
    assert built.choices.keys() and set(built.choices.values()) == {farm.frag}
    assert [name for name, _, _ in await shop.groups(built)] == ["Тип", "Вага"]
    assert built.da_variant is None and built.part_counts == {}
    assert await farm.as_it_was() == was


# --- where a variant goes ------------------------------------------------------------------


async def test_a_renamed_group_is_still_theirs(shop, farm, db_session):  # noqa: F811
    first = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    group = await db_session.scalar(select(ProductVariantGroup).where(ProductVariantGroup.name == "Вага"))
    group.name = "Маса"
    await db_session.commit()
    built = await shop.take(file("W1_DA_ur_1500.stl", at=9), file(LID, at=1), options=weight("1500"))
    assert (await shop.groups(built))[1] == ("Маса", ["600", "1000", "1500"], "600")
    assert built.choices.keys() == first.choices.keys()


async def test_another_trait_does_not_go_into_that_group(shop, farm):  # noqa: F811
    await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    built = await shop.take(*kit_of(FLASK_600), options=[raw_option("Колір", "чорний")])
    assert [name for name, _, _ in await shop.groups(built)] == ["Тип", "Вага", "Варіант"]


async def test_a_variant_stays_where_it_went(shop, farm):  # noqa: F811
    """A trait the product has no group for opens BamDude's own; a weight goes on going to the person's."""
    first = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    was = await shop.kit(first)
    await shop.take(*kit_of(FLASK_600), options=[raw_option("Колір", "чорний")])
    before = await shop.rows()
    again = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    assert (again.choices, again.part_counts, again.notes) == (first.choices, {}, [])
    assert await shop.rows() == before and await shop.kit(again) == was
    await shop.take(file("W1_DA_ur_1500.stl", at=9), file(LID, at=1), options=weight("1500"))
    white = await shop.take(*kit_of(FLASK_600), options=[raw_option("Колір", "білий")])
    assert [(name, made) for name, made, _ in (await shop.groups(white))[1:]] == [
        ("Вага", ["600", "1000", "1500"]),
        ("Варіант", ["Без варіанта", "чорний", "білий"]),
    ]


async def test_several_traits_do_not_take_the_persons_group_away(shop, farm):  # noqa: F811
    await shop.take(*kit_of(FLASK_600), options=[raw_option("Вага (г)", "600"), raw_option("Колір", "чорний")])
    built = await shop.take(*kit_of(FLASK_600), options=weight("600"))
    assert set(built.choices.values()) == {farm.frag, farm.w600}
    assert [(name, made) for name, made, _ in (await shop.groups(built))[1:]] == [
        ("Вага", ["600"]),
        ("Варіант", ["Без варіанта", "600, чорний"]),
    ]
    assert built.part_counts == {} and len(await shop.kit(built)) == 3


@pytest.mark.parametrize("gone", ["renamed", "deleted"])
async def test_the_combination_is_remembered_without_its_sku(shop, farm, db_session, gone):  # noqa: F811
    async def sku():
        return (await product_skus.load(db_session, [farm.product.id]))[farm.product.id][0]

    await product_skus.update(db_session, farm.product.id, (await sku()).id, sku="W1", option_ids=[farm.blast])
    await db_session.commit()
    listed = file(FLASK_1000, at=5), file(LID, at=1)
    first = await shop.take(*listed, options=weight("1000"))
    assert farm.blast in first.choices.values()
    if gone == "renamed":
        await product_skus.update(db_session, farm.product.id, (await sku()).id, sku="МІЙ-1", option_ids=[farm.blast])
    else:
        await product_skus.delete(db_session, farm.product.id, (await sku()).id)
    await db_session.commit()
    again = await shop.take(*listed, options=weight("1000"))
    assert (again.product.id, again.choices, again.notes) == (first.product.id, first.choices, [])
    # A combination its person moves the SKU to is the one from then on.
    if gone == "renamed":
        await product_skus.update(db_session, farm.product.id, (await sku()).id, sku="W1", option_ids=[farm.frag])
        await db_session.commit()
        moved = await shop.take(*listed, options=weight("1000"))
        assert farm.frag in moved.choices.values()


async def test_a_deleted_option_is_not_remembered(shop, farm, db_session):  # noqa: F811
    await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    known = select(DrukArmyProduct.sku_options)
    assert await db_session.scalar(known) == [farm.frag]
    await catalog.detach_options(db_session, [farm.frag])
    assert await db_session.scalar(known) == []


async def test_a_trait_the_sku_names_is_the_requests(shop, farm, db_session):  # noqa: F811
    """The SKU was put on the one weight its person knew of."""
    row = (await product_skus.load(db_session, [farm.product.id]))[farm.product.id][0]
    await product_skus.update(db_session, farm.product.id, row.id, sku="W1", option_ids=[farm.frag, farm.w600])
    await db_session.commit()
    built = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    big = await shop.option(built, "1000")
    assert set(built.choices.values()) == {farm.frag, big}
    assert built.part_counts == {}
    assert FLASK_1000.lower() in await shop.kit(built) and f"3261565_{FLASK_600}".lower() not in await shop.kit(built)


async def test_a_yes_or_no_finds_its_option(shop, db_session):  # noqa: F811
    product = await handmade(db_session, "корпус.stl")
    magnet = await product_variants.create_group(db_session, product.id, "Магніт", ["Ні", "Так"])
    await db_session.commit()
    built = await shop.take(file("корпус.stl"), options=[raw_option("Магніт", "true", "boolean")])
    assert built.choices == {magnet.id: magnet.options[1].id}
    assert (await shop.groups(built)) == [("Магніт", ["Ні", "Так"], "Ні")]


@pytest.mark.parametrize("variant", [("1000",), ("1000", "чорний")])
async def test_without_such_a_group_the_product_stays_the_standard(shop, db_session, variant):  # noqa: F811
    product = await handmade(db_session, "корпус.stl", "колба 600.stl")
    await part(db_session, product, "Гвинт М3", kind="purchased", qty=4)
    order = Project(name="Замовлення")
    db_session.add(order)
    await db_session.flush()
    line = ProjectLine(project_id=order.id, product_id=product.id, quantity=5)
    db_session.add(line)
    await db_session.flush()
    await line_config.seed_line(db_session, line, choices=None, counts=None)
    await db_session.commit()

    built = await shop.take(file("корпус.stl"), file("колба 1000.stl", at=1), variant=variant)
    name = ", ".join(variant)
    assert await shop.groups(built) == [("Варіант", ["Без варіанта", name], "Без варіанта")]
    assert await shop.kit(built) == {"корпус.stl": 1, "колба 1000.stl": 1, "гвинт м3": 4}
    assert built.part_counts == {} and codes(built) == ["product_joined", "part_new"]
    chosen = (await line_config.load_line_configs(db_session, [line.id]))[line.id].choices
    parts = (await shop.parts(built)).values()
    kit = line_composition.composition(list(parts), "product", set(chosen.values()), {})
    assert {made.name: per for made, per in kit} == {"корпус.stl": 1, "колба 600.stl": 1, "Гвинт М3": 4}

    # What stands for no variant is its person's: a later list without one is the line's.
    plain = await shop.take(file("корпус.stl", 2), file("колба 600.stl", at=3))
    assert plain.part_counts == {next(p.id for p in parts if p.name == "корпус.stl"): 2}


async def test_two_codes_are_two_combinations_of_one_product(shop, farm, db_session):  # noqa: F811
    await product_skus.create(db_session, farm.product.id, "W2", [farm.blast])
    await db_session.commit()
    first = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    other = await shop.take(file("W2_flask.stl", at=5), file(LID, at=1), options=weight("1000"), code="W2")
    assert other.product.id == first.product.id
    big = await shop.option(first, "1000")
    assert (set(first.choices.values()), set(other.choices.values())) == ({farm.frag, big}, {farm.blast, big})
    assert await shop.kit(other) == {f"3388267_{LID}".lower(): 1, "w2_flask.stl": 1}
    assert FLASK_1000.lower() in await shop.kit(first) and "w2_flask.stl" not in await shop.kit(first)


async def test_a_variant_made_for_one_code_is_filled_for_the_other(shop, farm, db_session):  # noqa: F811
    await product_skus.create(db_session, farm.product.id, "W2", [farm.blast])
    await db_session.commit()
    first = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    listed = file("W2_flask.stl", 2, at=5), file(LID, at=1)
    other = await shop.take(*listed, options=weight("1000"), code="W2")
    assert codes(other) == ["product_joined", "part_new"]
    assert other.part_counts == {} and (await shop.standard(other))["w2_flask.stl"] == 2
    for rows, code, built in ((listed, "W2", other), (kit_of(FLASK_1000), "W1", first)):
        again = await shop.take(*rows, options=weight("1000"), code=code)
        assert (again.choices, again.part_counts, again.notes) == (built.choices, {}, [])


async def test_a_code_takes_into_a_shared_variant_only_what_is_its_own(shop, farm, db_session):  # noqa: F811
    """A part put into the weight of 1000 for one type would be in the other type's 1000 as well."""
    await product_skus.create(db_session, farm.product.id, "W2", [farm.blast])
    await part(db_session, farm.product, "гвинт.stl", [farm.w600])
    await part(db_session, farm.product, "гак.stl", [farm.blast, farm.w600])
    await db_session.commit()
    first = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    was = await shop.standard(first)
    other = await shop.take(
        file(LID, at=1), file("гвинт.stl", 3, at=2), file("гак.stl", 2, at=3), options=weight("1000"), code="W2"
    )
    parts = await shop.parts(other)
    assert other.part_counts == {parts["гвинт.stl"].id: 3}
    assert await shop.standard(other) == {f"3388267_{LID}".lower(): 1, "гак.stl": 2}
    assert await shop.standard(first) == was


async def test_a_card_with_two_codes_gets_two_kits(shop, db_session):  # noqa: F811
    product = await handmade(db_session, sku=None)
    kind = await product_variants.create_group(db_session, product.id, "Тип", ["А", "Б"])
    for sku, option in zip(("W1", "W2"), kind.options, strict=True):
        await product_skus.create(db_session, product.id, sku, [option.id])
    await db_session.commit()
    one = await shop.take(file("а.stl", 2))
    two = await shop.take(file("б.stl", 3), code="W2")
    assert one.product.id == two.product.id == product.id
    assert await shop.standard(one) == {"а.stl": 2} and await shop.standard(two) == {"б.stl": 3}
    assert one.part_counts == two.part_counts == {}
    assert (await shop.take(file("а.stl", 2))).notes == []


@pytest.mark.parametrize("named", [False, True])
async def test_a_kit_is_written_for_the_combination_taken_alone(shop, db_session, named):  # noqa: F811
    """Nothing printed stands under the standard options, and the person's other ones have parts."""
    product = await handmade(db_session, sku=None if named else "W1")
    kind = await product_variants.create_group(db_session, product.id, "Тип", ["А", "Б"])
    size = await product_variants.create_group(db_session, product.id, "Вага", ["600", "800"])
    (a, b), (small, large) = ([option.id for option in group.options] for group in (kind, size))
    if named:
        await product_skus.create(db_session, product.id, "W1", [a])
    for name, options in (("мій.stl", [b]), ("твій.stl", [a, large])):
        await part(db_session, product, name, options)
    await db_session.commit()
    built = await shop.take(file("а.stl", 2), file("гвинт.stl", 4, at=1))
    parts = list((await shop.parts(built)).values())

    def kit(*options):
        return {made.name_key: per for made, per in line_composition.composition(parts, "product", set(options), {})}

    assert built.part_counts == {} and kit(a, small) == {"а.stl": 2, "гвинт.stl": 4}
    assert (kit(a, large), kit(b, small), kit(b, large)) == ({"твій.stl": 1}, {"мій.stl": 1}, {"мій.stl": 1})


@pytest.mark.parametrize("variant", [None, "1000"])
@pytest.mark.parametrize("plain_first", [False, True])
async def test_a_code_of_the_whole_product_and_one_of_a_combination(shop, db_session, plain_first, variant):  # noqa: F811
    product = await handmade(db_session)
    kind = await product_variants.create_group(db_session, product.id, "Тип", ["А", "Б"])
    await product_variants.create_group(db_session, product.id, "Вага", ["600"])
    await product_skus.create(db_session, product.id, "W2", [kind.options[1].id])
    await db_session.commit()
    codes_of = {"W1": file("а.stl", 2), "W2": file("б.stl", 3)}
    for code in sorted(codes_of, reverse=not plain_first):
        await shop.take(codes_of[code], options=variant and weight(variant), code=code)
    built = await shop.take(codes_of["W1"], options=variant and weight(variant))
    assert built.part_counts == {} and await shop.standard(built) == {"а.stl": 2}
    # Taken first, the code of the whole product has its parts of a new weight in every type.
    other = await shop.take(codes_of["W2"], options=variant and weight(variant), code="W2")
    assert await shop.kit(other) == {"б.stl": 3}
    if not (plain_first and variant):
        assert other.part_counts == {}


async def test_a_part_of_another_combination_is_named_and_counted_in_the_line(shop, db_session):  # noqa: F811
    product = await handmade(db_session, sku=None)
    kind = await product_variants.create_group(db_session, product.id, "Тип", ["А", "Б"])
    for sku, option in zip(("W1", "W2"), kind.options, strict=True):
        await product_skus.create(db_session, product.id, sku, [option.id])
    await db_session.commit()
    await shop.take(file("кришка.stl"))
    built = await shop.take(file("кришка.stl"), file("б.stl", 3, at=1), code="W2")
    assert await shop.kit(built) == {"кришка.stl": 1, "б.stl": 3}
    assert await shop.standard(built) == {"б.stl": 3}
    assert {"code": "count_kept", "file": "кришка.stl", "ours": 0, "theirs": 1} in built.notes


async def test_a_variants_sku_stands_on_the_whole_combination(shop, farm, db_session):  # noqa: F811
    built = await shop.take(*kit_of(FLASK_1000), options=weight("1000"), sku="W1-1000")
    rows = (await product_skus.load(db_session, [farm.product.id]))[farm.product.id]
    assert {(row.sku, row.options) for row in rows} == {
        ("W1", frozenset({farm.frag})),
        ("W1-1000", frozenset(built.choices.values())),
    }


# --- which part a file is ------------------------------------------------------------------


@pytest.mark.parametrize("mine", ["корпус.stl", "3388267_корпус.stl", "Корпус.STL", "3388267_корпус", "корпус"])
async def test_a_part_is_known_by_the_files_name(shop, db_session, mine):  # noqa: F811
    product = await handmade(db_session, mine)
    built = await shop.take(file("корпус.stl"))
    ((key, known),) = (await shop.parts(built)).items()
    assert (known.product_id, key, known.name) == (product.id, mine.lower(), mine)
    assert names(built) == ["корпус.stl"] and "корпус.stl" in known.aliases
    assert built.part_counts == {} and codes(built) == ["product_joined"]


@pytest.mark.parametrize("mine", ["600_корпус.stl", "корпус 2.step", "мій корпус.stl"])
async def test_a_name_that_only_looks_alike_is_another_part(shop, db_session, mine):  # noqa: F811
    await handmade(db_session, mine)
    built = await shop.take(file("корпус.stl"))
    assert len(await shop.parts(built)) == 2
    assert await shop.kit(built) == {"корпус.stl": 1}
    assert codes(built) == ["product_joined", "part_new_zero", "part_unlisted"]


async def test_of_two_that_fit_none_is_guessed(shop, db_session):  # noqa: F811
    await handmade(db_session, "3388267_корпус.stl", "3388268_корпус.stl")
    built = await shop.take(file("корпус.stl"))
    assert len(await shop.parts(built)) == 3 and await shop.kit(built) == {"корпус.stl": 1}


async def test_a_part_answers_to_one_file(shop, db_session):  # noqa: F811
    await handmade(db_session, "корпус.stl")
    built = await shop.take(file("корпус.stl"), file("корпус.stl", 2, at=1))
    assert names(built) == ["корпус.stl", "корпус 2.stl"]
    assert await shop.kit(built) == {"корпус.stl": 1, "корпус 2.stl": 2}


async def test_a_part_of_another_variant_is_named_when_it_joins(shop, farm, db_session):  # noqa: F811
    """One name is all that says it is the same model, so its person is told."""
    await part(db_session, farm.product, "насадка.stl", [farm.frag, farm.w600])
    await db_session.commit()
    listed = *kit_of(FLASK_1000), file("насадка.stl", at=7)
    built = await shop.take(*listed, options=weight("1000"))
    assert built.part_counts == {} and "насадка.stl" in await shop.kit(built)
    assert built.notes[1:] == [{"code": "part_new", "file": FLASK_1000}, {"code": "part_joined", "file": "насадка.stl"}]
    assert (await shop.take(*listed, options=weight("1000"))).notes == []


async def test_a_part_a_person_does_not_count_is_not_asked_for(shop, db_session):  # noqa: F811
    product = await handmade(db_session, "корпус.stl")
    await part(db_session, product, "кубик.stl", qty=0, ignored=True)
    await db_session.commit()
    built = await shop.take(file("корпус.stl"), file("кубик.stl", at=1))
    assert built.part_counts == {}
    assert built.notes[1:] == [{"code": "count_kept", "file": "кубик.stl", "ours": 0, "theirs": 1}]


async def test_print_parameters_are_filled_and_a_persons_kept(shop, db_session):  # noqa: F811
    product = await handmade(db_session, "корпус.stl")
    await part(db_session, product, "кришка.stl", print_params={"wall_loops": 6})
    await db_session.commit()
    built = await shop.take(file("корпус.stl", wall_lines_count="3"), file("кришка.stl", at=1, wall_lines_count="3"))
    parts = await shop.parts(built)
    assert parts["корпус.stl"].print_params["wall_loops"] == 3
    assert own(parts["кришка.stl"].print_params) == {"wall_loops": 6}


async def test_an_archive_may_hold_the_parts_that_are_not_listed(shop, db_session):  # noqa: F811
    await handmade(db_session, "корпус.stl", "кришка.stl")
    built = await shop.take(file("корпус.stl"), file("решта.zip", at=1))
    assert await shop.kit(built) == {"корпус.stl": 1, "кришка.stl": 1}
    assert codes(built) == ["product_joined", "file_not_printable"]


async def test_a_product_that_was_only_a_card_is_filled(shop, db_session):  # noqa: F811
    product = await handmade(db_session)
    built = await shop.take(file("корпус.stl", 2), file("кришка.stl", at=1))
    assert built.product.id == product.id
    assert await shop.standard(built) == {"корпус.stl": 2, "кришка.stl": 1}


# --- another product all the same ------------------------------------------------------------


async def test_a_separate_product_when_asked_and_from_then_on(shop, farm, db_session):  # noqa: F811
    built = await shop.take(*kit_of(FLASK_1000), options=weight("1000"), separate=True)
    assert built.created and built.product.id != farm.product.id and built.product.sku is None
    assert built.notes == [{"code": "sku_taken", "theirs": "W1"}]
    assert len(await shop.parts(built)) == 3
    again = await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    assert again.product.id == built.product.id and not again.created


async def test_what_the_page_says_before_a_take(shop, farm, db_session):  # noqa: F811
    async def said(code: str):
        found = await catalog.known_product(db_session, code)
        return found and (found.id, found.name, found.linked)

    assert await said("w1") == (farm.product.id, "Свій", False)
    assert await said("W3") is None
    await shop.take(*kit_of(FLASK_1000), options=weight("1000"))
    assert await said("W1") == (farm.product.id, "Свій", True)


async def test_a_deleted_product_is_not_the_one(shop, farm, db_session):  # noqa: F811
    """Its rows here forget whose variants they were."""
    await shop.take(*kit_of(FLASK_600), options=weight("600"))
    await catalog.detach_product(db_session, farm.product.id)
    await db_session.flush()
    row = (await product_skus.load(db_session, [farm.product.id]))[farm.product.id][0]
    await product_skus.delete(db_session, farm.product.id, row.id)
    await db_session.commit()
    built = await shop.take(*kit_of(FLASK_600), options=weight("600"))
    assert built.created and await shop.groups(built) == [("Варіант", ["600"], "600")]
    assert await shop.standard(built) == {FLASK_600.lower(): 1, LID.lower(): 1, BOTTOM.lower(): 1}
    flags = await db_session.execute(select(DrukArmyProduct.adopted, DrukArmyVariant.adopted))
    assert flags.all() == [(False, False)]


# --- a variant that is in the code's own group ------------------------------------------


async def test_a_variant_named_by_hand_in_the_codes_own_group_is_taken(shop, db_session):  # noqa: F811
    first = await shop.take(file(FLASK_1000, at=5), file(LID, at=1), options=weight("1000"))
    group = next(iter(first.choices))
    await product_variants.add_option(db_session, first.product.id, group, "600")
    await db_session.commit()
    built = await shop.take(file(FLASK_600, at=6), file(LID, at=1), options=weight("600"))
    assert (await shop.groups(built))[0][1] == ["1000", "600"]
    assert built.choices == {group: await shop.option(built, "600")}
    assert built.da_variant.adopted
    # Its kit is the person's, and the line has PrintArmy's.
    assert await shop.standard(built) == {}
    assert await shop.kit(built) == {FLASK_600.lower(): 1, LID.lower(): 1}


async def test_an_option_that_is_another_variant_of_the_code_is_not_taken_by_name(shop, db_session):  # noqa: F811
    first = await shop.take(file(FLASK_600, at=5), options=weight("600"))
    option = first.product and (await product_variants.groups(db_session, first.product.id))[0].options[0]
    option.name = "1000"
    await db_session.commit()
    built = await shop.take(file(FLASK_1000, at=6), options=weight("1000"))
    assert (await shop.groups(built))[0][1] == ["1000", "1000 2"]
    assert built.choices != first.choices and not built.da_variant.adopted


async def test_a_sku_written_down_meanwhile_is_another_try(shop, farm, monkeypatch):  # noqa: F811
    """The product got the code between the two questions. Its gate would come after the code's row, and whoever
    merges or deletes it takes the two the other way about: on PostgreSQL each would wait for the other."""
    found, asked = catalog._with_sku, []

    async def later(db, code):
        asked.append(code)
        return None if len(asked) == 1 else await found(db, code)

    monkeypatch.setattr(catalog, "_with_sku", later)
    with pytest.raises(ProductBusy):
        await shop.take(*kit_of(FLASK_600))
    await shop.db.rollback()
    built = await shop.take(*kit_of(FLASK_600))
    assert built.product.id == farm.product.id


async def test_a_request_without_a_variant_goes_where_it_went(shop, farm, db_session):  # noqa: F811
    """What stood for no variant is an option of a person's group, as after a merge."""
    await shop.take(*kit_of(FLASK_600))
    code = await db_session.scalar(select(DrukArmyProduct))
    db_session.add(DrukArmyVariant(da_product_id=code.id, set_key="", option_id=farm.blast, adopted=True))
    await db_session.commit()
    built = await shop.take(*kit_of(FLASK_600))
    assert built.choices.keys() and set(built.choices.values()) == {farm.blast}
    assert built.da_variant is None and code.group_id is None
