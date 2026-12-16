"""A library slice's output is a new library file's initial write, owned like an upload's.

A data restore closes library writes from its start until BamDude restarts and
drains the ones it admitted before it replaces the storage
(``library_file_runtime.upload_writes``). The slice job wrote its output past
that owner, so a slice finishing during a restore could land a file in the
storage being replaced; it now writes through the owner, and a closed owner
refuses the slice with the upload's own sentence, writing nothing.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from backend.app.core.config import settings
from backend.app.models.library import LibraryFile
from backend.tests.integration.test_swap_library_ingest import _Request, a_3mf

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture
def sliced(tmp_path, monkeypatch):
    from backend.app.api.routes import library as library_routes
    from backend.app.services.slicer_api import SliceResult

    content = a_3mf(tmp_path / "out" / "sliced.gcode.3mf", "owned slice output")

    async def slicer(db, **_kwargs):
        return SliceResult(content=content, print_time_seconds=60, filament_used_g=1.0, filament_used_mm=10.0), False

    async def no_preview(db, data, **_kwargs):
        return data

    monkeypatch.setattr(library_routes, "_run_slicer_with_fallback", slicer)
    monkeypatch.setattr(library_routes, "sliced_preview", no_preview)
    return content


async def _slice(db_session):
    from backend.app.api.routes import library as library_routes

    return await library_routes.slice_and_persist(
        db_session,
        model_bytes=b"model",
        model_filename="part.3mf",
        folder_id=None,
        extra_metadata=None,
        request=_Request(),
        current_user_id=None,
    )


def _library_files() -> set[str]:
    root = settings.base_dir / "library"
    return {p.name for p in root.rglob("*.gcode.3mf")} if root.exists() else set()


async def test_the_output_is_written_by_the_upload_owner(db_session, sliced, monkeypatch):
    from backend.app.services.library_file_runtime import upload_writes

    real_run, writes = upload_writes.run, []

    async def run(function, *args):
        writes.append(function.__name__)
        return await real_run(function, *args)

    monkeypatch.setattr(upload_writes, "run", run)

    answer = await _slice(db_session)

    row = await db_session.get(LibraryFile, answer.library_file_id)
    assert row is not None
    assert (settings.base_dir / row.file_path).read_bytes() == sliced
    assert writes == ["_write_upload"]


async def test_a_restore_refuses_the_slice_and_writes_nothing(db_session, sliced, monkeypatch):
    from backend.app.services.library_file_runtime import UPLOADS_CLOSED, upload_writes

    before = _library_files()
    rows_before = await db_session.scalar(select(func.count()).select_from(LibraryFile))
    monkeypatch.setattr(upload_writes, "closed", True)

    with pytest.raises(HTTPException) as refused:
        await _slice(db_session)

    assert (refused.value.status_code, refused.value.detail) == (503, UPLOADS_CLOSED)
    assert _library_files() == before
    assert await db_session.scalar(select(func.count()).select_from(LibraryFile)) == rows_before
