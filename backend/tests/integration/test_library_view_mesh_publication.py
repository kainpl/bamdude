"""A STEP picture and its view mesh are published by ONE CAS (spec §5, §4.5): both files written, then one
transaction writes ``thumbnail_path``, ``view_mesh_path`` and ``view_mesh_identity`` — or, without a mesh, NULL into
both mesh columns. Each new file is then kept only while a row refers to it. Columns AND files on disk are checked."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import struct
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import settings
from backend.app.models.library import LibraryFile
from backend.app.services import library_preview
from backend.app.services.library_preview import attach_result
from backend.app.services.library_view_mesh import ViewMesh, identity_for
from backend.tests.integration.test_library_preview_publication import png, publication_db  # noqa: F401
from backend.tests.integration.test_library_step_publication import seed

pytestmark = pytest.mark.integration

HASH = "a" * 64


def _stl(triangles: int = 12, salt: int = 0) -> bytes:
    header = b"BamDude STEP preview".ljust(80, b"\0") + struct.pack("<I", triangles)
    body = b"".join(struct.pack("<12fH", 0, 0, 1, salt, 0, 0, 1, 0, 0, 0, 1, i, 0) for i in range(triangles))
    return header + body


def _mesh(tmp_path, data: bytes | None = None, name: str = "view_mesh.stl") -> ViewMesh:
    path = tmp_path / name
    path.write_bytes(data if data is not None else _stl())
    return ViewMesh(path, identity_for(HASH))


def _thumbs(pattern: str) -> list[Path]:
    return sorted((settings.library_dir / "thumbnails").glob(pattern))


async def _row(factory, file_id: int) -> LibraryFile:
    async with factory() as db:
        return await db.get(LibraryFile, file_id)


# --- attach_result ----------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_step_attach_writes_picture_and_mesh_in_one_cas(publication_db, tmp_path):
    source = await seed(publication_db)
    mesh = _mesh(tmp_path)
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path), view_mesh=mesh) == "attached"
    row = await _row(publication_db, source.id)
    assert row.thumbnail_path != source.thumbnail_path and (settings.base_dir / row.thumbnail_path).is_file()
    assert row.view_mesh_identity == identity_for(HASH)
    stored = settings.base_dir / row.view_mesh_path
    assert stored.parent == settings.library_dir / "thumbnails" and stored.suffix == ".stl"
    assert stored.read_bytes() == mesh.path.read_bytes()
    assert not _thumbs("*.part")


@pytest.mark.asyncio
async def test_step_attach_without_mesh_writes_nulls(publication_db, tmp_path):
    thumbnails = settings.library_dir / "thumbnails"
    thumbnails.mkdir(parents=True, exist_ok=True)
    previous = thumbnails / "previous.stl"
    previous.write_bytes(_stl())
    source = await seed(
        publication_db,
        view_mesh_path="library/thumbnails/previous.stl",
        view_mesh_identity=identity_for(HASH),
    )
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path)) == "attached"
    row = await _row(publication_db, source.id)
    assert (row.view_mesh_path, row.view_mesh_identity) == (None, None)
    assert previous.is_file()  # a displaced mesh is never deleted by the attach (spec §5.4)


@pytest.mark.asyncio
async def test_mesh_write_failure_publishes_the_picture_only(publication_db, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="backend.app.services.library_preview")
    real = library_preview._publish

    def publish(source, target):
        if target.suffix == ".stl":
            raise OSError("C:/Users/someone/disk full")
        return real(source, target)

    monkeypatch.setattr(library_preview, "_publish", publish)
    source = await seed(publication_db)
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path), view_mesh=_mesh(tmp_path)) == "attached"
    row = await _row(publication_db, source.id)
    assert (settings.base_dir / row.thumbnail_path).is_file()
    assert (row.view_mesh_path, row.view_mesh_identity) == (None, None)
    assert not _thumbs("*.stl") and not _thumbs("*.part")
    assert "view_mesh_dropped why=write" in caplog.text and "someone" not in caplog.text


@pytest.mark.asyncio
async def test_failure_between_the_two_writes(publication_db, tmp_path, monkeypatch):
    """The picture is durable, the mesh's temporary file has bytes when its fsync fails: the picture is attached,
    the mesh columns are NULL and no new file without a reference stays behind."""
    import os

    calls = []
    real = os.fsync

    def fsync(fd):
        calls.append(fd)
        if len(calls) == 2:  # the PNG's fsync passed; the mesh's fails
            raise OSError("I/O error")
        return real(fd)

    monkeypatch.setattr(library_preview.os, "fsync", fsync)
    source = await seed(publication_db)
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path), view_mesh=_mesh(tmp_path)) == "attached"
    row = await _row(publication_db, source.id)
    assert (row.view_mesh_path, row.view_mesh_identity) == (None, None)
    assert [p.name for p in _thumbs("*")] == [Path(row.thumbnail_path).name]


@pytest.mark.asyncio
async def test_two_publishers_one_row(publication_db, tmp_path):
    source = await seed(publication_db)
    first, second = _mesh(tmp_path, name="a.stl"), _mesh(tmp_path, name="b.stl")
    async with publication_db() as one, publication_db() as two:
        outcomes = await asyncio.gather(
            attach_result(one, source, png(tmp_path), view_mesh=first),
            attach_result(two, source, png(tmp_path), view_mesh=second),
        )
    assert sorted(outcomes) == ["attached", "superseded"]
    row = await _row(publication_db, source.id)
    assert [p.name for p in _thumbs("*.png")] == [Path(row.thumbnail_path).name]
    assert [p.name for p in _thumbs("*.stl")] == [Path(row.view_mesh_path).name]  # the loser's files are gone


@pytest.mark.parametrize(
    "change",
    [
        {"deleted_at": datetime(2026, 12, 4)},  # trashed while the attempt ran
        {"recovery_identity": "22222222-2222-2222-2222-222222222222"},  # another row under the same id
        {"file_hash": "b" * 64},
    ],
)
@pytest.mark.asyncio
async def test_trash_race_and_row_replacement(publication_db, tmp_path, change):
    source = await seed(publication_db)
    async with publication_db() as db:
        await db.execute(update(LibraryFile).where(LibraryFile.id == source.id).values(**change))
        await db.commit()
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path), view_mesh=_mesh(tmp_path)) == "superseded"
    assert not _thumbs("*.png") and not _thumbs("*.stl")


@pytest.mark.asyncio
async def test_authority_lost(publication_db, tmp_path):
    source = await seed(publication_db)

    async def authorize(session):
        return False

    async with publication_db() as db:
        outcome = await attach_result(db, source, png(tmp_path), authorize=authorize, view_mesh=_mesh(tmp_path))
    assert outcome == "authority_missing"
    assert not _thumbs("*.png") and not _thumbs("*.stl")
    row = await _row(publication_db, source.id)
    assert (row.thumbnail_path, row.view_mesh_path) == (source.thumbnail_path, None)


@pytest.mark.asyncio
async def test_uncertain_commit_keeps_files(publication_db, tmp_path, monkeypatch):
    source = await seed(publication_db)

    class Unknown(AsyncSession):
        async def commit(self):
            await super().commit()
            raise OSError("lost ACK")

        async def scalar(self, *args, **kwargs):
            raise OSError("reference check also unavailable")

    maker = async_sessionmaker
    monkeypatch.setattr(library_preview, "async_sessionmaker", lambda bind, **kw: maker(bind, class_=Unknown, **kw))
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path), view_mesh=_mesh(tmp_path)) == "unavailable"
    assert len(_thumbs("*.png")) == 1 and len(_thumbs("*.stl")) == 1  # possibly referenced: kept


@pytest.mark.asyncio
async def test_stl_obj_attach_leaves_mesh_columns_untouched(publication_db, tmp_path):
    source = await seed(
        publication_db,
        filename="cube.stl",
        file_path="library/cube.stl",
        file_type="stl",
        view_mesh_path="library/thumbnails/fixture.stl",
        view_mesh_identity="fixture",
    )
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path), view_mesh=_mesh(tmp_path)) == "attached"
    row = await _row(publication_db, source.id)
    assert (row.view_mesh_path, row.view_mesh_identity) == ("library/thumbnails/fixture.stl", "fixture")
    assert not _thumbs("*.stl")  # a mesh offered for another type is not even written


# --- perform_step -----------------------------------------------------------------------------------------------


def _attempt(outcomes: list[str], mesh_file: Path | None, claim: tuple[int, str] | None, picture: Path):
    @asynccontextmanager
    async def attempt(inputs, **kwargs):
        from backend.app.services.preview_runtime import PreviewResult

        outcome = outcomes.pop(0)
        result = PreviewResult(outcome=outcome, kind="step", publishable=outcome == "ok")
        if outcome == "ok":
            result.files["preview"] = picture
            result.input_digests["mesh"] = HASH
            if mesh_file is not None:
                result.files["view_mesh"] = mesh_file
                result.view_mesh = claim
        yield result

    return attempt


async def _perform(publication_db, monkeypatch, source, attempt) -> str:
    from backend.app.core import database
    from backend.app.services import preview_runtime as preview_runtime_module
    from backend.app.services.library_preview_jobs import StepSource, perform_step

    monkeypatch.setattr(preview_runtime_module, "preview_attempt", attempt)
    monkeypatch.setattr(database, "async_session", publication_db)

    async def before_attach(session=None):
        return True

    step_source = StepSource(
        source.id, source.filename, "step", source.file_path, source.file_hash, None, source.thumbnail_path
    )
    return await perform_step(
        step_source,
        order=1,
        wait_seconds=1,
        on_admit=lambda: None,
        on_hand_off=lambda: None,
        before_attach=before_attach,
    )


@pytest.fixture
def step_file():
    settings.library_dir.mkdir(parents=True, exist_ok=True)
    (settings.library_dir / "part.step").write_bytes(b"ISO-10303-21;")


@pytest.mark.asyncio
async def test_perform_step_publishes_the_verified_mesh(publication_db, tmp_path, monkeypatch, step_file):
    source = await seed(publication_db)
    data = _stl()
    mesh = _mesh(tmp_path, data).path
    attempt = _attempt(["ok"], mesh, (12, hashlib.sha256(data).hexdigest()), png(tmp_path))
    assert await _perform(publication_db, monkeypatch, source, attempt) == "succeeded"
    row = await _row(publication_db, source.id)
    assert row.view_mesh_identity == identity_for(HASH)
    assert (settings.base_dir / row.view_mesh_path).read_bytes() == data


@pytest.mark.asyncio
async def test_other_stl_of_the_same_length_is_not_published(publication_db, tmp_path, monkeypatch, step_file, caplog):
    caplog.set_level(logging.WARNING, logger="backend.app.services.library_preview_jobs")
    source = await seed(publication_db)
    claimed = _stl(salt=0)
    other = _mesh(tmp_path, _stl(salt=1)).path  # same length, other bytes (spec §11)
    attempt = _attempt(["ok"], other, (12, hashlib.sha256(claimed).hexdigest()), png(tmp_path))
    assert await _perform(publication_db, monkeypatch, source, attempt) == "succeeded"
    row = await _row(publication_db, source.id)
    assert row.thumbnail_path != source.thumbnail_path
    assert (row.view_mesh_path, row.view_mesh_identity) == (None, None)
    assert not _thumbs("*.stl")
    assert "view_mesh_rejected" in caplog.text and "why=stl_sha256" in caplog.text


@pytest.mark.asyncio
async def test_deferred_step_retry_publishes_both(publication_db, tmp_path, monkeypatch, step_file):
    """A backup's pause deferred the first attempt; its retry publishes the picture AND the mesh (Review Focus 4)."""
    source = await seed(publication_db)
    data = _stl()
    attempt = _attempt(
        ["publication_deferred", "ok"],
        _mesh(tmp_path, data).path,
        (12, hashlib.sha256(data).hexdigest()),
        png(tmp_path),
    )
    assert await _perform(publication_db, monkeypatch, source, attempt) == "publication_deferred"
    row = await _row(publication_db, source.id)
    assert (row.thumbnail_path, row.view_mesh_path) == (source.thumbnail_path, None)
    assert await _perform(publication_db, monkeypatch, source, attempt) == "succeeded"
    row = await _row(publication_db, source.id)
    assert row.thumbnail_path != source.thumbnail_path
    assert (settings.base_dir / row.view_mesh_path).read_bytes() == data


@pytest.mark.asyncio
async def test_a_failing_directory_lookup_for_the_mesh_publishes_the_picture_only(
    publication_db, tmp_path, monkeypatch
):
    """The mesh is written beside the picture just written, with no second directory lookup: a lookup that would
    fail after the picture is durable (the directory went read-only, a NAS dropped) can no longer skip the CAS and
    lose the picture."""
    from backend.app.api.routes import library as routes

    real = routes.get_library_thumbnails_dir
    calls = []

    def lookup():
        calls.append(1)
        if len(calls) > 1:
            raise OSError("read-only file system")
        return real()

    monkeypatch.setattr(routes, "get_library_thumbnails_dir", lookup)
    source = await seed(publication_db)
    async with publication_db() as db:
        assert await attach_result(db, source, png(tmp_path), view_mesh=_mesh(tmp_path)) == "attached"
    row = await _row(publication_db, source.id)
    assert len(calls) == 1
    assert (settings.base_dir / row.thumbnail_path).is_file()
    assert (settings.base_dir / row.view_mesh_path).parent == (settings.base_dir / row.thumbnail_path).parent
    assert not _thumbs("*.part")
