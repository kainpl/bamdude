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
import json
import logging
import os
import shutil
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import astuple, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings
from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.models.library_file_version import LibraryFileVersion
from backend.app.models.product import Product, ProductPart, ProductPlate, product_files
from backend.app.services.library_version_pairing import pair_plates, part_diff, plate_sets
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


#: Every refusal of the version doors: the code the frontend reacts to → the sentence a person reads
#: (``i18n/api_errors`` translates it at the boundary; ``scripts/api_error_catalog.py`` lists this table).
VERSION_MESSAGES = {
    "source_changed": "The file changed since it was chosen. Open it again and retry.",
    "share_changed_unscanned": "The file on the share changed outside BamDude since the last scan. Scan its folder, then upload the version again.",
    "version_not_printable": "Only a printable file (3MF or G-code) can take a new version.",
    "version_folder_readonly": "This folder is read-only, so its files cannot take a new version.",
    "version_duplicate_of": "These bytes are already another file of the library.",
    "version_stage_expired": "The uploaded version is no longer waiting. Upload it again.",
    "version_rename_forbidden": "Keeping a renamed part as the same part needs the right to edit products.",
    "version_no_previous_bytes": "The previous version of this file has no bytes to return to.",
    "version_pairs_invalid": "The plate pairs name a plate twice or a plate that does not exist.",
    "version_rename_invalid": "A kept part names parts the comparison did not offer.",
}


class VersionRefused(Exception):
    """A version the door will not write; ``code`` is what the frontend reacts to."""

    def __init__(self, code: str, *, duplicate_of: int | None = None):
        self.code = code
        self.message = VERSION_MESSAGES[code]
        self.duplicate_of = duplicate_of
        super().__init__(self.message)


def refusal_http(refused: VersionRefused):
    """The refusal as the API answers it: ``{"error": code, "message": …}`` — 403 for a missing right, else 409."""
    from fastapi import HTTPException

    detail: dict = {"error": refused.code, "message": VERSION_MESSAGES[refused.code]}
    if refused.duplicate_of is not None:
        detail["duplicate_of"] = refused.duplicate_of
    return HTTPException(403 if refused.code == "version_rename_forbidden" else 409, detail)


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


#: Share paths a version is replacing, with how many writers hold each (a nested or overlapping guard on one path
#: keeps the mark until the last one ends).
_share_writes: Counter[str] = Counter()


def _share_key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


@asynccontextmanager
async def share_write_guard(path: Path | str) -> AsyncIterator[None]:
    """Held while a version replaces a share file; the scan leaves the file alone meanwhile."""
    key = _share_key(path)
    _share_writes[key] += 1
    try:
        yield
    finally:
        _share_writes[key] -= 1
        if _share_writes[key] <= 0:
            del _share_writes[key]


