"""The new-version API (spec library-file-new-version r3, §1–§2).

``name-check`` asks before the bytes go: a row the actor sees and may change, under the same name in the target
folder, is a "new version?" candidate (Unicode case folding); a stage returns the plate pairing and the part
comparison; the commit writes through the version door with the operator's pairing.
"""

from __future__ import annotations

import hashlib
import io
import uuid
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app.api.routes.library import get_library_files_dir, to_relative_path
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.product import Product
from backend.app.services import library_versions
from backend.app.services.library_identity import LibraryIdentity
from backend.app.services.product_sync import sync_product_for_file
from backend.tests.integration.test_library_version_write import ALL, a_mesh_row, mesh, sliced
from backend.tests.integration.test_media_token import _make_user

pytestmark = pytest.mark.integration


def sliced_bytes(plates: dict[int, list[str]]) -> bytes:
    with io.BytesIO() as buffer:
        from xml.etree.ElementTree import Element, SubElement, tostring

        root = Element("config")
        for index, names in plates.items():
            plate = SubElement(root, "plate")
            SubElement(plate, "metadata", key="index", value=str(index))
            for i, name in enumerate(names, start=1):
                SubElement(plate, "object", identify_id=str(index * 100 + i), name=name, skipped="false")
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("Metadata/slice_info.config", tostring(root, encoding="utf-8"))
            for index in plates:
                zf.writestr(f"Metadata/plate_{index}.gcode", f"; plate {index}\n")
        return buffer.getvalue()


