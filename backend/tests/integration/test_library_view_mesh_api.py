"""``GET /library/files/{id}/view-mesh`` (spec §6): the download's rule first, then the reader predicate; a mesh
that is not ``ready`` is a 404 naming its state, a row nobody may see is the plain 404 of every library read."""

from __future__ import annotations

import hashlib
import logging
import struct
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from backend.app.core.auth import generate_api_key
from backend.app.core.permissions import Permission
from backend.app.models.api_key import APIKey
from backend.app.models.group import Group
from backend.app.models.library import LibraryFile
from backend.app.models.user import User
from backend.app.services.library_view_mesh import identity_for
from backend.app.services.preview_protocol import STEP_INPUT_BYTES
from backend.tests.auth_helpers import bind_test_key, mint_test_access

pytestmark = pytest.mark.integration
HASH = "0123456789abcdef" * 4


def _stl(triangles: int = 12) -> bytes:
    header = b"BamDude STEP preview".ljust(80, b"\0") + struct.pack("<I", triangles)
    return header + b"".join(struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, i, 0) for i in range(triangles))


def _url(file_id: int) -> str:
    return f"/api/v1/library/files/{file_id}/view-mesh"


async def _step(db, *, owner=None, trashed=False, write=True, **changes) -> LibraryFile:
    from backend.app.api.routes.library import get_library_thumbnails_dir, to_relative_path

    mesh = get_library_thumbnails_dir() / f"mesh-{datetime.now().timestamp()}.stl"
    if write:
        mesh.write_bytes(_stl())
    values = {
        "filename": "part.step",
        "file_path": "library/part.step",
        "file_type": "step",
        "file_size": 1000,
        "file_hash": HASH,
        "view_mesh_path": to_relative_path(mesh),
        "view_mesh_identity": identity_for(HASH),
        "created_by_id": owner.id if owner else None,
        "deleted_at": datetime.now(timezone.utc) if trashed else None,
    }
    values.update(changes)
    row = LibraryFile(**values)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _user(db, name, permissions) -> User:
    group = Group(name=f"g-{name}", description="test", permissions=[p.value for p in permissions])
    db.add(group)
    await db.flush()
    user = User(username=name, email=f"{name}@example.com", password_hash="x", role="user", is_active=True)
    user.groups.append(group)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def _as(user) -> dict:
    return {"Authorization": f"Bearer {await mint_test_access(username=user.username)}"}


@pytest.mark.asyncio
async def test_view_mesh_bytes_equal_the_converter_output(async_client, db_session):
    row = await _step(db_session)
    response = await async_client.get(_url(row.id))
    assert response.status_code == 200
    assert response.content == _stl()
    assert response.headers["content-type"] == "model/stl"
    assert response.headers["content-disposition"].startswith("inline")
    assert response.headers["cache-control"] == "private, no-cache"
    name = row.view_mesh_path.replace("\\", "/").rsplit("/", 1)[-1]
    expected = hashlib.sha256(f"{row.view_mesh_identity}|{name}".encode()).hexdigest()[:32]
    assert response.headers["etag"] == f'"{expected}"'


@pytest.mark.asyncio
async def test_conditional_request_answers_304_with_the_same_headers(async_client, db_session):
    row = await _step(db_session)
    etag = (await async_client.get(_url(row.id))).headers["etag"]
    again = await async_client.get(_url(row.id), headers={"If-None-Match": etag})
    assert again.status_code == 304 and not again.content
    assert again.headers["etag"] == etag and again.headers["cache-control"] == "private, no-cache"


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({"view_mesh_path": None}, "missing"),
        ({"view_mesh_identity": f"{HASH}|thumbnail-0"}, "stale"),
        ({"file_size": STEP_INPUT_BYTES + 1}, "too_large"),
        ({"file_hash": None}, "source_unverified"),
    ],
)
@pytest.mark.asyncio
async def test_each_state_answers_its_error(async_client, db_session, changes, state):
    row = await _step(db_session, **changes)
    response = await async_client.get(_url(row.id))
    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail["error"] == state and isinstance(detail["message"], str) and detail["message"]


@pytest.mark.asyncio
async def test_ready_without_file_answers_missing(async_client, db_session):
    row = await _step(db_session, write=False)
    response = await async_client.get(_url(row.id))
    assert response.status_code == 404 and response.json()["detail"]["error"] == "missing"


