"""The one edit of an order's line, when BamDude itself makes it (spec drukarmy-progress)."""

from __future__ import annotations

from typing import NamedTuple

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select

from backend.app.models.customer import Customer
from backend.app.models.product import Product
from backend.app.models.project import Project, ProjectEvent
from backend.app.models.project_line import ProjectLine
from backend.app.schemas.project import ProjectLineUpdate
from backend.app.services import finished_stock, line_config
from backend.app.services.order_line_edit import LineChanged, edit_line

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class Line(NamedTuple):
    id: int
    project_id: int
    product_id: int


@pytest_asyncio.fixture
async def line(db_session) -> Line:
    """20 units of a product for a customer."""
    customer = Customer(name="Line edit customer")
    pipe = Product(name="Pipe")
    db_session.add_all([customer, pipe])
    await db_session.flush()
    order = Project(name="Line edit", status="active", customer_id=customer.id)
    db_session.add(order)
    await db_session.flush()
    row = ProjectLine(project_id=order.id, product_id=pipe.id, quantity=20, mode="product", sort_order=0)
    db_session.add(row)
    await db_session.flush()
    await line_config.seed_line(db_session, row, choices=None, counts=None)
    await db_session.commit()
    return Line(row.id, order.id, pipe.id)


async def _edit(db, line: Line, data: ProjectLineUpdate, **how) -> None:
    await edit_line(db, line.project_id, line.id, data, actor=None, creds=None, source="drukarmy", **how)


async def _events(db, line: Line) -> list[ProjectEvent]:
    return list(await db.scalars(select(ProjectEvent).where(ProjectEvent.project_id == line.project_id)))


async def _quantity(db, line: Line) -> int:
    return await db.scalar(select(ProjectLine.quantity).where(ProjectLine.id == line.id))


async def test_bamdude_changes_only_the_quantity(db_session, line):
    await _edit(db_session, line, ProjectLineUpdate(quantity=30), expected=20)
    await db_session.commit()
    assert await _quantity(db_session, line) == 30
    [event] = await _events(db_session, line)
    assert (event.kind, event.user_id) == ("line_changed", None)
    assert event.payload["source"] == "drukarmy"
    assert event.payload["changes"] == {"quantity": [20, 30]}


@pytest.mark.parametrize("data", [{"quantity": 30, "note": "x"}, {"note": "x"}, {}])
async def test_another_field_needs_a_person(db_session, line, data):
    with pytest.raises(ValueError, match="quantity"):
        await _edit(db_session, line, ProjectLineUpdate(**data))


async def test_a_line_that_moved_is_left_alone(db_session, line):
    (await db_session.get(ProjectLine, line.id)).quantity = 21
    await db_session.commit()
    with pytest.raises(LineChanged):
        await _edit(db_session, line, ProjectLineUpdate(quantity=30), expected=20)
    await db_session.rollback()
    assert await _quantity(db_session, line) == 21
    assert await _events(db_session, line) == []


@pytest.mark.parametrize("status", ["completed", "cancelled"])
async def test_a_line_of_a_closed_order_is_left_alone(db_session, line, status):
    order = await db_session.get(Project, line.project_id)
    order.status = status
    await db_session.commit()
    with pytest.raises(LineChanged):
        await _edit(db_session, line, ProjectLineUpdate(quantity=30), expected=20)
    await db_session.rollback()
    assert await _quantity(db_session, line) == 20
    assert await _events(db_session, line) == []


async def test_a_line_that_is_gone_is_left_alone(db_session, line):
    with pytest.raises(LineChanged):
        await edit_line(
            db_session,
            line.project_id,
            line.id + 1,
            ProjectLineUpdate(quantity=30),
            actor=None,
            creds=None,
            expected=20,
        )


async def test_below_what_is_issued_is_refused(db_session, line):
    item = await finished_stock.item_for(db_session, line.product_id, {}, create=True)
    await finished_stock.receive(db_session, item, 8)
    row = await db_session.get(ProjectLine, line.id)
    await finished_stock.reserve_for_line(db_session, row, 8)
    row.issued = 3
    await db_session.commit()
    with pytest.raises(HTTPException) as refused:
        await _edit(db_session, line, ProjectLineUpdate(quantity=5), expected=20)
    assert refused.value.status_code == 409
    assert refused.value.detail == "The quantity cannot go below what is issued and held for this order (8)"
