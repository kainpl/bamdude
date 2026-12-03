"""A STEP file's view mesh is valid by ONE reader predicate (spec §5): the state order, the SQL selection that
agrees with it, the bytes check main runs before publishing, and the stored path that never leaves the library's
thumbnails directory."""

from __future__ import annotations

import hashlib
import os
import struct
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.app.services.library_view_mesh import (
    VIEW_MESH_STATES,
    identity_for,
    needs_view_mesh,
    resolve_view_mesh,
    verified_mesh,
    view_mesh_state,
)
from backend.app.services.preview_protocol import CAD_TRIANGLES, STEP_INPUT_BYTES
from backend.app.services.step_thumbnail import VIEW_MESH_RECIPE

HASH = "0123456789abcdef" * 4
OTHER = "fedcba9876543210" * 4


def _row(**changes):
    row = {
        "file_type": "step",
        "file_size": 1000,
        "file_hash": HASH,
        "view_mesh_path": "library/thumbnails/a.stl",
        "view_mesh_identity": identity_for(HASH),
    }
    row.update(changes)
    return SimpleNamespace(**row)


def test_identity_is_the_hash_and_the_recipe():
    assert identity_for(HASH) == f"{HASH}|{VIEW_MESH_RECIPE}"
    assert VIEW_MESH_STATES == ("too_large", "source_unverified", "missing", "stale", "ready")


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({"file_size": STEP_INPUT_BYTES + 1}, "too_large"),  # even with a valid mesh
        ({"file_size": STEP_INPUT_BYTES + 1, "file_hash": None}, "too_large"),
        ({"file_hash": "A" * 64}, "source_unverified"),
        ({"file_hash": None}, "source_unverified"),
        ({"file_hash": HASH + "\n"}, "source_unverified"),
        ({"view_mesh_path": None}, "missing"),
        ({"view_mesh_path": ""}, "missing"),
        ({"view_mesh_identity": f"{HASH}|thumbnail-0"}, "stale"),  # another recipe
        ({"view_mesh_identity": identity_for(OTHER)}, "stale"),  # other bytes
        ({"view_mesh_identity": None}, "stale"),
        ({}, "ready"),
        ({"file_type": "stp"}, "ready"),
        ({"file_size": STEP_INPUT_BYTES}, "ready"),
        ({"file_type": "stl"}, None),
        ({"file_type": "3mf", "view_mesh_path": None}, None),
    ],
)
def test_state_order(changes, state):
    assert view_mesh_state(_row(**changes)) == state


@pytest.mark.asyncio
async def test_needs_view_mesh_selects_what_the_predicate_calls_missing_or_stale(db_session):
    from backend.app.models.library import LibraryFile

    rows = {
        "too_large": _row(file_size=STEP_INPUT_BYTES + 1, view_mesh_path=None),
        "source_unverified": _row(file_hash=None, view_mesh_path=None),
        "missing": _row(view_mesh_path=None, view_mesh_identity=None),
        "stale_recipe": _row(view_mesh_identity=f"{HASH}|thumbnail-0"),
        "stale_null": _row(view_mesh_identity=None),
        "ready": _row(),
    }
    ids = {}
    for name, values in rows.items():
        file = LibraryFile(
            filename=f"{name}.step",
            file_path=f"library/files/{name}.step",
            file_type=values.file_type,
            file_size=values.file_size,
            file_hash=values.file_hash,
            view_mesh_path=values.view_mesh_path,
            view_mesh_identity=values.view_mesh_identity,
        )
        db_session.add(file)
        await db_session.flush()
        ids[file.id] = name
    chosen = (await db_session.execute(select(LibraryFile.id).where(needs_view_mesh()))).scalars().all()
    assert sorted(ids[i] for i in chosen) == ["missing", "stale_null", "stale_recipe"]
    # the selection agrees with the reader for every row it takes
    assert all(view_mesh_state(rows[ids[i]]) in {"missing", "stale"} for i in chosen)


def _stl(triangles: int) -> bytes:
    header = b"BamDude STEP preview".ljust(80, b"\0") + struct.pack("<I", triangles)
    return header + b"".join(struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, i, 0) for i in range(triangles))


def test_verified_mesh(tmp_path):
    data = _stl(12)
    sha = hashlib.sha256(data).hexdigest()
    path = tmp_path / "view_mesh.stl"
    path.write_bytes(data)
    assert verified_mesh(path, 12, sha) is None

    path.write_bytes(data + b"\0" * 50)  # one record more than the header and the claim
    assert verified_mesh(path, 12, sha) == "stl_bytes"
    path.write_bytes(data[:83])
    assert verified_mesh(path, 12, sha) == "stl_bytes"

    counted = data[:80] + struct.pack("<I", 11) + data[84:]
    path.write_bytes(counted)
    assert verified_mesh(path, 12, hashlib.sha256(counted).hexdigest()) == "stl_count"

    path.write_bytes(data)
    assert verified_mesh(path, 12, OTHER) == "stl_sha256"

    assert verified_mesh(path, 0, sha) == "stl_range"
    assert verified_mesh(path, CAD_TRIANGLES + 1, sha) == "stl_range"


def test_verified_mesh_of_a_missing_file_is_named(tmp_path):
    assert verified_mesh(tmp_path / "gone.stl", 12, OTHER) == "stl_bytes"


def test_resolve_view_mesh_stays_in_the_thumbnails_dir(tmp_path):
    from backend.app.api.routes.library import get_library_thumbnails_dir, to_relative_path

    thumbnails = get_library_thumbnails_dir()
    inside = thumbnails / "a.stl"
    inside.write_bytes(_stl(1))
    assert resolve_view_mesh(to_relative_path(inside)) == inside.resolve()

    assert resolve_view_mesh(None) is None
    assert resolve_view_mesh("") is None
    outside = tmp_path / "x.stl"
    outside.write_bytes(_stl(1))
    assert resolve_view_mesh(to_relative_path(thumbnails) + "/../../x.stl") is None
    assert resolve_view_mesh(str(outside)) is None  # an absolute path elsewhere
    assert resolve_view_mesh(to_relative_path(thumbnails / "missing.stl")) is None

    link = thumbnails / "link.stl"
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("symlinks need a privilege on this Windows account")
    assert resolve_view_mesh(to_relative_path(link)) is None
