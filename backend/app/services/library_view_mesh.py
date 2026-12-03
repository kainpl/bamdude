"""A STEP library file's view mesh: its ONE reader predicate, the SQL selection that agrees with it, the bytes check
main runs before publishing, and the stored path's resolution (spec step-3d-viewer-mesh r3, §5–6).

The mesh is the converter's own binary STL of the thumbnail attempt; ``library_preview.attach_result`` is its only
writer. Whether a row's mesh may be shown is decided here and nowhere else — by ``capabilities``, the ``view-mesh``
route and the "generate missing" selection alike. Validity is counted against the REGISTERED revision of the
source, like the picture: a scan that sees new bytes changes ``file_hash`` and the mesh turns ``stale``.
"""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import ColumnElement, and_, or_

from backend.app.services.mesh_preview_types import CAD_TYPES
from backend.app.services.preview_protocol import CAD_TRIANGLES, STEP_INPUT_BYTES
from backend.app.services.step_thumbnail import VIEW_MESH_RECIPE

# In this order: the first that holds is the state (spec §5).
VIEW_MESH_STATES = ("too_large", "source_unverified", "missing", "stale", "ready")
# The queue's own rule for a usable source hash (library_preview_jobs): a row the queue would refuse
# ``source_unverified`` never reads as merely missing.
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class ViewMesh:
    """A verified mesh ready for publication: the downloaded file and the identity it is published under."""

    path: Path
    identity: str


def identity_for(file_hash: str) -> str:
    return f"{file_hash}|{VIEW_MESH_RECIPE}"


def view_mesh_state(row) -> str | None:
    """The row's view-mesh state, or None for a row that is not a STEP file (it has no mesh to show)."""
    if row.file_type not in CAD_TYPES:
        return None
    if row.file_size is None or row.file_size > STEP_INPUT_BYTES:
        return "too_large"
    file_hash = row.file_hash
    if not isinstance(file_hash, str) or not _SHA256.match(file_hash):
        return "source_unverified"
    if not row.view_mesh_path:
        return "missing"
    if row.view_mesh_identity != identity_for(file_hash):
        return "stale"
    return "ready"


def needs_view_mesh() -> ColumnElement[bool]:
    """SQL: a STEP file whose mesh is missing or stale. The hash's form is not checked in SQL — a row whose hash
    the queue cannot use is refused there as ``source_unverified``, as it is today."""
    from backend.app.models.library import LibraryFile

    return and_(
        LibraryFile.file_type.in_(CAD_TYPES),
        LibraryFile.file_size <= STEP_INPUT_BYTES,
        LibraryFile.file_hash.is_not(None),
        or_(
            LibraryFile.view_mesh_path.is_(None),
            LibraryFile.view_mesh_path == "",
            LibraryFile.view_mesh_identity.is_distinct_from(LibraryFile.file_hash + f"|{VIEW_MESH_RECIPE}"),
        ),
    )


def verified_mesh(path: Path, triangles: int, sha256: str) -> str | None:
    """None when ``path`` is exactly the converter's mesh — ``84 + 50·N`` bytes, header count N, the claimed
    SHA-256 of the whole file — else the first fault's code. Synchronous: callers run it through ``disk()``."""
    if type(triangles) is not int or not 0 < triangles <= CAD_TRIANGLES:
        return "stl_range"
    try:
        size = path.stat().st_size
        if size != 84 + 50 * triangles:
            return "stl_bytes"
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            head = stream.read(84)
            digest.update(head)
            if len(head) != 84 or struct.unpack_from("<I", head, 80)[0] != triangles:
                return "stl_count"
            while block := stream.read(1024 * 1024):
                digest.update(block)
    except OSError:
        return "stl_bytes"
    return None if digest.hexdigest() == sha256 else "stl_sha256"


def resolve_view_mesh(stored: str | None) -> Path | None:
    """The stored mesh path as an existing file inside the library's thumbnails directory (links resolved), or
    None — a path that leads anywhere else is never served or deleted through this column."""
    if not stored:
        return None
    from backend.app.api.routes.library import get_library_thumbnails_dir, to_absolute_path

    try:
        root = get_library_thumbnails_dir().resolve()
        target = to_absolute_path(stored).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not target.is_relative_to(root) or target == root or not target.is_file():
        return None
    return target
