"""Deleting a product part: the orders that still want it, and taking it out of them
on the person's explicit choice (spec part-delete-removes-from-orders).

An order line's kit is a document — a catalog delete alone never moves it. With
``remove_from_orders`` every line of an ACTIVE order that wants the part takes 0 of it
through the line's one writer (a new revision, the journal); completed orders keep
their kits; a line whose stock moved, or a parts line of this part alone, refuses the
whole delete, nothing written; the removal asks ``orders:update`` and, when a line holds
stock, ``stock:move``.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.services import finished_stock, line_composition, line_config, order_draft
from backend.app.services.entity_codes import code_for
from backend.tests.integration.test_workshop_library_rights import _jwt, _user

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def clip_kit(db_session):
    """A product of «body» ×1 and «clip» ×3; orders A (active, 2 units), B (active, 1),
    C (completed, 1), each with one product line saved while the clip was in the kit."""
    product = Product(name="Holder")
    db_session.add(product)
    await db_session.flush()
    body = ProductPart(product_id=product.id, kind="printed", name="body", name_key="body.stl", qty_per_unit=1)
    clip = ProductPart(product_id=product.id, kind="printed", name="clip", name_key="clip.stl", qty_per_unit=3)
    db_session.add_all([body, clip])
    await db_session.flush()
    orders, lines = {}, {}
    for label, status, quantity in (("A", "active", 2), ("B", "active", 1), ("C", "completed", 1)):
        order = Project(name=f"Order {label}", status="active")
        db_session.add(order)
        await db_session.flush()
        line = ProjectLine(project_id=order.id, product_id=product.id, quantity=quantity, mode="product", sort_order=0)
        db_session.add(line)
        await db_session.flush()
        await line_config.seed_line(db_session, line, choices=None, counts=None)
        order.status = status
        orders[label], lines[label] = order.id, line.id
    await db_session.commit()
    return {"product": product.id, "body": body.id, "clip": clip.id, "orders": orders, "lines": lines}


async def _kit(db, kit) -> dict[str, dict[str, int]]:
    """``label → {part name: per}`` of every saved line, read through the one reader."""
    catalog = (
        (
            await db.execute(
                select(ProductPart)
                .where(ProductPart.product_id == kit["product"])
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    lines = [await db.get(ProjectLine, line_id, populate_existing=True) for line_id in kit["lines"].values()]
    comps = await line_composition.compositions_for_lines(db, lines, {kit["product"]: catalog})
    return {label: {part.name: per for part, per in comps[line_id]} for label, line_id in kit["lines"].items()}


def _url(kit, tail=""):
    return f"/api/v1/products/{kit['product']}/parts/{kit['clip']}{tail}"


async def test_orders_wanting_the_part_are_the_active_ones(committing_client, clip_kit):
    response = await committing_client.get(_url(clip_kit, "/orders"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 2
    assert body["orders"] == [
        {
            "project_id": clip_kit["orders"]["A"],
            "code": code_for("order", clip_kit["orders"]["A"]),
            "name": "Order A",
            "quantity": 6,
            "blocked": None,
        },
        {
            "project_id": clip_kit["orders"]["B"],
            "code": code_for("order", clip_kit["orders"]["B"]),
            "name": "Order B",
            "quantity": 3,
            "blocked": None,
        },
    ]


async def test_delete_alone_leaves_the_orders_their_kits(committing_client, db_session, clip_kit):
    response = await committing_client.delete(_url(clip_kit))
    assert response.status_code == 200, response.text
    assert await db_session.get(ProductPart, clip_kit["clip"], populate_existing=True) is None
    kits = await _kit(db_session, clip_kit)
    assert kits["A"] == {"body": 1, "clip": 3}
    assert kits["C"] == {"body": 1, "clip": 3}


async def test_delete_with_removal_takes_the_part_out_of_active_orders(committing_client, db_session, clip_kit):
    response = await committing_client.delete(_url(clip_kit), params={"remove_from_orders": "true"})
    assert response.status_code == 200, response.text
    assert await db_session.get(ProductPart, clip_kit["clip"], populate_existing=True) is None
    kits = await _kit(db_session, clip_kit)
    assert kits["A"] == {"body": 1}
    assert kits["B"] == {"body": 1}
    # A completed order is history: its kit stays as it shipped.
    assert kits["C"] == {"body": 1, "clip": 3}
    # Each active line got a revision of its own, through the line's one writer, journaled.
    for label in ("A", "B"):
        line = await db_session.get(ProjectLine, clip_kit["lines"][label], populate_existing=True)
        assert len(line.composition_revisions) == 2
        events = (
            (
                await db_session.execute(
                    select(ProjectEvent.kind).where(ProjectEvent.project_id == clip_kit["orders"][label])
                )
            )
            .scalars()
            .all()
        )
        assert "line_configured" in events


@pytest.mark.parametrize("column", ["received", "written_off"])
async def test_a_line_whose_stock_moved_refuses_the_whole_delete(committing_client, db_session, clip_kit, column):
    await db_session.execute(update(ProjectLine).where(ProjectLine.id == clip_kit["lines"]["B"]).values({column: 1}))
    await db_session.commit()
    # The dialog marks the order before the person sends.
    listed = (await committing_client.get(_url(clip_kit, "/orders"))).json()["orders"]
    assert [o["blocked"] for o in listed] == [None, "stock_moved"]
    response = await committing_client.delete(_url(clip_kit), params={"remove_from_orders": "true"})
    assert response.status_code == 409, response.text
    assert code_for("order", clip_kit["orders"]["B"]) in response.json()["detail"]
    # Nothing written: the part is in the catalog and every kit still holds it.
    assert await db_session.get(ProductPart, clip_kit["clip"], populate_existing=True) is not None
    kits = await _kit(db_session, clip_kit)
    assert kits["A"] == {"body": 1, "clip": 3}
    assert kits["B"] == {"body": 1, "clip": 3}


async def test_the_plan_names_an_unplanned_part_and_why(committing_client, db_session, clip_kit):
    """The order 22 case: a part deleted after the line was saved is outstanding, no
    plate makes it — the preview names it by the line's own name and says why."""
    response = await committing_client.delete(_url(clip_kit))
    assert response.status_code == 200, response.text
    data = await order_draft.inputs(db_session, clip_kit["orders"]["A"])
    _plan, coverage, _issues, _targets = order_draft.project(data, [])
    rows = {row["name"]: row for row in order_draft.described_coverage(data, coverage)}
    assert rows["clip"]["missing"] == 6
    assert rows["clip"]["reason"] == "no_plate"
    assert rows["body"]["name"] == "body"
    # The rows the working plan stores are not touched.
    assert "name" not in coverage[0]