def share_write_in_progress(path: Path | str) -> bool:
    return _share_key(path) in _share_writes


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _copy_verified(source: Path, target: Path, expected: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    shutil.copyfile(source, partial)
    if sha256_file(partial) != expected:
        # The share no longer holds what the library last read: only a scan can bring the row up to date.
        partial.unlink(missing_ok=True)
        raise VersionRefused("share_changed_unscanned")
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


async def _refuse_unversionable(db: AsyncSession, row: LibraryFile) -> None:
    """A version is a re-slice: printable files only, and never into a read-only share folder."""
    if (row.file_type or "").lower() not in PRINTABLE_TYPES:
        raise VersionRefused("version_not_printable")
    await _refuse_readonly(db, row)


async def _refuse_readonly(db: AsyncSession, row: LibraryFile) -> None:
    folder = await db.get(LibraryFolder, row.folder_id) if row.folder_id is not None else None
    if row.is_external and folder is not None and folder.external_readonly:
        raise VersionRefused("version_folder_readonly")


async def _visible_duplicate(db: AsyncSession, digest: str, row_id: int, access) -> int | None:
    """Another active row the caller sees that already holds these bytes — the door offers Option II with it."""
    for other in (
        await db.execute(
            select(LibraryFile)
            .where(LibraryFile.file_hash == digest, LibraryFile.id != row_id, LibraryFile.deleted_at.is_(None))
            .order_by(LibraryFile.id)
        )
    ).scalars():
        if access.allows(other):
            return other.id
    return None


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
    theirs: bool = False,
    authority=None,
) -> VersionOutcome:
    """Write ``staged`` as the new version of the row ``identity`` names. The row keeps its id, folder, name,
    owner and links; its previous bytes become its previous version.

    ``decision`` is the operator's pairing (§2); ``None`` pairs automatically and marks what it cannot pair.
    ``before_commit`` runs inside the version's transaction after every write of the door — a MakerWorld refresh
    rechecks its authority and writes its source metadata there.
    ``theirs`` — a file that came from DrukArmy (``drukarmy_files.is_theirs``), which changes its meshes too: any
    type takes a version, a file with the same bytes elsewhere does not stand in the way, and bytes that are here
    already are ``same_bytes`` in a read-only folder as well. ``authority`` draws the picture of a mesh.
    Raises :class:`VersionRefused` for a version the door will not write; the staging file is the caller's.
    """
    from backend.app.api.routes import library as routes
    from backend.app.core.database import take_write_lock
    from backend.app.services import drukarmy_files, swap_compatibility
    from backend.app.services.library_delete_cleanup import finish
    from backend.app.services.library_delete_scope import lock_library
    from backend.app.services.library_file_runtime import upload_writes
    from backend.app.services.library_helpers import skip_objects_supported_from_metadata, sync_system_tags

    row = await db.get(LibraryFile, identity.id, populate_existing=True)
    if row is None or row.deleted_at is not None or not identity.matches(row) or not access.allows(row):
        raise VersionRefused("source_changed")
    if not theirs:
        await _refuse_unversionable(db, row)
    routes.validate_print_file_upload(row.filename, await asyncio.to_thread(routes._file_head, staged))
    new_hash = await asyncio.to_thread(sha256_file, staged)
    if new_hash == row.file_hash:
        await db.commit()
        return VersionOutcome(row, "same_bytes")
    if theirs:
        await _refuse_readonly(db, row)
    duplicate = None if theirs else await _visible_duplicate(db, new_hash, row.id, access)
    if duplicate is not None:
        raise VersionRefused("version_duplicate_of", duplicate_of=duplicate)
    old_path, old_hash, old_size = row.file_path, row.file_hash, row.file_size
    old_type, old_meta, old_thumbnail = row.file_type, row.file_metadata, row.thumbnail_path
    external = bool(row.is_external)
    old_abs = routes.to_absolute_path(old_path)
    suffix = old_abs.suffix if old_abs is not None and old_abs.suffix else ".3mf"
    await db.commit()
    if not swap_compatibility.valid_hash(old_hash):
        # A legacy row without a valid digest: its previous version is named by the bytes still on disk, if any.
        present = old_abs is not None and await asyncio.to_thread(old_abs.is_file)
        old_hash = await asyncio.to_thread(sha256_file, old_abs) if present else None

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
    committing = False
    try:
        # The hidden temporary name is ours from its first byte: the scan leaves it alone while this runs.
        async with share_write_guard(written):
            if copy is not None:
                await upload_writes.run(_copy_verified, old_abs, copy, old_hash)
            size = await upload_writes.run(routes._adopt_staged, written, staged)
            prepared = await routes._prepare_library_source(written, row.filename)
            if prepared.digest != new_hash:
                raise VersionRefused("source_changed")
            thumbnail = await routes._publish_prepared_thumbnail(prepared)

            # The file's row first (class 1), then its products' gates (class 2): the lock order of every door.
            await take_write_lock(db, LibraryFile.__table__, identity.id)
            row = (await lock_library(db, [identity.id])).get(identity.id)
            if row is None or row.deleted_at is not None or not identity.matches(row):
                raise VersionRefused("source_changed")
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
                await apply_pairing(db, row.id, old_meta, chosen)
                await drukarmy_files.not_theirs(db, row.id)
                if before_commit is not None:
                    await before_commit(db, row)
                await sync_system_tags(db, row)  # last: where the bytes are from is a part of what the tags say
                committing = True
                await db.commit()
                committed = True
    except BaseException:
        if committing and not committed:
            # ⚠️ A commit that raised may still have landed (an answer lost with its connection): the row may name the
            # new bytes and the kept copy. Nothing is removed — an orphan costs disk; a removed file costs the file.
            logger.warning("Library file %s: the version's commit did not answer; its files are kept", identity.id)
        elif not committed:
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
    await db.commit()
    if row is not None:
        await routes.render_picture(db, row, authority)
        row = await db.get(LibraryFile, identity.id, populate_existing=True)
    version = await db.scalar(select(LibraryFileVersion).where(LibraryFileVersion.library_file_id == identity.id))
    await db.commit()
    from backend.app.core.websocket import ws_manager

    # An invalidation only (the id): open lists and the file's details re-read its version and lag.
    await ws_manager.send_library_file_details_changed(identity.id)
    return VersionOutcome(row, "written", version)