async def a_row(db, name: str, plates: dict[int, list[str]], *, owner: int | None = None) -> LibraryFile:
    from backend.app.api.routes.library import _without_print_name
    from backend.app.services.library_file_preparation import prepare_file

    path = get_library_files_dir() / f"{uuid.uuid4().hex}.3mf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(sliced_bytes(plates))
    row = LibraryFile(
        filename=name,
        file_path=to_relative_path(path),
        file_type="gcode",
        file_size=path.stat().st_size,
        file_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        # What the library's own extractor reads from these bytes, as an upload would have stored it.
        file_metadata=_without_print_name(prepare_file(path, root=path.parent).metadata),
        created_by_id=owner,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@pytest.fixture(autouse=True)
def no_stages_left():
    library_versions.discard_stages()
    yield
    library_versions.discard_stages()


def as_user(jwt: str) -> dict:
    return {"Authorization": f"Bearer {jwt}"}


async def stage(client, row: LibraryFile, plates: dict[int, list[str]], headers=None):
    return await client.post(
        f"/api/v1/library/files/{row.id}/versions/stage",
        files={"file": (row.filename, sliced_bytes(plates), "application/octet-stream")},
        headers=headers or {},
    )


async def commit(client, row: LibraryFile, staged: dict, *, pairs=None, renames=None, headers=None):
    return await client.post(
        f"/api/v1/library/files/{row.id}/versions",
        json={
            "stage_id": staged["stage_id"],
            "identity": staged["identity"],
            "plate_pairs": pairs or {},
            "accepted_renames": renames or [],
        },
        headers=headers or {},
    )


async def test_name_check_finds_case_and_unicode_variants(async_client, db_session):
    lid = await a_row(db_session, "Кришка.gcode.3mf", {1: ["lid"]})
    eclair = await a_row(db_session, "Éclair.gcode.3mf", {1: ["e"]})

    resp = await async_client.post(
        "/api/v1/library/name-check",
        json={"folder_id": None, "names": ["КРИШКА.gcode.3mf", "éclair.gcode.3mf", "other.3mf"]},
    )

    assert resp.status_code == 200, resp.text
    matches = resp.json()["matches"]
    assert [m["id"] for m in matches["КРИШКА.gcode.3mf"]] == [lid.id]
    assert [m["id"] for m in matches["éclair.gcode.3mf"]] == [eclair.id]
    assert matches.get("other.3mf", []) == []
    assert matches["КРИШКА.gcode.3mf"][0]["identity"]


async def test_name_check_hides_rows_actor_cannot_modify(async_client, db_session):
    jwt, uid = await _make_user(
        async_client,
        username="version_own",
        permissions=["library:read_all", "library:update_own", "library:upload"],
    )
    _, other = await _make_user(async_client, username="version_other", permissions=["library:read_own"])
    mine = await a_row(db_session, "mine.3mf", {1: ["a"]}, owner=uid)
    await a_row(db_session, "theirs.3mf", {1: ["b"]}, owner=other)
    await a_row(db_session, "scanned.3mf", {1: ["c"]})

    resp = await async_client.post(
        "/api/v1/library/name-check",
        json={"folder_id": None, "names": ["mine.3mf", "theirs.3mf", "scanned.3mf"]},
        headers=as_user(jwt),
    )

    assert resp.status_code == 200, resp.text
    matches = resp.json()["matches"]
    assert [m["id"] for m in matches["mine.3mf"]] == [mine.id]
    assert matches.get("theirs.3mf", []) == []
    assert matches.get("scanned.3mf", []) == []


async def test_name_check_offers_only_files_that_take_a_version(async_client, db_session):
    # A same-named model file or a file of a read-only share cannot take a version: asking would end in a refusal.
    from backend.app.models.library import LibraryFolder

    model = await a_row(db_session, "box.stl", {1: ["a"]})
    model.file_type = "stl"
    share = LibraryFolder(name="ro", is_external=True, external_path="/nas/ro", external_readonly=True)
    db_session.add(share)
    await db_session.flush()
    locked = await a_row(db_session, "lid.gcode.3mf", {1: ["a"]})
    locked.folder_id, locked.is_external = share.id, True
    await db_session.commit()

    plain = await async_client.post("/api/v1/library/name-check", json={"folder_id": None, "names": ["box.stl"]})
    shared = await async_client.post(
        "/api/v1/library/name-check", json={"folder_id": share.id, "names": ["lid.gcode.3mf"]}
    )

    assert plain.status_code == shared.status_code == 200
    assert plain.json()["matches"].get("box.stl", []) == []
    assert shared.json()["matches"].get("lid.gcode.3mf", []) == []


async def test_stage_returns_pairing_and_part_diff(async_client, db_session):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid", "lid", "lid", "lid"]})

    resp = await stage(async_client, row, {1: ["lid_v2", "lid_v2", "lid_v2", "lid_v2"]})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["same_bytes"] is False
    assert body["duplicate_of"] is None
    [plate] = body["plates"]
    assert (plate["old"], plate["new"], plate["kind"]) == (0, 0, "paired")
    kinds = {part["key"]: part["kind"] for part in plate["parts"]}
    assert kinds == {"lid": "vanished", "lid_v2": "added"}
    assert [(r["old_key"], r["new_key"], r["count"]) for r in body["renames"]] == [("lid", "lid_v2", 4)]


async def test_stage_of_the_same_bytes_says_so(async_client, db_session):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    resp = await async_client.post(
        f"/api/v1/library/files/{row.id}/versions/stage",
        files={"file": (row.filename, sliced_bytes({1: ["lid"]}), "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["same_bytes"] is True


async def test_commit_writes_version_with_the_operators_pairs(async_client, db_session):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid", "lid"], 2: ["knob"]})
    staged = (await stage(async_client, row, {1: ["lid", "lid", "lid"], 2: ["lid", "lid", "lid"], 3: ["knob"]})).json()
    ambiguous = next(p for p in staged["plates"] if p["kind"] == "ambiguous")
    assert (ambiguous["old"], sorted(ambiguous["candidates"])) == (1, [1, 2])

    resp = await commit(async_client, row, staged, pairs={"1": 2})

    assert resp.status_code == 200, resp.text
    previous = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    assert previous.plate_pairs == {"1": 2, "2": 3}
    assert previous.origin == "upload"


async def test_commit_with_stale_identity_is_409_source_changed(async_client, db_session):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    staged = (await stage(async_client, row, {1: ["lid", "lid"]})).json()
    row.file_hash = "f" * 64
    await db_session.commit()

    resp = await commit(async_client, row, staged)

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["error"] == "source_changed"


async def test_commit_with_expired_stage_is_409_version_stage_expired(async_client, db_session, monkeypatch):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    staged = (await stage(async_client, row, {1: ["lid", "lid"]})).json()
    monkeypatch.setattr(library_versions, "STAGE_TTL_SECONDS", -1)

    resp = await commit(async_client, row, staged)

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["error"] == "version_stage_expired"


async def test_a_failed_write_drops_its_stage(async_client, db_session, monkeypatch):
    """A write that failed past the refusals may already have moved the staged file: the stage goes with it, so a
    retry says «stage expired» (upload again), never a 500 on a file that is no longer there."""
    import contextlib

    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    staged = (await stage(async_client, row, {1: ["lid", "lid"]})).json()

    async def broken(*_args, **_kwargs):
        raise RuntimeError("disk went away")

    monkeypatch.setattr(library_versions, "write_version", broken)
    with contextlib.suppress(RuntimeError):
        await commit(async_client, row, staged)

    assert staged["stage_id"] not in library_versions._stages


async def test_stage_belongs_to_its_actor(async_client, db_session):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    staged = (await stage(async_client, row, {1: ["lid", "lid"]})).json()
    jwt, _ = await _make_user(
        async_client,
        username="version_stranger",
        permissions=["library:read_all", "library:update_all", "library:upload"],
    )

    resp = await commit(async_client, row, staged, headers=as_user(jwt))

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["error"] == "version_stage_expired"


async def test_revert_stages_previous_bytes(async_client, db_session, tmp_path):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    first_hash = row.file_hash
    new = sliced(tmp_path / "staging" / "v2.3mf", {1: ["lid", "lid"]})
    await library_versions.write_version(
        db_session, identity=LibraryIdentity.capture(row), staged=new, access=ALL, actor=None, origin="upload"
    )
    second_hash = (await db_session.get(LibraryFile, row.id, populate_existing=True)).file_hash

    version = (await async_client.get(f"/api/v1/library/files/{row.id}/version")).json()
    assert version["previous"]["file_hash"] == first_hash
    assert version["previous"]["has_bytes"] is True

    staged = await async_client.post(f"/api/v1/library/files/{row.id}/versions/stage-previous")
    assert staged.status_code == 200, staged.text
    resp = await commit(async_client, row, staged.json())

    assert resp.status_code == 200, resp.text
    fresh = await db_session.get(LibraryFile, row.id, populate_existing=True)
    assert fresh.file_hash == first_hash
    previous = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))
    assert (previous.file_hash, previous.origin) == (second_hash, "revert")


async def test_revert_without_bytes_is_409(async_client, db_session):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    db_session.add(
        LibraryFileVersion(library_file_id=row.id, file_hash="a" * 64, file_size=1, origin="scan", relative_path=None)
    )
    await db_session.commit()

    resp = await async_client.post(f"/api/v1/library/files/{row.id}/versions/stage-previous")

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["error"] == "version_no_previous_bytes"


async def test_rename_without_products_update_is_403(async_client, db_session):
    jwt, uid = await _make_user(
        async_client,
        username="version_no_products",
        permissions=["library:read_all", "library:update_all", "library:upload"],
    )
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid", "lid"]}, owner=uid)
    product = Product(name="Box")
    db_session.add(product)
    await db_session.flush()
    await sync_product_for_file(db_session, library_file_id=row.id, product_ids=[product.id])
    await db_session.commit()
    staged = (await stage(async_client, row, {1: ["lid_v2", "lid_v2"]}, headers=as_user(jwt))).json()

    resp = await commit(async_client, row, staged, renames=[["lid", "lid_v2"]], headers=as_user(jwt))

    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["error"] == "version_rename_forbidden"


async def test_restore_discards_stages(async_client, db_session):
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    staged = (await stage(async_client, row, {1: ["lid", "lid"]})).json()
    files = [Path(s.path) for s in library_versions._stages.values()]
    assert files and all(path.exists() for path in files)

    assert library_versions.discard_stages() == 1

    assert not any(path.exists() for path in files)
    resp = await commit(async_client, row, staged)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["error"] == "version_stage_expired"


def test_the_restore_route_discards_stages():
    import inspect

    from backend.app.api.routes import settings as settings_routes

    source = inspect.getsource(settings_routes)
    assert "library_versions.discard_stages()" in source


async def test_a_file_tells_when_its_current_version_arrived(async_client, db_session):
    """The row keeps its creation date; ``version_at`` is when the current bytes came — what a card shows."""
    row = await a_row(db_session, "box.gcode.3mf", {1: ["lid"]})
    other = await a_row(db_session, "knob.gcode.3mf", {1: ["knob"]})
    staged = (await stage(async_client, row, {1: ["lid", "lid"]})).json()
    assert (await commit(async_client, row, staged)).status_code == 200
    previous = await db_session.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == row.id))

    one = (await async_client.get(f"/api/v1/library/files/{row.id}")).json()
    listed = {f["id"]: f for f in (await async_client.get("/api/v1/library/files")).json()}

    assert one["version_at"] is not None
    assert one["version_at"].startswith(previous.created_at.isoformat()[:19])
    assert listed[row.id]["version_at"] == one["version_at"]
    assert listed[other.id]["version_at"] is None


