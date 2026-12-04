"""A view mesh leaves, travels and is skipped like its picture (spec §7): every deletion door removes it after the
commit (never a mesh another row still names, never on a rollback), the trash keeps it, a backup copies it in the
pictures' phase, and a scan never registers the thumbnails directory's own files. Files on disk are checked."""

from __future__ import annotations

import hashlib
import os
import struct
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app.core.config import settings
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.library_scan import LibraryScanJob
from backend.app.services.library_view_mesh import identity_for, view_mesh_state

pytestmark = pytest.mark.integration


def _stl(salt: int = 0) -> bytes:
    header = b"BamDude STEP preview".ljust(80, b"\0") + struct.pack("<I", 2)
    return header + b"".join(struct.pack("<12fH", 0, 0, 1, salt, 0, 0, 1, 0, 0, 0, 1, i, 0) for i in range(2))


def _png(path: Path) -> None:
    from PIL import Image

    Image.new("RGB", (4, 4), (10, 200, 10)).save(path, format="PNG")


def _mesh_file(salt: int = 0) -> tuple[Path, str]:
    from backend.app.api.routes.library import get_library_thumbnails_dir, to_relative_path

    path = get_library_thumbnails_dir() / f"{uuid.uuid4().hex}.stl"
    path.write_bytes(_stl(salt))
    return path, to_relative_path(path)


async def _step(db, *, mesh: str | None = None, external: Path | None = None, **changes) -> LibraryFile:
    """A managed STEP file on disk (or an external one at ``external``) whose view mesh is ``mesh``."""
    from backend.app.api.routes.library import get_library_files_dir, to_relative_path

    content = b"ISO-10303-21;\nEND-ISO-10303-21;\n" + uuid.uuid4().hex.encode()
    if external is not None:
        external.write_bytes(content)
        stored = str(external)
    else:
        target = get_library_files_dir() / f"{uuid.uuid4().hex}.step"
        target.write_bytes(content)
        stored = to_relative_path(target)
    file_hash = hashlib.sha256(content).hexdigest()
    values = {
        "filename": "part.step",
        "file_path": stored,
        "file_type": "step",
        "file_size": len(content),
        "file_hash": file_hash,
        "is_external": external is not None,
        "view_mesh_path": mesh,
        "view_mesh_identity": identity_for(file_hash) if mesh else None,
    }
    values.update(changes)
    row = LibraryFile(**values)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# --- deletion doors ---------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trash_keeps_the_mesh_undo_serves_it_and_purge_removes_it(async_client, db_session):
    path, stored = _mesh_file()
    row = await _step(db_session, mesh=stored)
    url = f"/api/v1/library/files/{row.id}/view-mesh"
    assert (await async_client.get(url)).status_code == 200
    assert (await async_client.delete(f"/api/v1/library/files/{row.id}")).json()["trashed"] is True
    assert path.is_file()  # the trash keeps it
    assert (await async_client.get(url)).status_code == 404
    assert (await async_client.post(f"/api/v1/library/trash/{row.id}/restore")).status_code == 200
    assert (await async_client.get(url)).status_code == 200  # undo shows it again
    await async_client.delete(f"/api/v1/library/files/{row.id}")
    assert (await async_client.delete(f"/api/v1/library/trash/{row.id}")).status_code == 200
    assert not path.exists()


@pytest.mark.asyncio
async def test_empty_trash_removes_the_mesh(async_client, db_session):
    path, stored = _mesh_file()
    row = await _step(db_session, mesh=stored)
    await async_client.delete(f"/api/v1/library/files/{row.id}")
    assert (await async_client.delete("/api/v1/library/trash")).status_code == 200
    assert not path.exists()


@pytest.mark.asyncio
async def test_retention_removes_the_mesh(db_session):
    from backend.app.services.library_trash import library_trash_service

    path, stored = _mesh_file()
    await library_trash_service.set_retention_days(db_session, 30)
    row_id = (await _step(db_session, mesh=stored, deleted_at=datetime.now(timezone.utc) - timedelta(days=40))).id
    assert await library_trash_service._sweep(db_session) >= 1
    db_session.expire_all()
    assert await db_session.get(LibraryFile, row_id) is None
    assert not path.exists()


