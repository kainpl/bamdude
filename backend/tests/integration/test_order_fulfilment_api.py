"""The issue dialog's endpoints, the completion gate and the figures (spec workshop-order-issue, rules 12, 18, 19, 23)."""

import pytest
from sqlalchemy import func, select

from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.customer import Customer, CustomerContact, DeliveryMethod
from backend.app.models.finished_stock import StockItemMovement
from backend.app.models.product import Product, ProductPart
from backend.app.models.project import Project
from backend.app.models.project_line import ProjectLine
from backend.app.models.stock_issue import StockIssue
from backend.app.services import finished_stock, line_config, part_stock

pytestmark = pytest.mark.integration


@pytest.fixture
async def order(db_session):
    """The spec's line: Pipe ×10 for Acme — 2 ready off the shelf, 3 kits, 5 printed."""
    pipe = Product(name="Pipe")
    post = DeliveryMethod(name="Nova Poshta", name_key="nova poshta")
    acme = Customer(name="Acme")
    db_session.add_all([pipe, post, acme])
    await db_session.flush()
    db_session.add(
        CustomerContact(
            customer_id=acme.id,
            name="Ivan",
            phone="+380501112233",
            delivery_method_id=post.id,
            delivery_details="Branch 5",
        )
    )
    flask = ProductPart(product_id=pipe.id, kind="printed", name="flask", name_key="flask", qty_per_unit=1)
    db_session.add(flask)
    await db_session.flush()
    await part_stock.move(db_session, part_id=flask.id, delta=3, reason="manual", note="seed")
    position = await finished_stock.item_for(db_session, pipe.id, {}, create=True)
    await finished_stock.receive(db_session, position, 2)
    project = Project(name="O", customer_id=acme.id)
    db_session.add(project)
    await db_session.flush()
    line = ProjectLine(project_id=project.id, product_id=pipe.id, quantity=10)
    db_session.add(line)
    await db_session.flush()
    await line_config.seed_line(db_session, line, choices=None, counts=None)
    assert await finished_stock.reserve_for_line(db_session, line, 2) == 2
    assert await part_stock.reserve_for_line(db_session, line, 3) == 3
    archive = PrintArchive(
        project_id=project.id,
        project_line_id=line.id,
        filename="pipe",
        file_path="",
        file_size=0,
        status="completed",
        quantity=1,
    )
    db_session.add(archive)
    await db_session.flush()
    db_session.add(PrintArchivePart(archive_id=archive.id, name="flask", name_key="flask", quantity=5))
    await db_session.commit()
    return {"id": project.id, "line_id": line.id, "pipe": pipe, "acme": acme}


def _url(order):
    return f"/api/v1/projects/{order['id']}/fulfilment"


async def _line(client, order):
    [line] = (await client.get(f"/api/v1/projects/{order['id']}")).json()["lines"]
    return line


@pytest.mark.asyncio
async def test_the_dialog_reads_the_orders_state_and_its_recipient(committing_client, order):
    r = await committing_client.get(_url(order))
    assert r.status_code == 200, r.text
    body = r.json()
    # WS-13 E6 H04 added each line's configuration and stock position — pinned on
    # their own below, so the rest of the row keeps its exact shape.
    [row] = body["lines"]
    configuration, position = row.pop("configuration"), row.pop("stock_position")
    assert configuration["choices"] == [] and configuration["changed_parts"] == []
    assert position["code"] == f"SK-{position['id']:04d}" and position["location"] is None
    assert body["lines"] == [
        {
            "line_id": order["line_id"],
            "product_id": order["pipe"].id,
            "product_name": "Pipe",
            "mode": "product",
            "ordered": 10,
            "from_finished": 2,
            "kits_reserved": 3,
            "can_assemble": 3,
            "can_receive": 5,
            "held": 2,
            "issued": 0,
            "written_off": 0,
            "over": 0,
            "parts": [],
        }
    ]
    assert (body["ordered"], body["issued"], body["held"], body["fully_issued"]) == (10, 0, 2, False)
    # The order's own totals, so the banner never adds the rows up (WS-01).
    assert (body["can_assemble"], body["can_receive"], body["can_issue"]) == (3, 5, 10)
    # The contact it starts from (spec issue-recipient-as-contact); its value is pinned there.
    assert isinstance(body["recipient"].pop("contact_id"), int)
    assert body["recipient"] == {
        "name": "Ivan",
        "phone": "+380501112233",
        "delivery_method": "Nova Poshta",
        "delivery_details": "Branch 5",
    }


