"""One door writes a new version of a library file (spec library-file-new-version r3, §1).

The row stays the row — id, folder, name, owner — and its bytes change; the previous bytes become the previous
version. A share file is replaced in place without a moment where its path holds nothing.
"""

from __future__ import annotations

import hashlib
import os
import uuid
import zipfile
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring

import pytest
from sqlalchemy import select

from backend.app.api.routes.library import get_library_files_dir, to_absolute_path, to_relative_path
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.services import library_scan, library_versions
from backend.app.services.library_identity import LibraryIdentity
from backend.app.services.library_ingest import LibraryReadAccess
from backend.app.services.library_versions import VersionRefused, write_version

pytestmark = pytest.mark.integration

ALL = LibraryReadAccess(scope="all")


def sliced(path: Path, plates: dict[int, list[str]]) -> Path:
    """A sliced 3MF the library extractor reads plates and object names from."""
    root = Element("config")
    for index, names in plates.items():
        plate = SubElement(root, "plate")
        SubElement(plate, "metadata", key="index", value=str(index))
        SubElement(plate, "metadata", key="prediction", value="600")
        for i, name in enumerate(names, start=1):
            SubElement(plate, "object", identify_id=str(index * 100 + i), name=name, skipped="false")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Metadata/slice_info.config", tostring(root, encoding="utf-8"))
        for index in plates:
            zf.writestr(f"Metadata/plate_{index}.gcode", f"; plate {index}\n")
    return path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def a_managed_row(db, plates: dict[int, list[str]], *, owner_id: int | None = None) -> LibraryFile:
    path = sliced(get_library_files_dir() / f"{uuid.uuid4().hex}.3mf", plates)
    row = LibraryFile(
        filename="box.gcode.3mf",
        file_path=to_relative_path(path),
        file_type="gcode",
        file_size=path.stat().st_size,
        file_hash=digest(path),
        file_metadata={"plates": [{"index": i, "printable_objects": {}} for i in plates]},
        created_by_id=owner_id,
    )
    db.add(row)
    await db.commit()
    return row


async def a_share_row(db, tmp_path: Path, plates: dict[int, list[str]], *, readonly: bool = False):
    share = tmp_path / "share"
    path = sliced(share / "box.gcode.3mf", plates)
    folder = LibraryFolder(name="share", is_external=True, external_path=str(share), external_readonly=readonly)
    db.add(folder)
    await db.flush()
    row = LibraryFile(
        folder_id=folder.id,
        is_external=True,
        filename="box.gcode.3mf",
        file_path=str(path),
        file_type="gcode",
        file_size=path.stat().st_size,
        file_hash=digest(path),
        file_metadata={"plates": [{"index": i, "printable_objects": {}} for i in plates]},
    )
    db.add(row)
    await db.commit()
    return row, path


def staged(tmp_path: Path, plates: dict[int, list[str]]) -> Path:
    return sliced(tmp_path / "staging" / f"{uuid.uuid4().hex}.3mf", plates)


async def test_managed_version_keeps_row_id_name_folder_owner(db_session, tmp_path):
    row = await a_managed_row(db_session, {1: ["lid", "lid"]})
    old_path, old_hash = row.file_path, row.file_hash
    new = staged(tmp_path, {1: ["lid", "lid", "lid"]})
    new_hash = digest(new)
    new_bytes = new.read_bytes()

    outcome = await write_version(
        db_session, identity=LibraryIdentity.capture(row), staged=new, access=ALL, actor=None, origin="upload"
    )

    assert outcome.kind == "written"
    fresh = await db_session.get(LibraryFile, row.id, populate_existing=True)
    assert (fresh.id, fresh.filename, fresh.folder_id, fresh.created_by_id) == (row.id, "box.gcode.3mf", None, None)
    assert fresh.file_hash == new_hash
    assert fresh.file_path != old_path
    assert to_absolute_path(fresh.file_path).read_bytes() == new_bytes
    previous = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    assert previous.file_hash == old_hash
    assert previous.relative_path == old_path
    assert to_absolute_path(previous.relative_path).exists()
    assert previous.origin == "upload"
    names = [o for p in fresh.file_metadata["plates"] for o in p.get("printable_objects", {}).values()]
    assert names == ["lid", "lid", "lid"]