# --------------------------------------------------------------------------- #
# Stages — the upload dialog's comparison before the commit (§1–§2)
#
# Not a hidden draft of the library (rejected in the spec): a stage is the dialog's own file, kept in memory for
# its caller and its file only, for thirty minutes at most, and dropped by a restore. Its bytes sit in the importers'
# staging folder, whose sweeper removes what a dead process left.
# --------------------------------------------------------------------------- #

STAGE_TTL_SECONDS = 1800


@dataclass
class StagedVersion:
    stage_id: str
    actor_id: int | None
    file_id: int
    path: Path
    #: ``identity_token`` of the row the comparison was made against.
    identity: str
    digest: str
    metadata: dict | None
    origin: str
    created: float = field(default_factory=time.monotonic)


_stages: dict[str, StagedVersion] = {}


async def version_dates(db: AsyncSession, file_ids) -> dict[int, datetime]:
    """``file_id → when its current bytes arrived`` — the moment its previous version was recorded — for the files
    that have one. A file without a version is absent: its ``created_at`` is that moment."""
    ids = sorted(set(file_ids))
    if not ids:
        return {}
    rows = await db.execute(
        select(LibraryFileVersion.library_file_id, LibraryFileVersion.created_at).where(
            LibraryFileVersion.library_file_id.in_(ids)
        )
    )
    return dict(rows.all())


def identity_token(row: LibraryFile) -> str:
    """The row as read, as one opaque string a client carries back (``LibraryIdentity``, never its fields)."""
    from backend.app.services.library_identity import LibraryIdentity

    captured = json.dumps(astuple(LibraryIdentity.capture(row)), default=str)
    return hashlib.sha256(captured.encode("utf-8")).hexdigest()[:32]


def _expired(stage: StagedVersion) -> bool:
    return time.monotonic() - stage.created > STAGE_TTL_SECONDS


def drop_stage(stage: StagedVersion) -> None:
    _stages.pop(stage.stage_id, None)
    try:
        stage.path.unlink(missing_ok=True)
    except OSError:
        logger.warning("A version stage file could not be removed: %s", stage.path.name)


def stage_owns(path: Path) -> bool:
    return any(stage.path == path for stage in _stages.values())


def _prune_stages() -> None:
    for stage in [stage for stage in _stages.values() if _expired(stage)]:
        drop_stage(stage)


def take_stage(stage_id: str, actor_id: int | None, file_id: int) -> StagedVersion:
    """The caller's own live stage of this file, or ``version_stage_expired`` — never someone else's."""
    stage = _stages.get(stage_id)
    if stage is not None and _expired(stage):
        drop_stage(stage)
        stage = None
    if stage is None or stage.actor_id != actor_id or stage.file_id != file_id:
        raise VersionRefused("version_stage_expired")
    return stage


def discard_stages() -> int:
    """Drop every stage (a restore replaces the rows they compared against). Returns how many."""
    stages = list(_stages.values())
    for stage in stages:
        drop_stage(stage)
    return len(stages)


