"""The spare-parts catalog (``/api/v1/spare-parts``) and the parts used in a downtime record.

A group names its characteristics; an item is the group, its manufacturer and its values, and
one spelling of a part finds the item another spelling made (find-or-create). For a printer
model the compatible and universal items come first. A characteristic with values cannot be
removed; a change that would make two items one is refused. A part used in a record takes both
``maintenance:update`` and ``spare_parts:update``. Switched off, every route answers 404.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from backend.app.models.downtime import DowntimeRecordPart
from backend.app.models.settings import Settings
from backend.app.services import downtime_records
from backend.app.services.maintenance_reset import NOBODY

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

API = "/api/v1/spare-parts"
PASSWORD = "UserPass1!"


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


async def _group(client, name="Nozzle", characteristics=(("Diameter", True), ("Type", False))) -> dict:
    response = await client.post(
        f"{API}/groups",
        json={
            "name": name,
            "unit": "pcs",
            "installable": True,
            "characteristics": [{"name": n, "numeric": numeric} for n, numeric in characteristics],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _ids(group: dict) -> list[int]:
    return [c["id"] for c in group["characteristics"]]


async def _item(client, group_id: int, manufacturer: str, values: dict[int, str], models=None):
    response = await client.post(
        f"{API}/items",
        json={"group_id": group_id, "manufacturer": manufacturer, "values": values, "models": models},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()


class TestFindOrCreate:
    async def test_three_spellings_are_one_item(self, async_client, on):
        group = await _group(async_client)
        diameter, kind = _ids(group)

        first = await _item(async_client, group["id"], "Bambu Lab", {diameter: "0,4 ", kind: "ОРИГІНАЛ"})
        second = await _item(async_client, group["id"], "bambu  lab", {diameter: "0.4", kind: "оригінал"})
        third = await _item(async_client, group["id"], "BAMBU LAB", {diameter: "0.40", kind: " Оригінал "})

        assert first["created"] is True and second["created"] is False and third["created"] is False
        assert first["item"]["id"] == second["item"]["id"] == third["item"]["id"]
        assert first["item"]["name"] == "Nozzle Bambu Lab 0,4 ОРИГІНАЛ"

    async def test_a_value_of_another_group_is_refused(self, async_client, on):
        nozzles = await _group(async_client)
        belts = await _group(async_client, "Belt", (("Length", True),))

        response = await async_client.post(
            f"{API}/items", json={"group_id": nozzles["id"], "manufacturer": "X", "values": {_ids(belts)[0]: "100"}}
        )

        assert response.status_code == 422

    async def test_compatible_and_universal_come_first(self, async_client, on):
        group = await _group(async_client)
        diameter, _kind = _ids(group)
        x1c = (await _item(async_client, group["id"], "A", {diameter: "0.2"}, models=["X1C"]))["item"]
        universal = (await _item(async_client, group["id"], "B", {diameter: "0.4"}))["item"]
        p1s = (await _item(async_client, group["id"], "C", {diameter: "0.6"}, models=["P1S"]))["item"]

        listed = (await async_client.get(f"{API}/items?printer_model=P1S")).json()

        assert {item["id"] for item in listed[:2]} == {universal["id"], p1s["id"]}
        assert listed[2]["id"] == x1c["id"]
        assert [item["compatible"] for item in listed] == [True, True, False]
        assert universal["universal"] is True and p1s["models"] == ["P1S"]

    async def test_search_and_the_archived(self, async_client, on):
        group = await _group(async_client)
        diameter, kind = _ids(group)
        steel = (await _item(async_client, group["id"], "Bambu Lab", {diameter: "0.4", kind: "Загартована сталь"}))[
            "item"
        ]
        brass = (await _item(async_client, group["id"], "Other", {diameter: "0.4", kind: "brass"}))["item"]
        await async_client.patch(f"{API}/items/{brass['id']}", json={"is_archived": True})

        found = (await async_client.get(f"{API}/items?q=ЗАГАРТОВАНА")).json()
        active = (await async_client.get(f"{API}/items")).json()
        everything = (await async_client.get(f"{API}/items?include_archived=true")).json()

        assert [item["id"] for item in found] == [steel["id"]]
        assert [item["id"] for item in active] == [steel["id"]]
        assert {item["id"] for item in everything} == {steel["id"], brass["id"]}


class TestIdentityChanges:
    async def test_a_new_characteristic_keeps_existing_items_distinct(self, async_client, on):
        group = await _group(async_client, characteristics=(("Diameter", True),))
        (diameter,) = _ids(group)
        small = (await _item(async_client, group["id"], "BL", {diameter: "0.2"}))["item"]
        large = (await _item(async_client, group["id"], "BL", {diameter: "0.4"}))["item"]

        added = await async_client.post(f"{API}/groups/{group['id']}/characteristics", json={"name": "Material"})
        material = added.json()["id"]
        same = await _item(async_client, group["id"], "BL", {diameter: "0.2"})
        steel = await _item(async_client, group["id"], "BL", {diameter: "0.2", material: "steel"})

        assert added.status_code == 201, added.text
        assert small["id"] != large["id"]
        assert same["created"] is False and same["item"]["id"] == small["id"]
        assert steel["created"] is True

    async def test_a_characteristic_with_values_is_not_removed(self, async_client, on):
        group = await _group(async_client)
        diameter, kind = _ids(group)
        await _item(async_client, group["id"], "BL", {diameter: "0.4"})

        used = await async_client.delete(f"{API}/characteristics/{diameter}")
        unused = await async_client.delete(f"{API}/characteristics/{kind}")

        assert used.status_code == 409 and used.json()["detail"]["error"] == "characteristic_in_use"
        assert unused.status_code == 200
        groups = (await async_client.get(f"{API}/groups")).json()
        assert [c["id"] for c in groups[0]["characteristics"]] == [diameter]

    async def test_an_edit_onto_another_item_is_refused(self, async_client, on):
        group = await _group(async_client)
        diameter, _kind = _ids(group)
        small = (await _item(async_client, group["id"], "BL", {diameter: "0.2"}))["item"]
        large = (await _item(async_client, group["id"], "BL", {diameter: "0.4"}))["item"]

        response = await async_client.patch(f"{API}/items/{large['id']}", json={"values": {diameter: "0,2"}})

        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "item_identity_taken"
        assert response.json()["detail"]["item_id"] == small["id"]

    async def test_making_a_characteristic_numeric_may_not_merge_two_items(self, async_client, on):
        group = await _group(async_client, characteristics=(("Diameter", False),))
        (diameter,) = _ids(group)
        await _item(async_client, group["id"], "BL", {diameter: "0.4"})
        await _item(async_client, group["id"], "BL", {diameter: "0,4"})

        response = await async_client.patch(f"{API}/characteristics/{diameter}", json={"numeric": True})

        assert response.status_code == 409 and response.json()["detail"]["error"] == "item_identity_taken"

    async def test_suggestions(self, async_client, on):
        group = await _group(async_client)
        diameter, kind = _ids(group)
        await _item(async_client, group["id"], "Bambu Lab", {diameter: "0.4", kind: "Hardened"})
        await _item(async_client, group["id"], "Bambu Lab", {diameter: "0.6", kind: "hardened"})
        await _item(async_client, group["id"], "E3D", {diameter: "0.4", kind: "brass"})

        values = (await async_client.get(f"{API}/suggestions/values?characteristic_id={kind}&q=HARD")).json()
        makers = (await async_client.get(f"{API}/suggestions/manufacturers?group_id={group['id']}&q=b")).json()

        assert values == ["Hardened"]
        assert makers == ["Bambu Lab"]


class TestPartsUsedInARecord:
    async def _record(self, db, printer_id: int) -> int:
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

    async def _person(self, client, name: str, permissions: list[str]) -> dict:
        group = await client.post("/api/v1/groups/", json={"name": f"g-{name}", "permissions": permissions})
        assert group.status_code == 201, group.text
        user = await client.post(
            "/api/v1/users/",
            json={"username": name, "password": PASSWORD, "role": "user", "group_ids": [group.json()["id"]]},
        )
        assert user.status_code in (200, 201), user.text
        login = await client.post("/api/v1/auth/login", json={"username": name, "password": PASSWORD})
        return {"Authorization": f"Bearer {login.json()['access_token']}"}

    async def test_a_used_part_takes_both_rights(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        record_id = await self._record(on, printer.id)
        group = await _group(async_client)
        item = (await _item(async_client, group["id"], "BL", {_ids(group)[0]: "0.4"}))["item"]
        maintenance_only = await self._person(async_client, "m", ["maintenance:read", "maintenance:update"])
        parts_only = await self._person(async_client, "p", ["maintenance:read", "spare_parts:update"])
        both = await self._person(
            async_client, "b", ["maintenance:read", "maintenance:update", "spare_parts:read", "spare_parts:update"]
        )
        url = f"/api/v1/downtime/records/{record_id}/parts"
        body = {"item_id": item["id"], "quantity": 2, "note": "worn"}

        refused_m = await async_client.post(url, json=body, headers=maintenance_only)
        refused_p = await async_client.post(url, json=body, headers=parts_only)
        added = await async_client.post(url, json=body, headers=both)

        assert refused_m.status_code == 403 and refused_p.status_code == 403
        assert added.status_code == 200, added.text
        assert [(p["item_name"], p["quantity"], p["unit"]) for p in added.json()["parts"]] == [
            ("Nozzle BL 0.4", 2, "pcs")
        ]

    async def test_a_used_part_needs_a_quantity_and_is_removed(self, async_client, on, printer_factory):
        printer = await printer_factory(name="A")
        record_id = await self._record(on, printer.id)
        group = await _group(async_client)
        item = (await _item(async_client, group["id"], "BL", {_ids(group)[0]: "0.4"}))["item"]
        url = f"/api/v1/downtime/records/{record_id}/parts"

        zero = await async_client.post(url, json={"item_id": item["id"], "quantity": 0})
        added = await async_client.post(url, json={"item_id": item["id"], "quantity": 1})
        part_id = added.json()["parts"][0]["id"]
        removed = await async_client.delete(f"{url}/{part_id}")

        assert zero.status_code == 422
        assert removed.status_code == 200, removed.text
        assert removed.json()["parts"] == []
        assert await on.scalar(select(DowntimeRecordPart).where(DowntimeRecordPart.id == part_id)) is None


class TestTheSwitch:
    async def test_switched_off_every_route_answers_404(self, async_client, db_session):
        from backend.app.main import app

        routes = [
            (m, r.path) for r in app.routes if isinstance(r, APIRoute) and r.path.startswith(API) for m in r.methods
        ]
        assert len(routes) >= 11
        for method, path in routes:
            url = path.replace("{group_id}", "1").replace("{characteristic_id}", "1").replace("{item_id}", "1")
            response = await async_client.request(method, url, json={})
            assert response.status_code == 404, (method, path, response.text)
            assert response.json()["detail"]["error"] == "extended_maintenance_off", (method, path)


@pytest.mark.asyncio
async def test_two_find_or_adds_of_one_spelling_end_on_one_item(on, monkeypatch):
    """A double click races two «Find or add» calls: the second INSERT meets the first's row and the call
    returns that item instead of failing."""
    from backend.app.models.spare_parts import SparePartItem
    from backend.app.services import spare_parts_catalog

    group = await spare_parts_catalog.create_group(
        on, name="Nozzle race", unit="pcs", installable=True, characteristics=[("Diameter", True)]
    )
    await on.commit()
    [diameter] = await spare_parts_catalog._characteristics(on, group.id)
    first, created = await spare_parts_catalog.find_or_create_item(
        on, group.id, manufacturer="Bambu", values={diameter.id: "0.4"}
    )
    await on.commit()
    assert created is True

    real = spare_parts_catalog._same_identity
    missed = []

    async def blind_once(*args, **kwargs):
        if not missed:
            missed.append(True)
            return None  # the race window: the other call's row is not seen yet
        return await real(*args, **kwargs)

    monkeypatch.setattr(spare_parts_catalog, "_same_identity", blind_once)
    second, created_again = await spare_parts_catalog.find_or_create_item(
        on, group.id, manufacturer="bambu ", values={diameter.id: "0,4"}
    )
    await on.commit()

    assert created_again is False and second.id == first.id
    items = (await on.execute(select(SparePartItem).where(SparePartItem.group_id == group.id))).scalars().all()
    assert len(items) == 1
