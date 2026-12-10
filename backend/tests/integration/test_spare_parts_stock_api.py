"""The spare-parts stock API (``/api/v1/spare-parts``: stock, acts, installations).

Switched off, every route answers 404 ``extended_maintenance_off``. A receipt shows in the stock
with its value and the minimum mark; the badge counts the items below their minimum. A write-off
beyond the remainder is refused with what is there; a reversal takes ``spare_parts:manage``. Acts
with no printer are the farm's and everybody's; an act or an installation of a printer belongs to
that printer — a person outside it reads a 404, a scoped key a 403. A downtime record's parts are
acts linked to it, its cost the server's sum; the stage А door that added a part is gone, and an
installable group with stock keeps its kind.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from backend.app.models.settings import Settings
from backend.app.services import downtime_records
from backend.app.services.maintenance_reset import NOBODY
from backend.tests.integration.test_printer_scope_n62 import farm  # noqa: F401 -- N62's person fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/spare-parts"
PASSWORD = "UserPass1!"
MODULE = "backend.app.api.routes.spare_parts_stock"


async def _switch(db, on: bool) -> None:
    row = await db.scalar(select(Settings).where(Settings.key == "extended_maintenance_enabled"))
    if row is None:
        db.add(Settings(key="extended_maintenance_enabled", value="true" if on else "false"))
    else:
        row.value = "true" if on else "false"
    await db.commit()


@pytest.fixture
async def on(db_session):
    await _switch(db_session, True)
    return db_session


async def _item(client, *, installable: bool, name: str, unit: str = "pcs", min_quantity: float | None = None) -> dict:
    group = await client.post(
        f"{API}/groups",
        json={"name": name, "unit": unit, "installable": installable, "characteristics": [{"name": "Size"}]},
    )
    assert group.status_code == 201, group.text
    group = group.json()
    created = await client.post(
        f"{API}/items",
        json={"group_id": group["id"], "manufacturer": "Bambu", "values": {group["characteristics"][0]["id"]: "1"}},
    )
    assert created.status_code == 200, created.text
    item = created.json()["item"]
    if min_quantity is not None:
        patched = await client.patch(f"{API}/items/{item['id']}", json={"min_quantity": min_quantity})
        assert patched.status_code == 200, patched.text
    return item


async def _receive(client, item_id: int, quantity: float, price: float, headers=None) -> dict:
    response = await client.post(
        f"{API}/acts/receipt",
        json={"supplier": "Shop", "lines": [{"item_id": item_id, "quantity": quantity, "unit_price": price}]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["acts"][0]


async def _install(client, printer_id: int, item_id: int, headers=None, **extra):
    return await client.post(
        f"{API}/installations", json={"printer_id": printer_id, "item_id": item_id, **extra}, headers=headers
    )


async def _record(db, printer_id: int) -> int:
    record = await downtime_records.open_manual(
        db,
        printer_id,
        started_at=datetime(2026, 12, 1, 8, 0),
        ended_at=datetime(2026, 12, 1, 9, 0),
        cause_id=None,
        description=None,
        performer=NOBODY,
    )
    await db.commit()
    return record.id


async def _person(client, name: str, permissions: list[str] | None = None, groups: list[str] = ()) -> dict:
    group_ids = []
    if permissions is not None:
        made = await client.post("/api/v1/groups/", json={"name": f"g-{name}", "permissions": permissions})
        assert made.status_code == 201, made.text
        group_ids.append(made.json()["id"])
    if groups:
        listed = (await client.get("/api/v1/groups/")).json()
        group_ids += [g["id"] for g in listed if g["name"] in groups]
    user = await client.post(
        "/api/v1/users/", json={"username": name, "password": PASSWORD, "role": "user", "group_ids": group_ids}
    )
    assert user.status_code in (200, 201), user.text
    login = await client.post("/api/v1/auth/login", json={"username": name, "password": PASSWORD})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


class TestTheSwitch:
    async def test_switched_off_every_stock_route_answers_404(self, async_client, db_session):
        from backend.app.main import app

        routes = [
            (m, r.path)
            for r in app.routes
            if isinstance(r, APIRoute) and r.endpoint.__module__ == MODULE
            for m in r.methods
        ]
        assert len(routes) >= 15
        for method, path in routes:
            url = path
            for param in ("{item_id}", "{act_id}", "{installation_id}", "{instance_id}"):
                url = url.replace(param, "1")
            response = await async_client.request(method, url, json={})
            assert response.status_code == 404, (method, path, response.text)
            assert response.json()["detail"]["error"] == "extended_maintenance_off", (method, path)


class TestTheStock:
    async def test_a_receipt_shows_its_value_and_the_minimum(self, async_client, on):
        grease = await _item(async_client, installable=False, name="Grease", unit="g", min_quantity=100)
        belt = await _item(async_client, installable=False, name="Belt", min_quantity=1)

        act = await _receive(async_client, grease["id"], 50, 0.2)
        await _receive(async_client, belt["id"], 2, 7.5)
        listed = await async_client.get(f"{API}/stock")
        below = await async_client.get(f"{API}/stock?below_min=true")
        summary = await async_client.get(f"{API}/stock/summary")

        assert act["code"].startswith("SA-") and act["kind"] == "receipt"
        rows = {row["id"]: row for row in listed.json()["items"]}
        assert listed.json()["total"] == 2
        assert (rows[grease["id"]]["new"], rows[grease["id"]]["value"], rows[grease["id"]]["below_min"]) == (
            50,
            10.0,
            True,
        )
        assert rows[belt["id"]]["below_min"] is False
        assert [row["id"] for row in below.json()["items"]] == [grease["id"]]
        assert summary.json() == {"value": 25.0, "used_count": 0, "below_minimum": 1}

    async def test_an_item_page_carries_its_batches_and_the_last_price(self, async_client, on):
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, hotend["id"], 2, 40)
        await _receive(async_client, hotend["id"], 1, 45)

        response = await async_client.get(f"{API}/items/{hotend['id']}/stock")

        assert response.status_code == 200, response.text
        body = response.json()
        assert [b["quantity_remaining"] for b in body["batches"]] == [2, 1]
        assert [i["state"] for i in body["instances"]] == ["new", "new", "new"]
        assert body["instances"][0]["code"].startswith("SI-")
        assert body["last_receipt_price"] == 45
        assert body["item"]["id"] == hotend["id"] and body["value"] == 125.0

    async def test_a_write_off_beyond_the_remainder_is_409_with_what_is_there(self, async_client, on):
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        await _receive(async_client, grease["id"], 5, 1)

        response = await async_client.post(
            f"{API}/acts/write-off",
            json={"kind": "loss", "note": "spilt", "lines": [{"item_id": grease["id"], "quantity": 6}]},
        )

        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert (detail["error"], detail["available"], detail["unit"]) == ("not_enough_stock", 5, "g")

    async def test_an_inventory_with_a_changed_stock_is_refused_with_the_rows(self, async_client, on):
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        await _receive(async_client, grease["id"], 5, 1)

        stale = await async_client.post(
            f"{API}/acts/inventory", json={"lines": [{"item_id": grease["id"], "expected": 4, "counted": 3}]}
        )
        counted = await async_client.post(
            f"{API}/acts/inventory", json={"lines": [{"item_id": grease["id"], "expected": 5, "counted": 3}]}
        )

        assert stale.status_code == 409 and stale.json()["detail"]["error"] == "stock_changed"
        assert counted.status_code == 200, counted.text
        assert (await async_client.get(f"{API}/stock")).json()["items"][0]["new"] == 3

    async def test_a_reversal_takes_the_manage_right(self, async_client, on):
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        act = await _receive(async_client, grease["id"], 5, 1)
        operator = await _person(async_client, "olga", groups=["Operators"])

        refused = await async_client.post(f"{API}/acts/{act['id']}/reverse", json={"note": "typo"}, headers=operator)
        reversed_ = await async_client.post(f"{API}/acts/{act['id']}/reverse", json={"note": "typo"})
        detail = await async_client.get(f"{API}/acts/{act['id']}")

        assert refused.status_code == 403
        assert reversed_.status_code == 200, reversed_.text
        assert reversed_.json()["acts"][0]["kind"] == "reversal"
        assert detail.json()["reversed_by_code"] == reversed_.json()["acts"][0]["code"]
        assert (await async_client.get(f"{API}/stock")).json()["items"][0]["new"] == 0

    async def test_the_journal_filters_and_finds_a_code(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        receipt = await _receive(async_client, grease["id"], 5, 1)
        repair = await async_client.post(
            f"{API}/acts/write-off",
            json={"kind": "repair", "printer_id": printer.id, "lines": [{"item_id": grease["id"], "quantity": 1}]},
        )
        repair_act = repair.json()["acts"][0]

        everything = await async_client.get(f"{API}/acts")
        repairs = await async_client.get(f"{API}/acts?kind=repair")
        on_printer = await async_client.get(f"{API}/acts?printer_id={printer.id}")
        by_code = await async_client.get(f"{API}/acts?q={receipt['code'].lower()}")

        assert [a["id"] for a in everything.json()["items"]] == [repair_act["id"], receipt["id"]]
        assert everything.json()["total"] == 2
        assert [a["id"] for a in repairs.json()["items"]] == [repair_act["id"]]
        assert [a["id"] for a in on_printer.json()["items"]] == [repair_act["id"]]
        assert [a["id"] for a in by_code.json()["items"]] == [receipt["id"]]
        assert repair_act["amount"] == -1.0 and repair_act["printer_name"] == "A"


class TestThePrinterScope:
    async def test_a_person_sees_the_farms_acts_and_their_printers_not_anothers(
        self,
        async_client,
        on,
        farm,  # noqa: F811
    ):
        hotend = await _item(async_client, installable=True, name="Hotend")
        receipt = await _receive(async_client, hotend["id"], 3, 40)
        own = (await _install(async_client, farm["a"].id, hotend["id"])).json()["acts"][0]
        other = (await _install(async_client, farm["b"].id, hotend["id"])).json()["acts"][0]
        alice = farm["alice"]

        listed = await async_client.get(f"{API}/acts", headers=alice)
        foreign = await async_client.get(f"{API}/acts/{other['id']}", headers=alice)
        installed = await async_client.get(f"{API}/installations", headers=alice)
        refused = await _install(async_client, farm["b"].id, hotend["id"], headers=alice)
        item_page = await async_client.get(f"{API}/items/{hotend['id']}/stock", headers=alice)

        assert sorted(a["id"] for a in listed.json()["items"]) == sorted([receipt["id"], own["id"]])
        assert foreign.status_code == 404 and foreign.json()["detail"] == "Act not found"
        assert [i["printer_id"] for i in installed.json()] == [farm["a"].id]
        assert refused.status_code == 404
        printers = sorted((i["printer_id"] or 0) for i in item_page.json()["instances"] if i["state"] == "installed")
        assert printers == [0, farm["a"].id]

    async def test_a_deleted_printers_acts_stay_hidden_under_a_scope(
        self,
        async_client,
        on,
        farm,  # noqa: F811
    ):
        hotend = await _item(async_client, installable=True, name="Hotend")
        receipt = await _receive(async_client, hotend["id"], 2, 40)
        other = (await _install(async_client, farm["b"].id, hotend["id"])).json()["acts"][0]
        deleted = await async_client.delete(f"/api/v1/printers/{farm['b'].id}")
        assert deleted.status_code == 200, deleted.text
        alice = farm["alice"]

        listed = await async_client.get(f"{API}/acts", headers=alice)
        foreign = await async_client.get(f"{API}/acts/{other['id']}", headers=alice)
        everything = await async_client.get(f"{API}/acts")

        # The deleted printer's acts keep its name and stay its own: a farm act is one of no printer.
        assert {a["id"] for a in listed.json()["items"]} == {receipt["id"]}
        assert foreign.status_code == 404
        assert other["id"] in {a["id"] for a in everything.json()["items"]}

    async def test_a_reversal_that_reaches_another_printer_is_404_for_a_person(
        self,
        async_client,
        on,
        farm,  # noqa: F811
    ):
        # Alice may manage the stock, on her printers only.
        team = (await async_client.get(f"/api/v1/groups/{farm['team']}")).json()
        granted = await async_client.patch(
            f"/api/v1/groups/{farm['team']}", json={"permissions": [*team["permissions"], "spare_parts:manage"]}
        )
        assert granted.status_code == 200, granted.text
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, hotend["id"], 2, 40)
        await _install(async_client, farm["a"].id, hotend["id"])
        old = (await async_client.get(f"{API}/installations?printer_id={farm['a'].id}")).json()[0]
        # The admin put a new hotend on A and moved the old one onto B.
        replaced = await _install(
            async_client,
            farm["a"].id,
            hotend["id"],
            replace={
                "installation_id": old["id"],
                "destination": {"kind": "printer", "printer_id": farm["b"].id, "reason": "swap"},
            },
        )
        assert replaced.status_code == 200, replaced.text
        install_act = replaced.json()["acts"][-1]

        refused = await async_client.post(
            f"{API}/acts/{install_act['id']}/reverse", json={"note": "typo"}, headers=farm["alice"]
        )
        on_b = (await async_client.get(f"{API}/installations?printer_id={farm['b'].id}")).json()

        # Undoing it would take the part off B, a printer outside hers.
        assert refused.status_code == 404
        assert [i["instance_id"] for i in on_b] == [old["instance_id"]]

    async def test_a_move_from_another_printer_does_not_name_it(
        self,
        async_client,
        on,
        farm,  # noqa: F811
    ):
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, hotend["id"], 1, 40)
        await _install(async_client, farm["b"].id, hotend["id"])
        on_b = (await async_client.get(f"{API}/installations?printer_id={farm['b'].id}")).json()[0]
        moved = await async_client.post(
            f"{API}/installations/{on_b['id']}/remove",
            json={"destination": {"kind": "printer", "printer_id": farm["a"].id, "reason": "swap"}},
        )
        assert moved.status_code == 200, moved.text
        move = moved.json()["acts"][0]

        hers = (await async_client.get(f"{API}/acts/{move['id']}", headers=farm["alice"])).json()
        listed = (await async_client.get(f"{API}/acts", headers=farm["alice"])).json()["items"]
        admins = (await async_client.get(f"{API}/acts/{move['id']}")).json()

        # She sees the move onto A, not the name of the printer outside hers it came from.
        assert (hers["moved"], hers["moved_from"]) == (True, None)
        assert [(a["moved"], a["moved_from"]) for a in listed if a["id"] == move["id"]] == [(True, None)]
        assert (admins["moved"], admins["moved_from"]) == (True, "B")

    async def test_another_printers_installation_is_404_for_a_person(self, async_client, on, farm):  # noqa: F811
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, hotend["id"], 1, 40)
        await _install(async_client, farm["b"].id, hotend["id"])
        installation = (await async_client.get(f"{API}/installations?printer_id={farm['b'].id}")).json()[0]

        response = await async_client.post(
            f"{API}/installations/{installation['id']}/remove",
            json={"destination": {"kind": "stock", "reason": "worn"}},
            headers=farm["alice"],
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "Installation not found"

    async def test_an_install_on_another_printer_is_403_for_a_scoped_key(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        b = await printer_factory(name="B")
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, hotend["id"], 2, 40)
        created = await async_client.post(
            "/api/v1/api-keys/",
            json={"name": "only-a", "can_manage_maintenance": True, "can_read_status": True, "printer_ids": [a.id]},
        )
        headers = {"X-API-Key": created.json()["key"]}

        foreign = await _install(async_client, b.id, hotend["id"], headers=headers)
        own = await _install(async_client, a.id, hotend["id"], headers=headers)

        assert foreign.status_code == 403
        assert own.status_code == 200, own.text

    async def test_a_record_of_another_printer_in_the_body_is_403_for_a_scoped_key(
        self, async_client, on, printer_factory
    ):
        a = await printer_factory(name="A")
        b = await printer_factory(name="B")
        record_b = await _record(on, b.id)
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        await _receive(async_client, grease["id"], 5, 1)
        created = await async_client.post(
            "/api/v1/api-keys/",
            json={"name": "only-a", "can_manage_maintenance": True, "can_read_status": True, "printer_ids": [a.id]},
        )
        headers = {"X-API-Key": created.json()["key"]}

        response = await async_client.post(
            f"{API}/acts/write-off",
            json={
                "kind": "repair",
                "downtime_record_id": record_b,
                "lines": [{"item_id": grease["id"], "quantity": 1}],
            },
            headers=headers,
        )

        assert response.status_code == 403


class TestInstallations:
    async def test_install_replace_remove_and_label(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        b = await printer_factory(name="B")
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, hotend["id"], 2, 40)

        first = await _install(async_client, a.id, hotend["id"], place="Left")
        current = (await async_client.get(f"{API}/installations?printer_id={a.id}&place=left")).json()
        replaced = await _install(
            async_client,
            a.id,
            hotend["id"],
            place="Left",
            replace={"installation_id": current[0]["id"], "destination": {"kind": "printer", "printer_id": b.id}},
        )
        on_b = (await async_client.get(f"{API}/installations?printer_id={b.id}")).json()
        removed = await async_client.post(
            f"{API}/installations/{on_b[0]['id']}/remove",
            json={"destination": {"kind": "stock", "reason": "spare", "shelf_location": "A1"}},
        )
        labelled = await async_client.patch(f"{API}/instances/{on_b[0]['instance_id']}", json={"label": "  #7 "})
        places = await async_client.get(f"{API}/installations/places?printer_id={a.id}&q=le")

        assert first.status_code == 200, first.text
        assert current[0]["same_place"] is True and current[0]["place"] == "Left"
        assert replaced.status_code == 200, replaced.text
        assert [act["kind"] for act in replaced.json()["acts"]] == ["install", "install"]
        assert removed.status_code == 200, removed.text
        assert removed.json()["acts"][0]["kind"] == "return"
        assert labelled.status_code == 200 and labelled.json()["label"] == "#7"
        assert places.json() == ["Left"]
        assert (await async_client.get(f"{API}/stock/summary")).json()["used_count"] == 1

    async def test_a_part_installed_before_tracking(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        hotend = await _item(async_client, installable=True, name="Hotend")

        response = await async_client.post(
            f"{API}/installations/before-tracking",
            json={
                "printer_id": a.id,
                "item_id": hotend["id"],
                "installed_at": "2026-06-01T08:00:00",
                "hours_at_install": 0,
                "prior_hours": 120,
                "label": "old",
            },
        )
        listed = (await async_client.get(f"{API}/installations?printer_id={a.id}")).json()

        assert response.status_code == 200, response.text
        assert response.json()["acts"][0]["kind"] == "before_tracking"
        assert listed[0]["label"] == "old" and listed[0]["hours_total"] >= 120

    async def test_a_part_installed_before_tracking_today_needs_no_moment(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        hotend = await _item(async_client, installable=True, name="Hotend")

        response = await async_client.post(
            f"{API}/installations/before-tracking",
            json={"printer_id": a.id, "item_id": hotend["id"], "hours_at_install": 0, "prior_hours": 5},
        )

        assert response.status_code == 200, response.text
        assert response.json()["acts"][0]["kind"] == "before_tracking"

    async def test_an_install_from_a_record_of_another_printer_is_422(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        b = await printer_factory(name="B")
        record_b = await _record(on, b.id)
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, hotend["id"], 1, 40)

        response = await _install(async_client, a.id, hotend["id"], downtime_record_id=record_b)

        assert response.status_code == 422
        assert response.json()["detail"]["error"] == "record_of_another_printer"


class TestTheRecordsParts:
    async def test_the_record_shows_its_acts_and_their_cost(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _record(on, a.id)
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _receive(async_client, grease["id"], 10, 0.5)
        await _receive(async_client, hotend["id"], 1, 40)

        repair = await async_client.post(
            f"{API}/acts/write-off",
            json={
                "kind": "repair",
                "downtime_record_id": record_id,
                "lines": [{"item_id": grease["id"], "quantity": 4}],
            },
        )
        install = await _install(async_client, a.id, hotend["id"], downtime_record_id=record_id)
        detail = (await async_client.get(f"/api/v1/downtime/records/{record_id}")).json()
        await async_client.post(f"{API}/acts/{repair.json()['acts'][0]['id']}/reverse", json={"note": "mistake"})
        after = (await async_client.get(f"/api/v1/downtime/records/{record_id}")).json()
        printer_acts = await async_client.get(f"{API}/acts?downtime_record_id={record_id}")

        assert repair.status_code == 200 and install.status_code == 200, (repair.text, install.text)
        assert detail["parts_cost"] == 42.0
        assert [(line["act_kind"], line["item_name"], line["quantity"], line["amount"]) for line in detail["acts"]] == [
            ("repair", grease["name"], -4, -2.0),
            ("install", hotend["name"], -1, -40.0),
        ]
        assert detail["acts"][1]["instance_code"].startswith("SI-")
        assert after["parts_cost"] == 40.0
        assert [line["reversed"] for line in after["acts"] if line["act_kind"] == "repair"] == [True]
        assert {act["kind"] for act in printer_acts.json()["items"]} == {"repair", "install", "reversal"}

    async def test_a_record_in_the_body_takes_the_maintenance_right(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _record(on, a.id)
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        await _receive(async_client, grease["id"], 10, 0.5)
        stock_only = await _person(async_client, "s", ["spare_parts:read", "spare_parts:update", "maintenance:read"])
        line = [{"item_id": grease["id"], "quantity": 1}]

        refused = await async_client.post(
            f"{API}/acts/write-off",
            json={"kind": "repair", "downtime_record_id": record_id, "lines": line},
            headers=stock_only,
        )
        allowed = await async_client.post(
            f"{API}/acts/write-off", json={"kind": "repair", "printer_id": a.id, "lines": line}, headers=stock_only
        )

        assert refused.status_code == 403
        assert allowed.status_code == 200, allowed.text

    async def test_reversing_a_records_act_takes_the_maintenance_right(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _record(on, a.id)
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        receipt = await _receive(async_client, grease["id"], 10, 0.5)
        repair = await async_client.post(
            f"{API}/acts/write-off",
            json={
                "kind": "repair",
                "downtime_record_id": record_id,
                "lines": [{"item_id": grease["id"], "quantity": 1}],
            },
        )
        assert repair.status_code == 200, repair.text
        manager = await _person(
            async_client, "m", ["spare_parts:read", "spare_parts:update", "spare_parts:manage", "maintenance:read"]
        )

        refused = await async_client.post(
            f"{API}/acts/{repair.json()['acts'][0]['id']}/reverse", json={"note": "typo"}, headers=manager
        )
        allowed = await async_client.post(f"{API}/acts/{receipt['id']}/reverse", json={"note": "typo"}, headers=manager)

        assert refused.status_code == 403
        assert allowed.status_code in (200, 409), allowed.text  # the receipt's grease was used since
        assert allowed.status_code != 403

    async def test_the_stage_a_add_door_is_gone(self, async_client, on, printer_factory):
        a = await printer_factory(name="A")
        record_id = await _record(on, a.id)

        response = await async_client.post(f"/api/v1/downtime/records/{record_id}/parts", json={})

        assert response.status_code == 405


class TestTheGroupsKind:
    async def test_a_group_with_stock_keeps_its_kind(self, async_client, on):
        grease = await _item(async_client, installable=False, name="Grease", unit="g")
        empty = await _item(async_client, installable=False, name="Belt")
        await _receive(async_client, grease["id"], 1, 1)

        refused = await async_client.patch(f"{API}/groups/{grease['group_id']}", json={"installable": True})
        renamed = await async_client.patch(f"{API}/groups/{grease['group_id']}", json={"name": "Lube"})
        flipped = await async_client.patch(f"{API}/groups/{empty['group_id']}", json={"installable": True})

        assert refused.status_code == 409 and refused.json()["detail"]["error"] == "group_has_stock"
        assert renamed.status_code == 200
        assert flipped.status_code == 200 and flipped.json()["installable"] is True


class TestTheLife:
    async def test_the_life_table_and_the_item_page_carry_the_mean_life(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        printer.runtime_seconds = 0
        await on.commit()
        hotend = await _item(async_client, installable=True, name="Hotend")
        await _item(async_client, installable=False, name="Grease", unit="g")
        await _receive(async_client, hotend["id"], 2, 40)
        assert (await _install(async_client, printer.id, hotend["id"])).status_code == 200
        printer.runtime_seconds = 120 * 3600
        await on.commit()
        installation = (await async_client.get(f"{API}/installations?printer_id={printer.id}")).json()[0]
        removed = await async_client.post(
            f"{API}/installations/{installation['id']}/remove",
            json={"destination": {"kind": "retired", "reason": "worn"}},
        )
        assert removed.status_code == 200, removed.text

        table = await async_client.get(f"{API}/life")
        page = await async_client.get(f"{API}/items/{hotend['id']}/stock")

        assert table.status_code == 200, table.text
        assert table.json()["total"] == 1
        [row] = table.json()["items"]
        assert (row["id"], row["retired"], row["mean_hours"], row["on_printers"]) == (hotend["id"], 1, 120, 0)
        assert page.json()["life"] == {"retired": 1, "mean_hours": 120, "on_printers": 0}

    async def test_the_life_and_the_last_repairs_take_the_read_right(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        outsider = await _person(async_client, "nobody", ["maintenance:read"])

        for path in ("/life", f"/last-repairs?printer_id={printer.id}"):
            response = await async_client.get(f"{API}{path}", headers=outsider)
            assert response.status_code == 403, (path, response.text)

    async def test_the_last_repairs_show_a_consumables_newest_replacement(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        belt = await _item(async_client, installable=False, name="Belt")
        await _receive(async_client, belt["id"], 10, 2)
        for quantity in (1, 2):
            response = await async_client.post(
                f"{API}/acts/write-off",
                json={
                    "kind": "repair",
                    "printer_id": printer.id,
                    "lines": [{"item_id": belt["id"], "quantity": quantity}],
                },
            )
            assert response.status_code == 200, response.text
        newest = response.json()["acts"][0]

        listed = await async_client.get(f"{API}/last-repairs?printer_id={printer.id}")

        assert listed.status_code == 200, listed.text
        [repair] = listed.json()["items"]
        assert (repair["group_id"], repair["act_id"], repair["act_code"]) == (
            belt["group_id"],
            newest["id"],
            newest["code"],
        )
        assert (repair["quantity"], repair["unit"], repair["item_id"]) == (2, "pcs", belt["id"])
        assert repair["group_name"] == "Belt" and repair["item_name"]
        assert repair["occurred_at"]

    async def test_another_printers_last_repairs_are_404_for_a_person(self, async_client, on, farm):  # noqa: F811
        foreign = await async_client.get(f"{API}/last-repairs?printer_id={farm['b'].id}", headers=farm["alice"])
        own = await async_client.get(f"{API}/last-repairs?printer_id={farm['a'].id}", headers=farm["alice"])

        assert foreign.status_code == 404, foreign.text
        assert foreign.json()["detail"] == "Printer not found"
        assert own.status_code == 200, own.text
