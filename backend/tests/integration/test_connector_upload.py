"""The connector's raw upload (OrcaBamDude spec r2 §6).

- The bytes go through the library's own ingest: a new file is created, the same bytes again are deduplicated.
- The cap holds before the body when Content-Length says so and while streaming when it does not; the staging file
  is ours and goes in every case, the library is never touched by an overflow.
- Two uploads per process: the third is 429 with Retry-After before its body is read.
- A row the key cannot see after ingest is a 409 with exactly ``error`` and ``message`` -- no id, no name.
- The upload queues nothing, and its answer is what a submission then names.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from backend.app.core.auth import generate_api_key
from backend.app.models.api_key import APIKey
from backend.app.models.library import LibraryFile
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.settings import Settings
from backend.app.services import queue_sources
from backend.app.services.connector_runtime import connector_runtime
from backend.tests.auth_helpers import bind_test_key
from backend.tests.fixtures.filament_routing_cases import write_routing_3mf
from backend.tests.integration.test_filament_routing_dispatch import setup_source

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

BASE = "/api/v1/connector"


STAGING = {}


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    from backend.app.api.routes import connector as routes

    queue_sources._reset_state()
    connector_runtime._reset_for_tests()
    staging = tmp_path / "connector-uploads"
    staging.mkdir()
    STAGING["dir"] = staging
    monkeypatch.setattr(routes, "_staging_dir", lambda: staging)
    yield
    queue_sources._reset_state()
    connector_runtime._reset_for_tests()


@pytest.fixture
async def key(db_session):
    raw, key_hash, prefix = generate_api_key()
    row = await bind_test_key(
        db_session,
        APIKey(
            name="orca",
            key_hash=key_hash,
            key_prefix=prefix,
            enabled=True,
            can_queue=True,
            can_read_status=True,
            can_manage_library=True,
        ),
    )
    db_session.add(row)
    await db_session.commit()
    return raw


@pytest.fixture
def model(tmp_path) -> bytes:
    path = write_routing_3mf(
        tmp_path / "upload.gcode.3mf", {15: [{"id": 3, "type": "PLA", "color": "#FF0000", "used_g": "0.0001"}]}
    )
    return path.read_bytes()


def _staged() -> list:
    return list(STAGING["dir"].iterdir())


async def _upload(client, raw, content, name="part.gcode.3mf", **headers):
    return await client.post(
        f"{BASE}/files",
        params={"filename": name},
        content=content,
        headers={"X-API-Key": raw, "Content-Type": "application/octet-stream", **headers},
    )


async def test_new_bytes_create_a_file_and_the_same_bytes_are_deduplicated(async_client, db_session, key, model):
    first = await _upload(async_client, key, model)
    again = await _upload(async_client, key, model, name="renamed.gcode.3mf")

    assert first.status_code == 200, first.text
    assert first.json()["outcome"] == "created"
    assert first.json()["file_hash"] == hashlib.sha256(model).hexdigest()
    assert again.json()["outcome"] == "deduped" and again.json()["id"] == first.json()["id"]
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 1
    assert await db_session.scalar(select(func.count()).select_from(PrintQueueItem)) == 0
    assert _staged() == []


async def test_upload_passes_the_key_actor_and_owner_to_shared_ingest(
    async_client, db_session, key, model, monkeypatch
):
    from backend.app.api.routes import library
    from backend.app.models.api_key import APIKey
    from backend.app.models.user import User

    owner = User(username="connector-upload-owner", password_hash="unused", role="admin", is_active=True)
    db_session.add(owner)
    await db_session.flush()
    raw, hashed, prefix = generate_api_key()
    row = await bind_test_key(
        db_session, APIKey(name="owned-upload", key_hash=hashed, key_prefix=prefix, can_manage_library=True), owner
    )
    db_session.add(row)
    key = raw
    await db_session.commit()
    real = library.store_library_upload
    actors = []

    async def observed(db, **kwargs):
        actors.append((kwargs["authority"].kind, kwargs["authority"].key_id, kwargs["created_by_id"]))
        return await real(db, **kwargs)

    monkeypatch.setattr(library, "store_library_upload", observed)
    response = await _upload(async_client, key, model)
    assert response.status_code == 200, response.text
    stored = await db_session.get(LibraryFile, response.json()["id"])
    assert actors == [("api_key", row.id, owner.id)]
    assert stored.created_by_id == owner.id


async def test_a_declared_length_over_the_cap_is_refused_before_the_body(async_client, db_session, key, model):
    db_session.add(Settings(key="connector_max_upload_bytes", value="100"))
    await db_session.commit()

    response = await _upload(async_client, key, model)

    assert response.status_code == 413 and response.json()["detail"]["error"] == "upload_too_large"
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 0


async def test_a_stream_over_the_cap_is_cut_and_its_staging_removed(async_client, db_session, key, model):
    db_session.add(Settings(key="connector_max_upload_bytes", value="100"))
    await db_session.commit()

    async def chunks():
        for start in range(0, len(model), 256):
            yield model[start : start + 256]

    response = await async_client.post(
        f"{BASE}/files",
        params={"filename": "part.gcode.3mf"},
        content=chunks(),
        headers={"X-API-Key": key, "Content-Type": "application/octet-stream"},
    )

    assert response.status_code == 413 and response.json()["detail"]["error"] == "upload_too_large"
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 0
    assert _staged() == []


async def test_only_a_3mf_is_accepted(async_client, key):
    response = await _upload(async_client, key, b"G28\n", name="part.gcode")

    assert response.status_code == 422 and response.json()["detail"]["error"] == "invalid_file"


async def test_a_third_upload_is_refused_before_its_body(async_client, key, model):
    gate = asyncio.Event()
    busy = [asyncio.create_task(gate.wait()) for _ in range(2)]
    connector_runtime._uploads.update(busy)
    try:
        response = await _upload(async_client, key, model)
    finally:
        gate.set()
        await asyncio.gather(*busy)

    assert response.status_code == 429
    assert response.json()["detail"]["error"] == "capacity_exceeded"
    assert response.headers.get("retry-after")


async def test_a_row_the_key_cannot_see_is_a_minimal_conflict(async_client, db_session, key, model, monkeypatch):
    from backend.app.api.routes import library

    real = library.store_library_upload

    async def then_trashed(db, **kwargs):
        result = await real(db, **kwargs)
        await db.execute(update(LibraryFile).where(LibraryFile.id == result.file.id).values(deleted_at=func.now()))
        await db.commit()
        return result

    monkeypatch.setattr(library, "store_library_upload", then_trashed)

    response = await _upload(async_client, key, model)

    assert response.status_code == 409
    assert response.json() == {
        "detail": {"error": "exists_not_visible", "message": "The uploaded content is not accessible to this API key."}
    }


async def test_a_key_without_library_rights_cannot_upload(async_client, db_session, model):
    raw, key_hash, prefix = generate_api_key()
    db_session.add(
        await bind_test_key(
            db_session, APIKey(name="ro", key_hash=key_hash, key_prefix=prefix, enabled=True, can_manage_library=False)
        )
    )
    await db_session.commit()

    response = await _upload(async_client, raw, model)

    assert response.status_code == 403
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 0


async def test_the_uploaded_file_is_what_a_submission_then_prints(
    async_client, db_session, key, model, tmp_path, printer_factory, monkeypatch
):
    _source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    uploaded = (await _upload(async_client, key, model)).json()
    caps = (await async_client.get(f"{BASE}/capabilities", headers={"X-API-Key": key})).json()
    body = {
        "protocol_version": 1,
        "operation_id": str(uuid.uuid4()),
        "server_id": caps["connector_server_id"],
        "storage_epoch": caps["storage_epoch"],
        "library_file_id": uploaded["id"],
        "source_sha256": uploaded["file_hash"],
        "entries": [
            {
                "entry_id": str(uuid.uuid4()),
                "plate_id": 15,
                "target": {"kind": "printer", "printer_id": printer.id, "printer_identity": printer.connector_identity},
                "action": "queue_asap",
            }
        ],
    }

    response = await async_client.post(f"{BASE}/submissions", json=body, headers={"X-API-Key": key})

    assert response.status_code == 201, response.text
    assert response.json()["state"] == "complete"
    assert await db_session.scalar(select(func.count()).select_from(PrintQueueItem)) == 1


async def test_bytes_whose_file_left_the_disk_restore_the_same_row(async_client, db_session, key, model):
    # AC07: the managed row keeps its id and gets its bytes back; nothing is queued, deleted or duplicated.
    from backend.app.api.routes.library import to_absolute_path

    first = (await _upload(async_client, key, model)).json()
    row = await db_session.get(LibraryFile, first["id"])
    stored = Path(to_absolute_path(row.file_path))
    stored.unlink()

    again = await _upload(async_client, key, model, name="again.gcode.3mf")

    assert again.status_code == 200, again.text
    assert again.json()["outcome"] == "restored" and again.json()["id"] == first["id"]
    db_session.expire_all()
    row = await db_session.get(LibraryFile, first["id"])
    assert Path(to_absolute_path(row.file_path)).is_file()
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 1
    assert await db_session.scalar(select(func.count()).select_from(PrintQueueItem)) == 0
    assert _staged() == []


async def test_the_same_bytes_sent_again_as_a_new_operation_are_new_jobs(
    async_client, db_session, key, model, tmp_path, printer_factory, monkeypatch
):
    # AC08: a deliberate new send of the same file is a new operation with jobs of its own; the bytes are reused.
    _source, printer, _queue, _mqtt = await setup_source(db_session, tmp_path, printer_factory, monkeypatch)
    uploaded = (await _upload(async_client, key, model)).json()
    again = (await _upload(async_client, key, model, name="again.gcode.3mf")).json()
    assert again["outcome"] == "deduped" and again["id"] == uploaded["id"]
    caps = (await async_client.get(f"{BASE}/capabilities", headers={"X-API-Key": key})).json()

    def body():
        return {
            "protocol_version": 1,
            "operation_id": str(uuid.uuid4()),
            "server_id": caps["connector_server_id"],
            "storage_epoch": caps["storage_epoch"],
            "library_file_id": uploaded["id"],
            "source_sha256": uploaded["file_hash"],
            "entries": [
                {
                    "entry_id": str(uuid.uuid4()),
                    "plate_id": 15,
                    "target": {
                        "kind": "printer",
                        "printer_id": printer.id,
                        "printer_identity": printer.connector_identity,
                    },
                    "action": "queue_asap",
                }
            ],
        }

    first = await async_client.post(f"{BASE}/submissions", json=body(), headers={"X-API-Key": key})
    second = await async_client.post(f"{BASE}/submissions", json=body(), headers={"X-API-Key": key})

    assert first.status_code == second.status_code == 201, (first.text, second.text)
    jobs = [set(r.json()["entries"][0]["queue_item_ids"]) for r in (first, second)]
    assert all(len(ids) == 1 for ids in jobs) and not jobs[0] & jobs[1]
    assert await db_session.scalar(select(func.count()).select_from(PrintQueueItem)) == 2
    same_bytes = select(func.count()).select_from(LibraryFile).where(LibraryFile.file_hash == uploaded["file_hash"])
    assert await db_session.scalar(same_bytes) == 1  # setup_source keeps a library file of its own beside it


# -- the folder an upload names (OrcaBamDude: the library folder, 2026-12-05) -----------------------------------------


async def _folder(db_session, name, *, parent=None, **fields):
    from backend.app.models.library import LibraryFolder

    folder = LibraryFolder(name=name, parent_id=parent.id if parent is not None else None, **fields)
    db_session.add(folder)
    await db_session.commit()
    return folder


async def _upload_into(client, raw, content, folder_id, name="part.gcode.3mf"):
    return await client.post(
        f"{BASE}/files",
        params={"filename": name, "folder_id": folder_id},
        content=content,
        headers={"X-API-Key": raw, "Content-Type": "application/octet-stream"},
    )


async def test_an_upload_lands_in_the_folder_it_names(async_client, db_session, key, model):
    parent = await _folder(db_session, "Clients")
    folder = await _folder(db_session, "Acme", parent=parent, shared=True)

    response = await _upload_into(async_client, key, model, folder.id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["folder_id"], body["folder_path"], body["folder_fallback"]) == (folder.id, "Clients / Acme", None)
    stored = await db_session.get(LibraryFile, body["id"])
    assert stored.folder_id == folder.id
    assert _staged() == []


async def test_an_upload_without_a_folder_says_the_root(async_client, key, model):
    body = (await _upload(async_client, key, model)).json()

    assert (body["folder_id"], body["folder_path"], body["folder_fallback"]) == (None, None, None)


async def test_a_folder_that_is_gone_puts_the_file_in_the_root_and_says_so(async_client, db_session, key, model):
    response = await _upload_into(async_client, key, model, 987654)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["folder_id"], body["folder_fallback"]) == (None, "folder_unavailable")
    assert (await db_session.get(LibraryFile, body["id"])).folder_id is None


async def test_a_read_only_external_folder_puts_the_file_in_the_root(async_client, db_session, key, model, tmp_path):
    share = tmp_path / "share"
    share.mkdir()
    folder = await _folder(
        db_session, "NAS", is_external=True, external_readonly=True, external_path=str(share), shared=True
    )

    body = (await _upload_into(async_client, key, model, folder.id)).json()

    assert (body["folder_id"], body["folder_fallback"]) == (None, "folder_unavailable")
    assert list(share.iterdir()) == []


async def test_an_external_folder_that_refuses_the_file_puts_it_in_the_root(
    async_client, db_session, key, model, tmp_path
):
    folder = await _folder(db_session, "NAS", is_external=True, external_path=str(tmp_path / "unplugged"), shared=True)

    response = await _upload_into(async_client, key, model, folder.id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["folder_id"], body["folder_fallback"]) == (None, "folder_refused")
    assert (await db_session.get(LibraryFile, body["id"])).folder_id is None
    assert _staged() == []


async def test_the_same_bytes_into_another_folder_stay_where_they_are(async_client, db_session, key, model):
    first_folder = await _folder(db_session, "First", shared=True)
    second_folder = await _folder(db_session, "Second", shared=True)
    first = (await _upload_into(async_client, key, model, first_folder.id)).json()

    again = (await _upload_into(async_client, key, model, second_folder.id, name="again.gcode.3mf")).json()

    assert again["outcome"] == "deduped" and again["id"] == first["id"]
    assert (again["folder_id"], again["folder_path"], again["folder_fallback"]) == (first_folder.id, "First", None)


async def test_a_folder_the_key_owner_may_not_write_puts_the_file_in_the_root(
    async_client, db_session, key, model, monkeypatch
):
    from backend.app.core import auth
    from backend.app.models.user import User

    stranger = User(username="connector-folder-stranger", password_hash="unused", role="user", is_active=True)
    db_session.add(stranger)
    await db_session.commit()
    private = await _folder(db_session, "Private", created_by_id=stranger.id, shared=False)

    async def own_only(request, db, user):
        return "own"

    monkeypatch.setattr(auth, "library_name_scope", own_only)
    body = (await _upload_into(async_client, key, model, private.id)).json()

    assert (body["folder_id"], body["folder_fallback"]) == (None, "folder_unavailable")
    assert (await db_session.get(LibraryFile, body["id"])).folder_id is None


# -- the folders a key may put a file in ------------------------------------------------------------------------------


async def _folders(client, raw):
    return await client.get(f"{BASE}/folders", headers={"X-API-Key": raw})


async def test_the_folder_list_is_where_the_key_may_put_a_file(async_client, db_session, key, tmp_path):
    from backend.app.models.user import User

    stranger = User(username="connector-folders-stranger", password_hash="unused", role="user", is_active=True)
    db_session.add(stranger)
    await db_session.commit()
    clients = await _folder(db_session, "clients", shared=True)
    acme = await _folder(db_session, "Acme", parent=clients, shared=True)
    theirs = await _folder(db_session, "Theirs", created_by_id=stranger.id, shared=False)
    share = tmp_path / "nas"
    share.mkdir()
    await _folder(db_session, "NAS", is_external=True, external_readonly=True, external_path=str(share), shared=True)

    response = await _folders(async_client, key)

    assert response.status_code == 200, response.text
    rows = response.json()["folders"]
    # A key reads the whole library (library:read_all), so it may put a file in every folder but a read-only share.
    assert [(r["id"], r["parent_id"], r["name"], r["path"]) for r in rows] == [
        (clients.id, None, "clients", "clients"),
        (acme.id, clients.id, "Acme", "clients / Acme"),
        (theirs.id, None, "Theirs", "Theirs"),
    ]


async def test_the_folder_list_follows_the_owners_folder_rule(async_client, db_session, key, monkeypatch):
    from backend.app.core import auth
    from backend.app.models.user import User

    stranger = User(username="connector-folders-other", password_hash="unused", role="user", is_active=True)
    db_session.add(stranger)
    await db_session.commit()
    shared = await _folder(db_session, "Shared", shared=True)
    await _folder(db_session, "Private", created_by_id=stranger.id, shared=False)

    async def own_only(request, db, user):
        return "own"

    monkeypatch.setattr(auth, "library_name_scope", own_only)
    rows = (await _folders(async_client, key)).json()["folders"]

    assert [r["id"] for r in rows] == [shared.id]


async def test_a_key_without_library_rights_lists_no_folders(async_client, db_session):
    raw, key_hash, prefix = generate_api_key()
    db_session.add(
        await bind_test_key(
            db_session, APIKey(name="ro", key_hash=key_hash, key_prefix=prefix, enabled=True, can_manage_library=False)
        )
    )
    await db_session.commit()

    assert (await _folders(async_client, raw)).status_code == 403


async def test_the_folder_list_stops_with_the_kill_switch(async_client, db_session, key):
    db_session.add(Settings(key="connector_enabled", value="false"))
    await db_session.commit()

    response = await _folders(async_client, key)

    assert response.status_code == 503 and response.json()["detail"]["error"] == "connector_disabled"


async def test_the_capabilities_say_the_server_files_into_folders(async_client, db_session, key):
    raw, key_hash, prefix = generate_api_key()
    db_session.add(
        await bind_test_key(
            db_session,
            APIKey(
                name="status",
                key_hash=key_hash,
                key_prefix=prefix,
                enabled=True,
                can_read_status=True,
                can_manage_library=False,
            ),
        )
    )
    await db_session.commit()

    able = (await async_client.get(f"{BASE}/capabilities", headers={"X-API-Key": key})).json()
    unable = (await async_client.get(f"{BASE}/capabilities", headers={"X-API-Key": raw})).json()

    assert able["features"]["library_folders"] is True
    assert unable["features"]["library_folders"] is False