# --- a file that came from PrintArmy (spec drukarmy-progress, §6) ------------------------------------


async def of_drukarmy(db, row: LibraryFile) -> None:
    """Somebody's PrintArmy file lies in this row."""
    from datetime import datetime

    from backend.app.models.drukarmy import DrukArmyFileCopy, DrukArmyProduct, DrukArmyProductFile
    from backend.app.models.user import User

    product = DrukArmyProduct(code="W1")
    db.add(product)
    await db.flush()
    file = DrukArmyProductFile(
        da_product_id=product.id, da_created_at=datetime(2026, 5, 1), da_name="a", library_name="a", printable=True
    )
    db.add(file)
    await db.flush()
    owner = await db.scalar(select(User.id).order_by(User.id))
    db.add(DrukArmyFileCopy(file_id=file.id, user_id=owner, library_file_id=row.id, state="ready"))
    await db.commit()


async def test_drukarmys_mesh_takes_a_version_and_its_previous_one_back(async_client, db_session):
    row = await a_mesh_row(db_session, mesh("one"))
    await a_mesh_row(db_session, mesh("one"))  # a colleague's file holds the same bytes
    await of_drukarmy(db_session, row)
    assert (await async_client.get(f"/api/v1/library/files/{row.id}")).json()["drukarmy"] is True
    first = row.file_hash

    staged = await async_client.post(
        f"/api/v1/library/files/{row.id}/versions/stage", files={"file": ("case.stl", mesh("two"), "model/stl")}
    )
    assert staged.status_code == 200, staged.text
    resp = await commit(async_client, row, staged.json())
    assert resp.status_code == 200, resp.text
    back = await async_client.post(f"/api/v1/library/files/{row.id}/versions/stage-previous")
    assert back.status_code == 200 and back.json()["duplicate_of"] is None, back.text
    resp = await commit(async_client, row, back.json())
    assert resp.status_code == 200 and resp.json()["file_hash"] == first, resp.text


async def test_any_other_mesh_is_refused_as_before(async_client, db_session):
    row = await a_mesh_row(db_session, mesh("one"))
    assert (await async_client.get(f"/api/v1/library/files/{row.id}")).json()["drukarmy"] is False
    staged = await async_client.post(
        f"/api/v1/library/files/{row.id}/versions/stage", files={"file": ("case.stl", mesh("two"), "model/stl")}
    )
    assert staged.status_code == 409
    assert staged.json()["detail"]["error"] == "version_not_printable"
