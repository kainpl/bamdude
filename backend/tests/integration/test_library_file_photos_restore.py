"""A full restore owns the library's photos while it replaces the storage.

The restore closes photo admission before it replaces anything: a new add or delete answers 503, work already
admitted (an add's write, commit and clean-up; a delete; a removal after a purge's commit) is waited for, and
when it does not end in time the restore is refused with nothing replaced. A removal whose purge commits after
the closure is skipped -- the storage it would touch is the restore's.
"""

from __future__ import annotations

import asyncio
import io
import threading

import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import func, select

from backend.app.models.library import LibraryFile
from backend.app.models.library_file_photo import LibraryFilePhoto
from backend.app.services import library_file_photos as photos

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _open_admission():
    photos.photo_writes.closed = False
    yield
    photos.photo_writes.closed = False


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 16), (200, 30, 30)).save(buffer, "JPEG")
    return buffer.getvalue()


async def _file(db) -> LibraryFile:
    row = LibraryFile(filename="lamp.3mf", file_path="library/files/lamp.3mf", file_size=10, file_type="3mf")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _rows(db, file_id: int) -> int:
    return int(
        await db.scalar(
            select(func.count()).select_from(LibraryFilePhoto).where(LibraryFilePhoto.library_file_id == file_id)
        )
        or 0
    )


def _on_disk(file_id: int) -> list:
    folder = photos.photos_dir(file_id)
    return sorted(folder.iterdir()) if folder.exists() else []


async def test_a_closed_admission_refuses_an_add_and_writes_nothing(async_client, db_session):
    file = await _file(db_session)
    photos.photo_writes.closed = True

    response = await async_client.post(
        f"/api/v1/library/files/{file.id}/photos", files={"file": ("p.jpg", _jpeg(), "image/jpeg")}
    )

    assert response.status_code == 503, response.text
    assert await _rows(db_session, file.id) == 0
    assert _on_disk(file.id) == []


async def test_a_closed_admission_refuses_a_delete_and_keeps_the_photo(async_client, db_session):
    file = await _file(db_session)
    added = await async_client.post(
        f"/api/v1/library/files/{file.id}/photos", files={"file": ("p.jpg", _jpeg(), "image/jpeg")}
    )
    assert added.status_code in (200, 201), added.text
    kept = _on_disk(file.id)
    assert kept
    photos.photo_writes.closed = True

    response = await async_client.delete(f"/api/v1/library/files/{file.id}/photos/{added.json()['id']}")

    assert response.status_code == 503, response.text
    assert await _rows(db_session, file.id) == 1
    assert _on_disk(file.id) == kept


async def test_the_restore_waits_for_an_admitted_add_to_end(db_session, monkeypatch):
    """Closed while an add writes its files: the add still commits, and the restore goes on only after it."""
    file = await _file(db_session)
    file_id = file.id
    db_session.expunge(file)
    writing, release = threading.Event(), threading.Event()
    real = photos._encode_and_write

    def blocked(content, directory, stem):
        writing.set()
        release.wait(10)
        return real(content, directory, stem)

    monkeypatch.setattr(photos, "_encode_and_write", blocked)
    add = asyncio.create_task(photos.add_photo(db_session, file, _jpeg(), "p.jpg", None, None))
    await asyncio.to_thread(writing.wait, 10)

    assert await photos.photo_writes.quiesce(seconds=0.2) is False  # not ended: the restore would refuse
    assert photos.photo_writes.closed is True
    release.set()
    await add
    assert await photos.photo_writes.quiesce(seconds=5) is True
    assert await _rows(db_session, file_id) == 1
    assert len(_on_disk(file_id)) == 2  # the photo and its small copy


async def test_a_purge_removal_is_waited_for_and_one_after_the_closure_is_skipped(db_session):
    first = await _file(db_session)
    second = await _file(db_session)
    first_id, second_id = first.id, second.id
    for row in (first, second):
        await photos.add_photo(db_session, row, _jpeg(), "p.jpg", None, None)
    assert _on_disk(first_id) and _on_disk(second_id)

    # Committed while admission is open: the removal runs, and the restore waits for it.
    await photos.forget_files(db_session, [first_id])
    await db_session.commit()
    assert await photos.photo_writes.quiesce(seconds=5) is True
    assert _on_disk(first_id) == []

    # Committed after the closure: the storage is the restore's, its files are left to it.
    kept = _on_disk(second_id)
    await photos.forget_files(db_session, [second_id])
    await db_session.commit()
    await photos.drain()
    assert _on_disk(second_id) == kept


async def test_a_restore_is_refused_when_photo_work_did_not_end(monkeypatch):
    from backend.app.api.routes import settings as settings_routes
    from backend.app.services.library_file_runtime import upload_writes

    async def never(seconds: float = 30.0) -> bool:
        return False

    async def quiet(seconds: float = 30.0) -> bool:
        return True

    monkeypatch.setattr(upload_writes, "quiesce", quiet)
    monkeypatch.setattr(photos.photo_writes, "quiesce", never)

    with pytest.raises(HTTPException) as refused:
        await settings_routes._quiesce_library_previews()
    assert refused.value.status_code == 409
    assert "photo" in str(refused.value.detail).lower()