def plate_sliced(meta: dict | None, file_type: str | None, index: int) -> bool:
    """Whether one plate of a slice carries G-code — ``product_composition.recipe_for``'s own rule: a plate by its
    own estimate, the whole file (index 0) by the content flag. A file-level flag says nothing about which plates
    of a multi-plate file were sliced."""
    from backend.app.services.product_composition import PlateAt, recipe_for

    return recipe_for(PlateAt(0, index), meta or {}, file_type, []).sliced


def plate_summary(meta: dict | None, index: int, file_type: str | None = None) -> dict:
    """What the dialog shows beside a plate: filament slots, grams, time, model, nozzle, sliced."""
    sliced = plate_sliced(meta, file_type, index)
    meta = meta or {}
    plates = [plate for plate in meta.get("plates") or [] if isinstance(plate, dict)]
    plate = next((p for p in plates if p.get("index") == index), None)
    if plate is None and index == 0 and len(plates) == 1:
        plate = plates[0]
    source = plate if plate is not None else meta
    return {
        "filaments": [f for f in source.get("filaments") or [] if isinstance(f, dict)],
        "grams": source.get("filament_used_grams"),
        "time_seconds": source.get("print_time_seconds"),
        "model": meta.get("sliced_for_model"),
        "nozzle": None if meta.get("nozzle_diameter") is None else str(meta.get("nozzle_diameter")),
        "sliced": sliced,
    }


def part_rows(old: Counter[str], new: Counter[str], names: dict[str, str]) -> list[dict]:
    """Each part of a plate before and after: same, count changed, vanished or added (by object name)."""
    diff = part_diff(old, new)
    rows = []
    for kind, entries in (
        ("same", {k: (n, n) for k, n in diff.same.items()}),
        ("count_changed", diff.count_changed),
        ("vanished", {k: (n, 0) for k, n in diff.vanished.items()}),
        ("added", {k: (0, n) for k, n in diff.added.items()}),
    ):
        for key, (before, after) in entries.items():
            rows.append({"key": key, "name": names.get(key, key), "old": before, "new": after, "kind": kind})
    return sorted(rows, key=lambda row: row["key"])


def compare(old_meta: dict | None, new_meta: dict | None, file_type: str | None = None) -> dict:
    """The comparison the dialog shows: every plate paired, ambiguous, vanished or added, its parts, and the
    "the same part?" offers (§2: object name and count only — never shape)."""
    from backend.app.services.product_composition import plate_key_counts

    old_sets, new_sets = plate_sets(old_meta), plate_sets(new_meta)
    names: dict[str, str] = {}
    for meta, sets in ((old_meta, old_sets), (new_meta, new_sets)):
        for index in sets:
            for key, display in plate_key_counts(meta, index)[1].items():
                names.setdefault(key, display)
    pairing = pair_plates(old_sets, new_sets)
    plates: list[dict] = []
    offers: dict[tuple[str, str], dict] = {}

    def entry(old, new, kind, **extra) -> dict:
        return {
            "old": old,
            "new": new,
            "kind": kind,
            "candidates": [],
            "parts": [],
            "renames": [],
            "old_summary": plate_summary(old_meta, old, file_type) if old is not None else None,
            "new_summary": plate_summary(new_meta, new, file_type) if new is not None else None,
            **extra,
        }

    for old, new in sorted(pairing.pairs.items()):
        diff = part_diff(old_sets[old], new_sets[new])
        renames = [
            {
                "old_key": gone,
                "new_key": came,
                "old_name": names.get(gone, gone),
                "new_name": names.get(came, came),
                "count": diff.vanished[gone],
            }
            for gone, came in diff.renames
        ]
        for offer in renames:
            offers.setdefault((offer["old_key"], offer["new_key"]), offer)
        plates.append(entry(old, new, "paired", parts=part_rows(old_sets[old], new_sets[new], names), renames=renames))
    for old, candidates in sorted(pairing.ambiguous.items()):
        plates.append(
            entry(
                old, None, "ambiguous", candidates=sorted(candidates), parts=part_rows(old_sets[old], Counter(), names)
            )
        )
    for old in sorted(pairing.vanished):
        plates.append(entry(old, None, "vanished", parts=part_rows(old_sets[old], Counter(), names)))
    for new in sorted(pairing.added):
        plates.append(entry(None, new, "added", parts=part_rows(Counter(), new_sets[new], names)))
    return {"plates": plates, "renames": list(offers.values())}


