"""PrintArmy's product as a product of the Workshop: its variants, parts, counts and print parameters.

Spec drukarmy-orders §3. What a take asks for is one kit, and it is checked as one: the product's own
count, the option's, and what is left for the order's line together always give PrintArmy's list,
while what a person changed in the product stays theirs. The same tests run on PostgreSQL
(``test_drukarmy_catalog_postgres.py``).
"""

from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import func, select

from backend.app.core.database import Base
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyVariant
from backend.app.models.product import Product, ProductPart, ProductSku
from backend.app.models.product_variant import ProductPartOption, ProductVariantGroup, ProductVariantOption
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.schemas.drukarmy import DrukArmyText
from backend.app.schemas.product import PartPrintParamsIn
from backend.app.services import drukarmy_catalog as catalog, line_composition, product_skus, product_variants
from backend.app.services.drukarmy_reading import spec_files, take_facts
from backend.app.services.part_print_params import by_person, own
from backend.tests.unit.test_drukarmy_reading import raw_option, row, take

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

BIG = ("1200", "чорний")
SMALL = ("600", "чорний")
_TABLES = (
    DrukArmyProduct,
    DrukArmyVariant,
    DrukArmyProductFile,
    Product,
    ProductPart,
    ProductPartOption,
    ProductSku,
    ProductVariantGroup,
    ProductVariantOption,
)


def of(values: tuple[str, ...]) -> list[dict]:
    names = ("Розмір", "Колір")
    return [raw_option(name, value) for name, value in zip(names, values, strict=False)]


def file(name: str, qty: int | None = 1, at: int = 0, **changes) -> dict:
    """A file DrukArmy made ``at`` that minute; its shown name is its own unless one is given."""
    title = changes.pop("title", name.rpartition(".")[0])
    made = row(name, quantity=qty, created_at=f"2026-05-01T10:{at:02}:00Z", **changes)
    return {**made, "name": title, "name_uk": title, "name_en": None}


class Shop:
    """Takes a request and reads the product as it stands afterwards."""

    def __init__(self, db):
        self.db = db

    async def take(
        self,
        *rows,
        variant: tuple[str, ...] | None = None,
        sku: str | None = None,
        options=None,
        separate=False,
        user_id=None,
        **more,
    ):
        options = of(variant) if variant else options
        raw = take(options=options, product={"code": "W1", **more})
        if options:
            raw["request"]["product_variant"]["sku"] = sku
        facts = take_facts(raw)
        built = await catalog.build(
            self.db, facts, spec_files(list(rows), facts, None), "uk", separate_product=separate, user_id=user_id
        )
        await self.db.commit()
        return built

    async def parts(self, built) -> dict[str, ProductPart]:
        """By key, as the database has them."""
        found = await self.db.scalars(
            select(ProductPart)
            .where(ProductPart.product_id == built.product.id)
            .order_by(ProductPart.sort_order)
            .execution_options(populate_existing=True)
        )
        return {part.name_key: part for part in found}

    async def groups(self, built) -> list[tuple[str, list[str], str]]:
        """Each group's name, its options and the standard one."""
        return [
            (
                group.name,
                [o.name for o in group.options],
                next(o.name for o in group.options if o.id == group.default_option_id),
            )
            for group in await product_variants.groups(self.db, built.product.id)
        ]

    async def option(self, built, name: str) -> int:
        found = await product_variants.groups(self.db, built.product.id)
        return next(o.id for group in found for o in group.options if o.name == name)

    async def kit(self, built, *, counts: dict[int, int] | None = None) -> dict[str, int]:
        """What one unit of the order's line is made of."""
        standard = (await line_composition.default_options(self.db, [built.product.id]))[built.product.id]
        chosen = set({**standard, **built.choices}.values())
        made = line_composition.composition(
            list((await self.parts(built)).values()),
            "product",
            chosen,
            built.part_counts if counts is None else counts,
        )
        return {part.name_key: per for part, per in made}

    async def standard(self, built) -> dict[str, int]:
        """The same with nothing changed on the line."""
        return await self.kit(built, counts={})

    async def rows(self) -> list[int]:
        return [await self.db.scalar(select(func.count()).select_from(model)) for model in _TABLES]

    async def files(self) -> list[DrukArmyProductFile]:
        return list(
            await self.db.scalars(
                select(DrukArmyProductFile).order_by(DrukArmyProductFile.id).execution_options(populate_existing=True)
            )
        )


@pytest.fixture
def shop(db_session):
    return Shop(db_session)


def codes(built) -> list[str]:
    return [note["code"] for note in built.notes]


# --- the product -------------------------------------------------------------------


