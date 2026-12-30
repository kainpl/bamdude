"""What main takes from the packing child's directory: nothing the child says is trusted (the child parses
untrusted meshes, so its result file and its outputs are treated as hostile)."""

import hashlib
import json
import re
from pathlib import Path

import pytest
from platenest import Zone

from backend.app.schemas.assembly import AssemblyLayout, AssemblyPrinter
from backend.app.services.assembly import job
from backend.app.services.assembly.job import Plan, Row, Source, _counts, _read_member, _stage, _take_packed
from backend.app.services.library_identity import LibraryIdentity

REF = {"source": "local", "id": "1"}
TARGET = AssemblyPrinter(printer_preset=REF, process_preset=REF, filament_preset=REF)


def _plan(split=False, sources=()) -> Plan:
    return Plan(
        mode="new",
        name="jar",
        parts=({"name": "a.stl", "quantity": 1, "fill": False, "orientation": "as_is"},) * 2,
        sources=tuple(sources),
        printers=(TARGET,),
        layout=AssemblyLayout(split_plates=split),
        folder_id=None,
        authority=None,
        owner_id=None,
        cloud_user_id=None,
    )


def _row() -> Row:
    return Row(key="p0", request=TARGET, label="X1")


@pytest.fixture
def root(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    for name in ("p0.3mf", "p0_1.3mf", "p0_2.3mf", "p0_plate_1.png", "p1.3mf"):
        (out / name).write_bytes(b"PK" + name.encode())
    (tmp_path / "secret.3mf").write_bytes(b"secret")
    return tmp_path


def _packed(files, **extra) -> dict:
    return {"status": "ok", "files": files, "plates": [], **extra}


def test_a_good_row_names_its_files_without_reading_them(root):
    row = _row()
    taken = _take_packed(_plan(), row, _packed([{"member": "out/p0.3mf", "plate": None}]), root, [0])
    assert taken == [("out/p0.3mf", None)] and row.status == "ok"
    split = _take_packed(
        _plan(split=True),
        _row(),
        _packed([{"member": "out/p0_1.3mf", "plate": 0}, {"member": "out/p0_2.3mf", "plate": 1}]),
        root,
        [0],
    )
    assert split == [("out/p0_1.3mf", 0), ("out/p0_2.3mf", 1)]


@pytest.mark.parametrize(
    "files",
    [
        [],
        "out/p0.3mf",
        [{"member": "out/p0.3mf", "plate": None}] * 2,  # the same file twice
        [{"member": "out/p0.3mf", "plate": None}, {"member": "out/p0_1.3mf", "plate": None}],  # two for one file
        [{"member": "out/p1.3mf", "plate": None}],  # another row's file
        [{"member": "secret.3mf", "plate": None}],
        [{"member": "out/../secret.3mf", "plate": None}],
        [{"member": "out/p0_9.3mf", "plate": None}],  # not there
        [{"member": "out/p0.3mf", "plate": -1}],
        [{"member": "out/p0.3mf", "plate": "0"}],
        [{"member": 7, "plate": None}],
        ["out/p0.3mf"],
    ],
)
def test_anything_else_fails_the_row_and_takes_nothing(root, files):
    row = _row()
    assert _take_packed(_plan(), row, _packed(files), root, [0]) == []
    assert (row.status, row.reason) == ("failed", "bad_result")


def test_a_split_row_cannot_name_more_files_than_plates_exist(root, monkeypatch):
    monkeypatch.setattr(job, "MAX_ROW_FILES", 1)
    row = _row()
    files = [{"member": "out/p0_1.3mf", "plate": 0}, {"member": "out/p0_2.3mf", "plate": 1}]
    assert _take_packed(_plan(split=True), row, _packed(files), root, [0]) == []
    assert row.reason == "bad_result"


@pytest.mark.parametrize("packed", [None, [], {"status": "published"}, {"status": "failed", "reason": "../x"}])
def test_a_result_of_another_shape_is_a_bad_result(root, packed):
    row = _row()
    assert _take_packed(_plan(), row, packed, root, [0]) == []
    assert row.status == "failed" and row.reason == "bad_result"


def test_a_failed_row_keeps_only_closed_words_and_our_own_part_names(root):
    row = _row()
    packed = {
        "status": "failed",
        "reason": "part_rejected",
        "parts": [
            {"index": 1, "name": "C:/secret/path.stl", "reason": "too_large"},
            {"index": 9, "name": "x", "reason": "too_large"},
            {"index": 0, "name": "x", "reason": "a sentence with a path"},
            "nonsense",
        ],
    }
    assert _take_packed(_plan(), row, packed, root, [0]) == []
    assert row.reason == "part_rejected"
    assert row.parts == [
        {"index": 1, "name": "a.stl", "reason": "too_large"},
        {"index": 0, "name": "a.stl", "reason": ""},
    ]


@pytest.mark.parametrize("reason", ["too_many_plates", "too_many_files"])
def test_too_many_plates_come_with_their_number_and_the_limit(root, reason):
    row = _row()
    limit = {"too_many_plates": 36, "too_many_files": job.MAX_ROW_FILES}[reason]
    assert _take_packed(_plan(), row, {"status": "failed", "reason": reason, "plate_count": 700}, root, [0]) == []
    assert (row.status, row.reason) == ("failed", reason)
    assert row.reason_args == {"plates": 700, "limit": limit}


@pytest.mark.parametrize("plates", [None, "700", True, -1, 36, 2.5])
def test_a_number_of_plates_that_is_none_is_a_bad_result(root, plates):
    row = _row()
    packed = {"status": "failed", "reason": "too_many_plates", "plate_count": plates}
    assert _take_packed(_plan(), row, packed, root, [0]) == []
    assert (row.reason, row.reason_args) == ("bad_result", {})


def test_the_child_is_told_the_blocked_corners_besides_the_area(tmp_path):
    corner = ((0.0, 0.0), (18.0, 0.0), (18.0, 28.0), (0.0, 28.0))
    row = _row()
    row.zone, row.corners, row.bed_size = Zone(256, 256), (corner,), (256, 256)
    _stage(tmp_path, _plan(), [row])
    zone = json.loads((tmp_path / "job.json").read_text(encoding="utf-8"))["printers"][0]["zone"]
    assert zone["corners"] == [[list(point) for point in corner]] and zone["excluded"] == []


def test_counts_survive_keys_that_only_look_like_numbers():
    assert _counts({"0": 2, "1": 3, "\u00b2": 4, "7": 1, "x": 1, "1 ": 1, "-1": 1}, 2) == {"0": 2, "1": 3}
    assert _counts({"0": True, "1": 0}, 2) == {}
    assert _counts(["0"], 2) == {}


def test_a_member_is_read_only_under_its_cap_and_inside_the_directory(root):
    pattern = re.compile(r"out/p0(_\d+)?\.3mf")
    assert _read_member(root, "out/p0.3mf", pattern, 100) == b"PKp0.3mf"
    assert _read_member(root, "out/p0.3mf", pattern, 3) is None
    assert _read_member(root, "out/../secret.3mf", pattern, 100) is None
    assert _read_member(root, "out/p0_5.3mf", pattern, 100) is None
    assert _read_member(root, None, pattern, 100) is None


def _source(tmp_path: Path, data: bytes, claimed: bytes | None = None) -> Source:
    path = tmp_path / "model.stl"
    path.write_bytes(data)
    digest = hashlib.sha256(claimed if claimed is not None else data).hexdigest()
    return Source(LibraryIdentity(1, "model.stl", digest, None), path, "stl", "model.stl")


def test_staging_refuses_bytes_that_are_not_the_ones_the_caller_chose(tmp_path):
    root = tmp_path / "stage"
    with pytest.raises(job.SourceChanged):
        _stage(root, _plan(sources=[_source(tmp_path, b"new bytes", claimed=b"old bytes")]), [])


def test_staging_copies_a_source_whose_hash_matches_or_is_unknown(tmp_path):
    _stage(tmp_path / "a", _plan(sources=[_source(tmp_path, b"bytes")]), [])
    assert (tmp_path / "a" / "src" / "0.stl").read_bytes() == b"bytes"
    unknown = Source(LibraryIdentity(1, "model.stl", None, None), tmp_path / "model.stl", "stl", "model.stl")
    _stage(tmp_path / "b", _plan(sources=[unknown]), [])
    assert (tmp_path / "b" / "src" / "0.stl").is_file()


def test_staging_refuses_a_source_larger_than_the_request_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "MAX_SOURCE_BYTES", 4)
    with pytest.raises(ValueError):
        _stage(tmp_path / "a", _plan(sources=[_source(tmp_path, b"too many bytes")]), [])


