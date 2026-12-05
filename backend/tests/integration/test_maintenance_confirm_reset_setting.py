"""The farm-wide «ask before a maintenance reset» switch (``maintenance_confirm_reset``).

On by default. The Maintenance page reads it through ``ui-preferences`` (an operator who
resets tasks may lack ``settings:read``) and, when it is off, resets at once with an
empty comment. A null in the update body is refused, never stored as off.
"""

import pytest
from httpx import AsyncClient

UI_PREFERENCES = "/api/v1/settings/ui-preferences"
SETTINGS = "/api/v1/settings/"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_the_reset_dialog_is_asked_for_by_default(async_client: AsyncClient):
    resp = await async_client.get(UI_PREFERENCES)
    assert resp.status_code == 200
    assert resp.json()["maintenance_confirm_reset"] is True

    full = await async_client.get(SETTINGS)
    assert full.status_code == 200
    assert full.json()["maintenance_confirm_reset"] is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_switching_the_dialog_off_reaches_the_maintenance_page(async_client: AsyncClient):
    saved = await async_client.put(SETTINGS, json={"maintenance_confirm_reset": False})
    assert saved.status_code == 200
    assert saved.json()["maintenance_confirm_reset"] is False

    resp = await async_client.get(UI_PREFERENCES)
    assert resp.json()["maintenance_confirm_reset"] is False

    back = await async_client.put(SETTINGS, json={"maintenance_confirm_reset": True})
    assert back.status_code == 200
    assert (await async_client.get(UI_PREFERENCES)).json()["maintenance_confirm_reset"] is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_a_null_does_not_switch_the_dialog_off(async_client: AsyncClient):
    resp = await async_client.put(SETTINGS, json={"maintenance_confirm_reset": None})
    assert resp.status_code == 422
    assert (await async_client.get(UI_PREFERENCES)).json()["maintenance_confirm_reset"] is True
