"""An autologin sign-in can be kept past the tab, per provider (upstream #4082).

The autologin redirect never carried Remember Me, so a closed tab or PWA went through SSO again. Each
provider now says whether its autologin sign-ins are kept; off by default.
"""

from __future__ import annotations

import os

import pytest

from backend.app.core import database
from backend.app.core.oidc_env import apply_env_oidc_provider
from backend.app.models.oidc_provider import OIDCProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PROVIDERS = "/api/v1/auth/oidc/providers"
BASE = {"name": "Farm SSO", "issuer_url": "https://id.example.com", "client_id": "farm", "client_secret": "s"}
ENV = {
    "BAMDUDE_OIDC_NAME": "Env SSO",
    "BAMDUDE_OIDC_ISSUER_URL": "https://id.example.com",
    "BAMDUDE_OIDC_CLIENT_ID": "farm",
    "BAMDUDE_OIDC_CLIENT_SECRET": "s",
    "BAMDUDE_OIDC_AUTOLOGIN": "true",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("BAMDUDE_OIDC_"):
            monkeypatch.delenv(key)


async def _create(client, **fields) -> dict:
    created = await client.post(PROVIDERS, json={**BASE, **fields})
    assert created.status_code == 201, created.text
    return created.json()


async def _autologin(client) -> tuple[int | None, bool]:
    status = (await client.get("/api/v1/auth/advanced-auth/status")).json()
    return status["autologin_provider_id"], status["autologin_remember"]


async def test_the_login_page_learns_that_the_autologin_provider_keeps_sign_ins(async_client):
    provider = await _create(async_client, is_autologin=True, autologin_remember=True)
    assert (provider["is_autologin"], provider["autologin_remember"]) == (True, True)
    assert await _autologin(async_client) == (provider["id"], True)


async def test_an_autologin_sign_in_is_for_the_tab_only_by_default(async_client):
    provider = await _create(async_client, is_autologin=True)
    assert provider["autologin_remember"] is False
    assert await _autologin(async_client) == (provider["id"], False)


async def test_a_new_autologin_provider_takes_the_place_of_the_last_one(async_client):
    first = await _create(async_client, is_autologin=True)
    second = await _create(async_client, name="Second", is_autologin=True)
    assert await _autologin(async_client) == (second["id"], False)
    rows = {row["id"]: row["is_autologin"] for row in (await async_client.get(f"{PROVIDERS}/all")).json()}
    assert (rows[first["id"]], rows[second["id"]]) == (False, True)


async def test_only_the_enabled_autologin_provider_counts(async_client):
    provider = await _create(async_client, autologin_remember=True)
    assert await _autologin(async_client) == (None, False)
    turned_off = await async_client.put(
        f"{PROVIDERS}/{provider['id']}", json={"is_autologin": True, "is_enabled": False}
    )
    assert turned_off.status_code == 200, turned_off.text
    assert await _autologin(async_client) == (None, False)


async def test_it_is_changed_through_the_api_without_ending_a_sign_in_under_way(async_client):
    provider = await _create(async_client, is_autologin=True)

    async def stored() -> OIDCProvider:
        async with database.async_session() as session:
            return await session.get(OIDCProvider, provider["id"])

    revision = (await stored()).policy_revision
    updated = await async_client.put(f"{PROVIDERS}/{provider['id']}", json={"autologin_remember": True})
    assert updated.status_code == 200, updated.text
    assert updated.json()["autologin_remember"] is True
    row = await stored()
    # Not a policy field: who may sign in and as whom stays the same.
    assert (row.autologin_remember, row.policy_revision) == (True, revision)


async def test_the_environment_decides_for_its_provider(async_client, db_session, monkeypatch):
    for key, value in {**ENV, "BAMDUDE_OIDC_AUTOLOGIN_REMEMBER": "true"}.items():
        monkeypatch.setenv(key, value)
    await apply_env_oidc_provider(db_session)
    assert (await _autologin(async_client))[1] is True

    monkeypatch.delenv("BAMDUDE_OIDC_AUTOLOGIN_REMEMBER")
    await apply_env_oidc_provider(db_session)
    provider_id, remember = await _autologin(async_client)
    assert provider_id is not None and remember is False