async def test_a_product_is_made_as_a_draft(shop):
    built = await shop.take(file("корпус.stl", 2), file("кришка.stl", at=1))
    product = built.product
    assert built.created and built.da_variant is None and built.choices == {} and built.part_counts == {}
    assert (product.name, product.status, product.origin, product.sku) == ("Корпус", "draft", "catalog", "W1")
    assert await shop.groups(built) == []
    assert await shop.standard(built) == {"корпус.stl": 2, "кришка.stl": 1}
    part = (await shop.parts(built))["корпус.stl"]
    assert (part.name, part.kind, part.aliases, part.auto) == ("корпус", "printed", ["корпус.stl"], True)
    assert part.print_params["source"]["from"] == "drukarmy"
    assert built.notes == []
    assert [(known.library_name, listed.da_name) for known, listed in built.files] == [
        ("корпус.stl", "корпус.stl"),
        ("кришка.stl", "кришка.stl"),
    ]


async def test_the_description_is_stored_without_markup(shop):
    built = await shop.take(
        file("a.stl"), description_uk="<p>Міцний&nbsp;<b>корпус</b></p><script>alert(1)</script>", description_en=None
    )
    assert built.product.description == "Міцний корпус\nalert(1)"


async def test_taking_the_same_again_changes_nothing(shop):
    listed = file("корпус.stl", 2), file("кришка.stl", at=1), file("інструкція.pdf", at=2)
    first = await shop.take(*listed, variant=SMALL, sku="W1-600")
    before, params = await shop.rows(), (await shop.parts(first))["корпус.stl"].print_params
    again = await shop.take(*listed, variant=SMALL, sku="W1-600")
    assert await shop.rows() == before
    assert not again.created
    assert (again.product.id, again.da_variant.id) == (first.product.id, first.da_variant.id)
    assert (again.choices, again.part_counts) == (first.choices, {})
    assert (await shop.parts(again))["корпус.stl"].print_params == params
    assert codes(again) == ["file_not_printable"]


# --- the variant ---------------------------------------------------------------------


async def test_the_first_variant_is_the_standard(shop):
    built = await shop.take(file("корпус.stl", 2), variant=SMALL)
    assert await shop.groups(built) == [("Варіант", ["600, чорний"], "600, чорний")]
    option = await shop.option(built, "600, чорний")
    assert list(built.choices.values()) == [option] and built.part_counts == {}
    part = (await shop.parts(built))["корпус.stl"]
    assert (list(part.bound.values()), part.own_counts) == ([frozenset({option})], {})
    assert built.da_variant.option_id == option


async def test_a_variant_of_a_product_that_had_none(shop, db_session):
    plain = await shop.take(file("корпус.stl", 2), file("кришка.stl", at=1))
    db_session.add(ProductPart(product_id=plain.product.id, name="Гвинт", name_key="гвинт.stl", aliases=["гвинт.stl"]))
    await db_session.commit()

    built = await shop.take(file("корпус.stl", 2), file("ніжка.stl", 4, at=2), variant=SMALL)
    assert await shop.groups(built) == [("Варіант", ["Без варіанта", "600, чорний"], "Без варіанта")]
    assert await shop.kit(built) == {"корпус.stl": 2, "ніжка.stl": 4, "гвинт.stl": 1}
    assert built.part_counts == {}
    # The product as it was is what stands for no variant; a person's own part is in every one.
    assert await shop.standard(plain) == {"корпус.stl": 2, "кришка.stl": 1, "гвинт.stl": 1}
    assert (await shop.parts(built))["гвинт.stl"].bound == {}


async def test_a_known_variant_keeps_its_option(shop, db_session):
    first = await shop.take(file("корпус.stl"), variant=SMALL)
    option = await db_session.get(ProductVariantOption, await shop.option(first, "600, чорний"))
    option.name = "малий"
    await db_session.commit()
    assert (await shop.take(file("корпус.stl"), variant=SMALL)).choices == first.choices

    other = await shop.take(file("корпус.stl"), variant=BIG)
    assert await shop.groups(other) == [("Варіант", ["малий", "1200, чорний"], "малий")]
    assert other.choices != first.choices


async def test_a_request_without_a_variant_for_a_product_that_has_them(shop):
    first = await shop.take(file("корпус.stl", 2), file("кришка.stl", at=1), variant=SMALL)
    before = await shop.standard(first)
    built = await shop.take(file("корпус.stl", 2), file("ніжка.stl", 4, at=2))
    assert built.da_variant is None
    assert await shop.groups(built) == [("Варіант", ["600, чорний", "Без варіанта"], "600, чорний")]
    assert await shop.kit(built) == {"корпус.stl": 2, "ніжка.stl": 4}
    assert await shop.standard(built) == {}
    assert await shop.standard(first) == before
    assert (await shop.take(file("корпус.stl", 2), file("ніжка.stl", 4, at=2))).choices == built.choices