@pytest.mark.asyncio
async def test_folder_delete_removes_the_mesh(async_client, db_session):
    folder = LibraryFolder(name="parts")
    db_session.add(folder)
    await db_session.commit()
    path, stored = _mesh_file()
    folder_id = folder.id
    row_id = (await _step(db_session, mesh=stored, folder_id=folder_id)).id
    assert (await async_client.delete(f"/api/v1/library/folders/{folder_id}")).status_code == 200
    await async_client.delete("/api/v1/library/trash")  # a folder's files may wait in the trash first
    db_session.expire_all()
    assert await db_session.get(LibraryFile, row_id) is None
    assert not path.exists()


@pytest.mark.asyncio
async def test_external_delete_keeps_the_original_and_removes_the_mesh(async_client, db_session, tmp_path):
    original = tmp_path / "nas" / "part.step"
    original.parent.mkdir()
    path, stored = _mesh_file()
    row = await _step(db_session, mesh=stored, external=original)
    response = await async_client.delete(f"/api/v1/library/files/{row.id}")
    assert response.status_code == 200 and response.json()["trashed"] is False
    assert original.is_file()  # never the user's own file
    assert not path.exists()


@pytest.mark.asyncio
async def test_a_mesh_another_row_names_is_kept(async_client, db_session):
    path, stored = _mesh_file()
    gone = await _step(db_session, mesh=stored)
    await _step(db_session, mesh=stored)
    await async_client.delete(f"/api/v1/library/files/{gone.id}")
    await async_client.delete(f"/api/v1/library/trash/{gone.id}")
    assert path.is_file()


@pytest.mark.asyncio
async def test_a_mesh_path_outside_the_thumbnails_dir_is_never_removed(async_client, db_session):
    """Purge removes a mesh only where GET would serve it from — the thumbnails directory (resolve_view_mesh). A
    row whose mesh path names another library file never takes that file with it."""
    from backend.app.api.routes.library import get_library_files_dir, to_relative_path

    other = get_library_files_dir() / f"{uuid.uuid4().hex}.stl"
    other.write_bytes(_stl())
    row = await _step(db_session, mesh=to_relative_path(other))
    await async_client.delete(f"/api/v1/library/files/{row.id}")
    assert (await async_client.delete(f"/api/v1/library/trash/{row.id}")).status_code == 200
    assert other.is_file()


@pytest.mark.asyncio
async def test_a_rolled_back_delete_keeps_the_files(db_session, monkeypatch):
    from backend.app.services.library_delete_cleanup import finish
    from backend.app.services.library_trash import library_trash_service

    path, stored = _mesh_file()
    row = await _step(db_session, mesh=stored)
    row_id = row.id

    async def failing_commit():
        raise OSError("the disk went away at the commit")

    monkeypatch.setattr(db_session, "commit", failing_commit)
    with pytest.raises(OSError):
        await library_trash_service.hard_delete_now(db_session, row)
    monkeypatch.undo()
    await db_session.rollback()
    await finish(db_session)
    assert path.is_file()
    assert await db_session.get(LibraryFile, row_id, populate_existing=True) is not None


# --- the scan ---------------------------------------------------------------------------------------------------


async def _scan(db, root: Path) -> LibraryFolder:
    from backend.app.services.library_scan import run_scan

    folder = (
        await db.execute(select(LibraryFolder).where(LibraryFolder.external_path == str(root)))
    ).scalar_one_or_none()
    if folder is None:
        folder = LibraryFolder(name=f"NAS {uuid.uuid4().hex[:6]}", is_external=True, external_path=str(root))
        db.add(folder)
        await db.commit()
    job = LibraryScanJob(folder_id=folder.id, status="queued")
    db.add(job)
    await db.commit()
    await run_scan(job.id)
    await db.refresh(job)
    assert job.status == "finished", job.error
    return folder


async def _external_rows(db) -> list[LibraryFile]:
    db.expire_all()
    return list((await db.execute(select(LibraryFile).where(LibraryFile.is_external.is_(True)))).scalars())


@pytest.mark.asyncio
async def test_the_thumbnails_dir_as_an_external_folder_registers_nothing(db_session):
    """Otherwise another OWN user would see a private STEP's mesh as a shared external file."""
    from backend.app.api.routes.library import get_library_thumbnails_dir

    _mesh_file()
    _png(get_library_thumbnails_dir() / "picture.png")
    await _scan(db_session, get_library_thumbnails_dir())
    assert await _external_rows(db_session) == []


