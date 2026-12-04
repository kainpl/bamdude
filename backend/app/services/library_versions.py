"""A new version of a library file (spec library-file-new-version r3).

Part 1 — what a new version does to the products that use the file (§2). A library row cannot change its bytes
without telling its products what became of their plates and parts: ``product_sync`` rewrites plates by index
and seeds an unknown object name as a new part, which order lines' stored compositions do not know. So, before
the version commits and inside its transaction:

- each ``ProductPlate`` follows its plate's pair — the row (and its id, which working-plan entries and an
  ad-hoc product's origin name) stays, its ``plate_index`` moves; a plate with no pair goes, as it always did;
- a rename the operator agreed to makes the new object name an alias of the existing part;
- a product whose parts changed without the operator's word, or whose plates could not all be paired, is marked
  (``Product.version_notice``) — never silently re-composed.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.product import Product, ProductPart, ProductPlate, product_files
from backend.app.services.library_version_pairing import pair_plates, plate_sets
from backend.app.services.product_composition import (
    AliasTaken,
    AliasTooLong,
    add_alias,
    normalise_alias,
    part_index,
)
from backend.app.services.product_gate import product_gate
from backend.app.services.product_sync import resync_file_products

logger = logging.getLogger(__name__)

NOTICE_PARTS_CHANGED = "parts_changed"
NOTICE_PAIRING_NEEDED = "pairing_needed"


@dataclass
class PairingDecision:
    """What a version does to its products' plates and parts — the operator's word, or the automatic pairing."""

    #: Previous plate index → new plate index. A previous plate not named here has no pair.
    plate_pairs: dict[int, int] = field(default_factory=dict)
    #: ``(previous name_key, new name_key)`` the operator agreed are the same part.
    accepted_renames: list[tuple[str, str]] = field(default_factory=list)
    #: Plates were left unpaired for want of an answer (an automatic pairing met an ambiguous plate).
    unresolved: bool = False


async def _linked_and_plated(db: AsyncSession, library_file_id: int) -> tuple[list[ProductPlate], list[int]]:
    plates = list(
        (
            await db.execute(
                select(ProductPlate).where(ProductPlate.library_file_id == library_file_id).order_by(ProductPlate.id)
            )
        ).scalars()
    )
    linked = set(
        (
            await db.execute(
                select(product_files.c.product_id).where(product_files.c.library_file_id == library_file_id)
            )
        ).scalars()
    )
    return plates, sorted(linked | {plate.product_id for plate in plates})


def _union(sets: dict[int, Counter[str]]) -> set[str]:
    return {key for counts in sets.values() for key in counts}


async def apply_pairing(
    db: AsyncSession, library_file_id: int, old_meta: dict | None, decision: PairingDecision
) -> None:
    """Carry the products of ``library_file_id`` over to its new version.

    Call it after the row's new ``file_metadata`` is flushed and before the version commits. Takes the product
    gates of every product the file touches first (no-op where the caller already holds them); the session must
    have nothing unflushed when they are not yet held.
    """
    plates, product_ids = await _linked_and_plated(db, library_file_id)
    if not product_ids:
        return
    await product_gate(db, product_ids)
    new_meta = await db.scalar(select(LibraryFile.file_metadata).where(LibraryFile.id == library_file_id))
    old_sets, new_sets = plate_sets(old_meta), plate_sets(new_meta)
    pairs = dict(decision.plate_pairs)
    parts_by_product: dict[int, list[ProductPart]] = {pid: [] for pid in product_ids}
    for part in (
        await db.execute(select(ProductPart).where(ProductPart.product_id.in_(product_ids)).order_by(ProductPart.id))
    ).scalars():
        parts_by_product[part.product_id].append(part)
    products = {
        product.id: product
        for product in (await db.execute(select(Product).where(Product.id.in_(product_ids)))).scalars()
    }

    # What the version would do to each product's parts — judged before any is seeded.
    renamed_old = {old for old, _new in decision.accepted_renames}
    renamed_new = {normalise_alias(new) for _old, new in decision.accepted_renames}
    old_keys, new_keys = _union(old_sets), _union(new_sets)
    changed: set[int] = set()
    for product_id, parts in parts_by_product.items():
        known = part_index(parts)
        seeded = any(key not in known and key not in renamed_new for key in new_keys)
        lost = any(key in known and key not in new_keys and key not in renamed_old for key in old_keys)
        if seeded or lost:
            changed.add(product_id)

    # Plates follow their pairs. A plate with no pair goes; the rest move in two steps, because
    # ``uq_product_plates_file_plate`` would refuse a swap made one row at a time.
    for plate in plates:
        if plate.plate_index not in pairs and plate.plate_index in old_sets:
            await db.delete(plate)
    moving = [p for p in plates if p.plate_index in pairs and pairs[p.plate_index] != p.plate_index]
    for plate in moving:
        plate.plate_index = -(plate.plate_index + 1)
    await db.flush()
    for plate in moving:
        plate.plate_index = pairs[-plate.plate_index - 1]
    for product in products.values():
        if product.origin_plate_index is not None and product.origin_plate_index in pairs:
            product.origin_plate_index = pairs[product.origin_plate_index]
    await db.flush()

    # Agreed renames: the new name is an alias of the part the order lines already hold.
    for product_id, parts in parts_by_product.items():
        for old_key, new_key in decision.accepted_renames:
            target = part_index(parts).get(old_key)
            if target is None:
                continue
            try:
                add_alias(parts, target, normalise_alias(new_key))
            except (AliasTaken, AliasTooLong):
                logger.info(
                    "version of library file %s: alias %r refused on product %s", library_file_id, new_key, product_id
                )
                changed.add(product_id)
    await db.flush()

    await resync_file_products(db, library_file_id)

    kind_of = {
        product_id: NOTICE_PAIRING_NEEDED if decision.unresolved else NOTICE_PARTS_CHANGED
        for product_id in product_ids
        if decision.unresolved or product_id in changed
    }
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    for product_id, kind in kind_of.items():
        product = products.get(product_id)
        if product is not None:
            product.version_notice = {"kind": kind, "library_file_id": library_file_id, "at": now}
    await db.flush()


def auto_decision(old_meta: dict | None, new_meta: dict | None) -> PairingDecision:
    """The pairing a door makes without asking: unambiguous pairs only, no renames (§2)."""
    pairing = pair_plates(plate_sets(old_meta), plate_sets(new_meta))
    return PairingDecision(plate_pairs=dict(pairing.pairs), unresolved=bool(pairing.ambiguous))


# --------------------------------------------------------------------------- #
# Part 2 — the door (§1)
#
# One door writes a version: from a staging file (never bytes in memory), every file action owned by
# ``upload_writes`` so a restore drains it, the row's identity proven under its lock (409 ``source_changed``).
# A managed row moves to a new UUID file and its old file becomes the previous version where it lies. A share
# file is replaced in place in a safe order — the old bytes copied to managed storage and verified, the new
# ones written under a hidden temporary name in the same folder, then ``os.replace`` — so the row's path never
# holds nothing; nothing is deleted on the share.
# --------------------------------------------------------------------------- #

#: A version being written on a share is first written under this hidden name; the scan never reads it.
VERSION_TEMP_PREFIX = ".bamdude-version-"
#: A version is a re-slice: files the plan can print. CAD and images keep today's upload.
PRINTABLE_TYPES = frozenset({"3mf", "gcode"})


class VersionRefused(Exception):
    """A version the door will not write; ``code`` is what the frontend reacts to."""

    def __init__(self, code: str, message: str, *, duplicate_of: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.duplicate_of = duplicate_of


def refusal_http(refused: VersionRefused):
    """The refusal as a 409 the frontend reacts to by its code (``i18n/api_errors`` translates the message)."""
    from fastapi import HTTPException

    detail: dict = {"error": refused.code, "code": refused.code, "message": refused.message}
    if refused.duplicate_of is not None:
        detail["duplicate_of"] = refused.duplicate_of
    return HTTPException(409, detail)


@dataclass
class VersionOutcome:
    file: LibraryFile
    kind: Literal["written", "same_bytes"]
    previous: LibraryFileVersion | None = None


def versions_dir() -> Path:
    """Managed storage for the previous bytes of share files — under the library tree, so a full backup has it."""
    return Path(settings.library_dir) / "versions"


def _replace(source: Path, target: Path) -> None:
    """``os.replace`` — a seam, so a refused replace can be proven to leave the share as it was."""
    os.replace(source, target)


_share_writes: set[str] = set()


def _share_key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


@asynccontextmanager
async def share_write_guard(path: Path | str) -> AsyncIterator[None]:
    """Held while a version replaces a share file; the scan leaves the file alone meanwhile."""
    key = _share_key(path)
    _share_writes.add(key)
    try:
        yield
    finally:
        _share_writes.discard(key)


def share_write_in_progress(path: Path | str) -> bool:
    return _share_key(path) in _share_writes


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _copy_verified(source: Path, target: Path, expected: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    shutil.copyfile(source, partial)
    if _sha256_file(partial) != expected:
        partial.unlink(missing_ok=True)
        raise VersionRefused("source_changed", "The file changed while its previous version was being kept")
    os.replace(partial, target)


def _discard_copy(copy: Path) -> None:
    """Drop a kept copy a refused version made, and its file's folder when nothing else is in it."""
    copy.unlink(missing_ok=True)
    copy.with_name(copy.name + ".part").unlink(missing_ok=True)
    try:
        copy.parent.rmdir()
    except OSError:
        pass


