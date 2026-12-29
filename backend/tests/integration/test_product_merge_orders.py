"""Orders and stock of a product that goes into another one (spec workshop-product-merge, «Що куди переходить»).

No order and no shelf changes what it counts: an order's answer before the merge is its answer after it, but for
the numbers of what became something else. The same tests run on PostgreSQL
(``test_product_merge_orders_postgres.py``).
"""

from __future__ import annotations

from copy import deepcopy

import pytest
from sqlalchemy import select, update

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.customer import Customer
from backend.app.models.finished_stock import StockItem, StockItemMovement
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.product import Product, ProductPart, ProductPlate
from backend.app.models.project import ProjectEvent
from backend.app.models.project_line import ProjectLine, ProjectLinePartStock, ProjectProcurement
from backend.app.models.stock_issue import StockIssueLine
from backend.app.models.stock_write_off import StockWriteOffLine
from backend.app.services import finished_stock, part_stock, product_variants
from backend.app.services.entity_codes import code_for
from backend.app.services.line_composition import (
    compositions_for_items,
    compositions_for_lines,
    config_key,
    load_item_configs,
    load_line_configs,
)
from backend.app.services.printer_queues import ensure_printer_queue
from backend.app.services.product_gate import product_gate
from backend.tests.integration.test_drukarmy_known_product import (  # noqa: F401
    FLASK_1000,
    LID,
    farm,
    part,
    shop,
)
from backend.tests.integration.test_product_merge import broken, merge, product
from backend.tests.integration.test_product_merge_api import (  # noqa: F401
    FRAG,
    Twins,
    library_file,
    ordered,
    twins,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

SAME = (
    "id", "quantity", "mode", "units_printed", "from_stock_units", "from_finished", "from_kit_units", "assembled",
    "received", "issued", "held", "written_off", "covered_units", "progress", "archive_ids", "prints_in_progress",
    "prints_queued",
)  # fmt: skip


async def told(client, order_id: int) -> list[dict]:
    """What the order's page says of its lines, without the numbers that name rows of a product."""
    answer = await client.get(f"/api/v1/projects/{order_id}")
    assert answer.status_code == 200, answer.text

    def rows(parts: list[dict]) -> list[dict]:
        plain = [{k: v for k, v in p.items() if k not in ("part_id", "part_identity", "image")} for p in parts]
        return sorted(plain, key=lambda p: p["name"])

    return [
        {key: line[key] for key in SAME} | {"parts": rows(line["parts"]), "purchased": rows(line["purchased"])}
        for line in answer.json()["lines"]
    ]


async def parts_of(db, product_id: int) -> list[ProductPart]:
    found = select(ProductPart).where(ProductPart.product_id == product_id).order_by(ProductPart.id)
    return list(await db.scalars(found.execution_options(populate_existing=True)))


async def line_kit(db, line_id: int) -> dict[str, int]:
    line = await db.get(ProjectLine, line_id, populate_existing=True)
    found = await compositions_for_lines(db, [line], {line.product_id: await parts_of(db, line.product_id)})
    return {part.name: per for part, per in found[line.id]}


async def item_kit(db, item_id: int) -> dict[str, int]:
    item = await db.get(StockItem, item_id, populate_existing=True)
    found = await compositions_for_items(db, [item], {item.product_id: await parts_of(db, item.product_id)})
    return {part.name: per for part, per in found[item.id]}


async def shelf_of(db, line_id: int) -> int | None:
    line = await db.get(ProjectLine, line_id, populate_existing=True)
    item = await finished_stock.position_for_line(db, line, create=False)
    return item and item.id


async def one_option(db, product_id: int, group: str, option: str, **more) -> tuple[int, int]:
    """(group, option) of a new group with one option."""
    made = await product_variants.create_group(db, product_id, group, [option], **more)
    return made.id, made.options[0].id


# --- the case it was asked for -----------------------------------------------------------


async def test_the_owners_case(twins):  # noqa: F811
    db, client = twins.db, twins.client
    old, new = twins.farm.line.project_id, twins.order.id
    first_line, line_id, kind, frag = twins.farm.line.id, twins.line.id, twins.kind, twins.farm.frag

    async def the_firsts() -> dict:
        row = await db.get(ProjectLine, first_line, populate_existing=True)
        return deepcopy({column.key: getattr(row, column.key) for column in ProjectLine.__table__.columns})

    untouched = await the_firsts()
    were = [await told(client, order) for order in (old, new)]
    kit = await line_kit(db, line_id)
    assert kit == {"W1_DA_ur_1000": 1, "W1_DA_lid": 1, "W1_DA_bottom": 1}
    _, sample = await ordered(db, twins.first, 240, {kind: frag, twins.grams: twins.farm.w600})
    sold = await line_kit(db, sample.id)
    name = (await db.get(Product, twins.second)).name

    await merge(db, twins.first, twins.second)
    assert await broken(db) == []
    assert [await told(client, order) for order in (old, new)] == were

    line = await db.get(ProjectLine, line_id, populate_existing=True)
    options = {o.name: o.id for g in await product_variants.groups(db, twins.first) for o in g.options}
    choices = {kind: frag, twins.grams: options["1000"]}
    config = (await load_line_configs(db, [line.id]))[line.id]
    assert (line.product_id, line.quantity, config.choices, config.counts) == (twins.first, 17, choices, {})
    assert line.config_key == config_key("product", choices, {})
    assert len(line.composition_revisions) == 1  # nobody changed the order
    saved = line.composition_revisions[-1]
    assert [(c["group_name"], c["option_name"], c["is_default"]) for c in saved["configuration"]["choices"]] == [
        ("Тип", FRAG, True),
        ("Вага", "1000", False),
    ]
    now = {part.id: part.composition_identity for part in await parts_of(db, twins.first)}
    assert {row["name"]: row["qty"] for row in saved["parts"]} == kit == await line_kit(db, line_id)
    assert all(now[row["id"]] == row["identity"] for row in saved["parts"])
    assert {row["id"] for row in saved["parts"]} == {
        twins.farm.parts["lid"],
        twins.farm.parts["bottom"],
        twins.theirs["flask"],
    }

    assert await the_firsts() == untouched
    _, again = await ordered(db, twins.first, 240, {kind: frag, twins.grams: twins.farm.w600})
    assert await line_kit(db, again.id) == sold == await line_kit(db, sample.id)
    # A new order of what came: the kit of the second and the screws the preview named.
    _, big = await ordered(db, twins.first, 1, choices)
    assert sorted((await line_kit(db, big.id)).values()) == [1, 1, 1, 4]

    events = list(await db.scalars(select(ProjectEvent).where(ProjectEvent.kind == "product_merged")))
    assert [(event.project_id, event.payload) for event in events] == [
        (new, {"from": name, "from_code": code_for("product", twins.second), "to": "Свій"})
    ]


async def test_the_journal_says_it_once_an_order(db_session):
    db = db_session
    first, second = await product(db, "Перший"), await product(db, "Другий")
    for of in (first, second):
        await part(db, of, "lid.stl")
    order, _ = await ordered(db, second.id, 1)
    await ordered(db, second.id, 2, order=order)
    other, _ = await ordered(db, second.id, 3, mode="parts", counts={(await parts_of(db, second.id))[0].id: 1})
    await ordered(db, first.id, 4)
    await merge(db, first.id, second.id)
    events = select(ProjectEvent.project_id).where(ProjectEvent.kind == "product_merged")
    assert sorted(await db.scalars(events)) == [order.id, other.id]


# --- the shelves --------------------------------------------------------------------------


async def test_a_line_finds_its_shelf(twins):  # noqa: F811
    db, client, line_id, order = twins.db, twins.client, twins.line.id, twins.order.id
    await product_gate(db, [twins.second])
    await finished_stock.produce_for_line(db, twins.line, 9)
    item = await finished_stock.position_for_line(db, twins.line, create=False)
    await finished_stock.receive(db, item, 3)
    await finished_stock.set_params(db, item, {"location": "А-3", "min_qty": 2})
    customer = Customer(name="Acme")
    db.add(customer)
    await db.flush()
    twins.order.customer_id = customer.id
    await db.commit()
    item_id, path = item.id, f"/api/v1/projects/{order}/fulfilment"

    async def stock() -> list:
        row = await db.get(StockItem, item_id, populate_existing=True)
        moves = await db.scalars(select(StockItemMovement).order_by(StockItemMovement.id))
        columns = [c.key for c in StockItemMovement.__table__.columns]
        return [
            (row.on_hand, row.reserved, row.location, row.min_qty, row.created_at),
            [tuple(getattr(move, column) for column in columns) for move in moves],
        ]

    async def fulfil(**numbers) -> dict:
        body = {"lines": [{"line_id": line_id, **numbers}], "write_off_note": "тріснула"}
        answer = await client.post(path, json=body)
        assert answer.status_code == 200, answer.text
        return answer.json()

    await fulfil(issue=4)
    was, page = await stock(), await told(client, order)
    assert was[0][:2] == (8, 5)

    await merge(db, twins.first, twins.second, first_only={twins.screw: False})
    assert await broken(db) == []
    assert await stock() == was and await told(client, order) == page
    assert await shelf_of(db, line_id) == item_id
    moved = await db.get(StockItem, item_id, populate_existing=True)
    config = (await load_item_configs(db, [item_id]))[item_id]
    line = (await load_line_configs(db, [line_id]))[line_id]
    assert (moved.product_id, config, moved.config_key) == (twins.first, line, f"#merged:{item_id}")
    assert moved.variant_key == config_key("product", line.choices, {})

    # Everything goes on from the same shelf.
    await product_gate(db, [twins.first])
    row = await db.get(ProjectLine, line_id, populate_existing=True)
    await finished_stock.produce_for_line(db, row, 2)
    await db.commit()
    await fulfil(issue=3)
    await fulfil(write_off=1)
    assert (await stock())[0][:2] == (6, 3)
    assert set(await db.scalars(select(StockItemMovement.item_id))) == {item_id}
    # A new order of that kit takes what is free there.
    _, new = await ordered(db, twins.first, 5, line.choices)
    assert await finished_stock.take_for_line(db, new, 5) == 3 and await shelf_of(db, new.id) == item_id
    shown = await client.get(f"/api/v1/stock/items/{item_id}")
    assert shown.status_code == 200 and shown.json()["code"] == code_for("stock_item", item_id)


@pytest.mark.parametrize("empty", ["first", "second"])
async def test_two_shelves_of_one_kit_stay_two(db_session, empty):
    db = db_session
    products = await product(db, "Перший"), await product(db, "Другий")
    items = []
    for of in products:
        await part(db, of, "lid.stl")
        items.append(await finished_stock.item_for(db, of.id, {}, create=True))
    await db.commit()
    full = items[empty == "first"]
    await finished_stock.receive(db, full, 5)
    await db.commit()
    ids, first = [item.id for item in items], products[0].id
    await merge(db, first, products[1].id)
    rows = list(await db.scalars(select(StockItem).order_by(StockItem.id).execution_options(populate_existing=True)))
    assert [(row.id, row.product_id) for row in rows] == [(item, first) for item in ids]
    assert [row.config_key for row in rows] == ["", f"#merged:{ids[1]}"]
    assert sum(row.on_hand for row in rows) == 5
    # The one with units is the shelf a new order is offered, and nobody makes a third.
    found = await finished_stock.item_for(db, first, {}, create=True)
    assert found.id == full.id
    _, line = await ordered(db, first, 7)
    assert await shelf_of(db, line.id) == full.id
    assert await finished_stock.take_for_line(db, line, 7) == 5


async def test_a_shelf_merged_twice_stays_its_own(db_session):
    db = db_session
    made = [await product(db, name) for name in ("Перший", "Другий", "Третій")]
    ids = [of.id for of in made]
    for of in made:
        await part(db, of, "lid.stl")
        await finished_stock.receive(db, await finished_stock.item_for(db, of.id, {}, create=True), 1)
        await db.commit()
    await merge(db, ids[1], ids[2])
    await merge(db, ids[0], ids[1])
    rows = list(await db.scalars(select(StockItem).execution_options(populate_existing=True)))
    assert {row.product_id for row in rows} == {ids[0]} and len({row.config_key for row in rows}) == 3


async def test_the_first_becomes_an_option_of_its_lines(db_session):
    """The first has no groups and is «600»; the second brings «Вага» with «1000» (point 4)."""
    db = db_session
    first, second = await product(db, "Перший"), await product(db, "Другий")
    weight, w1000 = await one_option(db, second.id, "Вага", "1000")
    await part(db, first, "flask_600.stl")
    for of in (first, second):
        await part(db, of, "lid.stl")
    await part(db, second, "flask_1000.stl", [w1000])
    ours, theirs = [await finished_stock.item_for(db, of.id, {}, create=True) for of in (first, second)]
    for item in (ours, theirs):
        await finished_stock.receive(db, item, 2)
    await db.commit()
    lines = [(await ordered(db, of.id, 1))[1].id for of in (first, second)]
    items, kits = [ours.id, theirs.id], [await line_kit(db, line) for line in lines]
    first_id = first.id
    await merge(db, first_id, second.id, first_as={weight: {"name": "600"}})
    (group,) = await product_variants.groups(db, first_id)
    w600 = next(o.id for o in group.options if o.name == "600")
    assert (group.id, group.default_option_id) == (weight, w600)
    configs = await load_line_configs(db, lines), await load_item_configs(db, items)
    for ids, found in zip((lines, items), configs, strict=True):
        assert [found[one].choices for one in ids] == [{weight: w600}, {weight: w1000}]
    keys = [row.config_key for row in await db.scalars(select(ProjectLine).order_by(ProjectLine.id))]
    assert keys == [f"{weight}={w600}", f"{weight}={w1000}"]
    assert [await shelf_of(db, line) for line in lines] == items
    assert [await line_kit(db, line) for line in lines] == kits
    assert [await item_kit(db, item) for item in items] == kits
    # New orders of either find the same shelves.
    for option, item in ((w600, items[0]), (w1000, items[1])):
        _, line = await ordered(db, first_id, 1, {weight: option})
        assert await shelf_of(db, line.id) == item


# --- what a line has of its own ----------------------------------------------------------


async def test_changed_counts_and_what_a_group_took_later(twins):  # noqa: F811
    """A count the line changed is its own after the merge; an option it only read from the second's standard
    does not become the first's."""
    db, theirs = twins.db, twins.theirs
    their_kind = await product_variants.create_group(db, twins.second, "Тип", ["Навчальний"])
    choices = {twins.variant: twins.w1000, their_kind.id: their_kind.options[0].id}
    counts = {theirs["lid"]: 3, theirs["bottom"]: 0}
    _, line = await ordered(db, twins.second, 2, choices, counts=counts)
    kit = await line_kit(db, line.id)
    assert kit == {"W1_DA_ur_1000": 1, "W1_DA_lid": 3}
    await merge(db, twins.first, twins.second)
    options = {o.name: o.id for g in await product_variants.groups(db, twins.first) for o in g.options}
    config = (await load_line_configs(db, [line.id]))[line.id]
    assert config.choices == {twins.kind: options["Навчальний"], twins.grams: options["1000"]}
    assert config.counts[twins.farm.parts["lid"]] == 3
    row = await db.get(ProjectLine, line.id, populate_existing=True)
    assert row.config_key == config_key("product", config.choices, config.counts)
    changed = row.composition_revisions[-1]["configuration"]["changed_parts"]
    assert {(one["part_id"], one["name"], one["qty"]) for one in changed} == {
        (twins.farm.parts["lid"], "W1_DA_lid", 3),
        (twins.farm.parts["bottom"], "W1_DA_bottom", 0),
    }
    assert await line_kit(db, line.id) == kit
    # Its editor changes one count and leaves the rest.
    path = f"/api/v1/projects/{row.project_id}/lines/{line.id}/configuration"
    answer = await twins.client.put(path, json={"part_edits": {str(theirs["flask"]): 2}})
    assert answer.status_code == 200, answer.text
    assert await line_kit(db, line.id) == {**kit, "W1_DA_ur_1000": 2}


async def test_a_line_of_parts(twins):  # noqa: F811
    db, client, theirs, ours = twins.db, twins.client, twins.theirs, twins.farm.parts
    counts = {theirs["flask"]: 3, theirs["lid"]: 2}
    order, line = await ordered(db, twins.second, 1, mode="parts", counts=counts)
    await part_stock.receive_parts_for_line(db, line, {theirs["flask"]: 1, theirs["lid"]: 2}, created_by=None)
    await part_stock.write_off_parts_for_line(
        db, line, {theirs["lid"]: 1}, note="тріснула", created_by=None, write_off_id=None
    )
    await db.commit()
    was, kit = await told(client, order.id), await line_kit(db, line.id)
    assert was[0]["held"] == 2
    await merge(db, twins.first, twins.second)
    assert await broken(db) == []
    config = (await load_line_configs(db, [line.id]))[line.id]
    wanted = {theirs["flask"]: 3, ours["lid"]: 2}
    assert (config.choices, config.counts) == ({}, wanted)
    row = await db.get(ProjectLine, line.id, populate_existing=True)
    assert (row.product_id, row.config_key) == (twins.first, config_key("parts", {}, wanted))
    assert row.composition_revisions[-1]["configuration"]["choices"] == []
    assert await told(client, order.id) == was and await line_kit(db, line.id) == kit
    counters = await db.scalars(select(ProjectLinePartStock).execution_options(populate_existing=True))
    assert {(one.part_id, one.received, one.written_off) for one in counters} == {
        (theirs["flask"], 1, 0),
        (ours["lid"], 2, 1),
    }


async def test_extra_parts_and_recounts_follow_the_part(twins):  # noqa: F811
    db, client, theirs, ours = twins.db, twins.client, twins.theirs, twins.farm.parts
    for name, percent in (("lid", 10), ("flask", 20)):
        (await db.get(ProductPart, theirs[name])).extra_percent = percent
    order, line = await ordered(db, twins.second, 10, twins_choice(twins))
    assert line.extra_percentages == {str(theirs["lid"]): 10, str(theirs["flask"]): 20}
    line.part_count_adjustments = {str(theirs["lid"]): -1, str(theirs["flask"]): 2}
    await db.commit()
    was = await told(client, order.id)
    assert {p["name"]: p["need"] for p in was[0]["parts"]} == {
        "W1_DA_lid": 11,
        "W1_DA_ur_1000": 12,
        "W1_DA_bottom": 10,
    }
    await merge(db, twins.first, twins.second)
    row = await db.get(ProjectLine, line.id, populate_existing=True)
    assert row.extra_percentages == {str(ours["lid"]): 10, str(theirs["flask"]): 20}
    assert row.part_count_adjustments == {str(ours["lid"]): -1, str(theirs["flask"]): 2}
    assert await told(client, order.id) == was


def twins_choice(twins: Twins) -> dict[int, int]:  # noqa: F811
    return {twins.variant: twins.w1000}


async def test_acquired_adds_up(db_session):
    db = db_session
    first, second = await product(db, "Перший"), await product(db, "Другий")
    for of in (first, second):
        await part(db, of, "lid.stl")
    magnets = [
        await part(db, of, "Магніт", kind="purchased", aliases=None, name_key="purchased:магніт")
        for of in (first, second)
    ]
    glue = await part(db, second, "Клей", kind="purchased", aliases=None, name_key="purchased:клей")
    both, _ = await ordered(db, first.id, 9)
    await ordered(db, second.id, 9, order=both)
    only_second, _ = await ordered(db, second.id, 9)
    only_first, _ = await ordered(db, first.id, 9)
    ours, theirs = (magnet.id for magnet in magnets)
    for order, magnet, count in (
        (both, ours, 3),
        (both, theirs, 5),
        (both, glue.id, 1),
        (only_second, theirs, 2),
        (only_first, ours, 7),
    ):
        db.add(ProjectProcurement(project_id=order.id, product_part_id=magnet, quantity_acquired=count))
    await db.commit()
    await merge(db, first.id, second.id)
    assert await broken(db) == []
    rows = await db.scalars(select(ProjectProcurement).execution_options(populate_existing=True))
    assert {(row.project_id, row.product_part_id): row.quantity_acquired for row in rows} == {
        (both.id, ours): 8,
        (both.id, glue.id): 1,
        (only_second.id, ours): 2,
        (only_first.id, ours): 7,
    }


async def test_a_line_with_no_saved_kit(twins):  # noqa: F811
    """A row from before the kits were saved keeps the kit it reads now – of either product."""
    db, client = twins.db, twins.client
    ours = await finished_stock.item_for(db, twins.first, {}, create=True)
    theirs = await finished_stock.item_for(db, twins.second, twins_choice(twins), create=True)
    await db.commit()
    items, lines = [ours.id, theirs.id], [twins.farm.line.id, twins.line.id]
    orders = twins.farm.line.project_id, twins.order.id
    parts_line = (await ordered(db, twins.second, 1, mode="parts", counts={twins.theirs["lid"]: 2}))[1].id
    lines.append(parts_line)
    await db.execute(update(ProjectLine).values(composition_revisions=None))
    await db.execute(update(StockItem).values(composition_parts=None, variant_key=None))
    await db.commit()
    db.expire_all()
    kits = [await line_kit(db, line) for line in lines], [await item_kit(db, item) for item in items]
    pages = [await told(client, order) for order in orders]
    await merge(db, twins.first, twins.second)

    def numbers(kit: dict[str, int]) -> list[int]:
        return sorted(kit.values())

    now = [await line_kit(db, line) for line in lines], [await item_kit(db, item) for item in items]
    assert [list(map(numbers, some)) for some in now] == [list(map(numbers, some)) for some in kits]
    for row in await db.scalars(select(ProjectLine).execution_options(populate_existing=True)):
        assert len(row.composition_revisions) == 1
    for row in await db.scalars(select(StockItem).execution_options(populate_existing=True)):
        assert row.composition_parts and row.variant_key
    assert [await shelf_of(db, line) for line in lines[:2]] == items
    assert [await told(client, order) for order in orders] == pages


# --- the plan of an order -----------------------------------------------------------------


async def test_the_working_plan(twins):  # noqa: F811
    db, client, order, line = twins.db, twins.client, twins.order.id, twins.line.id
    both = await library_file(db, "both.gcode.3mf", [{FLASK_1000: 1}], twins.first, twins.second)
    own = await library_file(db, "one.gcode.3mf", [{FLASK_1000: 1}, {LID: 2}], twins.second)
    plates = {
        (row.product_id, row.library_file_id, row.plate_index): row.id for row in await db.scalars(select(ProductPlate))
    }
    second, path = twins.second, f"/api/v1/projects/{order}/working-plan"
    targets = {
        "shared": plates[second, both.id, 1],
        "own": plates[second, own.id, 1],
        "renamed": plates[second, own.id, 2],
    }
    entries = [
        {"entry_id": name, "line_id": line, "plate_id": plate, "count": 4, "manual": True, "target": {"kind": "auto"}}
        for name, plate in targets.items()
    ]
    token = (await client.get(f"/api/v1/projects/{order}/plan")).json()["inputs_token"]
    made = await client.put(path, json={"expected_revision": 0, "inputs_token": token, "entries": entries})
    assert made.status_code == 200 and made.json()["issues"] == [], made.text
    state = made.json()
    saved = await client.post(
        f"{path}/save",
        json={
            "expected_revision": state["revision"],
            "expected_saved_revision": 0,
            "expected_epoch": state["epoch"],
            "inputs_token": state["inputs_token"],
        },
    )
    assert saved.status_code == 200, saved.text

    await merge(db, twins.first, second)
    now = (await client.get(path)).json()
    wanted = {**targets, "shared": plates[twins.first, both.id, 1]}
    assert now["revision"] == state["revision"] + 1
    for of in (now["entries"], now["saved_entries"]):
        assert {entry["entry_id"]: entry["plate_id"] for entry in of} == wanted
    assert {issue["entry_id"]: issue["code"] for issue in now["issues"]} == {
        "shared": "source_changed",
        "renamed": "source_changed",
    }
    late = await client.put(path, json={"expected_revision": state["revision"], "entries": entries})
    assert late.status_code == 409 and "plan_conflict" in late.text


async def test_a_plan_with_nothing_of_it_stands(twins):  # noqa: F811
    """Nothing on the plan is renumbered – its revision is its people's."""
    db, client, order, line = twins.db, twins.client, twins.order.id, twins.line.id
    own = await library_file(db, "one.gcode.3mf", [{FLASK_1000: 1}], twins.second)
    plate = await db.scalar(select(ProductPlate.id).where(ProductPlate.library_file_id == own.id))
    path = f"/api/v1/projects/{order}/working-plan"
    token = (await client.get(f"/api/v1/projects/{order}/plan")).json()["inputs_token"]
    entry = {"entry_id": "a", "line_id": line, "plate_id": plate, "count": 4, "target": {"kind": "auto"}}
    made = await client.put(path, json={"expected_revision": 0, "inputs_token": token, "entries": [entry]})
    assert made.status_code == 200, made.text
    await merge(db, twins.first, twins.second)
    now = (await client.get(path)).json()
    assert (now["revision"], now["issues"]) == (made.json()["revision"], [])


# --- parts on the shelf, prints, documents -------------------------------------------------


async def test_free_parts_add_up(twins):  # noqa: F811
    db, client, theirs, ours = twins.db, twins.client, twins.theirs, twins.farm.parts
    await part_stock.move(db, part_id=ours["lid"], delta=4, reason="manual")
    for name, count in (("lid", 6), ("flask", 2), ("bottom", 2)):
        await part_stock.move(db, part_id=theirs[name], delta=count, reason="manual")
    held = await part_stock.reserve_for_line(
        db, twins.line, 2, comp=await part_stock.line_composition_of(db, twins.line), created_by=None
    )
    await db.commit()
    assert held == 2
    was = await told(client, twins.order.id)
    moves = select(ProductPartStockMovement.id, ProductPartStockMovement.delta).order_by(ProductPartStockMovement.id)
    history = (await db.execute(moves)).all()
    await merge(db, twins.first, twins.second)
    assert await broken(db) == []
    assert {pid: n for pid, n in (await part_stock.balances(db, twins.first)).items() if n} == {ours["lid"]: 8}
    assert (await db.execute(moves)).all() == history
    line = await db.get(ProjectLine, twins.line.id, populate_existing=True)
    assert await part_stock.reserved_units_for_line(db, line) == 2
    assert await told(client, twins.order.id) == was
    assert await part_stock.reserved_parts_for_line(db, line) == {
        ours["lid"]: 2,
        ours["bottom"]: 2,
        theirs["flask"]: 2,
    }


async def test_what_was_printed_still_counts(twins, printer_factory):  # noqa: F811
    db, client, order, line = twins.db, twins.client, twins.order.id, twins.line.id
    sliced = await library_file(db, "one.gcode.3mf", [{FLASK_1000: 2}, {LID: 5}], twins.second)
    keys = {name: (await db.get(ProductPart, one)).name_key for name, one in twins.theirs.items()}
    for number, (of_line, status, parts) in enumerate(
        [
            (line, "completed", {"flask": 4, "lid": 3}),
            (None, "completed", {"bottom": 6}),
            (line, "printing", {"lid": 5}),
        ]
    ):
        run = PrintArchive(
            project_id=order,
            project_line_id=of_line,
            library_file_id=sliced.id,
            plate_index=2,
            filename=f"run {number}",
            file_path="",
            file_size=0,
            status=status,
            quantity=1,
        )
        db.add(run)
        await db.flush()
        for name, count in parts.items():
            row = PrintArchivePart(archive_id=run.id, name=name, name_key=keys[name], quantity=count, defective=0)
            db.add(row)
    printer = await printer_factory()
    await ensure_printer_queue(db, printer.id)
    job = PrintQueueItem(
        queue_id=printer.id, library_file_id=sliced.id, plate_id=2, project_id=order, project_line_id=line,
        status="pending",
    )  # fmt: skip
    db.add(job)
    await db.commit()
    was = await told(client, order)
    assert {p["name"]: (p["usable"], p["in_progress"], p["queued"]) for p in was[0]["parts"]} == {
        "W1_DA_ur_1000": (4, 0, 0),
        "W1_DA_lid": (3, 5, 5),
        "W1_DA_bottom": (6, 0, 0),
    }
    job_id, columns = job.id, [column.key for column in PrintQueueItem.__table__.columns]
    row = {column: getattr(job, column) for column in columns}
    await merge(db, twins.first, twins.second)
    assert await told(client, order) == was
    job = await db.get(PrintQueueItem, job_id, populate_existing=True)
    assert {column: getattr(job, column) for column in columns} == row


async def test_documents_keep_their_words(twins):  # noqa: F811
    db, client = twins.db, twins.client
    item = await finished_stock.item_for(db, twins.second, twins_choice(twins), create=True)
    await finished_stock.receive(db, item, 5)
    await part_stock.move(db, part_id=twins.theirs["lid"], delta=6, reason="manual")
    customer = Customer(name="Acme")
    db.add(customer)
    await db.commit()
    lines = [
        {"item_id": item.id, "qty": 1, "expected": 5},
        {"part_id": twins.theirs["lid"], "qty": 2, "expected": 6},
    ]
    issued = await client.post("/api/v1/stock-issues/", json={"customer_id": customer.id, "lines": lines})
    assert issued.status_code == 201, issued.text
    lines[0]["expected"], lines[1]["expected"] = 4, 4
    act = await client.post("/api/v1/stock/write-offs", json={"note": "тріснуло", "lines": lines})
    assert act.status_code == 201, act.text

    async def documents(model) -> list[dict]:
        rows = await db.scalars(select(model).order_by(model.id).execution_options(populate_existing=True))
        return [{column.key: getattr(row, column.key) for column in model.__table__.columns} for row in rows]

    was = [await documents(model) for model in (StockIssueLine, StockWriteOffLine)]
    assert all(len(rows) == 2 and {row["product_id"] for row in rows} == {twins.second} for rows in was)
    await merge(db, twins.first, twins.second)
    now = [await documents(model) for model in (StockIssueLine, StockWriteOffLine)]
    assert now == [[{**row, "product_id": twins.first} for row in rows] for rows in was]
    note = await client.get(f"/api/v1/stock-issues/{issued.json()['issue_id']}")
    assert note.status_code == 200 and "Корпус" in note.text