@pytest.mark.asyncio
async def test_a_parent_of_the_thumbnails_dir_registers_only_its_own_files(db_session):
    from backend.app.api.routes.library import get_library_thumbnails_dir

    _mesh_file()
    _png(get_library_thumbnails_dir() / "picture.png")
    (settings.library_dir / "own.stl").write_bytes(_stl(7))
    await _scan(db_session, settings.library_dir)
    assert [row.filename for row in await _external_rows(db_session)] == ["own.stl"]


@pytest.mark.asyncio
async def test_vanished_during_scan_removes_the_mesh(db_session, tmp_path):
    mount = tmp_path / "mount"
    mount.mkdir()
    (mount / "keep.stl").write_bytes(_stl(1))  # a stocked folder: an empty walk would delete nothing
    (mount / "part.step").write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")
    await _scan(db_session, mount)
    step = next(row for row in await _external_rows(db_session) if row.filename == "part.step")
    path, stored = _mesh_file()
    step.view_mesh_path, step.view_mesh_identity = stored, identity_for(step.file_hash)
    await db_session.commit()
    (mount / "part.step").unlink()
    await _scan(db_session, mount)
    assert [row.filename for row in await _external_rows(db_session)] == ["keep.stl"]
    assert not path.exists()


@pytest.mark.asyncio
async def test_new_bytes_make_the_mesh_stale(db_session, tmp_path):
    mount = tmp_path / "mount"
    mount.mkdir()
    (mount / "part.step").write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")
    await _scan(db_session, mount)
    (step,) = await _external_rows(db_session)
    _, stored = _mesh_file()
    step.view_mesh_path, step.view_mesh_identity = stored, identity_for(step.file_hash)
    await db_session.commit()
    assert view_mesh_state(step) == "ready"
    (mount / "part.step").write_bytes(b"ISO-10303-21;\n/* new bytes */\nEND-ISO-10303-21;\n")
    await _scan(db_session, mount)
    (step,) = await _external_rows(db_session)
    assert view_mesh_state(step) == "stale"
    assert step.view_mesh_path == stored  # the doors that change bytes never touch the mesh columns (§11)


@pytest.mark.asyncio
async def test_rename_and_same_bytes_keep_the_mesh(async_client, db_session, tmp_path):
    mount = tmp_path / "mount"
    mount.mkdir()
    source = mount / "part.step"
    source.write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")
    await _scan(db_session, mount)
    (step,) = await _external_rows(db_session)
    _, stored = _mesh_file()
    step.view_mesh_path, step.view_mesh_identity = stored, identity_for(step.file_hash)
    await db_session.commit()

    renamed = await async_client.put(f"/api/v1/library/files/{step.id}", json={"filename": "Renamed Part.STP"})
    assert renamed.status_code == 200, renamed.text
    (step,) = await _external_rows(db_session)
    assert view_mesh_state(step) == "ready"

    await _scan(db_session, mount)  # the same bytes scanned again
    (step,) = await _external_rows(db_session)
    assert view_mesh_state(step) == "ready"

    stat = source.stat()
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # prepared again, same bytes
    await _scan(db_session, mount)
    (step,) = await _external_rows(db_session)
    assert view_mesh_state(step) == "ready" and step.view_mesh_path == stored


# --- backup -----------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_backup_after_displacement_restores_mesh_a(db_session, tmp_path):
    """The backup's database names mesh A; a new picture displaced A before the pictures' copy phase. The attach
    never deletes a displaced mesh, so the copy still holds A and the restored row's mesh is there."""
    from backend.app.services.backup_files import stage_library_thumbnails

    path_a, stored_a = _mesh_file(salt=1)
    row = await _step(db_session, mesh=stored_a)
    snapshot = row.view_mesh_path  # what the backup's database copy names
    _, stored_b = _mesh_file(salt=2)
    row.view_mesh_path = stored_b  # displaced (the attach writes it; here only the outcome matters)
    await db_session.commit()
    staging = tmp_path / "staging" / "library"
    stage_library_thumbnails(settings.library_dir, staging)
    copied = staging / "thumbnails" / Path(snapshot).name
    assert copied.read_bytes() == path_a.read_bytes()