def test_a_step_source_is_staged_for_the_converter_and_named_as_the_mesh_it_will_leave(tmp_path):
    """Part order is source order whatever the type: the packer reads part 1 from the converter's output."""
    import json

    mesh = _source(tmp_path, b"mesh")
    drawing = tmp_path / "drawing.stp"
    drawing.write_bytes(b"ISO-10303-21;")
    step = Source(
        LibraryIdentity(2, "drawing.stp", hashlib.sha256(b"ISO-10303-21;").hexdigest(), None),
        drawing,
        "stp",
        "drawing.stp",
    )
    root = tmp_path / "stage"
    _stage(root, _plan(sources=[mesh, step, mesh]), [])
    assert (root / "step" / "1" / "input.step").read_bytes() == b"ISO-10303-21;"
    assert sorted(path.name for path in (root / "src").iterdir()) == ["0.stl", "2.stl"]
    assert json.loads((root / "job.json").read_text())["sources"] == [
        {"member": "src/0.stl", "format": "stl"},
        {"member": "step/1/mesh.stl", "format": "stl"},
        {"member": "src/2.stl", "format": "stl"},
    ]


def test_a_changed_step_source_is_caught_like_any_other(tmp_path):
    drawing = tmp_path / "drawing.step"
    drawing.write_bytes(b"new")
    step = Source(
        LibraryIdentity(2, "drawing.step", hashlib.sha256(b"old").hexdigest(), None), drawing, "step", "drawing.step"
    )
    with pytest.raises(job.SourceChanged):
        _stage(tmp_path / "stage", _plan(sources=[step]), [])