def _restore_share(copy: Path, target: Path) -> None:
    """Put the previous bytes back on the share after a replace whose commit failed — again by replace."""
    temp = target.with_name(f"{VERSION_TEMP_PREFIX}{uuid.uuid4().hex}{target.suffix}")
    shutil.copyfile(copy, temp)
    os.replace(temp, target)


async def _plated_products(db: AsyncSession, library_file_id: int) -> list[int]:
    _plates, product_ids = await _linked_and_plated(db, library_file_id)
    return product_ids


async def write_version(
    db: AsyncSession,
    *,
    identity,
    staged: Path,
    access,
    actor,
    origin: str,
    decision: PairingDecision | None = None,
    before_commit: Callable[[AsyncSession, LibraryFile], Awaitable[None]] | None = None,
) -> VersionOutcome:
    """Write ``staged`` as the new version of the row ``identity`` names. The row keeps its id, folder, name,
    owner and links; its previous bytes become its previous version.

    ``decision`` is the operator's pairing (§2); ``None`` pairs automatically and marks what it cannot pair.
    ``before_commit`` runs inside the version's transaction after every write of the door — a MakerWorld refresh
    rechecks its authority and writes its source metadata there.
    Raises :class:`VersionRefused` for a version the door will not write; the staging file is the caller's.
    """
    from backend.app.api.routes import library as routes
    from backend.app.core.database import take_write_lock
    from backend.app.services import swap_compatibility
    from backend.app.services.library_delete_cleanup import finish
    from backend.app.services.library_delete_scope import lock_library
    from backend.app.services.library_file_runtime import upload_writes
    from backend.app.services.library_helpers import skip_objects_supported_from_metadata, sync_system_tags

    row = await db.get(LibraryFile, identity.id, populate_existing=True)
    if row is None or row.deleted_at is not None or not identity.matches(row) or not access.allows(row):
        raise VersionRefused("source_changed", "The file changed since it was chosen")
    if (row.file_type or "").lower() not in PRINTABLE_TYPES:
        raise VersionRefused("version_not_printable", "Only a printable file can take a new version")
    folder = await db.get(LibraryFolder, row.folder_id) if row.folder_id is not None else None
    if row.is_external and folder is not None and folder.external_readonly:
        raise VersionRefused("version_folder_readonly", "This folder is read-only")
    routes.validate_print_file_upload(row.filename, await asyncio.to_thread(routes._file_head, staged))
    new_hash = await asyncio.to_thread(_sha256_file, staged)
    if new_hash == row.file_hash:
        await db.commit()
        return VersionOutcome(row, "same_bytes")
    for other in (
        await db.execute(
            select(LibraryFile)
            .where(LibraryFile.file_hash == new_hash, LibraryFile.id != row.id, LibraryFile.deleted_at.is_(None))
            .order_by(LibraryFile.id)
        )
    ).scalars():
        if access.allows(other):
            raise VersionRefused(
                "version_duplicate_of", "These bytes are already another file of the library", duplicate_of=other.id
            )
    old_path, old_hash, old_size = row.file_path, row.file_hash, row.file_size
    old_type, old_meta, old_thumbnail = row.file_type, row.file_metadata, row.thumbnail_path
    external = bool(row.is_external)
    old_abs = routes.to_absolute_path(old_path)
    suffix = old_abs.suffix if old_abs is not None and old_abs.suffix else ".3mf"
    await db.commit()
    if not swap_compatibility.valid_hash(old_hash):
        # A legacy row without a valid digest: its previous version is named by the bytes still on disk, if any.
        present = old_abs is not None and await asyncio.to_thread(old_abs.is_file)
        old_hash = await asyncio.to_thread(_sha256_file, old_abs) if present else None

    # Files first, outside any transaction; every write owned by ``upload_writes``.
    copy: Path | None = None
    if external:
        if old_hash is not None:
            copy = versions_dir() / str(identity.id) / f"{old_hash}{suffix}"
        written = old_abs.parent / f"{VERSION_TEMP_PREFIX}{uuid.uuid4().hex}{suffix}"
    else:
        written = routes.get_library_files_dir() / f"{uuid.uuid4().hex}{suffix}"
    thumbnail: str | None = None
    replaced = False
    committed = False
    try:
        # The hidden temporary name is ours from its first byte: the scan leaves it alone while this runs.
        async with share_write_guard(written):
            if copy is not None:
                await upload_writes.run(_copy_verified, old_abs, copy, old_hash)
            size = await upload_writes.run(routes._adopt_staged, written, staged)
            prepared = await routes._prepare_library_source(written, row.filename)
            if prepared.digest != new_hash:
                raise VersionRefused("source_changed", "The new file changed while it was being read")
            thumbnail = await routes._publish_prepared_thumbnail(prepared)

            # The file's row first (class 1), then its products' gates (class 2): the lock order of every door.
            await take_write_lock(db, LibraryFile.__table__, identity.id)
            row = (await lock_library(db, [identity.id])).get(identity.id)
            if row is None or row.deleted_at is not None or not identity.matches(row):
                raise VersionRefused("source_changed", "The file changed since it was chosen")
            await product_gate(db, await _plated_products(db, row.id))
            await supersede(db, row.id)

            async with share_write_guard(old_abs if external else written):
                if external:
                    await upload_writes.run(_replace, written, old_abs)
                    replaced = True
                    row.fs_modified_at = routes._mtime_to_utc((await asyncio.to_thread(old_abs.stat)).st_mtime)
                else:
                    row.file_path = routes.to_relative_path(written)
                    row.fs_modified_at = None
                new_meta = routes._without_print_name(prepared.metadata)
                row.file_size = size
                row.file_hash = new_hash
                row.file_metadata = new_meta
                row.thumbnail_path = thumbnail
                row.skip_objects_supported = skip_objects_supported_from_metadata(new_meta)
                # New bytes declare again by the classifier: an operator's declaration was for the old ones.
                swap_compatibility.declare_ingest(
                    row, swap_compatibility.classify_external_name(row.filename), origin="classifier"
                )
                chosen = decision if decision is not None else auto_decision(old_meta, new_meta)
                if old_hash is not None:
                    db.add(
                        LibraryFileVersion(
                            library_file_id=row.id,
                            file_hash=old_hash,
                            file_size=old_size or 0,
                            file_type=old_type,
                            relative_path=routes.to_relative_path(copy) if copy is not None else old_path,
                            file_metadata=old_meta,
                            plate_pairs={str(old): new for old, new in chosen.plate_pairs.items()},
                            origin=origin,
                            created_by_id=getattr(actor, "id", None),
                        )
                    )
                await db.flush()
                await sync_system_tags(db, row)
                await apply_pairing(db, row.id, old_meta, chosen)
                if before_commit is not None:
                    await before_commit(db, row)
                await db.commit()
                committed = True
    except BaseException:
        if not committed:
            await db.rollback()
            if replaced and copy is not None:
                await upload_writes.run(_restore_share, copy, old_abs)
            if copy is not None:
                await asyncio.to_thread(_discard_copy, copy)
            await routes._discard_ingest_stage(written if not replaced else None, thumbnail)
        raise

    # The superseded version's bytes leave the disk only now, after the commit (the content-delete plan).
    await finish(db)
    await _discard_unreferenced_thumbnail(db, old_thumbnail)
    row = await db.get(LibraryFile, identity.id, populate_existing=True)
    version = await db.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == identity.id))
    await db.commit()
    return VersionOutcome(row, "written", version)


