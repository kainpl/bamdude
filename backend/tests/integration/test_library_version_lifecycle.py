"""The previous version's life beside its file (spec library-file-new-version r3, §1 and «Зберігання»).

A share file rewritten outside BamDude leaves a metadata-only previous version at the scan; a MakerWorld refresh
is a version door; a new version supersedes the kept one after its commit; trash keeps it, purge removes it; the
full backup carries it; a start-up sweep removes only what no record names.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import select

from backend.app.api.routes.library import to_absolute_path
from backend.app.core.config import settings
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.library_scan import LibraryScanJob
from backend.app.models.product import Product, ProductPlate
from backend.app.services import library_versions
from backend.app.services.library_identity import LibraryIdentity
from backend.app.services.library_scan import run_scan
from backend.app.services.library_versions import write_version
from backend.app.services.product_sync import sync_product_for_file
from backend.tests.integration.test_library_version_write import ALL, a_managed_row, digest, sliced, staged

pytestmark = pytest.mark.integration


async def a_mount(db, tmp_path):
    root = tmp_path / "nas"
    root.mkdir()
    folder = LibraryFolder(name="NAS", is_external=True, external_path=str(root), external_show_hidden=False)
    db.add(folder)
    await db.commit()
    return root, folder


async def scan(db, folder: LibraryFolder) -> None:
    job = LibraryScanJob(folder_id=folder.id, status="queued")
    db.add(job)
    await db.commit()
    await run_scan(job.id)
    await db.refresh(job)
    assert job.status == "finished", job.error


async def a_scanned_share_file(db, tmp_path, plates):
    root, folder = await a_mount(db, tmp_path)
    path = sliced(root / "box.gcode.3mf", plates)
    await scan(db, folder)
    row = await db.scalar(select(LibraryFile).where(LibraryFile.file_path == str(path)))
    assert row is not None
    product = Product(name="Box")
    db.add(product)
    await db.flush()
    await sync_product_for_file(db, library_file_id=row.id, product_ids=[product.id])
    await db.commit()
    return root, folder, path, row, product


def rewrite(path, plates) -> None:
    """The file changed on the share, outside BamDude — newer mtime, other bytes."""
    stat = path.stat()
    sliced(path, plates)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


async def plates_of(db, product: Product) -> dict[int, int]:
    rows = (await db.execute(select(ProductPlate).where(ProductPlate.product_id == product.id))).scalars()
    return {plate.id: plate.plate_index for plate in rows}


async def test_scan_refresh_records_metadata_only_previous_version(db_session, tmp_path):
    _root, folder, path, row, _product = await a_scanned_share_file(db_session, tmp_path, {1: ["lid", "lid"]})
    old_hash, old_meta = row.file_hash, row.file_metadata

    rewrite(path, {1: ["lid", "lid", "lid"]})
    await scan(db_session, folder)

    previous = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    assert previous is not None
    assert previous.origin == "scan"
    assert previous.relative_path is None
    assert previous.file_hash == old_hash
    assert previous.file_metadata == old_meta
    fresh = await db_session.get(LibraryFile, row.id, populate_existing=True)
    assert fresh.file_hash == digest(path)


async def test_scan_refresh_pairs_unambiguous_plates_and_marks_the_rest(db_session, tmp_path):
    _root, folder, path, row, product = await a_scanned_share_file(
        db_session, tmp_path, {1: ["lid", "lid"], 2: ["knob"]}
    )
    by_index = {index: plate_id for plate_id, index in (await plates_of(db_session, product)).items()}

    # "knob" moved to plate 3 — one answer; plate 1's lids fit new plate 1 and 2 alike (2 of 3) — no answer.
    rewrite(path, {1: ["lid", "lid", "lid"], 2: ["lid", "lid", "lid"], 3: ["knob"]})
    await scan(db_session, folder)

    after = await plates_of(db_session, product)
    assert after[by_index[2]] == 3
    notice = (await db_session.get(Product, product.id, populate_existing=True)).version_notice
    assert notice["kind"] == "pairing_needed"
    assert notice["library_file_id"] == row.id


async def test_makerworld_redownload_writes_previous_version(async_client, db_session, monkeypatch):
    from backend.app.services.model_providers import makerworld_provider
    from backend.tests.integration.test_makerworld_provider_routes import _FakeMakerWorld

    row = await a_managed_row(db_session, {1: ["lid"]})
    row.source_type = "makerworld"
    row.source_url = "https://makerworld.com/models/1400373"
    await db_session.commit()
    old_path, old_hash = row.file_path, row.file_hash
    fake = _FakeMakerWorld()

    async def build_service(**_kwargs):
        return fake

    monkeypatch.setattr(makerworld_provider, "build_service", build_service)

    resp = await async_client.post(f"/api/v1/makerworld/imports/{row.id}/redownload")

    assert resp.status_code == 200, resp.text
    assert resp.json()["library_file_id"] == row.id
    previous = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    assert previous.origin == "makerworld"
    assert previous.file_hash == old_hash
    assert previous.relative_path == old_path
    assert to_absolute_path(old_path).exists()


async def test_new_version_supersedes_previous_bytes_after_commit(db_session, tmp_path, monkeypatch):
    row = await a_managed_row(db_session, {1: ["lid"]})
    first_path = row.file_path
    await write_version(
        db_session,
        identity=LibraryIdentity.capture(row),
        staged=staged(tmp_path, {1: ["lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )
    row = await db_session.get(LibraryFile, row.id, populate_existing=True)
    row_id = row.id

    async def refuse(*_args, **_kwargs):
        raise RuntimeError("the pairing could not be written")

    monkeypatch.setattr(library_versions, "apply_pairing", refuse)
    with pytest.raises(RuntimeError):
        await write_version(
            db_session,
            identity=LibraryIdentity.capture(row),
            staged=staged(tmp_path, {1: ["lid", "lid", "lid"]}),
            access=ALL,
            actor=None,
            origin="upload",
        )

    # The commit never happened: the kept version and its bytes are still there.
    kept = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row_id))
    assert kept.relative_path == first_path
    assert to_absolute_path(first_path).exists()


async def test_purge_removes_version_row_and_bytes(db_session, tmp_path):
    from backend.app.services.library_trash import library_trash_service

    row = await a_managed_row(db_session, {1: ["lid"]})
    first_path = row.file_path
    await write_version(
        db_session,
        identity=LibraryIdentity.capture(row),
        staged=staged(tmp_path, {1: ["lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )
    row = await db_session.get(LibraryFile, row.id, populate_existing=True)
    row_id = row.id

    await library_trash_service.hard_delete_now(db_session, row)

    assert (
        await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row_id)) is None
    )
    assert not to_absolute_path(first_path).exists()


async def test_trash_restore_keeps_version(db_session, tmp_path):
    from backend.app.services.library_trash import library_trash_service

    row = await a_managed_row(db_session, {1: ["lid"]})
    first_path = row.file_path
    await write_version(
        db_session,
        identity=LibraryIdentity.capture(row),
        staged=staged(tmp_path, {1: ["lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )
    row = await db_session.get(LibraryFile, row.id, populate_existing=True)

    from backend.app.services.library_delete_scope import library_delete_scope

    async with library_delete_scope(db_session, [LibraryIdentity.capture(row)]):
        current = await db_session.get(LibraryFile, row.id, populate_existing=True)
        assert await library_trash_service.trash_or_purge(db_session, current)
        await db_session.commit()
    row = await db_session.get(LibraryFile, row.id, populate_existing=True)
    assert row.deleted_at is not None
    await library_trash_service.restore(db_session, row)

    kept = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    assert kept.relative_path == first_path
    assert to_absolute_path(first_path).exists()


def test_full_backup_covers_versions_dir():
    from backend.app.services import backup_files

    library = backup_files.directories(settings)["library"]
    assert library_versions.versions_dir().resolve().is_relative_to(library.resolve())
    assert backup_files._RESTORED_PATH_COLUMNS["library_file_versions"] == ("library", ("relative_path",))


def test_startup_cleanup_removes_orphans_only(tmp_path):
    library = tmp_path / "library"
    versions = library / "versions"
    (versions / "5").mkdir(parents=True)
    (versions / "6").mkdir(parents=True)
    known = versions / "5" / ("a" * 64 + ".3mf")
    known.write_bytes(b"kept")
    orphan = versions / "6" / ("b" * 64 + ".3mf")
    orphan.write_bytes(b"orphan")
    partial = versions / "5" / ("c" * 64 + ".3mf.part")
    partial.write_bytes(b"half")
    beside = library / "files" / "keep.3mf"
    beside.parent.mkdir(parents=True)
    beside.write_bytes(b"not a version")

    removed = library_versions.cleanup_orphans(library, {str(known)})

    assert removed == 2
    assert known.exists()
    assert not orphan.exists()
    assert not partial.exists()
    assert not (versions / "6").exists()
    assert beside.exists()


async def test_scan_removes_a_stale_version_temp_but_not_a_pending_one(tmp_path):
    from backend.app.services import library_scan

    stale = sliced(tmp_path / f"{library_versions.VERSION_TEMP_PREFIX}stale.3mf", {1: ["lid"]})
    pending = sliced(tmp_path / f"{library_versions.VERSION_TEMP_PREFIX}pending.3mf", {1: ["lid"]})

    async with library_versions.share_write_guard(pending):
        for temp in (stale, pending):
            stat = temp.stat()
            assert (
                await library_scan.prepare_via_service(
                    str(tmp_path), temp.name, tmp_path, None, "", stat.st_size, stat.st_mtime_ns
                )
                is None
            )

    assert not stale.exists()
    assert pending.exists()


async def test_superseded_bytes_an_archive_names_stay(db_session, tmp_path):
    # As the MakerWorld refresh this door replaced: bytes an archive names are never removed under it.
    from backend.app.models.archive import PrintArchive

    row = await a_managed_row(db_session, {1: ["lid"]})
    first_path = row.file_path
    await write_version(
        db_session,
        identity=LibraryIdentity.capture(row),
        staged=staged(tmp_path, {1: ["lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )
    db_session.add(PrintArchive(filename="box.gcode.3mf", file_path=first_path, file_size=1, status="completed"))
    await db_session.commit()
    row = await db_session.get(LibraryFile, row.id, populate_existing=True)

    await write_version(
        db_session,
        identity=LibraryIdentity.capture(row),
        staged=staged(tmp_path, {1: ["lid", "lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )

    assert to_absolute_path(first_path).exists()