@pytest.mark.asyncio
async def test_the_delete_right_is_read_again_before_the_previous_files_go(monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from backend.app.core.permissions import Permission
    from backend.app.services import domain_authority

    holds: set = set()

    async def fresh(db, authority, *, permissions=(), printer_id=None, proof=None):
        if not set(permissions) <= holds:
            raise HTTPException(403, "no")
        return SimpleNamespace(user=SimpleNamespace(id=7))

    monkeypatch.setattr(domain_authority, "fresh", fresh)
    assert await job._delete_rights(None, object(), None) == (False, None)
    holds.add(Permission.LIBRARY_DELETE_OWN.value)
    assert await job._delete_rights(None, object(), None) == (False, 7)
    holds.add(Permission.LIBRARY_DELETE_ALL.value)
    assert await job._delete_rights(None, object(), None) == (True, 7)
    assert job._may_delete(SimpleNamespace(created_by_id=3), (True, 7))
    assert job._may_delete(SimpleNamespace(created_by_id=7), (False, 7))
    assert not job._may_delete(SimpleNamespace(created_by_id=3), (False, 7))
    assert not job._may_delete(SimpleNamespace(created_by_id=None), (False, None))


@pytest.mark.asyncio
async def test_two_assemblies_never_choose_a_free_name_at_the_same_moment(tmp_path, monkeypatch):
    """The name is chosen and the row written under one lock: two jobs saving "jar.3mf" get two names."""
    from fastapi import HTTPException

    from backend.app.api.routes import library

    held = []

    async def save(db, **kwargs):
        held.append(job._PUBLISH_LOCK.locked())
        raise HTTPException(403, "stop here")

    monkeypatch.setattr(library, "save_3mf_bytes_to_library", save)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "p0.3mf").write_bytes(b"PK")
    row = Row(key="p0", request=TARGET, label="X")
    await job._publish(_plan(), row, [("out/p0.3mf", None)], tmp_path, [])
    assert held == [True] and not job._PUBLISH_LOCK.locked() and row.status == "failed"


def _two_plates(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "p0_1.3mf").write_bytes(b"PK1")
    (tmp_path / "out" / "p0_2.3mf").write_bytes(b"PK2")
    return [("out/p0_1.3mf", 1), ("out/p0_2.3mf", 2)]


def _saving(outcome, monkeypatch):
    """The first plate saves with ``outcome``; the second fails as the disk or the database would."""
    from datetime import datetime
    from types import SimpleNamespace

    from backend.app.api.routes import library

    first = SimpleNamespace(
        id=7, filename="jar_1.3mf", file_path="/library/jar_1.3mf", file_hash="a" * 64, created_at=datetime(2026, 1, 1)
    )
    calls = []

    async def save(db, **kwargs):
        calls.append(kwargs["filename"])
        if len(calls) == 1:
            return SimpleNamespace(file=first, outcome=outcome, fallback_reason=None)
        raise RuntimeError("the second plate could not be saved")

    monkeypatch.setattr(library, "save_3mf_bytes_to_library", save)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "taken_back"), [("created", {7}), ("deduped", set()), ("restored", set())])
async def test_a_failed_plate_takes_back_only_a_file_this_assembly_created(tmp_path, monkeypatch, outcome, taken_back):
    """The output is deterministic, so a repeated assembly's first plate can come back as a library file that
    already existed or was in the trash. A later plate failing takes back the earlier plates — never a file the
    library had before this assembly (withdrawal hard-deletes)."""
    _saving(outcome, monkeypatch)
    seen = []

    async def withdraw(row):
        seen.append(set(row.cleanup_proofs))

    monkeypatch.setattr(job, "_withdraw", withdraw)
    row = Row(key="p0", request=TARGET, label="X1")
    await job._publish(_plan(split=True), row, _two_plates(tmp_path), tmp_path, [])
    assert seen == [taken_back]
    assert [entry["library_file_id"] for entry in row.files] == [7]
    assert (row.status, row.reason) == ("partial", "publish_failed")


@pytest.mark.asyncio
async def test_the_withdrawal_never_opens_a_plate_without_a_proof(monkeypatch):
    """Through the real withdrawal: a listed plate with no proof (a reused file) is never opened for deletion —
    it stays on the row, and the row is not turned into ``failed``."""
    from backend.app.core import database

    def no_session():
        raise AssertionError("a plate without a proof must not reach the deletion path")

    monkeypatch.setattr(database, "async_session", no_session)
    row = Row(key="p0", request=TARGET, label="X1")
    row.files.append({"library_file_id": 7, "filename": "jar_1.3mf"})
    row.status = "partial"
    await job._withdraw(row)
    assert [entry["library_file_id"] for entry in row.files] == [7]
    assert row.status == "partial"