# --------------------------------------------------------------------------- #
# Part 3 — the previous version's life (spec «Зберігання»)
# --------------------------------------------------------------------------- #


async def supersede(db: AsyncSession, library_file_id: int) -> list[Path]:
    """Remove the file's kept previous version, if any: the row in this transaction, its bytes staged for after
    the commit (``library_delete_cleanup.finish``). Returns the paths staged."""
    from backend.app.api.routes.library import to_absolute_path
    from backend.app.services.content_delete_rows import VersionRemoval
    from backend.app.services.library_delete_cleanup import stage

    previous = await db.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == library_file_id))
    if previous is None:
        return []
    paths: list[Path] = []
    if previous.relative_path:
        stage(db, VersionRemoval(library_file_id, previous.relative_path))
        path = to_absolute_path(previous.relative_path)
        if path is not None:
            paths.append(path)
    await db.delete(previous)
    await db.flush()
    return paths


async def record_scan_previous(db: AsyncSession, row: LibraryFile, new_meta: dict | None) -> PairingDecision:
    """A share file rewritten outside BamDude: its bytes are gone, its description is not. Records a
    metadata-only previous version (``relative_path`` NULL, origin ``scan``) of ``row`` as it stands — call it
    before the row takes the new hash — and returns the automatic pairing (§2: unambiguous pairs only)."""
    decision = auto_decision(row.file_metadata, new_meta)
    await supersede(db, row.id)
    db.add(
        LibraryFileVersion(
            library_file_id=row.id,
            file_hash=row.file_hash,
            file_size=row.file_size or 0,
            file_type=row.file_type,
            relative_path=None,
            file_metadata=row.file_metadata,
            plate_pairs={str(old): new for old, new in decision.plate_pairs.items()},
            origin="scan",
        )
    )
    await db.flush()
    return decision