@pytest.fixture
def database_url(request, tmp_path):
    if "outcome" in request.fixturenames:
        return f"sqlite+aiosqlite:///{tmp_path / 'dispatch.db'}"
    return "sqlite+aiosqlite:///:memory:"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["confirmed", "unknown", "refused", "changed", "private", "declined", "uncertain"])
async def test_book_partial_dispatch_once(committing_client, order, monkeypatch, outcome, test_engine, db_session):
    import asyncio
    from uuid import uuid4

    from cryptography.fernet import Fernet
    from sqlalchemy import text, update

    from backend.app.core import encryption
    from backend.app.models.stock_issue import NpBooking
    from backend.app.models.user import User
    from backend.app.services import nova_poshta as np, np_booking

    monkeypatch.setenv("BAMDUDE_NP_CREATE", "1")
    monkeypatch.setattr(encryption, "_fernet_instance", Fernet(Fernet.generate_key()))
    root = "/api/v1/nova-poshta"
    phone = "380501112233"
    origin = np.Origin(
        name="office",
        sender=uuid4(),
        contact=uuid4(),
        address=uuid4(),
        city=uuid4(),
        phone=phone,
        kind="Warehouse",
        payer="Sender",
        payment="Cash",
        declared_uah=500,
    )
    assert (await committing_client.put(root + "/key", json={"key": "a" * 32})).status_code == 200
    assert (
        await committing_client.put(root + "/origins", json={"origins": [origin.model_dump(mode="json")]})
    ).status_code == 200
    packing = {
        "groups": [
            {
                "name": "Small parcel",
                "length_mm": 210,
                "width_mm": 145,
                "height_mm": 85,
                "gross_g": 8000,
                "count": 2,
                "units": 2,
            }
        ]
    }
    create = {
        "operation": str(uuid4()),
        "route": {"origin": "office", "units": 4, "city": str(uuid4()), "branch": str(uuid4()), "packing": packing},
        "recipient": str(uuid4()),
        "contact": str(uuid4()),
        "expected_uah": 90,
        "description": "Synthetic parcel",
    }
    body = {
        "lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 4}],
        "packing": packing,
        "recipient": {"name": "Example", "phone": phone},
        "create_waybill": create,
    }
    private = outcome in ("private", "declined", "uncertain")
    if private:
        body["recipient"]["name"] = "Зразок Тест"
        create.pop("recipient")
        create.pop("contact")
        create["private_recipient"] = True
    parent, person = str(uuid4()), str(uuid4())
    calls = []
    sessions = []
    ask = np_booking.ask

    async def observed(db, *args):
        sessions.append(db)
        return await ask(db, *args)

    async def writer():
        async with test_engine.begin() as conn:
            await conn.execute(text("UPDATE projects SET name = name WHERE id = :id"), {"id": order["id"]})

    async def carrier(key, model, method, props):
        assert sessions and not sessions[-1].in_transaction()
        calls.append(method)
        if outcome == "confirmed":
            await asyncio.gather(asyncio.sleep(1), asyncio.wait_for(writer(), timeout=0.8))
        if method == "getWarehouses":
            dims = dict.fromkeys(("Length", "Width", "Height"), 100)
            return [
                {
                    **props,
                    "WarehouseStatus": "Working",
                    "TotalMaxWeightAllowed": "100",
                    "PlaceMaxWeightAllowed": "30",
                    "SendingLimitationsOnDimensions": dims,
                    "ReceivingLimitationsOnDimensions": dims,
                }
            ]
        if method == "getDocumentPrice":
            return [{"Cost": "90"}]
        if method == "getCounterparties":
            return []
        if model == "CounterpartyGeneral":
            assert method == "save" and props["MiddleName"] == "" and props["Phone"] == phone
            assert props["LastName"] == "Зразок" and props["FirstName"] == "Тест"
            if outcome == "declined":
                raise np.Rejected(denied=False)
            if outcome == "uncertain":
                raise np.Unavailable
            return [
                {"Ref": parent, "Counterparty": "other", "ContactPerson": {"success": True, "data": [{"Ref": person}]}}
            ]
        if private:
            assert props["Recipient"] == parent and props["ContactRecipient"] == person
            assert props["RecipientAddress"] == create["route"]["branch"]
        if method == "getCounterpartyContactPersons":
            if outcome == "changed":
                async with test_engine.begin() as conn:
                    await conn.execute(update(User).values(np_origins=[]))
            return [{"Ref": create["contact"], "Phones": phone}]
        assert method == "save"
        if outcome == "unknown":
            raise np.Unavailable
        if outcome == "refused":
            raise np.Rejected(denied=False)
        return [{"IntDocNumber": "20450000000001", "Ref": str(uuid4())}]

    monkeypatch.setattr(np_booking, "ask", observed)
    monkeypatch.setattr(np, "call", carrier)
    assert (await committing_client.post(_url(order), json=body)).status_code == 422
    body["seen"] = {"issue_id": 0, "write_off_id": 0}
    before = await db_session.scalar(select(func.count()).select_from(StockItemMovement))
    await db_session.commit()
    response = await committing_client.post(_url(order), json=body)
    if outcome in ("declined", "uncertain"):
        code = "np_contact_refused" if outcome == "declined" else "np_contact_unknown"
        assert code in response.text, response.text
        assert calls.count("save") == 1
        assert not await db_session.scalar(select(StockIssue.id))
        assert not await db_session.scalar(select(NpBooking.issue_id))
        assert await db_session.scalar(select(func.count()).select_from(StockItemMovement)) == before
        return
    assert calls[:4] == [
        "getWarehouses",
        "getWarehouses",
        "getDocumentPrice",
        "getCounterparties" if private else "getCounterpartyContactPersons",
    ], response.text
    if outcome == "changed":
        assert response.status_code == 409 and "np_origin" in response.text, response.text
        assert not await db_session.scalar(select(StockIssue.id))
        assert not await db_session.scalar(select(NpBooking.issue_id))
        assert await db_session.scalar(select(func.count()).select_from(StockItemMovement)) == before
        assert "save" not in calls
        return
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["issue_units"] == 4
    assert (await db_session.get(StockIssue, result["issue_id"])).delivery_method == "Nova Poshta"
    await db_session.commit()
    booking = result["booking"]
    assert booking["needs_check"] is (outcome == "unknown")
    assert booking["refused"] is (outcome == "refused")
    assert bool(booking["waybill"]) is (outcome in ("confirmed", "private"))
    url = root + "/operations/" + create["operation"]
    assert (await committing_client.get(url)).json() == booking
    if outcome == "refused":
        response = await committing_client.patch(
            f"/api/v1/stock-issues/{result['issue_id']}", json={"waybill": "20450000000002"}
        )
        assert response.status_code == 200, response.text
        assert await db_session.get(NpBooking, result["issue_id"]) is None
        await db_session.commit()
    assert (await committing_client.post(_url(order), json=body)).status_code == 409
    assert calls.count("save") == (2 if private else 1)
    assert len((await db_session.scalars(select(StockIssue.id))).all()) == 1


