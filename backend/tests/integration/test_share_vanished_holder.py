"""An arrival written to a share takes the place of a row whose file vanished from it (owner, 2026-12-01).

The share is the truth: a row whose stored path is the arrival's destination and whose file is gone is what the
next scan purges as vanished, so it is purged before the write, the same way. Left in place it would become a second
row on one path, and the next scan would hand it the new bytes.
"""

import hashlib
import os
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from backend.app.api.routes.library import get_library_files_dir, save_3mf_bytes_to_library, store_library_upload
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.services.library_preview_jobs import Authority
from backend.tests.auth_helpers import mint_test_authority
from backend.tests.integration.test_library_dedup import _3mf, isolated_archive_dir  # noqa: F401
from backend.tests.integration.test_workshop_library_rights import _user

pytestmark = pytest.mark.integration


async def _share_with_stale_row(db, tmp_path, *, stored_name="clip.3mf", filed=True, content=b"<old/>"):
    share = tmp_path / "share"
    share.mkdir()
    folder = LibraryFolder(name="nas", is_external=True, external_path=str(share), external_readonly=False)
    db.add(folder)
    owner = await _user(db, "stale-owner", ["library:read_all", "library:upload"])
    maker = await _user(db, "arrival-maker", ["library:read_own", "library:upload"])
    await db.flush()
    old = _3mf(content)
    stale = LibraryFile(
        filename=stored_name,
        file_path=str(share / stored_name),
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


async def _rows(db) -> int:
    return await db.scalar(select(func.count()).select_from(LibraryFile))


async def _owners(db) -> list[int | None]:
    """Who owns the rows left. By owner, not id: SQLite hands a purged row's id to the next row."""
    return list(await db.scalars(select(LibraryFile.created_by_id).order_by(LibraryFile.id)))


@pytest.mark.parametrize("door", ["upload", "generated"])
@pytest.mark.parametrize("filed", [True, False], ids=["in-the-share", "moved-to-root"])
async def test_an_arrival_takes_the_place_of_a_row_whose_file_vanished(
    db_session, isolated_archive_dir, tmp_path, door, filed
):
    share, folder, stale_id, kwargs = await _share_with_stale_row(db_session, tmp_path, filed=filed)
    new = _3mf(b"<new/>")
    if door == "upload":
        result = await store_library_upload(
            db_session, filename="clip.3mf", content=new, target_folder=folder, **kwargs
        )
    else:
        result = await save_3mf_bytes_to_library(
            db_session, filename="clip.3mf", content=new, folder=folder, destination="unique", **kwargs
        )
    assert result.outcome == "created"
    assert result.file.filename == "clip.3mf"
    assert Path(result.file.file_path).resolve() == (share / "clip.3mf").resolve()
    assert (share / "clip.3mf").read_bytes() == new
    assert await _owners(db_session) == [kwargs["created_by_id"]]


async def test_the_place_is_compared_without_case(db_session, isolated_archive_dir, tmp_path):
    """A share may fold case; a stale row named in another case is the same place, and gone either way."""
    _share, folder, stale_id, kwargs = await _share_with_stale_row(db_session, tmp_path, stored_name="Clip.3mf")
    result = await store_library_upload(
        db_session, filename="clip.3mf", content=_3mf(b"<new/>"), target_folder=folder, **kwargs
    )
    assert result.outcome == "created"
    assert await _owners(db_session) == [kwargs["created_by_id"]]


async def test_a_row_whose_file_is_there_is_left_alone(db_session, isolated_archive_dir, tmp_path):
    share, folder, stale_id, kwargs = await _share_with_stale_row(db_session, tmp_path)
    (share / "clip.3mf").write_bytes(_3mf(b"<old/>"))
    with pytest.raises(HTTPException) as taken:
        await store_library_upload(
            db_session, filename="clip.3mf", content=_3mf(b"<new/>"), target_folder=folder, **kwargs
        )
    assert taken.value.status_code == 409
    assert await db_session.get(LibraryFile, stale_id, populate_existing=True) is not None


async def test_a_failed_stat_removes_nothing_and_writes_nothing(
    db_session, isolated_archive_dir, tmp_path, monkeypatch
):
    """Only "no such file" is absence — a share that blinked must not read as empty."""
    share, folder, stale_id, kwargs = await _share_with_stale_row(db_session, tmp_path)
    real_lstat = os.lstat

    def refusing(path, *args, **kwargs):
        if Path(path).name == "clip.3mf":
            raise PermissionError(13, "share unavailable", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", refusing)
    with pytest.raises(PermissionError):
        await store_library_upload(
            db_session, filename="clip.3mf", content=_3mf(b"<new/>"), target_folder=folder, **kwargs
        )
    monkeypatch.setattr(os, "lstat", real_lstat)
    assert await db_session.get(LibraryFile, stale_id, populate_existing=True) is not None
    assert not (share / "clip.3mf").exists()


async def test_a_failed_hash_leaves_no_file_behind(db_session, isolated_archive_dir, monkeypatch):
    """The hash after the write sits inside the clean-up of what was written (managed storage, ordinary upload)."""
    before = {p for p in get_library_files_dir().rglob("*") if p.is_file()}

    class Broken:
        async def hash(self, path, **kwargs):
            raise RuntimeError("file service unavailable")

    monkeypatch.setattr("backend.app.services.library_file_runtime.get_library_file_runtime", lambda: Broken())
    with pytest.raises(RuntimeError):
        await store_library_upload(db_session, filename="model.3mf", content=_3mf(), target_folder=None)
    assert {p for p in get_library_files_dir().rglob("*") if p.is_file()} == before
    assert await _rows(db_session) == 0