def cleanup_orphans(library_dir: Path, known: set[str]) -> int:
    """Start-up: remove what a dead process left under ``<library>/versions`` — a half-copied ``.part`` and any
    file no version record names (``known``: absolute paths). Empty folders go too. Returns the files removed."""
    root = Path(library_dir) / "versions"  # SEC-PATH-OK: a fixed subtree name under the configured library root.
    if not root.is_dir():
        return 0
    names = {os.path.normcase(os.path.abspath(path)) for path in known}
    removed = 0
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            path = os.path.join(dirpath, name)
            if name.endswith(".part") or os.path.normcase(os.path.abspath(path)) not in names:
                try:
                    os.unlink(path)
                    removed += 1
                except OSError:
                    logger.warning("A stale previous-version file could not be removed: %s", name)
        if os.path.normcase(dirpath) != os.path.normcase(str(root)):
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
    return removed


async def sweep_orphans() -> int:
    """The start-up sweep against the database's records — best-effort, before the first version is written."""
    from backend.app.api.routes.library import to_absolute_path
    from backend.app.core.database import async_session

    async with async_session() as db:
        stored = (
            await db.execute(
                select(LibraryFileVersion.relative_path).where(LibraryFileVersion.relative_path.is_not(None))
            )
        ).scalars()
        known = {str(path) for path in (to_absolute_path(value) for value in stored) if path is not None}
    return await asyncio.to_thread(cleanup_orphans, Path(settings.library_dir), known)


async def _discard_unreferenced_thumbnail(db: AsyncSession, thumbnail_path: str | None) -> None:
    from backend.app.api.routes import library as routes

    if not thumbnail_path:
        return
    named = await db.scalar(select(LibraryFile.id).where(LibraryFile.thumbnail_path == thumbnail_path).limit(1))
    await db.commit()
    if named is None:
        await routes._discard_ingest_stage(None, thumbnail_path)
