"""A name a library row holds on a share stays taken until a scan clears it (owner, 2026-12-01).

A row whose file vanished from the share keeps its place: the scan is the only remover, with its guards against a
share that blinked. A new arrival under that name would become a second row on one path, and the next scan would
hand the stale row the new bytes. So an upload is told to scan the folder, and a slice or generated output takes
the next free name. Nothing is deleted on a write.
"""

import ast
import hashlib
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from backend.app.api.routes import library as library_routes
from backend.app.api.routes.library import get_library_files_dir, save_3mf_bytes_to_library, store_library_upload
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.services.library_preview_jobs import Authority
from backend.tests.auth_helpers import mint_test_authority
from backend.tests.integration.test_library_dedup import _3mf, isolated_archive_dir  # noqa: F401
from backend.tests.integration.test_workshop_library_rights import _user
from backend.tests.library_uploads import staged_upload

pytestmark = pytest.mark.integration


async def _share_with_stale_row(db, tmp_path, *, filed=True):
    share = tmp_path / "share"
    share.mkdir()
    folder = LibraryFolder(name="nas", is_external=True, external_path=str(share), external_readonly=False)
    db.add(folder)
    owner = await _user(db, "stale-owner", ["library:read_all", "library:upload"])
    maker = await _user(db, "arrival-maker", ["library:read_own", "library:upload"])
    await db.flush()
    old = _3mf(b"<old/>")
    stale = LibraryFile(
        filename="clip.3mf",
        file_path=str(share / "clip.3mf"),
        file_type="3mf",
        file_size=len(old),
        file_hash=hashlib.sha256(old).hexdigest(),
        folder_id=folder.id if filed else None,
        is_external=True,
        created_by_id=owner.id,
    )
    db.add(stale)
    await db.commit()
    await db.refresh(folder)
    authority = Authority.user(maker.id, capture=await mint_test_authority(db, username=maker.username))
    return share, folder, stale.id, {"authority": authority, "created_by_id": maker.id}


@pytest.mark.parametrize("filed", [True], ids=["in-the-share"])  # a row filed elsewhere: a documented limit
async def test_an_upload_onto_a_vanished_rows_name_is_told_to_scan(db_session, isolated_archive_dir, tmp_path, filed):
    share, folder, stale_id, kwargs = await _share_with_stale_row(db_session, tmp_path, filed=filed)
    with pytest.raises(HTTPException) as held:
        await store_library_upload(
            db_session, filename="clip.3mf", staged=staged_upload(_3mf(b"<new/>")), target_folder=folder, **kwargs
        )
    assert held.value.status_code == 409
    assert "Scan the folder" in held.value.detail
    assert not (share / "clip.3mf").exists()
    stale = await db_session.get(LibraryFile, stale_id, populate_existing=True)
    assert stale is not None and stale.file_path == str(share / "clip.3mf")
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 1


async def test_generated_output_takes_the_next_name_and_deletes_nothing(db_session, isolated_archive_dir, tmp_path):
    share, folder, stale_id, kwargs = await _share_with_stale_row(db_session, tmp_path)
    new = _3mf(b"<new/>")
    result = await save_3mf_bytes_to_library(
        db_session, filename="clip.3mf", content=new, folder=folder, destination="unique", **kwargs
    )
    assert result.outcome == "created"
    assert result.file.filename == "clip (2).3mf"
    assert (share / "clip (2).3mf").read_bytes() == new
    assert not (share / "clip.3mf").exists()
    assert (await db_session.get(LibraryFile, stale_id, populate_existing=True)).file_path == str(share / "clip.3mf")


async def test_a_failed_hash_leaves_no_file_behind(db_session, isolated_archive_dir, monkeypatch):
    """The hash after an ordinary upload's write sits inside the clean-up of what was written."""
    before = {p for p in get_library_files_dir().rglob("*") if p.is_file()}

    class Broken:
        async def hash(self, path, **kwargs):
            raise RuntimeError("file service unavailable")

    monkeypatch.setattr("backend.app.services.library_file_runtime.get_library_file_runtime", lambda: Broken())
    with pytest.raises(RuntimeError):
        await store_library_upload(db_session, filename="model.3mf", staged=staged_upload(_3mf()), target_folder=None)
    assert {p for p in get_library_files_dir().rglob("*") if p.is_file()} == before
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == 0


def test_every_destination_resolution_passes_the_held_names():
    """Each writer to a share asks which names rows hold — the slice route included."""
    tree = ast.parse(Path(library_routes.__file__).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"_resolve_upload_destination", "_resolve_slice_destination"}
    ]
    assert len(calls) == 4, len(calls)
    for call in calls:
        passed = len(call.args) >= 3 or any(keyword.arg == "held" for keyword in call.keywords)
        assert passed, f"{call.func.id} at line {call.lineno} does not pass the held names"


async def test_a_move_into_the_share_skips_a_vanished_rows_name(
    async_client, db_session, isolated_archive_dir, tmp_path
):
    """Moving a managed file onto a name a vanished row holds is skipped like a name collision — the
    move never makes a second row on one path."""
    share, folder, stale_id, _kwargs = await _share_with_stale_row(db_session, tmp_path)
    managed_path = get_library_files_dir() / "moving.3mf"
    managed_path.write_bytes(_3mf(b"<moving/>"))
    moving = LibraryFile(
        filename="clip.3mf",
        file_path=library_routes.to_relative_path(managed_path),
        file_type="3mf",
        file_size=managed_path.stat().st_size,
    )
    db_session.add(moving)
    await db_session.commit()
    moving_id, before_path = moving.id, moving.file_path

    response = await async_client.post(
        "/api/v1/library/files/move", json={"file_ids": [moving_id], "folder_id": folder.id}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["moved"] == 0
    assert [reason["code"] for reason in body["skipped_reasons"]] == ["name_collision"]
    assert not (share / "clip.3mf").exists()
    assert (await db_session.get(LibraryFile, moving_id, populate_existing=True)).file_path == before_path
    assert (await db_session.get(LibraryFile, stale_id, populate_existing=True)).file_path == str(share / "clip.3mf")
