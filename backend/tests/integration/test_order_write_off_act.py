"""An order's write-off is an act too — one ``WO-…`` per batch, its basis the order (spec
workshop-write-offs-and-manual-issue, item 14)."""

import pytest
from sqlalchemy import func, select

from backend.app.models.finished_stock import StockItemMovement
from backend.app.models.part_stock import ProductPartStockMovement
from backend.app.models.project import ProjectEvent
from backend.app.models.stock_write_off import StockWriteOff, StockWriteOffLine
from backend.app.services import order_fulfilment, stock_write_offs
from backend.app.services.entity_codes import code_for
from backend.app.services.order_fulfilment import LineRequest
from backend.app.services.stock_issues import Recipient
from backend.tests.integration.test_order_write_off import _line, _print, shop  # noqa: F401 — the fixture

pytestmark = pytest.mark.integration


async def _apply(db, shop, requests, *, write_off_note=None):
    await db.commit()
    return await order_fulfilment.apply(
        db,
        shop["order"],
        requests,
        recipient=Recipient(name="Ivan"),
        waybill=None,
        note=None,
        complete=False,
        actor=None,
        write_off_note=write_off_note,
    )


@pytest.mark.asyncio
async def test_an_order_write_off_opens_one_act(db_session, shop):
    flask = shop["flask"]
    whole = await _line(db_session, shop, quantity=2)
    parts = await _line(db_session, shop, quantity=1, mode="parts", counts={flask.id: 3})
    await _print(db_session, shop, whole, flask=2, cap=2)
    await _print(db_session, shop, parts, flask=3)
    await _apply(db_session, shop, [LineRequest(whole.id, receive=2), LineRequest(parts.id, parts={flask.id: (3, 0)})])

    done = await _apply(
        db_session,
        shop,
        [LineRequest(whole.id, write_off=1), LineRequest(parts.id, parts_write_off={flask.id: 2})],
        write_off_note="dropped",
    )
    act = done.write_off
    assert done.issue is None
    assert (act.project_id, act.order_code, act.note, act.units) == (
        shop["order"].id,
        code_for("order", shop["order"].id),
        "dropped",
        3,
    )
    assert await db_session.scalar(select(func.count()).select_from(StockWriteOff)) == 1
    lines = (await db_session.execute(select(StockWriteOffLine).order_by(StockWriteOffLine.position))).scalars().all()
    assert [(line.product_name, line.part_name, line.quantity) for line in lines] == [
        ("Pipe", None, 1),
        ("Pipe", "flask", 2),
    ]
    stamped = await db_session.scalar(
        select(func.count()).select_from(StockItemMovement).where(StockItemMovement.write_off_id == act.id)
    )
    assert stamped == 1
    part_rows = (
        (
            await db_session.execute(
                select(ProductPartStockMovement.reason).where(ProductPartStockMovement.write_off_id == act.id)
            )
        )
        .scalars()
        .all()
    )
    assert part_rows == ["written_off_for_order"]  # the hold's release is its pair, not the act's
    events = (
        (await db_session.execute(select(ProjectEvent.payload).where(ProjectEvent.kind == "goods_written_off")))
        .scalars()
        .all()
    )
    assert {(event["write_off_id"], event["write_off_code"]) for event in events} == {
        (act.id, code_for("write_off", act.id))
    }


@pytest.mark.asyncio
async def test_an_order_act_records_the_external_id(committing_client, db_session, shop):
    """Spec workshop-variant-order-and-order-external-id, rule 10: the act keeps the order's
    external ID as it was; a later change of it on the order leaves the act alone."""
    shop["order"].external_id = "DA-7"
    whole = await _line(db_session, shop, quantity=1)
    await _print(db_session, shop, whole, flask=1, cap=1)
    await _apply(db_session, shop, [LineRequest(whole.id, receive=1)])
    act = (await _apply(db_session, shop, [LineRequest(whole.id, write_off=1)], write_off_note="cracked")).write_off
    assert act.order_external_id == "DA-7"
    await db_session.commit()
    shop["order"].external_id = "DA-8"
    await db_session.commit()
    r = await committing_client.get(f"/api/v1/stock/write-offs/{act.id}")
    assert r.status_code == 200, r.text
    assert r.json()["order_external_id"] == "DA-7"
    page = (await committing_client.get("/api/v1/stock/write-offs", params={"q": "DA-7"})).json()
    assert [row["id"] for row in page["items"]] == [act.id]


@pytest.mark.asyncio
async def test_an_act_off_free_stock_has_no_external_id(db_session):
    act = await stock_write_offs.create(db_session, note="lost", actor=None)
    assert (act.order_code, act.order_external_id) == (None, None)


@pytest.mark.asyncio
async def test_a_refused_seal_is_the_batch_refusal(db_session, shop, monkeypatch):
    # Final review M7: the act's sealing refusal is the batch's answer, as its opening is —
    # never an unhandled error (a 500).
    from backend.app.services import stock_write_offs

    async def refuse(*_a, **_k):
        raise stock_write_offs.StockWriteOffError("A write-off act is sealed once", 409)

    monkeypatch.setattr(stock_write_offs, "seal", refuse)
    line = await _line(db_session, shop, quantity=2)
    await _print(db_session, shop, line, flask=2, cap=2)
    with pytest.raises(order_fulfilment.FulfilmentError) as e:
        await _apply(db_session, shop, [LineRequest(line.id, receive=2, write_off=1)], write_off_note="dropped")
    assert e.value.status == 409


@pytest.mark.asyncio
async def test_a_batch_without_a_write_off_opens_no_act(db_session, shop):
    line = await _line(db_session, shop, quantity=2)
    await _print(db_session, shop, line, flask=2, cap=2)
    done = await _apply(db_session, shop, [LineRequest(line.id, receive=2)])
    assert (done.issue, done.write_off) == (None, None)
    assert await db_session.scalar(select(func.count()).select_from(StockWriteOff)) == 0


@pytest.mark.asyncio
async def test_the_fulfil_answer_names_the_act(committing_client, db_session, shop):
    line = await _line(db_session, shop, quantity=2)
    await _print(db_session, shop, line, flask=2, cap=2)
    await db_session.commit()
    url = f"/api/v1/projects/{shop['order'].id}/fulfilment"
    r = await committing_client.post(url, json={"lines": [{"line_id": line.id, "receive": 2}]})
    assert r.status_code == 200, r.text
    assert (r.json()["write_off_id"], r.json()["write_off_code"]) == (None, None)
    r = await committing_client.post(
        url, json={"lines": [{"line_id": line.id, "write_off": 1}], "write_off_note": "cracked"}
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["write_off_code"] == f"WO-{out['write_off_id']:04d}"
    listed = (await committing_client.get("/api/v1/stock/write-offs", params={"project_id": shop["order"].id})).json()
    assert [row["code"] for row in listed["items"]] == [out["write_off_code"]]