@pytest.mark.asyncio
async def test_packing_is_part_of_the_batch(committing_client, db_session, order):
    size = {"name": "Small parcel", "length_mm": 210, "width_mm": 145, "height_mm": 85, "tare_g": 50}
    group = {**size, "gross_g": 8000, "count": 2, "units": 3, "remember": True}
    body = {
        "lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 4}],
        "packing": {"groups": [group]},
    }
    assert (await committing_client.post(_url(order), json=body)).status_code == 422
    group["units"] = 2
    response = await committing_client.post(_url(order), json=body)
    assert response.status_code == 200, response.text
    issue = await db_session.get(StockIssue, response.json()["issue_id"])
    assert issue.units == 4
    assert issue.packing["groups"][0]["gross_g"] == 8000
    note = await committing_client.get(f"/api/v1/stock-issues/{issue.id}")
    assert note.json()["packing"]["groups"][0]["units"] == 2
    presets = (await committing_client.get("/api/v1/stock-issues/packing/boxes")).json()
    assert size in presets
    carrier = next(box for box in presets if box["height_mm"] == 285)
    assert carrier["preset"] == "np" and carrier["kg"] == 10 and "name" not in carrier
    path = "/api/v1/stock-issues/packing/boxes"
    renamed = {**size, "name": "Renamed"}
    assert (await committing_client.put(path, json=[renamed])).json() == [renamed]
    assert (await committing_client.put(path, json=[])).json() == []
    assert all("preset" in b for b in (await committing_client.get(path)).json())
    assert (await committing_client.get(f"/api/v1/stock-issues/{issue.id}")).json()["packing"] == note.json()["packing"]