async def test_a_first_list_without_a_variant_stays_out_of_the_variants(shop, db_session):
    """The group is there, and every part was deleted by hand since."""
    first = await shop.take(file("корпус.stl", 2), variant=SMALL)
    part = (await shop.parts(first))["корпус.stl"]
    await catalog.detach_part(db_session, part.id)
    await db_session.delete(part)
    await db_session.commit()
    built = await shop.take(file("корпус.stl", 2), file("ніжка.stl", 4, at=2))
    assert await shop.standard(built) == {"корпус.stl": 2, "ніжка.stl": 4}
    assert await shop.standard(first) == {}


async def test_names_are_stored_in_the_systems_language(db_session):
    facts = take_facts(take(options=of(SMALL)))
    built = await catalog.build(db_session, facts, spec_files([row("case.stl")], facts, None), "en")
    assert await Shop(db_session).groups(built) == [("Variant", ["600, чорний"], "600, чорний")]
    assert (built.product.name, (await Shop(db_session).parts(built))["case.stl"].name) == ("Case", "Case")


async def test_a_group_a_person_already_has_is_left_to_them(shop, db_session):
    plain = await shop.take(file("корпус.stl"))
    await product_variants.create_group(db_session, plain.product.id, "варіант", ["Так", "Ні"])
    await db_session.commit()
    first = await shop.take(file("корпус.stl"), variant=SMALL)
    assert [name for name, _, _ in await shop.groups(first)] == ["варіант", "Варіант ДрукАрмії"]

    # A variant they added to BamDude's own by its very name is the one that is taken.
    group = next(iter(first.choices))
    await product_variants.add_option(db_session, first.product.id, group, "1200, Чорний")
    await db_session.commit()
    built = await shop.take(file("корпус.stl"), variant=BIG)
    assert (await shop.groups(built))[1][1] == ["Без варіанта", "600, чорний", "1200, Чорний"]
    assert await shop.kit(built) == {"корпус.stl": 1}


async def test_a_deleted_option_is_made_again(shop, db_session):
    first = await shop.take(file("корпус.stl"), variant=SMALL)
    await shop.take(file("корпус.stl"), variant=BIG)
    group = next(iter(first.choices))
    big = await shop.option(first, "1200, чорний")
    part = (await shop.parts(first))["корпус.stl"]
    await product_variants.set_part_options(db_session, part, list(first.choices.values()))
    await db_session.commit()
    await product_variants.delete_option(db_session, first.product.id, group, big)
    await db_session.commit()

    built = await shop.take(file("корпус.stl"), variant=BIG)
    assert await shop.groups(built) == [("Варіант", ["600, чорний", "1200, чорний"], "600, чорний")]
    assert await shop.kit(built) == {"корпус.stl": 1}


# --- its files and counts ------------------------------------------------------------


async def test_a_shared_file_is_one_part_with_an_own_count(shop):
    first = await shop.take(file("гвинт.stl", 4), variant=SMALL)
    built = await shop.take(file("гвинт.stl", 8), variant=BIG)
    parts = await shop.parts(built)
    small, big = await shop.option(built, "600, чорний"), await shop.option(built, "1200, чорний")
    assert list(parts) == ["гвинт.stl"] and len(await shop.files()) == 1
    part = parts["гвинт.stl"]
    assert part.qty_per_unit == 4 and part.own_counts == {big: 8}
    assert list(part.bound.values()) == [frozenset({small, big})]
    assert (await shop.kit(first), await shop.kit(built)) == ({"гвинт.stl": 4}, {"гвинт.stl": 8})
    assert built.part_counts == {} and built.notes == []


async def test_the_same_count_is_not_an_own_one(shop):
    await shop.take(file("гвинт.stl", 4), variant=SMALL)
    built = await shop.take(file("гвинт.stl", 4), variant=BIG)
    assert (await shop.parts(built))["гвинт.stl"].own_counts == {}
    assert await shop.kit(built) == {"гвинт.stl": 4}


async def test_a_later_list_without_a_variant_is_the_lines(shop):
    """The first one is the product's; whether another is the whole product nobody says."""
    first = await shop.take(file("корпус.stl", 2), file("кришка.stl", at=1))
    built = await shop.take(file("корпус.stl", 3), file("ніжка.stl", 4, at=2))
    parts = await shop.parts(built)
    assert await shop.standard(built) == {"корпус.stl": 2, "кришка.stl": 1}
    assert parts["ніжка.stl"].qty_per_unit == 0
    assert built.part_counts == {
        parts["корпус.stl"].id: 3,
        parts["ніжка.stl"].id: 4,
        parts["кришка.stl"].id: 0,
    }
    assert built.product.id == first.product.id