async def test_a_parts_line_of_this_part_alone_refuses_and_is_named(committing_client, db_session, clip_kit):
    """A parts line needs at least one part: 0 of its only part is no line the removal may
    write. The dialog marks the order, the delete refuses with its code, nothing written."""
    order = Project(name="Order D", status="active")
    db_session.add(order)
    await db_session.flush()
    line = ProjectLine(project_id=order.id, product_id=clip_kit["product"], quantity=1, mode="parts", sort_order=0)
    db_session.add(line)
    await db_session.flush()
    await line_config.seed_line(db_session, line, choices=None, counts={clip_kit["clip"]: 4})
    await db_session.commit()
    listed = {o["project_id"]: o for o in (await committing_client.get(_url(clip_kit, "/orders"))).json()["orders"]}
    assert listed[order.id]["blocked"] == "parts_alone"
    assert listed[order.id]["quantity"] == 4
    assert listed[clip_kit["orders"]["A"]]["blocked"] is None
    response = await committing_client.delete(_url(clip_kit), params={"remove_from_orders": "true"})
    assert response.status_code == 409, response.text
    assert code_for("order", order.id) in response.json()["detail"]
    assert "parts line" in response.json()["detail"]
    assert await db_session.get(ProductPart, clip_kit["clip"], populate_existing=True) is not None
    assert (await _kit(db_session, clip_kit))["A"] == {"body": 1, "clip": 3}