async def stage_version(
    db: AsyncSession,
    *,
    row: LibraryFile,
    staged: Path,
    actor_id: int | None,
    origin: str,
    access,
    theirs: bool = False,
) -> tuple[StagedVersion, dict]:
    """Read ``staged`` (the caller's spooled upload) as the next version of ``row`` and register it for the
    caller; returns the stage and the comparison. The file passes to the stage only on success. ``theirs`` as in
    :func:`write_version`."""
    from backend.app.api.routes import library as routes

    if not theirs:
        await _refuse_unversionable(db, row)
    routes.validate_print_file_upload(row.filename, await asyncio.to_thread(routes._file_head, staged))
    prepared = await routes._prepare_library_source(staged, row.filename)
    new_meta = routes._without_print_name(prepared.metadata)
    same_bytes = prepared.digest == row.file_hash
    if theirs and not same_bytes:
        await _refuse_readonly(db, row)
    duplicate_of = None if same_bytes or theirs else await _visible_duplicate(db, prepared.digest, row.id, access)
    _prune_stages()
    stage = StagedVersion(
        stage_id=uuid.uuid4().hex,
        actor_id=actor_id,
        file_id=row.id,
        path=staged,
        identity=identity_token(row),
        digest=prepared.digest,
        metadata=new_meta,
        origin=origin,
    )
    _stages[stage.stage_id] = stage
    comparison = {
        "stage_id": stage.stage_id,
        "identity": stage.identity,
        "same_bytes": same_bytes,
        "duplicate_of": duplicate_of,
        **compare(row.file_metadata, new_meta, row.file_type),
    }
    return stage, comparison


def decision_for(
    old_meta: dict | None,
    new_meta: dict | None,
    plate_pairs: dict[int, int | None],
    accepted_renames: list[tuple[str, str]],
) -> PairingDecision:
    """The operator's answers made a decision: their pairs first, the unambiguous rest automatically, what stays
    ambiguous marks the products; only renames the comparison offered may be kept."""
    old_sets, new_sets = plate_sets(old_meta), plate_sets(new_meta)
    try:
        pairing = pair_plates(old_sets, new_sets, forced={int(o): n for o, n in plate_pairs.items()})
    except ValueError:
        raise VersionRefused("version_pairs_invalid") from None
    offered: set[tuple[str, str]] = set()
    for old, new in pairing.pairs.items():
        offered.update(part_diff(old_sets[old], new_sets[new]).renames)
    accepted = [(str(old), str(new)) for old, new in accepted_renames]
    if any(rename not in offered for rename in accepted):
        raise VersionRefused("version_rename_invalid")
    return PairingDecision(
        plate_pairs=dict(pairing.pairs), accepted_renames=accepted, unresolved=bool(pairing.ambiguous)
    )


async def renamed_parts_procured(db: AsyncSession, library_file_id: int, old_keys: list[str]) -> bool:
    """Whether a part a kept rename would alias was acquired by an order (its alias reaches the orders too)."""
    from sqlalchemy import exists

    from backend.app.models.project_line import ProjectProcurement

    _plates, product_ids = await _linked_and_plated(db, library_file_id)
    if not product_ids or not old_keys:
        return False
    parts = select(ProductPart.id).where(ProductPart.product_id.in_(product_ids), ProductPart.name_key.in_(old_keys))
    return bool(await db.scalar(select(exists().where(ProjectProcurement.product_part_id.in_(parts)))))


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
    from backend.app.services import drukarmy_files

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
    await drukarmy_files.not_theirs(db, row.id)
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
