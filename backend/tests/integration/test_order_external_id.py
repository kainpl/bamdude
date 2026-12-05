"""An order's external ID (spec workshop-variant-order-and-order-external-id, rules 5–11).

Free text up to 128 characters, trimmed, blank = none, not unique; the list finds an
order by it, a change of it is journaled, and a duplicate takes neither it nor the link.
"""

import pytest
from sqlalchemy import select

from backend.app.models.project import ProjectEvent

pytestmark = pytest.mark.integration

ORDERS = "/api/v1/projects/"


async def _create(client, **fields) -> dict:
    r = await client.post(ORDERS, json={"name": "O", **fields})
    assert r.status_code in (200, 201), r.text
    return r.json()


@pytest.mark.asyncio
async def test_an_order_keeps_its_external_id_trimmed(committing_client):
    order = await _create(committing_client, external_id="  12345 ")
    assert order["external_id"] == "12345"
    url = f"{ORDERS}{order['id']}"
    assert (await committing_client.get(url)).json()["external_id"] == "12345"
    r = await committing_client.patch(url, json={"external_id": "   "})
    assert r.status_code == 200, r.text
    assert r.json()["external_id"] is None
    assert (await committing_client.patch(url, json={"external_id": "x" * 129})).status_code == 422
    assert (await committing_client.patch(url, json={"external_id": "x" * 128})).json()["external_id"] == "x" * 128
    # Not unique: another order may carry the same number.
    assert (await _create(committing_client, external_id="x" * 128))["external_id"] == "x" * 128


@pytest.mark.asyncio
async def test_the_list_carries_and_finds_the_external_id(committing_client):
    order = await _create(committing_client, external_id="DA-12345")
    await _create(committing_client, name="Other")
    page = (await committing_client.get(ORDERS, params={"page": 1, "q": "2345"})).json()
    assert [row["id"] for row in page["items"]] == [order["id"]]
    assert page["items"][0]["external_id"] == "DA-12345"
    flat = (await committing_client.get(ORDERS)).json()
    assert next(row for row in flat if row["id"] == order["id"])["external_id"] == "DA-12345"


@pytest.mark.asyncio
async def test_changing_the_external_id_is_journaled(committing_client, db_session):
    order = await _create(committing_client)
    r = await committing_client.patch(f"{ORDERS}{order['id']}", json={"external_id": "DA-7"})
    assert r.status_code == 200, r.text
    payloads = (
        await db_session.scalars(
            select(ProjectEvent.payload).where(
                ProjectEvent.project_id == order["id"], ProjectEvent.kind == "fields_changed"
            )
        )
    ).all()
    assert any("external_id" in payload["fields"] for payload in payloads)


@pytest.mark.asyncio
async def test_a_duplicate_takes_neither_the_external_id_nor_the_link(committing_client):
    """Rule 11: the link is the order's page in the other system — a reorder is another order there."""
    order = await _create(committing_client, external_id="DA-7", url="https://da.example/orders/7", description="d")
    r = await committing_client.post(f"{ORDERS}{order['id']}/duplicate", json={})
    assert r.status_code == 200, r.text
    copy = r.json()
    assert (copy["external_id"], copy["url"]) == (None, None)
    assert copy["description"] == "d"  # the rest is still copied