@pytest.mark.asyncio
async def test_personal_box_limit_and_rollback(committing_client, order):
    path = "/api/v1/stock-issues/packing/boxes"
    size = {"name": "Extra", "length_mm": 200, "width_mm": 100, "height_mm": 90, "tare_g": 20}
    saved = [{**size, "name": f"Box {i}"} for i in range(50)]
    assert (await committing_client.put(path, json=[size, {**size, "name": "extra "}])).status_code == 422
    assert (await committing_client.put(path, json=saved)).json() == saved
    assert (await committing_client.put(path, json=[*saved, size])).status_code == 422
    body = {
        "lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 4}],
        "packing": {"groups": [{**size, "gross_g": 500, "count": 1, "remember": True}]},
    }
    response = await committing_client.post(_url(order), json=body)
    assert response.status_code == 422 and "50" in response.text
    assert (await committing_client.get(_url(order))).json()["issued"] == 0
    assert (await committing_client.get(path)).json()[-50:] == saved


@pytest.mark.asyncio
async def test_key_cannot_write_personal_boxes(committing_client, db_session):
    from backend.tests.integration.test_workshop_library_rights import _key, _user

    owner = await _user(db_session, "box_owner", ["stock:move"])
    raw = await _key(db_session, owner, can_manage_projects=True)
    path = "/api/v1/stock-issues/packing/boxes"
    response = await committing_client.put(path, headers={"Authorization": f"Bearer {raw}"}, json=[])
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_a_batch_is_performed_and_answers_its_issue(committing_client, db_session, order):
    body = {
        "lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 4}],
        "recipient": {"name": "Petro", "phone": "+380", "delivery_method": "Nova Poshta", "delivery_details": "B7"},
        "waybill": "20450000000001",
        "note": "first box",
        "complete": False,
    }
    r = await committing_client.post(_url(order), json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    issue = await db_session.get(StockIssue, out["issue_id"])
    assert (issue.customer_id, issue.recipient_name, issue.waybill, issue.note) == (
        order["acme"].id,
        "Petro",
        "20450000000001",
        "first box",
    )
    [line] = out["order"]["lines"]
    assert (line["assembled"], line["received"], line["issued"], line["held"]) == (3, 5, 4, 6)
    assert out["order"]["status"] == "active"


@pytest.mark.asyncio
async def test_a_refusal_is_the_sentence_of_the_service(committing_client, order):
    r = await committing_client.post(_url(order), json={"lines": [{"line_id": order["line_id"], "issue": 3}]})
    assert r.status_code == 409
    assert r.json()["detail"] == "«Pipe»: only 2 can be issued"
    nothing = await committing_client.post(_url(order), json={"lines": [{"line_id": order["line_id"]}]})
    assert (nothing.status_code, nothing.json()["detail"]) == (422, "Nothing to do")


@pytest.mark.asyncio
async def test_a_waybill_is_at_most_24_characters(committing_client, order):
    body = {"lines": [{"line_id": order["line_id"], "issue": 1}], "waybill": "1" * 25}
    assert (await committing_client.post(_url(order), json=body)).status_code == 422


@pytest.mark.asyncio
async def test_an_order_completes_only_fully_issued(committing_client, db_session, order):
    r = await committing_client.patch(f"/api/v1/projects/{order['id']}", json={"status": "completed"})
    assert r.status_code == 409
    assert r.json()["detail"] == "Issue everything the order holds before completing it"
    moves = await db_session.scalar(
        select(func.count()).select_from(StockItemMovement).where(StockItemMovement.kind == "issue")
    )
    assert moves == 0  # the WS-10 silent issue at completion is gone

    everything = {"lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 10}], "complete": True}
    r = await committing_client.post(_url(order), json=everything)
    assert r.status_code == 200, r.text
    assert r.json()["order"]["status"] == "completed"


@pytest.mark.asyncio
async def test_a_fully_issued_order_may_be_completed_by_patch_too(committing_client, order):
    everything = {"lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 10}]}
    assert (await committing_client.post(_url(order), json=everything)).status_code == 200
    r = await committing_client.patch(f"/api/v1/projects/{order['id']}", json={"status": "completed"})
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
async def test_the_orders_list_says_how_much_went_out(committing_client, order):
    body = {"lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 4}]}
    assert (await committing_client.post(_url(order), json=body)).status_code == 200
    [row] = (await committing_client.get("/api/v1/projects/")).json()
    assert (row["ordered"], row["issued_units"]) == (10, 4)


@pytest.mark.asyncio
async def test_assembling_a_kit_does_not_change_the_lines_coverage(committing_client, order):
    before = await _line(committing_client, order)
    assert (before["from_stock_units"], before["from_kit_units"], before["covered_units"]) == (5, 3, 10)
    body = {"lines": [{"line_id": order["line_id"], "assemble": 3}]}
    assert (await committing_client.post(_url(order), json=body)).status_code == 200
    after = await _line(committing_client, order)
    assert (after["from_stock_units"], after["from_kit_units"], after["covered_units"]) == (5, 3, 10)
    assert all(
        part["need"] == before_part["need"] for part, before_part in zip(after["parts"], before["parts"], strict=True)
    )


@pytest.mark.asyncio
async def test_the_order_figures_carry_issued_and_held_as_the_lines_sum_them(committing_client, order):
    """WS-13 E1 OR8: the order page's «issued» / «held» tiles are the lines' own
    counters summed on the server, and ``counts.issues`` counts the order's notes."""
    body = {"lines": [{"line_id": order["line_id"], "assemble": 3, "receive": 5, "issue": 4}]}
    assert (await committing_client.post(_url(order), json=body)).status_code == 200
    detail = (await committing_client.get(f"/api/v1/projects/{order['id']}")).json()
    lines = detail["lines"]
    assert detail["figures"]["issued_units"] == sum(line["issued"] for line in lines) == 4
    assert detail["figures"]["held_units"] == sum(line["held"] for line in lines) == 6
    assert detail["counts"]["issues"] == 1
    assert detail["figures"]["dispatch"] == {
        "ordered": 10,
        "issued": 4,
        "held": 6,
        "available": 6,
        "outstanding": 6,
        "shortfall": 0,
    }


@pytest.mark.asyncio
async def test_staged_dispatch_distinguishes_held_from_available(committing_client, db_session, order):
    line = await db_session.get(ProjectLine, order["line_id"])
    line.quantity = 15
    await db_session.commit()
    url = f"/api/v1/projects/{order['id']}"
    for issued in (0, 1, 2):
        if issued:
            body = {"lines": [{"line_id": line.id, "issue": 1}]}
            response = await committing_client.post(_url(order), json=body)
            assert response.status_code == 200, response.text
        figures = (await committing_client.get(url)).json()["figures"]
        assert (figures["printed"], figures["remaining"]) == (5, 5)
        assert figures["dispatch"] == {
            "ordered": 15,
            "issued": issued,
            "held": 2 - issued,
            "available": 10 - issued,
            "outstanding": 15 - issued,
            "shortfall": 5,
        }


@pytest.mark.asyncio
async def test_stock_orders_and_cancelled_orders_have_no_dispatch_target(committing_client, db_session, order):
    project = await db_session.get(Project, order["id"])
    url = f"/api/v1/projects/{project.id}"
    project.status = "cancelled"
    await db_session.commit()
    assert (await committing_client.get(url)).json()["figures"]["dispatch"] is None
    project.status = "active"
    project.customer_id = None
    await db_session.commit()
    assert (await committing_client.get(url)).json()["figures"]["dispatch"] is None


@pytest.mark.asyncio
async def test_unreceived_purchases_are_not_on_hand(committing_client, db_session, order):
    bought = Product(name="Fastener")
    db_session.add(bought)
    await db_session.flush()
    part = ProductPart(product_id=bought.id, kind="purchased", name="Nut", name_key="nut", qty_per_unit=1)
    db_session.add(part)
    await db_session.flush()
    line = ProjectLine(project_id=order["id"], product_id=bought.id, quantity=7)
    db_session.add(line)
    await db_session.flush()
    await line_config.seed_line(db_session, line, choices=None, counts=None)
    await db_session.commit()
    url = f"/api/v1/projects/{order['id']}"
    summary = (await committing_client.get(url)).json()["figures"]["dispatch"]
    assert (summary["available"], summary["shortfall"]) == (10, 7)
    body = {"lines": [{"line_id": line.id, "receive": 3}]}
    response = await committing_client.post(_url(order), json=body)
    assert response.status_code == 200, response.text
    summary = response.json()["order"]["figures"]["dispatch"]
    assert (summary["available"], summary["shortfall"]) == (13, 4)
