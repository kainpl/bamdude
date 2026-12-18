"""Deleting a product part: the orders that still want it, and taking it out of them
on the person's explicit choice (spec part-delete-removes-from-orders).

An order line's kit is a document — a catalog delete alone never moves it. With
``remove_from_orders`` every line of an ACTIVE order that wants the part takes 0 of it
through the line's one writer (a new revision, the journal); completed orders keep
their kits; a line whose stock moved refuses the whole delete, nothing written.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.services import line_composition, line_config, order_draft
from backend.app.services.entity_codes import code_for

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
        },
        {
            "project_id": clip_kit["orders"]["B"],
            "code": code_for("order", clip_kit["orders"]["B"]),
            "name": "Order B",
            "quantity": 3,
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


async def test_a_line_whose_stock_moved_refuses_the_whole_delete(committing_client, db_session, clip_kit):
    await db_session.execute(update(ProjectLine).where(ProjectLine.id == clip_kit["lines"]["B"]).values(received=1))
    await db_session.commit()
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