async def test_a_zero_of_ours_gives_way_to_the_first_variant(shop):
    await shop.take(file("корпус.stl", 2))
    plain = await shop.take(file("корпус.stl", 2), file("ніжка.stl", 4, at=2))
    built = await shop.take(file("ніжка.stl", 3, at=2), variant=SMALL)
    part = (await shop.parts(built))["ніжка.stl"]
    assert (part.qty_per_unit, part.own_counts, built.part_counts) == (3, {}, {})
    assert await shop.kit(built) == {"ніжка.stl": 3}
    assert await shop.standard(plain) == {"корпус.stl": 2}


async def test_a_zero_of_a_persons_does_not(shop, db_session):
    first = await shop.take(file("корпус.stl", 2), variant=SMALL)
    part = (await shop.parts(first))["корпус.stl"]
    part.qty_per_unit, part.auto = 0, False
    await db_session.commit()
    for variant in (SMALL, BIG):
        built = await shop.take(file("корпус.stl", 2), variant=variant)
        assert (await shop.parts(built))["корпус.stl"].qty_per_unit == 0
        assert built.notes == [{"code": "count_kept", "file": "корпус.stl", "ours": 0, "theirs": 2}]
        assert await shop.kit(built) == {"корпус.stl": 2}


@pytest.mark.parametrize("variant", [None, SMALL])
async def test_a_part_a_person_does_not_count_is_not_asked_for(shop, db_session, variant):
    """No line may want such a part: it would refuse the whole order."""
    first = await shop.take(file("корпус.stl", 2), file("кубик.stl", at=1), variant=variant)
    part = (await shop.parts(first))["кубик.stl"]
    part.qty_per_unit, part.ignored, part.auto = 0, True, False
    await db_session.commit()
    built = await shop.take(file("корпус.stl", 2), file("кубик.stl", at=1), variant=variant)
    assert built.part_counts == {}
    assert built.notes == [{"code": "count_kept", "file": "кубик.stl", "ours": 0, "theirs": 1}]


async def test_a_changed_number_of_ours_is_updated_and_a_persons_is_not(shop, db_session):
    await shop.take(file("гвинт.stl", 4), file("шайба.stl", 4, at=1), variant=SMALL)
    first = await shop.take(file("гвинт.stl", 8), file("шайба.stl", 4, at=1), variant=BIG)
    big = await shop.option(first, "1200, чорний")

    changed = await shop.take(file("гвинт.stl", 10), file("шайба.stl", 5, at=1), variant=BIG)
    parts = await shop.parts(changed)
    assert parts["гвинт.stl"].own_counts == {big: 10} and parts["шайба.stl"].own_counts == {big: 5}
    assert (changed.part_counts, changed.notes) == ({}, [])

    back = await shop.take(file("гвинт.stl", 4), file("шайба.stl", 5, at=1), variant=BIG)
    part = (await shop.parts(back))["гвинт.stl"]
    assert part.own_counts == {}
    await product_variants.set_part_options(db_session, part, [o.option_id for o in part.option_links], {big: 7})
    await db_session.commit()

    built = await shop.take(file("гвинт.stl", 9), file("шайба.stl", 5, at=1), variant=BIG)
    assert (await shop.parts(built))["гвинт.stl"].own_counts == {big: 7}
    assert built.part_counts == {part.id: 9}
    assert built.notes == [{"code": "count_kept", "file": "гвинт.stl", "ours": 7, "theirs": 9}]


async def test_a_part_taken_out_of_a_variant_by_a_person_stays_out(shop, db_session):
    await shop.take(file("гвинт.stl", 4), variant=SMALL)
    first = await shop.take(file("гвинт.stl", 4), file("корпус.stl", at=1), variant=BIG)
    small = await shop.option(first, "600, чорний")
    part = (await shop.parts(first))["гвинт.stl"]
    await product_variants.set_part_options(db_session, part, [small])
    await db_session.commit()
    built = await shop.take(file("гвинт.stl", 4), file("корпус.stl", at=1), variant=BIG)
    assert list((await shop.parts(built))["гвинт.stl"].bound.values()) == [frozenset({small})]
    assert built.part_counts == {part.id: 4} and codes(built) == ["count_kept"]


async def test_a_part_a_person_made_common_is_not_bound_again(shop, db_session):
    first = await shop.take(file("гвинт.stl", 4), variant=SMALL)
    part = (await shop.parts(first))["гвинт.stl"]
    await product_variants.set_part_options(db_session, part, [])
    await db_session.commit()
    built = await shop.take(file("гвинт.stl", 8), variant=BIG)
    assert (await shop.parts(built))["гвинт.stl"].bound == {}
    assert await shop.kit(built) == {"гвинт.stl": 8} and codes(built) == ["count_kept"]