async def test_a_written_version_tells_open_pages(db_session, tmp_path, monkeypatch):
    from backend.app.core.websocket import ws_manager

    told: list[int] = []

    async def record(file_id: int):
        told.append(file_id)

    monkeypatch.setattr(ws_manager, "send_library_file_details_changed", record)
    row = await a_managed_row(db_session, {1: ["lid"]})

    await write_version(
        db_session,
        identity=LibraryIdentity.capture(row),
        staged=staged(tmp_path, {1: ["lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )

    assert told == [row.id]


async def test_second_version_supersedes_the_kept_one(db_session, tmp_path):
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
    fresh = await db_session.get(LibraryFile, row.id, populate_existing=True)
    second_path = fresh.file_path

    await write_version(
        db_session,
        identity=LibraryIdentity.capture(fresh),
        staged=staged(tmp_path, {1: ["lid", "lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )

    versions = (await db_session.execute(select(LibraryFileVersion))).scalars().all()
    assert [v.relative_path for v in versions] == [second_path]
    assert not to_absolute_path(first_path).exists()
    assert to_absolute_path(second_path).exists()


async def test_same_bytes_is_a_noop(db_session, tmp_path):
    row = await a_managed_row(db_session, {1: ["lid"]})
    copy = tmp_path / "staging" / "same.3mf"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(to_absolute_path(row.file_path).read_bytes())

    outcome = await write_version(
        db_session, identity=LibraryIdentity.capture(row), staged=copy, access=ALL, actor=None, origin="upload"
    )

    assert outcome.kind == "same_bytes"
    assert await db_session.scalar(select(LibraryFileVersion)) is None


async def test_duplicate_of_other_visible_row_is_refused_with_its_id(db_session, tmp_path):
    row = await a_managed_row(db_session, {1: ["lid"]})
    other = await a_managed_row(db_session, {1: ["knob"]})
    copy = tmp_path / "staging" / "dup.3mf"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(to_absolute_path(other.file_path).read_bytes())

    with pytest.raises(VersionRefused) as refused:
        await write_version(
            db_session, identity=LibraryIdentity.capture(row), staged=copy, access=ALL, actor=None, origin="upload"
        )

    assert refused.value.code == "version_duplicate_of"
    assert refused.value.duplicate_of == other.id


async def test_changed_row_refuses_source_changed(db_session, tmp_path):
    row = await a_managed_row(db_session, {1: ["lid"]})
    identity = LibraryIdentity.capture(row)
    row.file_hash = "f" * 64
    await db_session.commit()

    with pytest.raises(VersionRefused) as refused:
        await write_version(
            db_session,
            identity=identity,
            staged=staged(tmp_path, {1: ["lid", "lid"]}),
            access=ALL,
            actor=None,
            origin="upload",
        )
    assert refused.value.code == "source_changed"


async def test_share_version_replaces_in_place_and_keeps_copy(db_session, tmp_path):
    row, path = await a_share_row(db_session, tmp_path, {1: ["lid"]})
    old_bytes = path.read_bytes()
    new = staged(tmp_path, {1: ["lid", "lid"]})
    new_bytes = new.read_bytes()

    await write_version(
        db_session, identity=LibraryIdentity.capture(row), staged=new, access=ALL, actor=None, origin="upload"
    )

    assert path.read_bytes() == new_bytes
    assert [p.name for p in path.parent.iterdir()] == ["box.gcode.3mf"]
    fresh = await db_session.get(LibraryFile, row.id, populate_existing=True)
    assert fresh.file_path == str(path)
    assert fresh.file_hash == hashlib.sha256(new_bytes).hexdigest()
    assert fresh.file_size == len(new_bytes)
    assert fresh.fs_modified_at is not None
    previous = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    assert to_absolute_path(previous.relative_path).read_bytes() == old_bytes


async def test_a_share_file_changed_since_the_scan_asks_for_a_scan(db_session, tmp_path):
    """The share's bytes no longer match what the library last read: a retry cannot help until a scan reads them,
    so the refusal says to scan, not to retry."""
    row, path = await a_share_row(db_session, tmp_path, {1: ["lid"]})
    sliced(path, {1: ["lid", "knob"]})  # rewritten outside BamDude, not scanned yet

    with pytest.raises(VersionRefused) as refused:
        await write_version(
            db_session,
            identity=LibraryIdentity.capture(row),
            staged=staged(tmp_path, {1: ["lid", "lid"]}),
            access=ALL,
            actor=None,
            origin="upload",
        )

    assert refused.value.code == "share_changed_unscanned"


async def test_share_replace_failure_leaves_old_file(db_session, tmp_path, monkeypatch):
    row, path = await a_share_row(db_session, tmp_path, {1: ["lid"]})
    row_id = row.id
    old_bytes = path.read_bytes()

    def refuse(src, dst):
        raise PermissionError("the file is open elsewhere")

    monkeypatch.setattr(library_versions, "_replace", refuse)

    with pytest.raises(OSError):
        await write_version(
            db_session,
            identity=LibraryIdentity.capture(row),
            staged=staged(tmp_path, {1: ["lid", "lid"]}),
            access=ALL,
            actor=None,
            origin="upload",
        )

    assert path.read_bytes() == old_bytes
    assert [p.name for p in path.parent.iterdir()] == ["box.gcode.3mf"]
    fresh = await db_session.get(LibraryFile, row_id, populate_existing=True)
    assert fresh.file_hash == hashlib.sha256(old_bytes).hexdigest()
    assert await db_session.scalar(select(LibraryFileVersion)) is None
    versions_dir = library_versions.versions_dir()
    assert not any(versions_dir.rglob("*")) if versions_dir.exists() else True


async def test_scan_ignores_version_temp_name(tmp_path):
    temp = sliced(tmp_path / f"{library_versions.VERSION_TEMP_PREFIX}abc.3mf", {1: ["lid"]})
    stat = temp.stat()
    prepared = await library_scan.prepare_via_service(
        str(tmp_path), temp.name, tmp_path, None, "", stat.st_size, stat.st_mtime_ns
    )
    assert prepared is None


async def test_scan_waits_for_share_write_guard(tmp_path):
    path = tmp_path / "box.gcode.3mf"
    assert not library_versions.share_write_in_progress(str(path))
    async with library_versions.share_write_guard(path):
        assert library_versions.share_write_in_progress(str(path))
        assert library_versions.share_write_in_progress(os.path.normcase(str(path)))
    assert not library_versions.share_write_in_progress(str(path))


async def test_nested_share_write_guards_hold_until_the_last_ends(tmp_path):
    path = tmp_path / "box.gcode.3mf"
    async with library_versions.share_write_guard(path):
        async with library_versions.share_write_guard(path):
            pass
        assert library_versions.share_write_in_progress(str(path))
    assert not library_versions.share_write_in_progress(str(path))


async def test_operator_swap_declaration_not_carried(db_session, tmp_path):
    from backend.app.services import swap_compatibility

    row = await a_managed_row(db_session, {1: ["lid"]})
    swap_compatibility.declare_ingest(row, True, origin="classifier")
    await db_session.commit()

    await write_version(
        db_session,
        identity=LibraryIdentity.capture(row),
        staged=staged(tmp_path, {1: ["lid", "lid"]}),
        access=ALL,
        actor=None,
        origin="upload",
    )

    fresh = await db_session.get(LibraryFile, row.id, populate_existing=True)
    assert fresh.swap_compatible is False


async def test_readonly_share_refused(db_session, tmp_path):
    row, _path = await a_share_row(db_session, tmp_path, {1: ["lid"]}, readonly=True)
    with pytest.raises(VersionRefused) as refused:
        await write_version(
            db_session,
            identity=LibraryIdentity.capture(row),
            staged=staged(tmp_path, {1: ["lid", "lid"]}),
            access=ALL,
            actor=None,
            origin="upload",
        )
    assert refused.value.code == "version_folder_readonly"


async def test_an_uncertain_commit_keeps_the_bytes_the_row_may_name(db_session, tmp_path, monkeypatch):
    # The commit landed, but its answer was lost (a dropped PostgreSQL connection): the row names the new bytes, so
    # the door must not remove them — an orphan file costs disk, a removed one costs the file.
    row = await a_managed_row(db_session, {1: ["lid"]})
    row_id, old_hash = row.id, row.file_hash
    real_commit = type(db_session).commit
    lost = []

    async def landed_then_lost(self):
        await real_commit(self)
        if not lost:
            stored = await self.scalar(select(LibraryFile.file_hash).where(LibraryFile.id == row_id))
            if stored != old_hash:
                lost.append(stored)
                raise ConnectionError("connection lost after COMMIT")

    monkeypatch.setattr(type(db_session), "commit", landed_then_lost)
    with pytest.raises(ConnectionError):
        await write_version(
            db_session,
            identity=LibraryIdentity.capture(row),
            staged=staged(tmp_path, {1: ["lid", "lid"]}),
            access=ALL,
            actor=None,
            origin="upload",
        )
    monkeypatch.setattr(type(db_session), "commit", real_commit)

    assert lost  # the version's own commit was the one that lost its answer
    fresh = await db_session.get(LibraryFile, row_id, populate_existing=True)
    assert to_absolute_path(fresh.file_path).is_file()
    assert digest(to_absolute_path(fresh.file_path)) == fresh.file_hash


# --- a file that came from PrintArmy (spec drukarmy-progress, §6) ------------------------------------


def mesh(text: str) -> bytes:
    return text.encode()[:80].ljust(80) + b"\0\0\0\0"


async def a_mesh_row(db, content: bytes, *, name: str = "case.stl", folder: LibraryFolder | None = None) -> LibraryFile:
    path = get_library_files_dir() / f"{uuid.uuid4().hex}{Path(name).suffix}"
    if folder is not None:
        path = Path(folder.external_path) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    row = LibraryFile(
        folder_id=folder.id if folder else None,
        is_external=folder is not None,
        filename=name,
        file_path=str(path) if folder else to_relative_path(path),
        file_type=Path(name).suffix.removeprefix("."),
        file_size=len(content),
        file_hash=digest(path),
    )
    db.add(row)
    await db.commit()
    return row


async def renew(db, row: LibraryFile, tmp_path: Path, content: bytes, **how):
    new = tmp_path / "staging" / uuid.uuid4().hex
    new.parent.mkdir(parents=True, exist_ok=True)
    new.write_bytes(content)
    said = {"access": ALL, "actor": None, "origin": "upload", "theirs": True, **how}
    return await write_version(db, identity=LibraryIdentity.capture(row), staged=new, **said)


async def test_a_mesh_from_drukarmy_takes_a_version(db_session, tmp_path):
    row = await a_mesh_row(db_session, mesh("one"))
    old_path, old_hash = row.file_path, row.file_hash
    outcome = await renew(db_session, row, tmp_path, mesh("two"))
    assert (outcome.kind, outcome.file.id, outcome.file.filename) == ("written", row.id, "case.stl")
    assert to_absolute_path(outcome.file.file_path).read_bytes() == mesh("two")
    assert outcome.file.file_path.endswith(".stl")
    assert (outcome.previous.file_hash, outcome.previous.relative_path) == (old_hash, old_path)


@pytest.mark.parametrize("name", ["case.stl", "case.step"])
async def test_any_other_mesh_takes_none(db_session, tmp_path, name):
    row = await a_mesh_row(db_session, mesh("one"), name=name)
    with pytest.raises(VersionRefused) as refused:
        await renew(db_session, row, tmp_path, mesh("two"), theirs=False)
    assert refused.value.code == "version_not_printable"


async def test_the_same_bytes_elsewhere_do_not_stand_in_drukarmys_way(db_session, tmp_path):
    row = await a_mesh_row(db_session, mesh("one"))
    await a_mesh_row(db_session, mesh("one"))
    await a_mesh_row(db_session, mesh("two"))
    assert (await renew(db_session, row, tmp_path, mesh("two"))).kind == "written"
    row = await db_session.get(LibraryFile, row.id, populate_existing=True)
    back = await renew(db_session, row, tmp_path, mesh("one"), origin="revert")
    assert (back.kind, back.previous.origin) == ("written", "revert")


async def test_a_version_has_a_picture_of_its_own(db_session, tmp_path, monkeypatch):
    from backend.app.api.routes import library

    drawn, queued = [], []

    async def draw(_db, source, **_how):
        drawn.append((source.id, source.file_hash))

    monkeypatch.setattr(library, "generate_library_preview", draw)
    monkeypatch.setattr(library, "MIN_USABLE_STL_BYTES", 1)
    monkeypatch.setattr(library, "_queue_step_thumbnail", lambda row, authority: queued.append((row.id, authority)))
    row = await a_mesh_row(db_session, mesh("one"))
    outcome = await renew(db_session, row, tmp_path, mesh("two"))
    assert drawn == [(row.id, outcome.file.file_hash)]
    step = await a_mesh_row(db_session, b"ISO-10303-21; one", name="case.step")
    await renew(db_session, step, tmp_path, b"ISO-10303-21; two", authority="whoever")
    assert queued == [(step.id, "whoever")] and len(drawn) == 1


async def test_a_picture_that_was_not_drawn_leaves_the_version(db_session, tmp_path, monkeypatch):
    from backend.app.api.routes import library

    async def draw(_db, _source, **_how):
        raise RuntimeError("no picture today")

    monkeypatch.setattr(library, "generate_library_preview", draw)
    monkeypatch.setattr(library, "MIN_USABLE_STL_BYTES", 1)
    row = await a_mesh_row(db_session, mesh("one"))
    assert (await renew(db_session, row, tmp_path, mesh("two"))).kind == "written"


async def a_share(db, tmp_path: Path, *, readonly: bool = False) -> LibraryFolder:
    share = tmp_path / "share"
    share.mkdir()
    folder = LibraryFolder(name="share", is_external=True, external_path=str(share), external_readonly=readonly)
    db.add(folder)
    await db.commit()
    return folder


async def test_a_mesh_on_a_share_is_replaced_in_place(db_session, tmp_path):
    row = await a_mesh_row(db_session, mesh("one"), folder=await a_share(db_session, tmp_path))
    outcome = await renew(db_session, row, tmp_path, mesh("two"))
    assert outcome.kind == "written" and outcome.file.file_path == row.file_path
    assert (tmp_path / "share" / "case.stl").read_bytes() == mesh("two")
    assert to_absolute_path(outcome.previous.relative_path).read_bytes() == mesh("one")


async def test_a_read_only_share_already_has_drukarmys_bytes(db_session, tmp_path):
    row = await a_mesh_row(db_session, mesh("one"), folder=await a_share(db_session, tmp_path, readonly=True))
    assert (await renew(db_session, row, tmp_path, mesh("one"))).kind == "same_bytes"
    with pytest.raises(VersionRefused) as refused:
        await renew(db_session, row, tmp_path, mesh("two"))
    assert refused.value.code == "version_folder_readonly"
    assert (tmp_path / "share" / "case.stl").read_bytes() == mesh("one")