async def test_a_reader_without_orders_gets_the_count_alone(committing_client, db_session, clip_kit):
    await _user(db_session, "pdo_catalog", ["products:read"])
    response = await committing_client.get(_url(clip_kit, "/orders"), headers=await _jwt("pdo_catalog"))
    assert response.status_code == 200, response.text
    assert response.json() == {"count": 2, "orders": None}


async def test_the_removal_asks_the_right_to_change_orders(committing_client, db_session, clip_kit):
    await _user(db_session, "pdo_editor", ["products:read", "products:update"])
    refused = await committing_client.delete(
        _url(clip_kit), params={"remove_from_orders": "true"}, headers=await _jwt("pdo_editor")
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["error"] == "consequence_right_required"
    assert refused.json()["detail"]["right"] == "orders:update"
    assert await db_session.get(ProductPart, clip_kit["clip"], populate_existing=True) is not None
    assert (await _kit(db_session, clip_kit))["A"] == {"body": 1, "clip": 3}
    # Without the flag the same person deletes the part; the orders keep it.
    kept = await committing_client.delete(_url(clip_kit), headers=await _jwt("pdo_editor"))
    assert kept.status_code == 200, kept.text
    assert (await _kit(db_session, clip_kit))["A"] == {"body": 1, "clip": 3}


async def test_a_line_holding_ready_units_asks_stock_move_and_gives_them_back(committing_client, db_session, clip_kit):
    """Ready units the line held follow it to the position of its new kit — none here, so
    they go back to the shelf — which is a stock movement: ``stock:move`` is asked too."""
    product = await db_session.get(Product, clip_kit["product"])
    item = await finished_stock.item_for(db_session, product.id, {}, create=True)
    await finished_stock.receive(db_session, item, 3)
    line_a = await db_session.get(ProjectLine, clip_kit["lines"]["A"])
    assert await finished_stock.reserve_for_line(db_session, line_a, 1) == 1
    await db_session.commit()
    await _user(db_session, "pdo_orders", ["products:read", "products:update", "orders:read", "orders:update"])
    refused = await committing_client.delete(
        _url(clip_kit), params={"remove_from_orders": "true"}, headers=await _jwt("pdo_orders")
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["error"] == "consequence_right_required"
    assert refused.json()["detail"]["right"] == "stock:move"
    assert (await _kit(db_session, clip_kit))["A"] == {"body": 1, "clip": 3}
    await _user(
        db_session, "pdo_keeper", ["products:read", "products:update", "orders:read", "orders:update", "stock:move"]
    )
    response = await committing_client.delete(
        _url(clip_kit), params={"remove_from_orders": "true"}, headers=await _jwt("pdo_keeper")
    )
    assert response.status_code == 200, response.text
    line_a = await db_session.get(ProjectLine, clip_kit["lines"]["A"], populate_existing=True)
    assert line_a.from_finished == 0
    assert (await _kit(db_session, clip_kit))["A"] == {"body": 1}
    changes = (
        (
            await db_session.execute(
                select(ProjectEvent.payload).where(
                    ProjectEvent.project_id == clip_kit["orders"]["A"], ProjectEvent.kind == "line_changed"
                )
            )
        )
        .scalars()
        .all()
    )
    assert any(c.get("changes", {}).get("from_finished") == [1, 0] for c in changes)


async def test_the_forecast_preview_route_names_the_parts(committing_client, clip_kit):
    response = await committing_client.delete(_url(clip_kit))
    assert response.status_code == 200, response.text
    preview = await committing_client.post(
        f"/api/v1/projects/{clip_kit['orders']['A']}/plan/forecast-preview",
        json={"client_revision": "r1", "entries": []},
    )
    assert preview.status_code == 200, preview.text
    rows = {row["name"]: row for row in preview.json()["coverage"]}
    assert rows["clip"]["missing"] == 6
    assert rows["clip"]["reason"] == "no_plate"