async def test_own_counts_in_another_group_leave_the_count_to_the_line(shop, db_session):
    first = await shop.take(file("гвинт.stl", 4), variant=SMALL)
    colour = await product_variants.create_group(db_session, first.product.id, "Кріплення", ["М3", "М4"])
    part = (await shop.parts(first))["гвинт.stl"]
    mine = {colour.options[1].id: 6}
    ticked = [o.option_id for o in part.option_links] + [o.id for o in colour.options]
    await product_variants.set_part_options(db_session, part, ticked, mine)
    await db_session.commit()

    built = await shop.take(file("гвинт.stl", 8), variant=BIG)
    assert (await shop.parts(built))["гвинт.stl"].own_counts == mine
    assert built.part_counts == {part.id: 8}
    assert await shop.kit(built) == {"гвинт.stl": 8}
    assert built.notes == [{"code": "count_kept", "file": "гвинт.stl", "ours": 4, "theirs": 8}]


async def test_a_file_that_left_the_variant_is_none_in_the_line(shop):
    await shop.take(file("корпус.stl", 2), file("ніжка.stl", 4, at=1), variant=SMALL)
    for _ in range(2):  # and it is still so the next time
        built = await shop.take(file("корпус.stl", 2), variant=SMALL)
        parts = await shop.parts(built)
        assert built.part_counts == {parts["ніжка.stl"].id: 0}
        assert built.notes == [{"code": "file_left", "file": "ніжка.stl"}]
        assert await shop.standard(built) == {"корпус.stl": 2, "ніжка.stl": 4}


async def test_a_new_file_of_a_known_variant_is_a_new_part(shop):
    await shop.take(file("корпус.stl", 2), variant=SMALL)
    built = await shop.take(file("корпус.stl", 2), file("ніжка.stl", 4, at=1), variant=SMALL)
    assert built.notes == [{"code": "file_new", "file": "ніжка.stl"}]
    assert await shop.standard(built) == {"корпус.stl": 2, "ніжка.stl": 4}


async def test_what_is_not_printed_is_no_part(shop):
    built = await shop.take(
        file("корпус.stl"),
        file("усе.zip", at=1),
        file("плата.gcode.3mf", at=2),
        file("старий.stl", at=3, stl_file_url=None),
    )
    assert list(await shop.parts(built)) == ["корпус.stl", "старий.stl"]
    assert built.notes == [
        {"code": "file_not_printable", "file": "усе.zip"},
        {"code": "file_not_printable", "file": "плата.gcode.3mf"},
        {"code": "file_withheld", "file": "старий.stl"},
    ]
    assert [known.printable for known, _ in built.files] == [True, False, False, True]


async def test_a_count_drukarmy_does_not_say_is_one(shop):
    assert await shop.kit(await shop.take(file("корпус.stl", None))) == {"корпус.stl": 1}


async def test_a_refused_write_goes_to_the_line(shop, db_session):
    """An order printing extras of the part holds its count: the take is still made."""
    await shop.take(file("гвинт.stl", 4), variant=SMALL)
    first = await shop.take(file("гвинт.stl", 8), variant=BIG)
    part = (await shop.parts(first))["гвинт.stl"]
    order = Project(name="Замовлення")
    db_session.add(order)
    await db_session.flush()
    db_session.add(
        ProjectLine(project_id=order.id, product_id=first.product.id, quantity=1, extra_percentages={str(part.id): 10})
    )
    await db_session.commit()

    built = await shop.take(file("гвинт.stl", 9), variant=BIG)
    big = await shop.option(built, "1200, чорний")
    assert (await shop.parts(built))["гвинт.stl"].own_counts == {big: 8}
    assert built.part_counts == {part.id: 9}
    assert built.notes == [{"code": "count_kept", "file": "гвинт.stl", "ours": 8, "theirs": 9}]


async def test_merged_parts_are_found_through_the_merge(shop, db_session):
    first = await shop.take(file("гвинт.stl", 4), file("гвинт-м3.stl", 2, at=1), variant=SMALL)
    parts = await shop.parts(first)
    kept, gone = parts["гвинт.stl"], parts["гвинт-м3.stl"]
    await catalog.repoint_part(db_session, gone.id, kept.id)
    kept.aliases, kept.auto = [*kept.aliases, gone.name_key], False
    await db_session.delete(gone)
    await db_session.commit()

    built = await shop.take(file("гвинт.stl", 4), file("гвинт-м3.stl", 2, at=1), variant=SMALL)
    assert list(await shop.parts(built)) == ["гвинт.stl"]
    assert await shop.kit(built) == {"гвинт.stl": 6}
    assert built.notes == [{"code": "count_kept", "file": "гвинт.stl", "ours": 4, "theirs": 6}]


