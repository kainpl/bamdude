"""The farm-wide «Extended maintenance» switch (``extended_maintenance_enabled``).

Off by default: a farm that does not keep a downtime journal sees the maintenance it had.
The sidebar reads it through ``ui-preferences`` (an operator may lack ``settings:read``).
A null in the update body is refused, never stored as off.
"""

import pytest
from httpx import AsyncClient

UI_PREFERENCES = "/api/v1/settings/ui-preferences"
SETTINGS = "/api/v1/settings/"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_extended_maintenance_is_off_by_default(async_client: AsyncClient):
    resp = await async_client.get(UI_PREFERENCES)
    assert resp.status_code == 200
    assert resp.json()["extended_maintenance_enabled"] is False

    full = await async_client.get(SETTINGS)
    assert full.status_code == 200
    assert full.json()["extended_maintenance_enabled"] is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_switching_it_on_reaches_the_sidebar(async_client: AsyncClient):
    saved = await async_client.put(SETTINGS, json={"extended_maintenance_enabled": True})
    assert saved.status_code == 200
    assert saved.json()["extended_maintenance_enabled"] is True

    resp = await async_client.get(UI_PREFERENCES)
    assert resp.json()["extended_maintenance_enabled"] is True

    back = await async_client.put(SETTINGS, json={"extended_maintenance_enabled": False})
    assert back.status_code == 200
    assert (await async_client.get(UI_PREFERENCES)).json()["extended_maintenance_enabled"] is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_null_does_not_switch_it(async_client: AsyncClient):
    await async_client.put(SETTINGS, json={"extended_maintenance_enabled": True})
    resp = await async_client.put(SETTINGS, json={"extended_maintenance_enabled": None})
    assert resp.status_code == 422
    assert (await async_client.get(UI_PREFERENCES)).json()["extended_maintenance_enabled"] is True
