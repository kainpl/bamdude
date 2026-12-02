"""A library upload is taken from a file on disk, never held whole in memory (OrcaBamDude P7, 2026-11-08).

Two 505 MiB connector uploads took about 1 GiB of server memory: ``store_library_upload`` took ``content: bytes`` and
every door read the whole upload into it. The ingest now takes a staging file (``staged``) and moves it into the
library; the browser upload and the ZIP extraction spool what they received into one in a worker thread, chunk by
chunk; Telegram downloads into one; a product import inflates its member into one.
"""

from __future__ import annotations

import inspect
import io
import zipfile

import pytest
from httpx import AsyncClient

from backend.app.api.routes import library
from backend.app.services import model_import

pytestmark = pytest.mark.integration


def _3mf(body: bytes = b"<model/>") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("3D/3dmodel.model", body)
    return buf.getvalue()


def _staged_leftovers() -> list[str]:
    return sorted(p.name for p in model_import.staging_dir().iterdir())


def test_the_ingest_takes_a_staged_file_not_bytes():
    parameters = inspect.signature(library.store_library_upload).parameters
    assert "staged" in parameters and "content" not in parameters


def test_spooling_reads_the_upload_in_bounded_chunks(tmp_path):
    reads = []

    class Recording(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            return super().read(size)

    body = b"x" * (3 * library.SPOOL_CHUNK_BYTES + 17)
    target = tmp_path / "staged.part"
    assert library.spool_upload(Recording(body), target) == len(body)
    assert target.read_bytes() == body
    assert reads and all(0 < size <= library.SPOOL_CHUNK_BYTES for size in reads), reads


@pytest.mark.asyncio
async def test_a_browser_upload_and_its_refusal_leave_nothing_in_staging(async_client: AsyncClient, db_session):
    before = _staged_leftovers()
    accepted = await async_client.post(
        "/api/v1/library/files", files={"file": ("cube.3mf", _3mf(), "application/octet-stream")}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["file_size"] == len(_3mf())
    refused = await async_client.post(
        "/api/v1/library/files", files={"file": ("broken.3mf", b"not a zip", "application/octet-stream")}
    )
    assert refused.status_code == 400
    assert _staged_leftovers() == before


@pytest.mark.asyncio
async def test_a_zip_member_is_streamed_not_read_whole(async_client: AsyncClient, db_session, monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("one.3mf", _3mf(b"<one/>"))
        zf.writestr("two.3mf", _3mf(b"<two/>"))
    whole_reads = []
    original = zipfile.ZipFile.read

    def recording(self, name, pwd=None):
        whole_reads.append(name)
        return original(self, name, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "read", recording)
    before = _staged_leftovers()
    response = await async_client.post(
        "/api/v1/library/files/extract-zip?preserve_structure=false",
        files={"file": ("batch.zip", archive.getvalue(), "application/zip")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["errors"] == [], body
    assert sorted(f["filename"] for f in body["files"]) == ["one.3mf", "two.3mf"]
    assert [name for name in whole_reads if str(name).endswith(".3mf") and "/" not in str(name)] == []
    assert _staged_leftovers() == before