# --- its print parameters --------------------------------------------------------------


async def test_print_parameters_follow_drukarmy_until_a_person_changes_them(shop, db_session):
    first = await shop.take(file("корпус.stl", wall_lines_count="3"))
    assert (await shop.parts(first))["корпус.stl"].print_params["wall_loops"] == 3

    changed = await shop.take(file("корпус.stl", wall_lines_count="4"))
    part = (await shop.parts(changed))["корпус.stl"]
    assert part.print_params["wall_loops"] == 4 and changed.notes == []

    part.print_params = by_person(part.print_params, PartPrintParamsIn(**{**own(part.print_params), "wall_loops": 6}))
    await db_session.commit()
    same = await shop.take(file("корпус.stl", wall_lines_count="4"))
    assert same.notes == []  # nothing new was said
    kept = await shop.take(file("корпус.stl", wall_lines_count="5"))
    assert (await shop.parts(kept))["корпус.stl"].print_params["wall_loops"] == 6
    assert kept.notes == [
        {"code": "params_kept", "file": "корпус.stl", "ours": {"wall_loops": 6}, "theirs": {"wall_loops": 5}}
    ]


async def test_emptied_parameters_are_filled_by_the_next_take(shop, db_session):
    first = await shop.take(file("корпус.stl", wall_lines_count="3", print_weight="35"))
    part = (await shop.parts(first))["корпус.stl"]
    part.print_params = by_person(part.print_params, PartPrintParamsIn(wall_loops=6))
    await db_session.commit()
    kept = await shop.take(file("корпус.stl", wall_lines_count="4", print_weight="36"))
    part = (await shop.parts(kept))["корпус.stl"]
    assert part.print_params["wall_loops"] == 6 and [note["code"] for note in kept.notes] == ["params_kept"]

    part.print_params = by_person(part.print_params, PartPrintParamsIn())
    await db_session.commit()
    filled = await shop.take(file("корпус.stl", wall_lines_count="4", print_weight="36"))
    params = (await shop.parts(filled))["корпус.stl"].print_params
    assert (params["wall_loops"], params["source"]["from"], filled.notes) == (4, "drukarmy", [])


async def test_a_new_weight_alone_is_no_difference_with_the_person(shop, db_session):
    first = await shop.take(file("корпус.stl", wall_lines_count="3", print_weight="35"))
    part = (await shop.parts(first))["корпус.stl"]
    part.print_params = by_person(part.print_params, PartPrintParamsIn(wall_loops=6))
    await db_session.commit()
    assert (await shop.take(file("корпус.stl", wall_lines_count="3", print_weight="40"))).notes == []


@pytest.mark.parametrize("variant", [SMALL, None])
async def test_a_person_settles_two_files_on_what_one_of_them_asks(shop, db_session, variant):
    """That DrukArmy's second file says the same makes the value no less theirs."""
    listed = file("гвинт.stl", layer_height=0.2), file("гвинт-м3.stl", at=1, layer_height=0.3)
    first = await shop.take(*listed, variant=variant)
    parts = await shop.parts(first)
    kept, gone = parts["гвинт.stl"], parts["гвинт-м3.stl"]
    await catalog.repoint_part(db_session, gone.id, kept.id)
    kept.aliases, kept.auto = [*kept.aliases, gone.name_key], False
    await db_session.delete(gone)
    for typed_in in (0.3, 0.12):
        section = {**own(kept.print_params), "layer_height": typed_in}
        kept.print_params = by_person(kept.print_params, PartPrintParamsIn(**section))
        await db_session.commit()
        # The second file asks for something else now, and later its person types just that.
        for second in (0.3, 0.3, 0.12, 0.12):
            again = await shop.take(listed[0], file("гвинт-м3.stl", at=1, layer_height=second), variant=variant)
            assert own((await shop.parts(again))["гвинт.stl"].print_params)["layer_height"] == typed_in


async def test_what_the_other_variant_asks_is_typed_here(shop, db_session):
    small, big = file("гвинт.stl", layer_height=0.2), file("гвинт.stl", layer_height=0.3)
    await shop.take(small, variant=SMALL)
    await shop.take(big, variant=BIG)
    built = await shop.take(small, variant=SMALL)
    (screw,) = (await shop.parts(built)).values()
    section = {**own(screw.print_params), "layer_height": 0.3}
    screw.print_params = by_person(screw.print_params, PartPrintParamsIn(**section))
    await db_session.commit()
    for listed, variant in ((big, BIG), (small, SMALL)):
        built = await shop.take(listed, variant=variant)
        assert own((await shop.parts(built))["гвинт.stl"].print_params)["layer_height"] == 0.3


