"""What a person is shown before two products become one (spec workshop-product-merge).

The case is the one the merge was asked for: a product its person made by hand, and beside it the draft a
PrintArmy take of the same thing made. The same tests run on PostgreSQL (``test_product_merge_api_postgres.py``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from backend.app.core.database import Base
from backend.app.models.archive import PrintArchive
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyTake
from backend.app.models.finished_stock import StockItem
from backend.app.models.library import LibraryFile
from backend.app.models.order_working_plan import OrderWorkingPlan
from backend.app.models.product import Product, ProductPart, ProductPlate, product_files
from backend.app.models.product_variant import ProductVariantOption
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.services import finished_stock, line_config, part_stock, product_skus, product_variants
from backend.app.services.entity_codes import code_for
from backend.tests.integration.test_drukarmy_known_product import (  # noqa: F401
    BOTTOM,
    FLASK_600,
    FLASK_1000,
    LID,
    Farm,
    Shop,
    farm,
    kit_of,
    part,
    shop,
    weight,
)
from backend.tests.integration.test_workshop_library_rights import _jwt, _key, _user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

EDIT = ["products:read", "products:update", "products:delete"]
FULL = [*EDIT, "orders:read", "orders:update", "stock:read", "stock:move"]
FRAG, BLAST = "Уламково-фугасний", "Фугасний"


async def ordered(db, product_id: int, quantity: int, choices=None, *, name="Замовлення", mode="product", **more):
    """An order with one line of the product."""
    order = more.pop("order", None)
    if order is None:
        order = Project(name=name)
        db.add(order)
        await db.flush()
    line = ProjectLine(project_id=order.id, product_id=product_id, quantity=quantity, mode=mode)
    db.add(line)
    await db.flush()
    await line_config.seed_line(db, line, choices=choices, counts=more.pop("counts", None), unsliced_ok=True)
    await db.commit()
    return order, line


async def library_file(db, name: str, plates: Sequence[dict[str, int]], *products: int, **meta) -> LibraryFile:
    """A sliced file of the products: each plate is ``{object's name: how many}``; ``meta`` – more of the file's."""
    listed = []
    for at, objects in enumerate(plates, 1):
        names = [key for key, count in objects.items() for _ in range(count)]
        listed.append(
            {
                "index": at,
                "printable_objects": {str(n): key for n, key in enumerate(names, 1)},
                "print_time_seconds": 60,
            }
        )
    made = LibraryFile(
        filename=name,
        file_path=name,
        file_size=1,
        file_type="gcode",
        file_hash=f"hash-of-{name}",
        file_metadata={"plates": listed, **meta},
    )
    db.add(made)
    await db.flush()
    for product_id in products:
        await db.execute(product_files.insert().values(product_id=product_id, library_file_id=made.id))
        db.add_all(
            ProductPlate(product_id=product_id, library_file_id=made.id, plate_index=at)
            for at in range(1, len(plates) + 1)
        )
    await db.commit()
    return made


@dataclass
class Twins:
    """№18 and №19 of the farm that asked for it, with their numbers."""

    client: Any
    db: Any
    farm: Farm
    first: int
    second: int
    w1000: int  # the second's only option
    variant: int  # and its group
    kind: int  # the first's groups
    grams: int
    screw: int  # a part only the first has
    theirs: dict[str, int]  # the second's parts
    order: Project
    line: ProjectLine

    async def preview(self, headers=None, status=200, first=None, second=None, **answers) -> dict:
        answer = await self.client.post(
            f"/api/v1/products/{first or self.first}/merge/preview",
            json={"source_id": second or self.second, "answers": answers},
            headers=headers,
        )
        assert answer.status_code == status, answer.text
        return answer.json()

    async def merge(self, headers=None, status=200, first=None, second=None, seen=None, **answers) -> dict:
        """The merge a person confirms: what they were just shown, or an earlier ``seen``."""
        if seen is None:
            seen = (await self.preview(first=first, second=second, **answers))["revision"]
        answer = await self.client.post(
            f"/api/v1/products/{first or self.first}/merge",
            json={"source_id": second or self.second, "answers": answers, "revision": seen},
            headers=headers,
        )
        assert answer.status_code == status, answer.text
        return answer.json()


async def everything(db) -> dict[str, list]:
    """Every row there is, but for the sessions: a request signs in."""
    found = {}
    for table in Base.metadata.sorted_tables:
        if table.name.startswith("auth_") or "session" in table.name:
            continue
        found[table.name] = sorted(map(repr, (await db.execute(select(table))).all()))
    await db.rollback()
    return found


@pytest.fixture
async def twins(committing_client, db_session, shop, farm) -> Twins:  # noqa: F811
    db = db_session
    first = await product_variants.groups(db, farm.product.id)
    screw = await part(db, farm.product, "Гвинт М3", qty=4, kind="purchased", aliases=None)
    screw.name_key = "purchased:гвинт м3"
    built = await shop.take(*kit_of(FLASK_1000), options=weight("1000"), separate=True)
    assert built.product.id != farm.product.id
    second = await product_variants.groups(db, built.product.id)
    parts = await shop.parts(built)
    order, line = await ordered(
        db, built.product.id, 17, built.choices, name="OR від ДрукАрмії", counts=built.part_counts
    )
    return Twins(
        client=committing_client,
        db=db,
        farm=farm,
        first=farm.product.id,
        second=built.product.id,
        w1000=second[0].options[0].id,
        variant=second[0].id,
        kind=first[0].id,
        grams=first[1].id,
        screw=screw.id,
        theirs={name: parts[key.lower()].id for name, key in (("flask", FLASK_1000), ("lid", LID), ("bottom", BOTTOM))},
        order=order,
        line=line,
    )


def named(choices: list[dict]) -> list[tuple[str, str]]:
    return [(one["group"], one["option"]) for one in choices]


async def test_the_preview_of_the_owners_case(twins):
    shown = await twins.preview()
    first, second = shown["first"], shown["second"]
    assert (first["id"], first["code"], first["name"], first["status"], first["catalogue"]) == (
        twins.first,
        code_for("product", twins.first),
        "Свій",
        "ready",
        True,
    )
    assert (second["id"], second["name"], second["status"]) == (twins.second, "Корпус", "draft")
    assert [(g["id"], g["name"], [o["name"] for o in g["options"]]) for g in first["groups"]] == [
        (twins.kind, "Тип", [FRAG, BLAST]),
        (twins.grams, "Вага", ["600"]),
    ]
    assert [o["id"] for g in second["groups"] for o in g["options"]] == [twins.w1000]
    parts, theirs = twins.farm.parts, twins.theirs
    assert [(p["id"], p["name"], p["kind"], p["qty_per_unit"], p["image"]) for p in second["parts"]] == [
        (theirs["lid"], "W1_DA_lid", "printed", 1, None),
        (theirs["bottom"], "W1_DA_bottom", "printed", 1, None),
        (theirs["flask"], "W1_DA_ur_1000", "printed", 1, None),
    ]

    assert shown["answers"] == {
        "groups": {str(twins.variant): {"to": twins.grams, "name": None}},
        "options": {str(twins.w1000): {"to": None, "name": "1000"}},
        "standing": {str(twins.kind): {"to": twins.farm.frag, "name": None}},
        "first_as": {},
        "parts": {
            str(theirs["flask"]): None,
            str(theirs["lid"]): parts["lid"],
            str(theirs["bottom"]): parts["bottom"],
        },
        "first_only": {str(twins.screw): True},
    }
    assert shown["because"][f"standing:{twins.kind}"] == "sku"
    assert shown["because"][f"part:{theirs['lid']}"] == "file_name"
    assert shown["asked"]["parts"] == [theirs["lid"], theirs["bottom"], theirs["flask"]]
    assert (shown["forced"], shown["problems"], shown["refusals"]) == ({}, [], [])

    assert shown["orders_count"] == 1
    (order,) = shown["orders"]
    assert (order["project_id"], order["code"], order["name"], order["line_id"], order["quantity"], order["mode"]) == (
        twins.order.id,
        code_for("order", twins.order.id),
        "OR від ДрукАрмії",
        twins.line.id,
        17,
        "product",
    )
    assert named(order["before"]) == [(second["groups"][0]["name"], "1000")]
    assert named(order["after"]) == [("Тип", FRAG), ("Вага", "1000")]
    assert (order["plan_review"], order["asks_taken"]) == (False, None)

    assert (shown["stock_count"], shown["stock"], shown["parts_stock"]) == (0, [], [])
    assert (shown["skus"], shown["reads_as"]) == ([], None)
    assert shown["files"] == {"added": 0, "shared": 0, "folders": 0}
    assert shown["card"] == {
        "filled": [],
        "dropped": ["description"],
        "notes_added": False,
        "attachments": 0,
        "missing": 0,
    }
    (difference,) = shown["differences"]
    assert (difference["kind"], difference["part_id"], difference["part"]) == ("count", twins.screw, "Гвинт М3")
    assert (difference["was"], difference["will"]) == (0, 4)
    assert [(one["group"], one["options"]) for one in difference["where"]] == [("Тип", [FRAG]), ("Вага", ["1000"])]
    assert (shown["needs"], shown["can_merge"], len(shown["revision"])) == ([], True, 64)


async def test_everything_of_the_second_is_named(twins):
    """Its goods, its parts, its SKUs, files and card, each under its name after the merge."""
    db, second = twins.db, await twins.db.get(Product, twins.second)
    first = twins.farm.product
    await product_skus.create(db, second.id, "W1-1000", [twins.w1000])
    await product_skus.set_base(db, second, "W1-OLD")
    item = await finished_stock.item_for(db, second.id, {twins.variant: twins.w1000}, create=True)
    await finished_stock.receive(db, item, 5)
    lid, ours = await db.get(ProductPart, twins.theirs["lid"]), await db.get(ProductPart, twins.farm.parts["lid"])
    await part_stock.move(db, part_id=lid.id, delta=6, reason="manual")
    await part_stock.move(db, part_id=ours.id, delta=4, reason="manual")
    await part_stock.move(db, part_id=twins.theirs["flask"], delta=2, reason="manual")
    first.designer, second.designer, second.license, second.notes = "Я", "Хтось", "CC-BY", "<p>клеїти</p>"
    second.description = None
    await library_file(db, "both.gcode.3mf", [{LID: 1}], first.id, second.id)
    await library_file(db, "one.gcode.3mf", [{FLASK_1000: 1}], second.id)

    shown = await twins.preview()
    (position,) = shown["stock"]
    assert (position["id"], position["code"], position["on_hand"]) == (item.id, code_for("stock_item", item.id), 5)
    assert named(position["after"]) == [("Тип", FRAG), ("Вага", "1000")] and len(position["before"]) == 1
    assert [(p["name"], p["first"], p["second"]) for p in shown["parts_stock"]] == [(ours.name, 4, 6)]
    assert [(s["sku"], named(s["before"]), s["after"] and named(s["after"]), s["reason"]) for s in shown["skus"]] == [
        ("W1-1000", [(shown["second"]["groups"][0]["name"], "1000")], [("Тип", FRAG), ("Вага", "1000")], None),
        ("W1-OLD", [], None, "place_taken"),
    ]
    assert shown["files"] == {"added": 1, "shared": 1, "folders": 0}
    assert shown["card"] == {
        "filled": ["license"],
        "dropped": ["designer"],
        "notes_added": True,
        "attachments": 0,
        "missing": 0,
    }
    assert shown["can_merge"] is True


async def test_nothing_is_written(twins):
    before = await everything(twins.db)
    for _ in range(3):
        await twins.preview()
    await twins.preview(groups={twins.variant: {"name": "Маса"}})
    assert await everything(twins.db) == before


async def test_the_revision_stands_while_goods_and_prints_move(twins):
    db = twins.db
    item = await finished_stock.item_for(db, twins.second, {twins.variant: twins.w1000}, create=True)
    await finished_stock.receive(db, item, 1)
    await db.commit()
    seen = (await twins.preview())["revision"]
    await db.execute(update(ProjectLine).where(ProjectLine.id == twins.line.id).values(quantity=18))
    await finished_stock.receive(db, item, 3)
    await finished_stock.reserve(db, item, 1)
    await part_stock.move(db, part_id=twins.theirs["lid"], delta=6, reason="manual")
    await db.commit()
    assert (await twins.preview())["revision"] == seen


@pytest.mark.parametrize(
    "what",
    ["option", "count", "alias", "percent", "choice", "line", "answer", "version", "sku", "code", "card", "first_line"],
)
async def test_the_revision_moves(twins, what):
    db = twins.db
    made = await library_file(db, "one.gcode.3mf", [{FLASK_1000: 1}], twins.second)
    if what == "choice":
        await product_variants.add_option(db, twins.second, twins.variant, "1200")
        await db.commit()
    seen, answers = (await twins.preview())["revision"], {}
    lid = await db.get(ProductPart, twins.theirs["lid"])
    match what:
        case "option":
            (await db.get(ProductVariantOption, twins.farm.w600)).name = "0,6 кг"
        case "count":
            lid.qty_per_unit = 2
        case "alias":
            lid.aliases = [*lid.aliases, "кришка"]
        case "percent":
            lid.extra_percent = 10
        case "choice":
            (group,) = await product_variants.groups(db, twins.second)
            await line_config.set_configuration(
                db, twins.line, choices={group.id: group.options[1].id}, counts={}, actor=None
            )
        case "line":
            await ordered(db, twins.second, 1)
        case "first_line":
            await ordered(db, twins.first, 1)
        case "answer":
            answers = {"first_only": {twins.screw: False}}
        case "version":
            made.file_hash = "another"
        case "sku":
            await product_skus.set_base(db, await db.get(Product, twins.second), "W1-OLD")
        case "code":
            (await db.scalar(select(DrukArmyProduct))).adopted = True
        case "card":
            (await db.get(Product, twins.second)).name = "Інша назва"
    await db.commit()
    assert (await twins.preview(**answers))["revision"] != seen


async def test_a_renamed_new_option_and_a_persons_own_answers(twins):
    shown = await twins.preview(
        options={twins.w1000: {"name": " 1 кг "}}, parts={twins.theirs["lid"]: None}, first_only={twins.screw: False}
    )
    assert named(shown["orders"][0]["after"]) == [("Тип", FRAG), ("Вага", "1 кг")]
    # Without the screw nothing of the second's is missing, and the lid it brings beside the first's is said.
    assert shown["answers"]["parts"][str(twins.theirs["lid"])] is None
    assert twins.screw not in {one["part_id"] for one in shown["differences"]}


async def test_what_is_not_answered_is_a_problem(twins):
    await twins.db.execute(update(DrukArmyProduct).values(code="W2"))
    await twins.db.commit()
    shown = await twins.preview()
    assert shown["problems"] == [{"code": "unanswered", "field": f"standing:{twins.kind}"}]
    assert shown["can_merge"] is False and shown["orders"][0]["after"] is None
    shown = await twins.preview(standing={twins.kind: {"to": twins.farm.blast}})
    assert shown["problems"] == [] and named(shown["orders"][0]["after"]) == [("Тип", BLAST), ("Вага", "1000")]


async def test_a_new_group_is_named_with_the_firsts_place_in_it(twins):
    """A group the first lacks: its own configurations get an option of it, and the second's stand somewhere
    in the first's group nobody answered for."""
    answers = {"groups": {twins.variant: {"name": "Маса"}}, "first_as": {twins.variant: {"name": "600"}}}
    shown = await twins.preview(**answers)
    assert shown["problems"] == [{"code": "unanswered", "field": f"standing:{twins.grams}"}]
    shown = await twins.preview(**answers, standing={twins.grams: {"to": twins.farm.w600}})
    assert named(shown["orders"][0]["after"]) == [("Тип", FRAG), ("Вага", "600"), ("Маса", "1000")]
    assert shown["can_merge"] is True


async def test_rights(twins):
    db = twins.db
    editor = await _user(db, "m_editor", ["products:read", "products:update"])
    await _user(db, "m_blind", EDIT)
    await _user(db, "m_reader", [*EDIT, "orders:read"])
    keeper = await _user(db, "m_full", FULL)
    await twins.preview(headers=await _jwt("m_editor"), status=403)
    blind = await twins.preview(headers=await _jwt("m_blind"))
    assert (blind["orders"], blind["orders_count"], blind["needs"]) == (None, 1, ["orders:update"])
    assert (blind["stock"], blind["parts_stock"], blind["can_merge"]) == (None, None, False)
    reader = await twins.preview(headers=await _jwt("m_reader"))
    assert len(reader["orders"]) == 1 and reader["needs"] == ["orders:update"]
    full = await twins.preview(headers=await _jwt("m_full"))
    assert (full["needs"], full["can_merge"]) == ([], True)

    item = await finished_stock.item_for(db, twins.second, {twins.variant: twins.w1000}, create=True)
    await finished_stock.receive(db, item, 1)
    await db.commit()
    assert (await twins.preview(headers=await _jwt("m_reader")))["needs"] == ["orders:update", "stock:move"]

    # A key by its own scope and by its owner's rights.
    for owner, scope, status in ((keeper, True, 200), (keeper, False, 403), (editor, True, 403)):
        raw = await _key(db, owner, can_manage_projects=scope)
        await twins.preview(headers={"Authorization": f"Bearer {raw}"}, status=status)


async def test_a_missing_product(twins):
    await twins.preview(first=9999, status=404)
    await twins.preview(second=9999, status=404)


async def test_the_same_product(twins):
    shown = await twins.preview(second=twins.first)
    assert [one["code"] for one in shown["refusals"]] == ["itself"] and shown["refusals"][0]["message"]
    assert shown["can_merge"] is False


async def test_a_one_off_can_only_be_the_one_that_goes(twins):
    await twins.db.execute(update(Product).where(Product.id == twins.first).values(origin="adhoc_job"))
    await twins.db.commit()
    assert [one["code"] for one in (await twins.preview())["refusals"]] == ["first_not_catalogue"]


@pytest.mark.parametrize("why", ["ordered", "in stock", "was in stock"])
async def test_a_part_that_is_not_counted(twins, why):
    db = twins.db
    lid = await db.get(ProductPart, twins.farm.parts["lid"])
    lid.qty_per_unit, lid.ignored = 0, True
    if why != "ordered":
        await db.execute(delete(ProjectLine).where(ProjectLine.id == twins.line.id))
        await db.commit()
        assert (await twins.preview())["refusals"] == []
        await part_stock.move(db, part_id=twins.theirs["lid"], delta=2, reason="manual")
        if why == "was in stock":  # its history has nowhere to go either
            await part_stock.move(db, part_id=twins.theirs["lid"], delta=-2, reason="manual")
    await db.commit()
    (refusal,) = (await twins.preview())["refusals"]
    assert refusal["code"] == "not_counted" and lid.name in refusal["message"]


async def test_a_recount_in_an_order_with_both(twins):
    await ordered(twins.db, twins.first, 3, order=twins.order)
    await twins.db.execute(
        update(ProjectLine)
        .where(ProjectLine.id == twins.line.id)
        .values(part_count_adjustments={str(twins.theirs["lid"]): -1})
    )
    await twins.db.commit()
    (refusal,) = (await twins.preview())["refusals"]
    assert refusal["code"] == "recounted" and code_for("order", twins.order.id) in refusal["message"]


async def test_an_order_with_both(twins):
    db, code = twins.db, await twins.db.scalar(select(DrukArmyProduct))
    await ordered(db, twins.first, 3, order=twins.order)
    other, _ = await ordered(db, twins.second, 2, name="Без узяття")
    take = DrukArmyTake(
        da_id=57474,
        request_id=1021,
        project_id=twins.order.id,
        line_id=twins.line.id,
        asked=17,
        reserved=17,
        agreed=17,
        da_state="accepted",
    )
    db.add(take)
    await db.commit()
    shown = {one["project_id"]: one for one in (await twins.preview())["orders"]}
    assert shown[twins.order.id]["asks_taken"] == {"taken": 17, "ordered": 20, "lines": 2}
    assert shown[other.id]["asks_taken"] is None

    # A take of a third product does not count these lines.
    third = Product(name="Третій")
    db.add(third)
    await db.flush()
    _, line = await ordered(db, third.id, 5, order=twins.order)
    take.line_id = line.id
    await db.commit()
    shown = {one["project_id"]: one for one in (await twins.preview())["orders"]}
    assert shown[twins.order.id]["asks_taken"] is None and code is not None


async def test_a_working_plan_of_the_second(twins):
    db = twins.db
    both = await library_file(db, "both.gcode.3mf", [{"щось": 1}], twins.first, twins.second)
    own = await library_file(db, "one.gcode.3mf", [{FLASK_1000: 1}, {LID: 2}], twins.second)
    plates = {
        (plate.library_file_id, plate.plate_index): plate.id
        for plate in await db.scalars(select(ProductPlate).where(ProductPlate.product_id == twins.second))
    }

    async def review(plate_id: int) -> bool:
        await db.merge(
            OrderWorkingPlan(
                id=twins.order.id,
                entries=[{"entry_id": "a", "line_id": twins.line.id, "plate_id": plate_id, "count": 1}],
                facts={},
            )
        )
        await db.commit()
        return (await twins.preview())["orders"][0]["plan_review"]

    assert await review(plates[own.id, 1]) is False  # the plate and its part move as they are
    assert await review(plates[own.id, 2]) is True  # the lid becomes the first's
    assert await review(plates[both.id, 1]) is True  # the first has this plate already
    assert await db.scalar(select(StockItem.id)) is None


# --- the merge itself ----------------------------------------------------------------------------


async def test_the_merge(twins):
    shown = await twins.preview()
    kept = await twins.merge(seen=shown["revision"])
    assert (kept["id"], kept["name"], kept["status"]) == (twins.first, "Свій", "ready")
    assert [(g["name"], [o["name"] for o in g["options"]]) for g in kept["variant_groups"]] == [
        ("Тип", [FRAG, BLAST]),
        ("Вага", ["600", "1000"]),
    ]
    assert (await twins.client.get(f"/api/v1/products/{twins.second}")).status_code == 404
    order = (await twins.client.get(f"/api/v1/projects/{twins.order.id}")).json()
    assert [line["product_id"] for line in order["lines"]] == [twins.first]
    # An answer that was lost: the same again finds no second product, and changes nothing.
    before = await everything(twins.db)
    again = await twins.merge(seen=shown["revision"], status=404)
    assert again["detail"]["error"] == "product_not_found"
    assert await everything(twins.db) == before


async def test_a_product_with_nothing_but_a_name(committing_client, db_session):
    first, second = Product(name="Є"), Product(name="Немає")
    db_session.add_all([first, second])
    await db_session.commit()
    source, url = second.id, f"/api/v1/products/{first.id}/merge"
    seen = (await committing_client.post(f"{url}/preview", json={"source_id": source})).json()["revision"]
    done = await committing_client.post(url, json={"source_id": source, "revision": seen})
    assert done.status_code == 200, done.text
    unseen = await committing_client.post(url, json={"source_id": source})
    assert unseen.status_code == 422, "a merge nobody has looked at"


@pytest.mark.parametrize("what", ["option", "line", "part"])
async def test_changed_since(twins, what):
    db, seen = twins.db, (await twins.preview())["revision"]
    match what:
        case "option":
            (await db.get(ProductVariantOption, twins.w1000)).name = "1 кг"
        case "line":
            await ordered(db, twins.second, 1)
        case "part":
            (await db.get(ProductPart, twins.farm.parts["lid"])).qty_per_unit = 2
    await db.commit()
    before = await everything(db)
    refused = await twins.merge(seen=seen, status=409)
    assert refused["detail"]["error"] == "merge_changed"
    assert await everything(db) == before


async def test_what_moves_by_itself_is_no_change(twins):
    db, seen = twins.db, (await twins.preview())["revision"]
    await db.execute(update(ProjectLine).where(ProjectLine.id == twins.line.id).values(quantity=18))
    await part_stock.move(db, part_id=twins.theirs["lid"], delta=3, reason="manual")
    db.add(PrintArchive(filename="a.3mf", file_path="", file_size=0, status="completed", project_id=twins.order.id))
    await db.commit()
    await twins.merge(seen=seen)
    line = await db.get(ProjectLine, twins.line.id, populate_existing=True)
    assert (line.product_id, line.quantity) == (twins.first, 18)


REFUSALS = ["itself", "first_not_catalogue", "not_counted", "names_of_two", "recounted", "unanswered", "submitting"]


@pytest.mark.parametrize("why", REFUSALS)
async def test_every_refusal_writes_nothing(twins, why):
    db, asked = twins.db, {}
    lid, ours = await db.get(ProductPart, twins.theirs["lid"]), await db.get(ProductPart, twins.farm.parts["lid"])
    match why:
        case "itself":
            asked = {"second": twins.first}
        case "first_not_catalogue":
            await db.execute(update(Product).where(Product.id == twins.first).values(origin="adhoc_job"))
        case "not_counted":
            ours.qty_per_unit, ours.ignored = 0, True
        case "names_of_two":
            flask = await db.get(ProductPart, twins.theirs["flask"])
            bottom = await db.get(ProductPart, twins.farm.parts["bottom"])
            flask.aliases = [*flask.aliases, ours.name_key, bottom.name_key]
        case "recounted":
            await ordered(db, twins.first, 3, order=twins.order)
            twins.line.part_count_adjustments = {str(lid.id): -1}
        case "unanswered":
            await db.execute(update(DrukArmyProduct).values(code="W2"))
        case "submitting":
            db.add(OrderWorkingPlan(id=twins.order.id, entries=[], facts={}, active_operation="a"))
    await db.commit()
    before = await everything(db)
    status, code = {"unanswered": (422, "merge_incomplete"), "submitting": (409, "product_busy")}.get(
        why, (409, "merge_refused")
    )
    refused = (await twins.merge(status=status, **asked))["detail"]
    assert refused["error"] == code and refused["message"]
    if code == "merge_refused":  # the very sentence the preview gave
        assert refused["message"] == (await twins.preview(**asked))["refusals"][0]["message"]
    assert await everything(db) == before


async def test_a_refusal_in_the_readers_language(twins):
    said = await twins.merge(second=twins.first, status=409, headers={"X-BamDude-Language": "uk"})
    assert said["detail"]["message"] == "Виріб не можна злити з самим собою"
    seen = {"X-BamDude-Language": "uk"}
    assert "Перегляньте" in (await twins.merge(seen="old", status=409, headers=seen))["detail"]["message"]


@pytest.mark.parametrize("right", ["orders:update", "stock:move"])
async def test_what_the_merge_asks_beside_the_products_rights(twins, right):
    """A right over the orders when the second is ordered, over the stock when it has been there. Without
    either nobody is asked for it."""
    db = twins.db
    if right == "stock:move":
        await db.execute(delete(ProjectLine).where(ProjectLine.id == twins.line.id))
        await part_stock.move(db, part_id=twins.theirs["lid"], delta=1, reason="manual")
        await db.commit()
    await _user(db, "d_editor", ["products:read", "products:update"])
    await _user(db, "d_short", [one for one in FULL if one != right])
    keeper = await _user(db, "d_full", FULL)
    raw, narrow = [await _key(db, keeper, can_manage_projects=scope) for scope in (True, False)]
    before = await everything(db)
    await twins.merge(headers=await _jwt("d_editor"), status=403)
    refused = await twins.merge(headers=await _jwt("d_short"), status=403)
    assert (refused["detail"]["error"], refused["detail"]["right"]) == ("consequence_right_required", right)
    await twins.merge(headers={"Authorization": f"Bearer {narrow}"}, status=403)
    after = await everything(db)
    assert {name for name in before if before[name] != after[name]} <= {"api_keys", "users"}  # who came when
    await twins.merge(headers={"Authorization": f"Bearer {raw}"})


async def test_nothing_ordered_and_nothing_in_stock_asks_for_nothing_more(twins):
    db = twins.db
    await db.execute(delete(ProjectLine).where(ProjectLine.id == twins.line.id))
    await db.commit()
    await _user(db, "e_editor", EDIT)
    await twins.merge(headers=await _jwt("e_editor"))


async def test_who_merged_is_in_the_orders_journal(twins):
    await _user(twins.db, "j_full", FULL)
    await twins.merge(headers=await _jwt("j_full"))
    said = select(ProjectEvent.user_name).where(
        ProjectEvent.project_id == twins.order.id, ProjectEvent.kind == "product_merged"
    )
    assert (await twins.db.scalars(said)).all() == ["j_full"]
