"""MCP opt-ins are independent of REST scopes and require an active owner."""

from dataclasses import fields

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core import auth
from backend.app.models.api_key import APIKey


async def test_existing_rest_key_has_no_mcp_grant(async_client):
    response = await async_client.post("/api/v1/api-keys/", json={"name": "existing integration"})
    assert response.status_code == 200
    body = response.json()
    assert body["can_access_mcp"] is False
    assert body["can_read_mcp_logs"] is False
    authority = await auth.resolve_api_key_authority(None, body["key"])
    assert authority.mcp_allowed is False
    assert authority.mcp_logs_allowed is False
    assert "mcp_allowed" in {field.name for field in fields(authority)}


async def test_mcp_grants_roundtrip_and_revoke_in_fresh_authority(async_client):
    created = await async_client.post(
        "/api/v1/api-keys/",
        json={"name": "assistant", "can_access_mcp": True, "can_read_mcp_logs": True},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["can_access_mcp"] and body["can_read_mcp_logs"]
    before = await auth.resolve_api_key_authority(None, body["key"])
    assert before.mcp_allowed and before.mcp_logs_allowed
    assert "can_access_mcp" not in before.scope_flags
    changed = await async_client.patch(f"/api/v1/api-keys/{body['id']}", json={"can_access_mcp": False})
    assert changed.status_code == 200, changed.text
    assert changed.json()["can_read_mcp_logs"] is False
    after = await auth.resolve_api_key_authority(None, body["key"])
    assert not after.mcp_allowed and not after.mcp_logs_allowed
    assert before.mcp_allowed  # the earlier request's immutable snapshot


async def test_log_opt_in_requires_mcp(async_client):
    response = await async_client.post("/api/v1/api-keys/", json={"name": "invalid", "can_read_mcp_logs": True})
    assert response.status_code == 400, response.text
    created = await async_client.post("/api/v1/api-keys/", json={"name": "plain"})
    response = await async_client.patch(f"/api/v1/api-keys/{created.json()['id']}", json={"can_read_mcp_logs": True})
    assert response.status_code == 400, response.text


async def test_ownerless_legacy_key_cannot_be_promoted_to_mcp(async_client, db_session):
    key = APIKey(name="legacy", key_prefix="bd_test", key_hash="unused", user_id=None)
    db_session.add(key)
    await db_session.commit()
    response = await async_client.patch(f"/api/v1/api-keys/{key.id}", json={"can_access_mcp": True})
    assert response.status_code == 400, response.text
    await db_session.refresh(key)
    assert not key.can_access_mcp


async def test_migration_preserves_rest_scopes_and_never_grants_old_keys(tmp_path):
    from backend.app.migrations import m212_mcp_key_opt_in as migration

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE api_keys (id INTEGER PRIMARY KEY, can_read_status BOOLEAN)"))
            await conn.execute(text("INSERT INTO api_keys VALUES (1, 1), (2, 0)"))
            await migration.upgrade(conn)
            await migration.upgrade(conn)
            rows = (
                await conn.execute(
                    text("SELECT can_read_status, can_access_mcp, can_read_mcp_logs FROM api_keys ORDER BY id")
                )
            ).all()
            assert rows == [(1, 0, 0), (0, 0, 0)]
            await conn.execute(text("INSERT INTO api_keys (id) VALUES (3)"))
            row = (await conn.execute(text("SELECT can_access_mcp, can_read_mcp_logs FROM api_keys WHERE id=3"))).one()
            assert row == (0, 0)
    finally:
        await engine.dispose()


# --- the personal-data opt-in (spec mcp-reports) -------------------------------------------------


async def test_new_key_personal_defaults_off(async_client):
    created = await async_client.post("/api/v1/api-keys/", json={"name": "assistant", "can_access_mcp": True})
    assert created.status_code == 200, created.text
    assert created.json()["can_read_mcp_personal"] is False
    authority = await auth.resolve_api_key_authority(None, created.json()["key"])
    assert authority.mcp_personal_allowed is False


async def test_personal_requires_mcp(async_client):
    response = await async_client.post("/api/v1/api-keys/", json={"name": "invalid", "can_read_mcp_personal": True})
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "MCP personal data access requires MCP access"
    created = await async_client.post("/api/v1/api-keys/", json={"name": "plain"})
    response = await async_client.patch(
        f"/api/v1/api-keys/{created.json()['id']}", json={"can_read_mcp_personal": True}
    )
    assert response.status_code == 400, response.text


async def test_turning_mcp_off_turns_personal_off(async_client):
    created = await async_client.post(
        "/api/v1/api-keys/",
        json={"name": "assistant", "can_access_mcp": True, "can_read_mcp_logs": True, "can_read_mcp_personal": True},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["can_read_mcp_personal"] is True
    before = await auth.resolve_api_key_authority(None, body["key"])
    assert before.mcp_personal_allowed is True
    changed = await async_client.patch(f"/api/v1/api-keys/{body['id']}", json={"can_access_mcp": False})
    assert changed.status_code == 200, changed.text
    assert changed.json()["can_read_mcp_personal"] is False
    assert changed.json()["can_read_mcp_logs"] is False
    after = await auth.resolve_api_key_authority(None, body["key"])
    assert after.mcp_personal_allowed is False


def test_cursor_not_shared_across_personal():
    from dataclasses import replace

    from backend.app.mcp_server.contracts import DiagnosticAccess
    from backend.app.services.farm_diagnostics import paging
    from backend.app.services.farm_diagnostics.access import DiagnosticError
    from backend.app.services.queue_sources import current_epoch

    plain = DiagnosticAccess(1, 1, frozenset({"printers:read"}), False, None, False, current_epoch())
    assert plain.personal_allowed is False
    personal = replace(plain, personal_allowed=True)
    token = paging.encode(personal, "t", {}, last=1, upper=2)
    assert paging.decode(token, personal, "t", {}) == (1, 2)
    with pytest.raises(DiagnosticError, match="invalid_cursor"):
        paging.decode(token, plain, "t", {})


async def test_m283_adds_personal_column_default_false(tmp_path):
    from backend.app.migrations import m283_mcp_personal_opt_in as migration

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE api_keys (id INTEGER PRIMARY KEY, can_access_mcp BOOLEAN)"))
            await conn.execute(text("INSERT INTO api_keys VALUES (1, 1)"))
            await migration.upgrade(conn)
            await migration.upgrade(conn)
            assert (await conn.execute(text("SELECT can_read_mcp_personal FROM api_keys"))).scalar_one() == 0
    finally:
        await engine.dispose()


# --- the camera opt-in (upstream #3986) -----------------------------------------------------------


async def test_the_camera_opt_in_is_off_by_default_and_needs_mcp(async_client):
    created = await async_client.post("/api/v1/api-keys/", json={"name": "assistant", "can_access_mcp": True})
    assert created.status_code == 200, created.text
    assert created.json()["can_read_mcp_camera"] is False
    assert (await auth.resolve_api_key_authority(None, created.json()["key"])).mcp_camera_allowed is False

    refused = await async_client.post("/api/v1/api-keys/", json={"name": "invalid", "can_read_mcp_camera": True})
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "MCP camera access requires MCP access"
    plain = await async_client.post("/api/v1/api-keys/", json={"name": "plain"})
    refused = await async_client.patch(f"/api/v1/api-keys/{plain.json()['id']}", json={"can_read_mcp_camera": True})
    assert refused.status_code == 400, refused.text


async def test_turning_mcp_off_turns_the_camera_off(async_client):
    created = await async_client.post("/api/v1/api-keys/", json={"name": "assistant", "can_access_mcp": True})
    key_id, key = created.json()["id"], created.json()["key"]
    changed = await async_client.patch(f"/api/v1/api-keys/{key_id}", json={"can_read_mcp_camera": True})
    assert changed.status_code == 200, changed.text
    assert changed.json()["can_read_mcp_camera"] is True
    assert (await auth.resolve_api_key_authority(None, key)).mcp_camera_allowed is True
    changed = await async_client.patch(f"/api/v1/api-keys/{key_id}", json={"can_access_mcp": False})
    assert changed.json()["can_read_mcp_camera"] is False
    assert (await auth.resolve_api_key_authority(None, key)).mcp_camera_allowed is False


async def test_m324_adds_the_camera_column_default_false(tmp_path):
    from backend.app.migrations import m324_mcp_camera_opt_in as migration

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE api_keys (id INTEGER PRIMARY KEY, can_access_mcp BOOLEAN)"))
            await conn.execute(text("INSERT INTO api_keys VALUES (1, 1)"))
            await migration.upgrade(conn)
            await migration.upgrade(conn)
            assert (await conn.execute(text("SELECT can_read_mcp_camera FROM api_keys"))).scalar_one() == 0
    finally:
        await engine.dispose()