async def test_two_files_of_one_part_that_ask_for_different_things(shop, db_session):
    """A person merged their parts and typed one word for both. What a file has said before is no news."""
    listed = file("гвинт.stl", layer_height=0.2), file("гвинт-м3.stl", at=1, layer_height=0.3)
    first = await shop.take(*listed, variant=SMALL)
    parts = await shop.parts(first)
    kept, gone = parts["гвинт.stl"], parts["гвинт-м3.stl"]
    await catalog.repoint_part(db_session, gone.id, kept.id)
    kept.aliases, kept.auto = [*kept.aliases, gone.name_key], False
    await db_session.delete(gone)
    await db_session.commit()
    assert "params_kept" not in codes(await shop.take(*listed, variant=SMALL))
    kept.print_params = by_person(kept.print_params, PartPrintParamsIn(layer_height=0.28))
    await db_session.commit()
    for _ in range(2):
        assert "params_kept" not in codes(await shop.take(*listed, variant=SMALL))
    changed = await shop.take(listed[0], file("гвинт-м3.stl", at=1, layer_height=0.12), variant=SMALL)
    assert codes(changed).count("params_kept") == 1
    again = await shop.take(listed[0], file("гвинт-м3.stl", at=1, layer_height=0.12), variant=SMALL)
    assert "params_kept" not in codes(again)


# --- names -----------------------------------------------------------------------------


async def test_two_variants_with_one_name_and_two_files(shop):
    await shop.take(file("корпус.stl", title="Корпус"), variant=SMALL)
    built = await shop.take(file("корпус.stl", at=5, title="Корпус"), variant=BIG)
    files, parts = await shop.files(), list((await shop.parts(built)).values())
    assert [f.library_name for f in files] == ["корпус.stl", "1200, чорний – корпус.stl"]
    assert parts[0].name_key == "корпус.stl"  # the first is never renamed
    assert parts[1].name_key == "1200, чорний – корпус.stl" and parts[1].aliases == [parts[1].name_key]
    assert [part.name for part in parts] == ["Корпус", "1200, чорний – Корпус"]
    assert await shop.kit(built) == {"1200, чорний – корпус.stl": 1}


async def test_names_that_differ_only_in_case_are_told_apart(shop):
    built = await shop.take(file("Корпус.STL"), file("корпус.stl", at=1), file("корпус.stl", at=2))
    assert [known.library_name for known, _ in built.files] == ["Корпус.STL", "корпус 2.stl", "корпус 3.stl"]
    assert len(await shop.parts(built)) == 3


async def test_a_second_file_of_one_name_in_one_variant_gets_a_number(shop):
    built = await shop.take(file("корпус.stl"), file("корпус.stl", at=1), file("корпус.stl", at=2), variant=SMALL)
    assert [known.library_name for known, _ in built.files] == [
        "корпус.stl",
        "600, чорний – корпус.stl",
        "600, чорний – корпус 2.stl",
    ]


async def test_a_name_a_persons_part_answers_to_is_taken(shop, db_session):
    first = await shop.take(file("корпус.stl"))
    db_session.add(
        ProductPart(product_id=first.product.id, name="Ніжка", name_key="leg.stl", aliases=["leg.stl", "ніжка.stl"])
    )
    await db_session.commit()
    built = await shop.take(file("корпус.stl"), file("Ніжка.stl", at=1))
    assert [known.library_name for known, _ in built.files] == ["корпус.stl", "Ніжка 2.stl"]


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("a/b:c.stl", "a-b-c.stl"),
        ("я" * 300 + ".stl", "я" * 125 + ".stl"),
        ("корпус.stl_2.stl", "корпус.stl_2.stl"),
        ("..stl", "file.stl"),
    ],
)
async def test_a_name_is_made_fit_for_a_disk(shop, name, stored):
    built = await shop.take(file(name))
    known = built.files[0][0]
    assert known.library_name == stored and len(stored.encode()) <= 255
    assert list(await shop.parts(built)) == [stored.lower()]


async def test_long_names_are_still_told_apart(shop):
    long = "я" * 300 + ".stl"
    built = await shop.take(file(long), file(long, at=1), file(long, at=2), variant=SMALL)
    names = [known.library_name for known, _ in built.files]
    assert len({name.lower() for name in names}) == 3
    assert all(len(name.encode()) <= 255 and name.endswith(".stl") for name in names)


# --- the same file again ---------------------------------------------------------------


