"""Any two products with anything that stands on them become one, and nothing that was counted changes.

The two are drawn as the plan's own test draws them, and then lived in: ordered in both modes, kept on shelves,
moved, bought, recounted, planned, known to DrukArmy. What each line and shelf is made of, what each finds and how
much there is of everything is read before and after. Ten pairs also run on PostgreSQL
(``test_product_merge_random_postgres.py``).
"""

from __future__ import annotations

import itertools
import random
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime

import pytest
from sqlalchemy import select

from backend.app.api.routes._workshop_rights import WorkshopView
from backend.app.models.drukarmy import DrukArmyProduct, DrukArmyProductFile, DrukArmyVariant
from backend.app.models.finished_stock import StockItem
from backend.app.models.order_working_plan import OrderWorkingPlan
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.product_variant import ProductVariantGroup, ProductVariantOption
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine, ProjectProcurement
from backend.app.models.stock_issue import StockIssue, StockIssueLine
from backend.app.models.stock_write_off import StockWriteOff, StockWriteOffLine
from backend.app.schemas.product_merge import MergeAnswers
from backend.app.services import finished_stock, part_stock, product_merge, product_skus, product_variants
from backend.app.services.line_composition import composition, config_key, load_item_configs, load_line_configs
from backend.app.services.product_merge_plan import MergePlan, Side, plan
from backend.app.services.product_skus import SkuError
from backend.tests.integration.test_drukarmy_known_product import part
from backend.tests.integration.test_product_merge import anything, broken, product, side
from backend.tests.integration.test_product_merge_api import library_file, ordered
from backend.tests.integration.test_product_merge_orders import item_kit, line_kit, parts_of
from backend.tests.unit.test_product_merge_plan import (
    after,
    combinations_of,
    covers,
    part as shape_of_part,
    random_answers,
    random_side,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


# --- two products with a life --------------------------------------------------------------------


async def written(db, shape: Side, name: str, ids: dict[int, int]) -> int:
    """The product of a drawn shape; ``ids`` learns what number each thing of it got."""
    made = await product(db, name)
    for group in shape.groups:
        names = [name for _, name in group.options]
        row = await product_variants.create_group(db, made.id, group.name, names, requires_part=group.strict)
        ids[group.id] = row.id
        ids.update(zip((option for option, _ in group.options), (option.id for option in row.options), strict=True))
    for one in shape.parts:
        more = {"kind": one.kind, "ignored": one.ignored, "sort_order": one.sort_order, "name_key": one.name_key}
        if one.kind == "printed":
            more["extra_percent"] = one.extra_percent
        else:
            more["aliases"] = None
        row = await part(db, made, one.name, qty=one.qty_per_unit, **more)
        ids[one.id] = row.id
        if options := [ids[option] for group in one.bound.values() for option in group]:
            await product_variants.set_part_options(db, row, options, {ids[o]: n for o, n in one.own_counts.items()})
    await db.commit()
    return made.id


def numbered(answers: MergeAnswers, ids: Mapping[int, int]) -> MergeAnswers:
    """The answers to the drawn products, said of the written ones."""

    def told(said: Mapping) -> dict:
        return {ids[of]: {"to": ids.get(answer.to), "name": answer.name} for of, answer in said.items()}

    return MergeAnswers.model_validate(
        {name: told(getattr(answers, name)) for name in ("groups", "options", "standing", "first_as")}
        | {"parts": {ids[of]: ids.get(to) for of, to in answers.parts.items()}}
        | {"first_only": {ids[of]: enters for of, enters in answers.first_only.items()}}
    )


async def lived(db, rng: random.Random, products: tuple[int, int], tag: str) -> None:
    """Orders, shelves and everything else that names a product, its parts and its variants."""
    shared = (await _an_order(db, f"Обидва {tag}")).id
    for number, product_id in enumerate(products):
        shape = await side(db, product_id)
        groups = {group.id: [option for option, _ in group.options] for group in shape.groups}
        counted = [one.id for one in shape.parts if one.kind == "printed" and not one.ignored]
        bought = [one.id for one in shape.parts if one.kind == "purchased"]
        lines = []

        def chosen(groups=groups) -> dict[int, int]:
            return {group: rng.choice(options) for group, options in groups.items()}

        def changed(counted=counted) -> dict[int, int]:
            return {one: rng.randint(0, 3) for one in counted if rng.random() < 0.3}

        for at in range(3):
            own = None if at else await db.get(Project, shared)
            order, line = await ordered(db, product_id, rng.randint(1, 9), chosen(), counts=changed(), order=own)
            lines.append((order.id, line.id))
        if counted:
            wanted = {one: rng.randint(1, 4) for one in rng.sample(counted, rng.randint(1, len(counted)))}
            order, line = await ordered(db, product_id, 1, mode="parts", counts=wanted)
            lines.append((order.id, line.id))
        for _, line_id in lines:
            if rng.random() < 0.15:  # as lines were before their kits were saved
                (await db.get(ProjectLine, line_id)).composition_revisions = None
        await db.commit()

        for _, line_id in rng.sample(lines[:3], 2):
            line = await db.get(ProjectLine, line_id)
            has = (await load_line_configs(db, [line_id]))[line_id]
            item = await finished_stock.item_for(db, product_id, has.choices, has.counts, create=True)
            await finished_stock.receive(db, item, rng.randint(1, 6))
            await finished_stock.reserve_for_line(db, line, rng.randint(0, 3))
            await db.commit()
        item = await finished_stock.item_for(db, product_id, chosen(), changed(), create=True)
        await finished_stock.receive(db, item, 2)
        for one in counted:
            await part_stock.move(db, part_id=one, delta=rng.randint(0, 5), reason="manual")
        db.add_all(
            ProjectProcurement(project_id=order_id, product_part_id=one, quantity_acquired=rng.randint(1, 5))
            for order_id, _ in lines
            for one in bought
        )
        if counted:  # a correction in an order of its own: one with both refuses the merge
            line = await db.get(ProjectLine, lines[1][1])
            line.part_count_adjustments = {str(rng.choice(counted)): -1}
        await db.commit()

        for at in range(2):
            options = [rng.choice(all_) for all_ in groups.values() if rng.random() < 0.7]
            try:
                if options:
                    await product_skus.create(db, product_id, f"{tag}-{number}-{at}", options)
                elif not at:
                    await product_skus.set_base(db, await db.get(Product, product_id), f"{tag}-{number}")
                await db.commit()
            except SkuError:  # two that would fit one combination equally
                await db.rollback()

        plates = [{one.name_key: rng.randint(1, 2)} for one in shape.parts if one.id in counted and rng.random() < 0.8]
        if plates:
            await library_file(db, f"{tag}-{number}.gcode.3mf", plates, product_id)
        await _known_to_drukarmy(db, rng, shape, f"{tag}{number}")
        await _documents(db, product_id)
        await db.commit()
    await library_file(db, f"{tag}-both.gcode.3mf", [{"lid": 1}, {"щось": 1}], *products)
    await _planned(db, rng, products)


async def _an_order(db, name: str) -> Project:
    order = Project(name=name)
    db.add(order)
    await db.flush()
    return order


async def _known_to_drukarmy(db, rng: random.Random, shape: Side, code: str) -> None:
    group = rng.choice([None, *shape.groups])
    options = [rng.choice(g.options)[0] for g in shape.groups if g is not group and rng.random() < 0.5]
    row = DrukArmyProduct(code=code, product_id=shape.id, group_id=group and group.id, sku_options=sorted(options))
    db.add(row)
    await db.flush()
    for at, (option, name) in enumerate(group.options if group is not None else ()):
        said = [{"name": {"uk": "Щось"}, "value": {"uk": f"{name} {at}"}}]
        db.add(DrukArmyVariant(da_product_id=row.id, set_key=f"{at}-{option}", options=said, option_id=option))
    for at, one in enumerate(shape.parts):
        if one.kind == "printed":
            made = {
                "da_created_at": datetime(2026, 1, 1 + at),
                "da_name": one.name,
                "library_name": one.name,
                "printable": True,
            }
            db.add(DrukArmyProductFile(da_product_id=row.id, part_id=one.id, **made))


async def _documents(db, product_id: int) -> None:
    issue, act = StockIssue(), StockWriteOff(note="тріснуло")
    db.add_all([issue, act])
    await db.flush()
    said = {"product_id": product_id, "position": 1, "product_name": "Виріб", "quantity": 1}
    db.add_all([StockIssueLine(issue_id=issue.id, **said), StockWriteOffLine(write_off_id=act.id, **said)])


async def _planned(db, rng: random.Random, products: Iterable[int]) -> None:
    entries: dict[int, list[dict]] = {}
    for product_id in products:
        plates = list(await db.scalars(select(ProductPlate.id).where(ProductPlate.product_id == product_id)))
        found = select(ProjectLine.project_id, ProjectLine.id).where(ProjectLine.product_id == product_id)
        for order_id, line_id in (await db.execute(found)).tuples():
            entry = {"line_id": line_id, "plate_id": rng.choice(plates), "count": 1}
            entries.setdefault(order_id, []).append({"entry_id": f"{line_id}", **entry})
    db.add_all(
        OrderWorkingPlan(id=order, entries=said, saved_entries=said, facts={}) for order, said in entries.items()
    )
    await db.commit()


# --- what is counted -----------------------------------------------------------------------------


async def counted(db, products: Iterable[int], became: Mapping[int, int]) -> dict:
    """Everything of these products an order or a shelf stands on; a part by the number it has ``became``."""
    products = list(products)
    lines = list(await db.scalars(select(ProjectLine).where(ProjectLine.product_id.in_(products))))
    items = list(await db.scalars(select(StockItem).where(StockItem.product_id.in_(products))))
    parts = [one for product_id in products for one in await parts_of(db, product_id)]
    finds = {}
    for line in lines:
        if line.mode == "product":
            snapshot = finished_stock.line_snapshot(line)
            found = await finished_stock.compatible_items(db, line.product_id, line.config_key, snapshot)
            finds[line.id] = {item.id for item in found}
    balances, acquired = Counter(), Counter()
    moves = select(ProductPartStockMovement.product_part_id, ProductPartStockMovement.delta)
    for part_id, delta in (await db.execute(moves)).tuples():
        balances[became.get(part_id, part_id)] += delta
    bought = select(ProjectProcurement.project_id, ProjectProcurement.product_part_id)
    for order_id, part_id, n in (await db.execute(bought.add_columns(ProjectProcurement.quantity_acquired))).tuples():
        acquired[order_id, became.get(part_id, part_id)] += n
    mine = {became.get(one.id, one.id) for one in parts}
    corrected = {
        line.id: {became.get(int(p), int(p)): n for p, n in (line.part_count_adjustments or {}).items()}
        for line in lines
    }
    return {
        "lines": {line.id: (line.quantity, line.from_finished, await line_kit(db, line.id)) for line in lines},
        "extra": {
            line.id: {became.get(int(p), int(p)): n for p, n in (line.extra_percentages or {}).items()}
            for line in lines
        },
        "corrected": corrected,
        "held": {line.id: await finished_stock.held_by_item(db, line.id) for line in lines},
        "items": {item.id: (item.on_hand, item.reserved, await item_kit(db, item.id)) for item in items},
        "balances": {one: n for one, n in balances.items() if one in mine and n},
        "acquired": {key: n for key, n in acquired.items() if key[1] in mine},
        "finds": finds,
    }


async def sells(db, product_id: int) -> dict[frozenset[int], tuple[dict[int, int], str | None]]:
    """Every combination of the product: its kit and its SKU."""
    shape = await side(db, product_id)
    parts, rows = await parts_of(db, product_id), shape.skus
    combinations = combinations_of({group.id: [option for option, _ in group.options] for group in shape.groups})
    return {
        frozenset(chosen.values()): (
            {one.id: per for one, per in composition(parts, "product", set(chosen.values()), {}) if per},
            product_skus.resolve(rows, chosen.values()),
        )
        for chosen in combinations
    }


async def nobody_is_forgotten(db, kept: int) -> None:
    """Numbers no foreign key watches: each names something of the product that stayed."""

    async def numbers(model) -> set[int]:
        return set(await db.scalars(select(model.id).where(model.product_id == kept)))

    parts, plates = await numbers(ProductPart), await numbers(ProductPlate)
    groups = await numbers(ProductVariantGroup)
    found = select(ProductVariantOption).where(ProductVariantOption.group_id.in_(groups))
    options = {option.id: option.group_id for option in await db.scalars(found)}
    for group in await db.scalars(select(ProductVariantGroup).where(ProductVariantGroup.product_id == kept)):
        assert options[group.default_option_id] == group.id
    lines = list(await db.scalars(select(ProjectLine).where(ProjectLine.product_id == kept)))
    configs = await load_line_configs(db, [line.id for line in lines])
    for line in lines:
        config, saved = configs[line.id], line.composition_revisions[-1]
        assert line.config_key == config_key(line.mode, config.choices, config.counts)
        assert {row["id"] for row in saved["parts"]} <= parts
        assert {row["part_id"] for row in saved["configuration"]["changed_parts"]} <= parts
        assert all(options[row["option_id"]] == row["group_id"] for row in saved["configuration"]["choices"])
        assert {int(p) for p in (line.extra_percentages or {})} <= parts
        assert {int(p) for p in (line.part_count_adjustments or {})} <= parts
        assert config.choices.keys() == (groups if line.mode == "product" else set())
        assert (
            all(options[option] == group for group, option in config.choices.items()) and config.counts.keys() <= parts
        )
        order = await db.get(OrderWorkingPlan, line.project_id)
        said = [entry for entry in (*order.entries, *order.saved_entries) if entry["line_id"] == line.id]
        assert said and {entry["plate_id"] for entry in said} <= plates
    items = list(await db.scalars(select(StockItem).where(StockItem.product_id == kept)))
    configs = await load_item_configs(db, [item.id for item in items])
    for item in items:
        assert item.variant_key == config_key("product", configs[item.id].choices, {})
        assert configs[item.id].choices.keys() == groups and configs[item.id].counts.keys() <= parts
        assert {row["id"] for row in item.composition_parts} <= parts
    codes = list(await db.scalars(select(DrukArmyProduct).where(DrukArmyProduct.product_id == kept)))
    assert len(codes) == 2 and all(
        code.sku_options is not None and set(code.sku_options) <= options.keys() for code in codes
    )
    files = list(
        await db.scalars(
            select(DrukArmyProductFile.part_id).where(DrukArmyProductFile.da_product_id.in_([c.id for c in codes]))
        )
    )
    assert None not in files and set(files) <= parts
    for model in (StockIssueLine, StockWriteOffLine):
        assert len(list(await db.scalars(select(model.id).where(model.product_id == kept)))) == 2


# --- the merge -----------------------------------------------------------------------------------


async def real(db, done: MergePlan) -> MergePlan:
    """The plan with the numbers the options it asked for have got."""
    named = {(option.group_id, option.name): option.id for option in done.options if option.id < 0}
    found = select(ProductVariantOption).where(ProductVariantOption.group_id.in_([group for group, _ in named]))
    rows = [(row.id, (row.group_id, row.name)) for row in await db.scalars(found)]
    return done.numbered({named[said]: number for number, said in rows if said in named})


async def one_pair(db, rng: random.Random, tag: str) -> bool:
    """Draws two products, lives in them and merges them; False – these two cannot be merged so."""
    numbers = itertools.count(1)
    shapes = [random_side(rng, number, numbers) for number in (1, 2)]
    shapes = [
        replace(one, parts=(*one.parts, shape_of_part(next(numbers), "Гвинт", 2, kind="purchased"))) for one in shapes
    ]
    drawn = plan(*shapes, random_answers(rng, *shapes))
    if drawn.problems or drawn.refusals:
        return False
    ids: dict[int, int] = {}
    first, second = [await written(db, shape, f"Виріб {tag}-{n}", ids) for n, shape in enumerate(shapes, 1)]
    await lived(db, rng, (first, second), tag)

    answers = numbered(drawn.answers, ids)
    was = await product_merge.sides(db, first, second)
    done = plan(was[0].side, was[1].side, answers)
    if done.problems or done.refusals:  # a part that is ordered and not counted in the other
        return False
    before, sold = await counted(db, (first, second), done.map.parts), await sells(db, first)
    seen = product_merge.revision(*was, answers)
    await product_merge.merge(db, first, second, answers, seen, actor=None, view=WorkshopView(), ask=anything)

    db.expire_all()
    done = await real(db, done)
    assert await db.get(Product, second) is None
    now = await counted(db, (first,), {})
    for name in before.keys() - {"finds"}:
        assert now[name] == before[name], name
    assert all(found <= now["finds"][line] for line, found in before["finds"].items())
    expected, kept = after(done, was[0].side, was[1].side), await side(db, first)
    assert {one.id: _bound(one) for one in kept.parts} == {number: _bound(one) for number, one in expected.items()}
    skus = {(row.id, row.sku, row.options) for row in was[0].side.skus}
    skus |= {(move.id, move.sku, move.options) for move in done.skus if move.options is not None}
    assert {(row.id, row.sku, row.options) for row in kept.skus} == skus
    sells_now, stands = await sells(db, first), done.map.target_standing
    group_of = {option: group.id for group in kept.groups for option, _ in group.options}
    for chosen, (kit, sku) in sold.items():
        here = chosen | set(stands.values())
        entered = [d for d in done.differences if d.kind == "enters_first"]
        new = {d.part_id: d.will for d in entered if covers(d, {group_of[option]: option for option in here})}
        assert sells_now[here] == ({**kit, **new}, sku or sells_now[here][1])
    await nobody_is_forgotten(db, first)
    await db.commit()
    return True


def _bound(one) -> tuple:
    bound = {group: set(options) for group, options in one.bound.items()}
    return one.qty_per_unit, bound, dict(one.own_counts), one.ignored, one.kind


async def many_pairs(db, seed: int, wanted: int) -> None:
    rng, merged = random.Random(seed), 0
    for at in itertools.count():
        merged += await one_pair(db, rng, f"{seed}-{at}")
        if merged == wanted:
            break
        assert at < wanted * 8, "too few of the drawn pairs can be merged"
    assert await broken(db) == []


@pytest.mark.parametrize("seed", range(6))
async def test_any_two_products(db_session, seed):
    await many_pairs(db_session, seed, 5)