@pytest.mark.asyncio
async def test_path_outside_thumbnails_dir_answers_missing_and_warns(async_client, db_session, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    outside = tmp_path / "elsewhere.stl"
    outside.write_bytes(_stl())
    row = await _step(db_session, view_mesh_path=str(outside))
    response = await async_client.get(_url(row.id))
    assert response.status_code == 404 and response.json()["detail"]["error"] == "missing"
    assert "view_mesh_path_outside" in caplog.text


@pytest.mark.asyncio
async def test_hidden_trashed_and_foreign_own_answer_plain_404(async_client, db_session):
    owner = await _user(db_session, "owner", [Permission.LIBRARY_READ_OWN])
    reader = await _user(db_session, "reader", [Permission.LIBRARY_READ_OWN])
    foreign = await _step(db_session, owner=owner)
    trashed = await _step(db_session, trashed=True)
    for file_id, headers in ((foreign.id, await _as(reader)), (trashed.id, None), (999_999, None)):
        response = await async_client.get(_url(file_id), headers=headers)
        assert response.status_code == 404 and response.json()["detail"] == "File not found"
    mine = await async_client.get(_url(foreign.id), headers=await _as(owner))
    assert mine.status_code == 200  # the owner with read_own reads their own


@pytest.mark.asyncio
async def test_jwt_api_key_and_bd_bearer_pass(async_client, db_session):
    row = await _step(db_session)
    admin = (await db_session.execute(select(User).where(User.username == "test_admin"))).scalar_one()
    raw, key_hash, key_prefix = generate_api_key()
    key = APIKey(
        name="k", key_hash=key_hash, key_prefix=key_prefix, enabled=True, user_id=admin.id, can_read_status=True
    )
    await bind_test_key(db_session, key, admin)
    db_session.add(key)
    await db_session.commit()
    jwt = {"Authorization": f"Bearer {await mint_test_access(username='test_admin')}"}
    for headers in (jwt, {"X-API-Key": raw, "Authorization": ""}, {"Authorization": f"Bearer {raw}"}):
        response = await async_client.get(_url(row.id), headers=headers)
        assert response.status_code == 200 and response.content == _stl(), headers.keys()


@pytest.mark.asyncio
async def test_no_credentials_is_401(async_client, db_session):
    row = await _step(db_session)
    response = await async_client.get(_url(row.id), headers={"Authorization": ""})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_conditional_request_rechecks_rights(async_client, db_session):
    reader = await _user(db_session, "reader", [Permission.LIBRARY_READ_ALL])
    row = await _step(db_session)
    headers = await _as(reader)
    first = await async_client.get(_url(row.id), headers=headers)
    assert first.status_code == 200
    group = (await db_session.execute(select(Group).where(Group.name == "g-reader"))).scalar_one()
    group.permissions = [Permission.LIBRARY_READ_OWN.value]  # the right to others' files is gone
    await db_session.commit()
    again = await async_client.get(_url(row.id), headers={**headers, "If-None-Match": first.headers["etag"]})
    assert again.status_code == 404


@pytest.mark.asyncio
async def test_non_step_row_is_404(async_client, db_session):
    row = await _step(db_session, filename="cube.stl", file_path="library/cube.stl", file_type="stl")
    response = await async_client.get(_url(row.id))
    assert response.status_code == 404 and response.json()["detail"] == "File not found"


@pytest.mark.asyncio
async def test_capabilities_names_the_state(async_client, db_session):
    step = await _step(db_session, file_tags=["step", "geometry"])
    stale = await _step(db_session, file_tags=["step", "geometry"], view_mesh_identity="other|thumbnail-1")
    stl = await _step(db_session, filename="c.stl", file_path="library/c.stl", file_type="stl", file_tags=["stl"])
    assert (await async_client.get(f"/api/v1/library/files/{step.id}/capabilities")).json()["view_mesh"] == "ready"
    assert (await async_client.get(f"/api/v1/library/files/{stale.id}/capabilities")).json()["view_mesh"] == "stale"
    assert "view_mesh" not in (await async_client.get(f"/api/v1/library/files/{stl.id}/capabilities")).json()


@pytest.mark.asyncio
async def test_capabilities_of_a_step_row_without_tags_has_a_model(async_client, db_session):
    """The reader decides a STEP row's 3D tab, not its cached tags: a row whose tags lack ``geometry`` still opens
    its view mesh."""
    row = await _step(db_session, file_tags=[])
    answer = (await async_client.get(f"/api/v1/library/files/{row.id}/capabilities")).json()
    assert answer["has_model"] is True and answer["view_mesh"] == "ready"


def test_no_new_public_pattern():
    from backend.app import main

    assert not any("view-mesh" in getattr(p, "pattern", str(p)) for p in main.PUBLIC_API_PATTERNS)
