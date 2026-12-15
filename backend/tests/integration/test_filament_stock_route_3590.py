"""``GET /inventory/filament-stock`` and the farm's ``filament_override_inventory`` (upstream #3590, G02 N16).

The stock is the inventory's, so it needs ``inventory:read`` beside ``queue:create``; the list comes only with the
setting on; Spoolman mode has no built-in stock. The setting is a farm setting: off by default, changed through the
settings API by whoever may change settings.
"""

from __future__ import annotations

import secrets

import pytest
from httpx import AsyncClient

from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.tests.auth_helpers import mint_test_access

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

_PW = "Aa1!" + secrets.token_urlsafe(12)  # pragma: allowlist secret


async def _admin() -> dict:
    return {"Authorization": f"Bearer {await mint_test_access(username='test_admin')}"}


async def _user(async_client: AsyncClient, username: str, permissions: list[str]) -> dict:
    admin = await _admin()
    group = await async_client.post(
        "/api/v1/groups/", headers=admin, json={"name": f"fs_{username}", "permissions": permissions}
    )
    assert group.status_code == 201, group.text
    user = await async_client.post(
        "/api/v1/users/",
        headers=admin,
        json={"username": username, "password": _PW, "role": "user", "group_ids": [group.json()["id"]]},
    )
    assert user.status_code == 201, user.text
    login = await async_client.post("/api/v1/auth/login", json={"username": username, "password": _PW})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_off_by_default_the_list_is_empty(async_client, db_session):
    db_session.add(Spool(material="PLA", rgba="FFFFFFFF", label_weight=1000, weight_used=0))
    await db_session.commit()

    response = await async_client.get("/api/v1/inventory/filament-stock", headers=await _admin())

    assert response.status_code == 200
    assert response.json() == {"enabled": False, "inventory_available": True, "filaments": []}


async def test_on_the_stock_is_listed(async_client, db_session):
    db_session.add_all(
        [
            Spool(material="PLA", rgba="FFFFFFFF", label_weight=1000, weight_used=250, color_name="Jade White"),
            Spool(material="PLA", rgba="FFFFFFFF", label_weight=0, weight_used=0),
            Settings(key="filament_override_inventory", value="true"),
        ]
    )
    await db_session.commit()

    body = (await async_client.get("/api/v1/inventory/filament-stock", headers=await _admin())).json()

    assert body["enabled"] is True and body["inventory_available"] is True
    (entry,) = body["filaments"]
    assert {k: entry[k] for k in ("type", "color", "tray_info_idx", "color_name")} == {
        "type": "PLA",
        "color": "#FFFFFF",
        "tray_info_idx": "",
        "color_name": "Jade White",
    }
    assert (entry["spool_count"], entry["remaining_grams"], entry["unknown_weight_spools"]) == (2, 750.0, 1)


@pytest.mark.parametrize("enabled", ["true", "false"])
async def test_spoolman_mode_has_no_built_in_stock(async_client, db_session, enabled):
    db_session.add_all(
        [Settings(key="spoolman_enabled", value="true"), Settings(key="filament_override_inventory", value=enabled)]
    )
    await db_session.commit()

    body = (await async_client.get("/api/v1/inventory/filament-stock", headers=await _admin())).json()

    assert body["inventory_available"] is False and body["filaments"] == []


@pytest.mark.parametrize(
    "permissions,status",
    [(["queue:create"], 403), (["inventory:read"], 403), (["queue:create", "inventory:read"], 200)],
)
async def test_it_needs_the_inventory_beside_the_queue(async_client, permissions, status):
    headers = await _user(async_client, "fs_" + "_".join(p.replace(":", "") for p in permissions), permissions)

    response = await async_client.get("/api/v1/inventory/filament-stock", headers=headers)

    assert response.status_code == status, response.text


async def test_the_setting_is_a_farm_setting_changed_with_the_settings_right(async_client):
    admin = await _admin()
    assert (await async_client.get("/api/v1/settings/", headers=admin)).json()["filament_override_inventory"] is False

    saved = await async_client.put("/api/v1/settings/", headers=admin, json={"filament_override_inventory": True})

    assert saved.status_code == 200, saved.text
    assert (await async_client.get("/api/v1/settings/", headers=admin)).json()["filament_override_inventory"] is True
    reader = await _user(async_client, "fs_reader", ["queue:create", "inventory:read", "settings:read"])
    refused = await async_client.put("/api/v1/settings/", headers=reader, json={"filament_override_inventory": False})
    assert refused.status_code == 403