async def test_a_renamed_file_is_known_by_its_time(shop):
    first = await shop.take(file("корпус.stl", 2), variant=SMALL)
    built = await shop.take(file("корпус-v2.stl", 2), variant=SMALL)
    assert [(f.da_name, f.library_name) for f in await shop.files()] == [("корпус-v2.stl", "корпус.stl")]
    assert list(await shop.parts(built)) == list(await shop.parts(first))
    assert built.notes == []


async def test_a_shared_file_renamed_before_the_second_variant_is_the_same(shop):
    await shop.take(file("корпус.stl", 2), variant=SMALL)
    built = await shop.take(file("корпус-v2.stl", 2), variant=BIG)
    assert list(await shop.parts(built)) == ["корпус.stl"]
    assert await shop.kit(built) == {"корпус.stl": 2}


async def test_files_made_in_one_second_are_known_by_name(shop):
    """An import makes many at once."""
    await shop.take(file("a.stl", 2), file("b.stl", 3), variant=SMALL)
    built = await shop.take(file("c.stl", 5, stl_file_byte_size=99), file("b.stl", 3), variant=BIG)
    assert list(await shop.parts(built)) == ["a.stl", "b.stl", "c.stl"]
    assert await shop.kit(built) == {"b.stl": 3, "c.stl": 5}


async def test_a_deleted_part_and_a_deleted_product_come_back(shop, db_session):
    await shop.take(file("корпус.stl", 2), file("ніжка.stl", at=1), variant=BIG)
    first = await shop.take(file("корпус.stl", 2), file("ніжка.stl", at=1), variant=SMALL)
    part = (await shop.parts(first))["корпус.stl"]
    await catalog.detach_part(db_session, part.id)
    await db_session.delete(part)
    await db_session.commit()
    again = await shop.take(file("корпус.stl", 2), file("ніжка.stl", at=1), variant=SMALL)
    assert await shop.kit(again) == {"корпус.stl": 2, "ніжка.stl": 1} and again.part_counts == {}

    await catalog.detach_product(db_session, first.product.id)
    for table in reversed(Base.metadata.sorted_tables):  # what a product's delete takes with it
        if table.name in ("product_part_options", "product_variant_options", "product_skus"):
            await db_session.execute(table.delete())
    group = await db_session.get(ProductVariantGroup, next(iter(first.choices)))
    await db_session.delete(group)
    for left in (await shop.parts(first)).values():
        await db_session.delete(left)
    await db_session.delete(await db_session.get(Product, first.product.id))
    await db_session.commit()

    built = await shop.take(file("корпус.stl", 2), file("ніжка.stl", at=1), variant=SMALL)
    assert built.created and built.da_product.id == first.da_product.id
    assert await shop.groups(built) == [("Варіант", ["600, чорний"], "600, чорний")]
    assert await shop.standard(built) == {"корпус.stl": 2, "ніжка.stl": 1}
    assert len(await shop.files()) == 2 and built.notes == []
    # What DrukArmy said of the deleted one's other variant is no word on this one's.
    other = await shop.take(file("корпус.stl", 3), file("ніжка.stl", at=1), variant=BIG)
    assert await shop.standard(other) == {"корпус.stl": 3, "ніжка.stl": 1} and other.notes == []


# --- its SKUs --------------------------------------------------------------------------


async def test_a_variant_has_its_sku(shop, db_session):
    built = await shop.take(file("корпус.stl"), variant=SMALL, sku="W1-600")
    rows = (await product_skus.load(db_session, [built.product.id]))[built.product.id]
    assert {(entry.sku, entry.options) for entry in rows} == {
        ("W1", frozenset()),
        ("W1-600", frozenset(built.choices.values())),
    }


async def test_a_variant_with_the_products_own_sku_needs_none(shop):
    built = await shop.take(file("корпус.stl"), variant=SMALL, sku="w1")
    assert built.product.sku == "W1" and built.notes == []


async def test_a_taken_variant_sku_never_fails_the_take(shop):
    await shop.take(file("корпус.stl"), variant=SMALL, sku="W1-X")
    built = await shop.take(file("корпус.stl"), variant=BIG, sku="W1-X")
    assert built.notes == [{"code": "sku_taken", "theirs": "W1-X"}]
    assert await shop.kit(built) == {"корпус.stl": 1}


async def test_a_product_named_in_one_language_only(shop, db_session):
    facts = dataclasses.replace(take_facts(take()), name=DrukArmyText(uk=None, en="Case"), code="W9")
    built = await catalog.build(db_session, facts, [], "uk")
    assert (built.product.name, built.files) == ("Case", [])
    nameless = dataclasses.replace(facts, name=DrukArmyText(), code="W10")
    assert (await catalog.build(db_session, nameless, [], "uk")).product.name == "W10"
