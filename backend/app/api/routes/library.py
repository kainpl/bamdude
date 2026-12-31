"""API routes for File Manager (Library) functionality."""

import asyncio
import base64
import binascii
import contextlib
import errno
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import unicodedata
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse as FastAPIFileResponse, JSONResponse
from sqlalchemy import and_, distinct, false, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes._workshop_rights import ensure_may_file_future
from backend.app.api.routes.cloud import resolve_api_key_cloud_owner
from backend.app.core.auth import (
    RequestCredentials,
    request_credentials,
    require_media_ownership_permission,
    require_ownership_permission,
    require_permission,
)
from backend.app.core.config import settings as app_settings
from backend.app.core.database import get_db, take_write_lock
from backend.app.core.permissions import Permission
from backend.app.models.archive import PrintArchive
from backend.app.models.library import (
    LibraryFile,
    LibraryFileTag,
    LibraryFolder,
    owner_scope_clause,
    owner_scope_sees,
)
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.product import Product, product_files, product_folders
from backend.app.models.user import User
from backend.app.schemas.archive import PaginationMeta
from backend.app.schemas.library import (
    BatchThumbnailRequest,
    BatchThumbnailResponse,
    BatchThumbnailResult,
    BulkDeleteRequest,
    BulkDeleteResponse,
    CardAuxOut,
    CardResponse,
    ExternalFolderCreate,
    FileDuplicate,
    FileExternalUrlUpdate,
    FileListResponse,
    FileMoveRequest,
    FilePrintRequest,
    FileResponse as FileResponseSchema,
    FileUpdate,
    FileUploadResponse,
    FolderCreate,
    FolderReadmeResponse,
    FolderResponse,
    FolderTreeItem,
    FolderUpdate,
    LibraryFileListPage,
    LibraryGroupingMetadata,
    LibraryGroupingPlate,
    OrderCandidateOut,
    PlateSummary,
    ProductRef,
    TagSummary,
    ThumbnailJobTicket,
    ZipExtractError,
    ZipExtractResponse,
    ZipExtractResult,
)
from backend.app.schemas.order_from_files import (
    PartsPreviewRequest,
    PartsPreviewResponse,
    PreviewCatalogPartOut,
    PreviewCatalogProductOut,
    PreviewFileOut,
    PreviewPartOut,
    PreviewPlateOut,
    PreviewYieldOut,
)
from backend.app.schemas.plate_objects import PlateObjectsResponse
from backend.app.schemas.slicer import (
    SliceMixPreview,
    SliceMixPreviewMix,
    SliceMixPreviewPlate,
    SlicePlanExtruder,
    SlicePlanFilament,
    SlicePlanPreview,
)
from backend.app.schemas.swap_declaration import SwapDeclarationRequest, SwapRefreshRequest
from backend.app.services import drukarmy_files, order_from_files, swap_compatibility
from backend.app.services.archive import ThreeMFParser
from backend.app.services.design_settings import (
    DesignOverride,
    apply_design_overrides,
    changed_process_keys,
    extract_design_filament_overrides,
    extract_design_process_overrides,
    filament_overrides_from_config,
    file_slicer,
    overrides_from_config,
    record_filament_changes,
    record_process_changes,
    shift_design_overrides,
    slicers_keeping_places,
)
from backend.app.services.dialog_filaments import mix_fields
from backend.app.services.entity_codes import code_for
from backend.app.services.library_file_runtime import (
    UPLOADS_CLOSED,
    LibraryFileServiceUnavailable,
    ensure_library_file_service_ready,
)
from backend.app.services.library_folder_access import (
    FolderActor,
    FolderIndex,
    can_rename_folder,
    can_share_folder,
    folder_delete_blocker,
    folder_flags,
    get_visible_folder,
    get_writable_folder,
    load_folder_index,
    make_external_subfolder,
    new_folder_owner,
    request_actor,
    result_folder_id,
    visible_folder_ids,
    writable_folder_named,
)
from backend.app.services.library_helpers import (
    NOT_SLICED_DETAIL,
    UNSLICED_PROJECT_DETAIL,
    answered_file_tags,
    detect_file_type,
    folder_activity_at,
    skip_objects_supported_from_metadata,
    sliced_source_refusal,
    sync_system_tags,
)
from backend.app.services.library_ingest import IngestResult, find_reusable_row, read_access, visible_clause
from backend.app.services.library_preview import (
    PauseBudget as PreviewPauseBudget,
    Source as PreviewSource,
    generate as generate_library_preview,
    sliced_preview,
)
from backend.app.services.library_trash import library_trash_service
from backend.app.services.line_composition import counted, default_options, standard_composition
from backend.app.services.mesh_preview_types import (
    CAD_TYPES as CAD_PREVIEW_TYPES,
    INLINE_TYPES as INLINE_PREVIEW_TYPES,
    is_cad as is_cad_preview,
    is_pdf as is_pdf_preview,
)
from backend.app.services.mix_edits import (
    SUBLAYER_KEY,
    MixFacts,
    MixRefusal,
    ProjectMixes,
    apply_mix_edits,
    broken_mixes,
    broken_refusal,
    effective_sublayer,
    mix_facts,
    order_refusal,
    read_project_mixes,
    recolour_mixes,
    remap_for_slice,
    remap_refusal,
    remapped_slot_count,
    restore_after_remap,
)
from backend.app.services.object_placement import (
    PlacementError,
    apply_edits,
    edited_plates,
    effective_edits,
    laid_out,
    moves,
    moves_kept,
)
from backend.app.services.order_filing import order_candidates, resolve_link
from backend.app.services.plate_copies import PlateCopiesError, repeat_plate
from backend.app.services.plate_summaries import cached_plates, plate_summary, split_types
from backend.app.services.preview_artifacts import disk as preview_disk
from backend.app.services.process_overrides import apply_process_overrides
from backend.app.services.product_composition import is_assembled
from backend.app.services.product_files import attachment_limit, exceeds_attachment_limit
from backend.app.services.product_sync import (
    apply_folder_products,
    inherit_folder_products,
    is_plan_eligible,
    join_products,
    linked_product_ids,
    sync_product_for_file,
)
from backend.app.services.slice_output_check import (
    missing_start_gcode_message,
    start_gcode_is_missing,
    unresolved_filament_message,
    unresolved_filament_slots,
)
from backend.app.services.slice_per_plate import plates_sliced_apart, printed_plates, slice_each_plate
from backend.app.services.slicer_3mf_pad import (
    AddedFilament,
    pad_project_filaments,
    project_filament_count,
    slot_count_for_slice,
)
from backend.app.services.slicer_routing import SlicerTarget
from backend.app.services.stl_thumbnail import MIN_USABLE_STL_BYTES
from backend.app.services.threemf_capabilities import (
    PRINTED_3MF_WITHOUT_MODEL_DETAIL,
    extract_3mf_capabilities,
    printed_3mf_without_model,
)
from backend.app.services.threemf_card import CARD_PICTURE_CATEGORIES, ThreeMFCardParser, content_type_for
from backend.app.utils.filename import (
    MAX_FILENAME_BYTES,
    InvalidFilenameError,
    safe_path_component,
    validate_print_filename,
)
from backend.app.utils.http import build_content_disposition
from backend.app.utils.mixed_filaments import SlotMap, renumbered_slot_settings, with_plate_mixes
from backend.app.utils.plate_colours import recoloured_plates
from backend.app.utils.printer_models import canonical_printer_model
from backend.app.utils.safe_path import PathTraversalError, safe_join_under
from backend.app.utils.slicer_strings import first_slicer_string
from backend.app.utils.threemf_tools import (
    PROCESS_SLOT_KEYS,
    ZIP_READ_ERRORS,
    empty_plates,
    extract_build_volume_from_3mf,
    extract_embedded_filament_presets_from_3mf,
    extract_embedded_presets_from_3mf,
    extract_project_filaments_from_3mf,
    file_slot_settings,
    normalise_slot_keys,
    plate_object_slot_settings,
    plate_process_slots,
    read_project_settings,
    repair_3mf_model_settings,
    sanitize_project_settings_sentinels,
    support_carry,
)

logger = logging.getLogger(__name__)

# Path of the embedded slicer config inside a BambuStudio / OrcaSlicer 3MF.
_PROJECT_SETTINGS_PATH = "Metadata/project_settings.config"

router = APIRouter(prefix="/library", tags=["library"])


def _library_file_visible(
    library_file: LibraryFile | None,
    user: User | None,
    can_read_all: bool,
    *,
    include_trashed: bool = False,
) -> bool:
    """Is this row visible to the caller?

    The non-raising half of ``_ensure_library_file_visible`` — extracted so a
    BATCH read can SKIP a row where a single-row read must 404. Both must stay
    one decision: the raising half below is this predicate plus the raise, and
    nothing else, so the two cannot drift.
    """
    if library_file is None:
        return False
    # ``include_trashed``: the trash list shows each deleted file with its
    # picture — past this check only, never past the ownership rule.
    if getattr(library_file, "deleted_at", None) is not None and not include_trashed:
        return False
    if can_read_all:
        return True
    if user is None:
        return False
    # The caller's own, or an ownerless file of an external folder; an ownerless
    # file in managed storage requires ALL — fail-closed.
    return owner_scope_sees(library_file, user.id)


def _files_visible_to(user: User | None, can_read_all: bool):
    """SQL: whose files the caller's COUNTERS may count (G11 U4) — the ownership half
    of :func:`_library_file_visible`; the trash is the caller's own clause.

    Which folders a caller sees is the folders' own rule (N56,
    ``services/library_folder_access``); the numbers on them (file count, latest
    activity) and a file's duplicates are facts about FILES and follow the files'
    rule, or a ``read_own`` caller reads how many files others keep where, when they
    touched them and under what name.
    """
    if can_read_all or user is None:
        return true()
    return owner_scope_clause(user.id)


def _folder_rights(user: User | None) -> dict[str, bool]:
    """The four library rights a folder's ``can_*`` flags ask of the caller (N56). An
    API key arrives as no user: its scope is asked by each route it calls."""
    if user is None:
        return {"modify_all": True, "may_update_own": True, "delete_all": True, "may_delete_own": True}
    return {
        "modify_all": user.has_permission(Permission.LIBRARY_UPDATE_ALL.value),
        "may_update_own": user.has_permission(Permission.LIBRARY_UPDATE_OWN.value),
        "delete_all": user.has_permission(Permission.LIBRARY_DELETE_ALL.value),
        "may_delete_own": user.has_permission(Permission.LIBRARY_DELETE_OWN.value),
    }


async def _folder_index_for(db: AsyncSession, actor: FolderActor, rights: dict[str, bool]) -> FolderIndex:
    """The folder index a folder answer needs: whose files sit where only when the
    caller sees not everything or may not delete everything."""
    return await load_folder_index(db, with_files=not actor.sees_all or not rights["delete_all"])


def _access_fields(index: FolderIndex, folder: LibraryFolder, actor: FolderActor, rights: dict[str, bool]) -> dict:
    return folder_flags(folder, index, actor, **rights)


async def _folder_access(db: AsyncSession, folder: LibraryFolder, actor: FolderActor) -> dict:
    """A single folder answer's ownership fields, for the caller."""
    rights = _folder_rights(actor.user)
    return _access_fields(await _folder_index_for(db, actor, rights), folder, actor, rights)


def file_name_visible(library_file: LibraryFile | None, user: User | None, scope: str) -> bool:
    """May this caller see the file's NAME (WS-13 E1 LV2)? ``scope`` is
    ``core.auth.library_name_scope``'s answer; ``none`` hides every file, the
    caller's own too. The SQL twin is :func:`library_file_name_visible`."""
    return scope != "none" and _library_file_visible(library_file, user, scope == "all")


def library_file_name_visible(scope: str, user_id: int | None):
    """The SQL twin of :func:`file_name_visible` (WS-13 E1 LV3) over ``LibraryFile``:
    outside the trash, and ``all`` → every file, ``own`` → the caller's own and the
    ownerless files of external folders (an ownerless managed file stays hidden),
    ``none`` → no file. One predicate for every search
    that matches a file name and for everything counted under the same ``q``."""
    if scope == "all":
        return LibraryFile.deleted_at.is_(None)
    if scope == "own" and user_id is not None:
        return and_(LibraryFile.deleted_at.is_(None), owner_scope_clause(user_id))
    return false()


def _ensure_library_file_visible(
    library_file: LibraryFile | None,
    user: User | None,
    can_read_all: bool,
    *,
    include_trashed: bool = False,
) -> LibraryFile:
    """Per-file visibility gate for ownership-scoped LIBRARY reads (#1726-adjacent).

    Mirrors archives.py::_ensure_archive_visible — single enforcement point so a
    less-guarded sibling route can't accidentally leak a row. Same shape:

      - Missing / soft-deleted → 404 (not 403, to avoid id-enumeration leaks).
      - ``can_read_all`` true (LIBRARY_READ_ALL or auth disabled) → file returned.
      - ``can_read_all`` false and ``created_by_id != user.id`` → 404.
      - Ownerless files (``created_by_id is None``) require ALL — fail-closed —
        unless they live in an external folder: those are shared.
    """
    # ``library_file is None`` is restated only to narrow the return type — the
    # predicate already answers False for it.
    if library_file is None or not _library_file_visible(
        library_file, user, can_read_all, include_trashed=include_trashed
    ):
        raise HTTPException(404, "File not found")
    return library_file


# The pictures of a library file (audit D9 a2): a media token in the URL — an
# ``<img>`` cannot send a header — or the ordinary headers, and either way the
# same ownership rule as every other library read.
_LIBRARY_MEDIA_READ = Depends(
    require_media_ownership_permission(Permission.LIBRARY_READ_ALL, Permission.LIBRARY_READ_OWN)
)


def _product_refs(products: list[Product]) -> list[ProductRef]:
    """Map a list of Product ORM rows to lightweight ProductRef DTOs."""
    return [ProductRef(id=p.id, name=p.name, is_active=p.is_active) for p in products]


# A file's effective activity timestamp, in SQL (#2680). The Python-side twin of
# this rule is ``library_helpers.folder_activity_at``; both must COALESCE the
# same way or the folder tree and the file list disagree about the same file.
_FILE_ACTIVITY = func.coalesce(LibraryFile.fs_modified_at, LibraryFile.updated_at)

# ``?sort_by=<key>_{asc,desc}`` column map for ``GET /library/files`` (task 1,
# 2026-08-29 server-driven lists). ``name`` mirrors the frontend's
# ``a.print_name || a.filename`` compare (FileManagerPage.tsx) — print_name
# lives only inside the ``file_metadata`` JSON blob, never a column, so it's
# extracted the same way ``LibraryFile.is_printable`` extracts
# ``has_sliced_gcode``. ``date`` reuses ``_FILE_ACTIVITY`` above rather than
# bare ``created_at`` — same #2680 rule this file already enforces for
# folder/file activity sorting.
_LIBRARY_FILE_SORT_COLUMNS = {
    "name": func.coalesce(LibraryFile.file_metadata["print_name"].as_string(), LibraryFile.filename),
    "date": _FILE_ACTIVITY,
    "size": LibraryFile.file_size,
    "type": LibraryFile.file_type,
}


def _mtime_to_utc(st_mtime: float) -> datetime:
    """An ``os.stat`` mtime as the naive-UTC datetime the DB columns hold.

    ``st_mtime`` is epoch seconds in whatever the OS reports; every timestamp
    column here is a naive ``DateTime`` written by ``func.now()``, which is UTC.
    Storing a local-time or tz-aware value would sort correctly against itself
    and wrongly against everything else in the same column.
    """
    return datetime.fromtimestamp(st_mtime, tz=timezone.utc).replace(tzinfo=None)


# Linking a file or a folder to a product is the order desk's business as well
# (WS-13 E13 B01): beside the library right, a write that changes the links asks
# ``products:update`` through the canonical gate, before anything is written.
_products_update = require_permission(Permission.PRODUCTS_UPDATE)


async def _product_ids_of_files(db: AsyncSession, file_ids: list[int]) -> dict[int, set[int]]:
    """Each file's current product links, read off the pivot in one query."""
    links: dict[int, set[int]] = {file_id: set() for file_id in file_ids}
    if file_ids:
        rows = await db.execute(
            select(product_files.c.library_file_id, product_files.c.product_id).where(
                product_files.c.library_file_id.in_(file_ids)
            )
        )
        for file_id, product_id in rows:
            links[file_id].add(product_id)
    return links


async def _resolve_products_for_assign(db: AsyncSession, product_ids: list[int]) -> list[Product]:
    """Validate every id in ``product_ids`` exists, return the ORM rows.

    Raises 404 with the offending id list if any are missing.
    """
    if not product_ids:
        return []
    rows = (await db.execute(select(Product).where(Product.id.in_(product_ids)))).scalars().all()
    found_ids = {p.id for p in rows}
    missing = [pid for pid in product_ids if pid not in found_ids]
    if missing:
        raise HTTPException(status_code=404, detail=f"Product(s) not found: {missing}")
    return list(rows)


def _clean_3mf_metadata(obj):
    """Remove non-JSON-serializable data (bytes, internal keys) from 3MF metadata."""
    if isinstance(obj, dict):
        return {
            k: _clean_3mf_metadata(v)
            for k, v in obj.items()
            if not isinstance(v, bytes) and k not in ("_thumbnail_data", "_thumbnail_ext")
        }
    elif isinstance(obj, list):
        return [_clean_3mf_metadata(i) for i in obj if not isinstance(i, bytes)]
    elif isinstance(obj, bytes):
        return None
    return obj


def _without_print_name(metadata: dict | None) -> dict | None:
    """Drop the embedded 3MF Title (``print_name``) from library-file metadata.

    The 3MF ``<metadata name="Title">`` holds the in-app project title — the
    generic ``"Exported 3D Model"`` for a Bambu Studio "Save As", a marketing
    title for a MakerWorld download — never the filename the user saved as.
    The FileManager keys its display name, search and sort off ``print_name``
    (``print_name || filename``), so storing it makes every card show the wrong
    name (#1489). A library file's display name is its filename; only
    ``PrintArchive`` carries a real ``print_name``. Returns the input unchanged
    when there's nothing to strip; otherwise a new dict (never mutates).
    """
    if not metadata or "print_name" not in metadata:
        return metadata
    return {k: v for k, v in metadata.items() if k != "print_name"}


async def _sliced_grams(out_path: Path, reported: float) -> float:
    """A slice's grams: the produced 3MF's own slice_info first (every plate's weight), the
    slicer service's figure only when the file names none. Sidecar images before version 3
    reported a multi-colour print's first filament alone (upstream #3764)."""
    from backend.app.utils.threemf_tools import sliced_weight_grams

    return await preview_disk(sliced_weight_grams, out_path) or reported


async def _prepare_library_source(file_path: Path, filename: str):
    """One file worker contract for managed and mounted library arrivals."""
    from backend.app.services.library_file_runtime import get_library_file_runtime

    return await get_library_file_runtime().prepare(file_path, root=file_path.parent, filename=filename)


async def _publish_prepared_thumbnail(prepared) -> str | None:
    if not prepared.thumbnail:
        return None
    extension = prepared.thumbnail_ext if prepared.thumbnail_ext in {".png", ".jpg", ".jpeg", ".webp"} else ".png"
    destination = get_library_thumbnails_dir() / f"{uuid.uuid4().hex}{extension}"
    await asyncio.to_thread(destination.write_bytes, prepared.thumbnail)
    return to_relative_path(destination)


def get_library_dir() -> Path:
    """The file manager's root, ``<DATA_DIR>/library`` - its own root since
    m177, not a child of the archive (vault 60-specs/data-dir-roots-spec)."""
    library_dir = Path(app_settings.library_dir)
    library_dir.mkdir(parents=True, exist_ok=True)
    return library_dir


def get_library_files_dir() -> Path:
    """Get the directory for library files."""
    files_dir = get_library_dir() / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    return files_dir


def get_library_thumbnails_dir() -> Path:
    """Get the directory for library thumbnails."""
    thumbnails_dir = get_library_dir() / "thumbnails"
    thumbnails_dir.mkdir(parents=True, exist_ok=True)
    return thumbnails_dir


def to_relative_path(absolute_path: Path | str) -> str:
    """Convert an absolute path to a path relative to base_dir for storage."""
    if not absolute_path:
        return ""
    abs_path = Path(absolute_path)
    base_dir = Path(app_settings.base_dir)
    try:
        return str(abs_path.relative_to(base_dir))
    except ValueError:
        # Path is not under base_dir, return as-is (shouldn't happen normally)
        return str(abs_path)


def to_absolute_path(relative_path: str | None) -> Path | None:
    """Convert a relative path (from database) to an absolute path for file operations."""
    if not relative_path:
        return None
    # Handle already-absolute paths (for backwards compatibility during migration)
    path = Path(relative_path)
    if path.is_absolute():
        return path
    return (
        Path(app_settings.base_dir) / relative_path
    )  # SEC-PATH-OK: relative_path is a server-persisted LibraryFile path (uuid basename); absolute paths are short-circuited just above


def calculate_file_hash(file_path: Path) -> str:
    """Calculate SHA256 hash of a file."""
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()


def validate_print_file_upload(filename: str, content: bytes) -> None:
    """Reject obviously-unprintable uploads early so the printer doesn't see them.

    Bambu printers in network mode only parse ``.gcode.3mf`` zip
    containers — raw ``.gcode`` and corrupt / non-zip ``.3mf`` uploads
    cascade into a confusing "Printing stopped because the printer was
    unable to parse the 3mf file" rejection 30 seconds after the user
    clicks Print. The background dispatcher appends ``.3mf`` to a raw-
    gcode filename when constructing the FTP destination, which is how
    the printer ends up with a file named ``.gcode.3mf`` whose body is
    raw gcode — exactly the shape that triggers the firmware parse
    failure. Catching both classes here gives an actionable error at
    upload time (upstream Bambuddy #1401).

    Compares the filename suffix rather than ``os.path.splitext`` —
    compound extensions like ``.gcode.3mf`` show up as just ``.3mf``
    after ``splitext``; the same zip-magic-byte check fires for both
    single-``.3mf`` and ``.gcode.3mf`` uploads.

    Raises ``HTTPException(400, ...)`` with a human-readable message
    on rejection; returns ``None`` for valid (or irrelevant — e.g.
    STL, image) uploads.
    """
    lower_filename = filename.lower()
    is_3mf_upload = lower_filename.endswith(".3mf")
    is_raw_gcode_upload = lower_filename.endswith(".gcode") and not lower_filename.endswith(".gcode.3mf")

    if is_raw_gcode_upload:
        raise HTTPException(
            status_code=400,
            detail=(
                "Raw .gcode files can't be printed on Bambu printers in network mode – "
                "they need a .gcode.3mf zip container (gcode plus metadata). Re-export from "
                "your slicer and make sure the file ends in '.gcode.3mf', not just '.gcode'. "
                "If your OS hides extensions, double-check the file with the extension visible."
            ),
        )

    if is_3mf_upload and not content.startswith(b"PK\x03\x04"):
        raise HTTPException(
            status_code=400,
            detail=(
                "This .3mf file isn't a valid ZIP container. 3MF files are ZIP archives – "
                "either the file is corrupted or it's raw gcode renamed to .3mf. Re-export "
                "from your slicer using its 'Export Plate Sliced File' action."
            ),
        )


async def _held_names(db: AsyncSession, folder: LibraryFolder | None) -> frozenset[str]:
    """Names in an external folder that a library row filed in it holds, its file on the share or not.

    A row whose file vanished from the share keeps its place until a scan of the folder removes it — the scan is
    the only remover, with its guards against a share that blinked (owner, 2026-12-01). Writing a new arrival there
    would make a second row on one path, and the next scan would hand the stale row the new bytes. Only rows filed
    in this folder count: they are what scanning it can clear, so the refusal's "scan the folder" holds. No
    filesystem access here. Known limits, accepted (review r2): a row filed elsewhere that still stores a path in
    this folder, a row stored under another spelling on a case-insensitive share, a dangling link on the share, the
    data directory itself mounted as a folder, and two uploads racing between this check and the write.
    """
    if folder is None or not folder.is_external or not folder.external_path:
        return frozenset()
    paths = await db.scalars(select(LibraryFile.file_path).where(LibraryFile.folder_id == folder.id))
    return frozenset(Path(stored).name for stored in paths if stored)


def _resolve_upload_destination(
    target_folder: LibraryFolder | None, filename: str, held: frozenset[str] = frozenset()
) -> tuple[Path, bool]:
    """Resolve the on-disk destination for an uploaded file.

    Non-external target: returns ``(<library_files_dir>/<uuid><ext>, False)``.
    Writable external target: writes to ``<external_path>/<filename>``
    (preserves the real filename so the file is recognisable on the mount);
    returns ``(dest, True)``. Raises ``HTTPException`` for read-only external
    folders (403), missing/inaccessible/non-writable external paths (400), and
    filename collisions on the external mount (409). See upstream #1112 —
    previously uploads to writable external folders were silently misrouted to
    the internal library dir.
    """
    if target_folder is not None and target_folder.is_external:
        if target_folder.external_readonly:
            raise HTTPException(status_code=403, detail="Cannot upload to a read-only external folder")
        if not target_folder.external_path:
            raise HTTPException(status_code=400, detail="External folder has no configured path")
        ext_dir = Path(target_folder.external_path)
        if not ext_dir.exists() or not ext_dir.is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"External path is not accessible: {target_folder.external_path}",
            )
        if not os.access(ext_dir, os.W_OK):
            raise HTTPException(
                status_code=400,
                detail=f"External path is not writable: {target_folder.external_path}",
            )
        # Guard against path-traversal via a pathological filename — join then
        # verify the resolved destination is still inside the external dir.
        dest = (
            ext_dir / filename
        ).resolve()  # SEC-PATH-OK: dest.relative_to(ext_dir.resolve()) containment guard just below raises HTTP 400 on traversal
        try:
            dest.relative_to(ext_dir.resolve())
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid filename") from None
        if dest.exists():
            raise HTTPException(
                status_code=409,
                detail=f"A file named {filename!r} already exists in the external folder",
            )
        if dest.name in held:
            raise HTTPException(
                status_code=409,
                detail=f"A file named {filename!r} in this folder belongs to a library entry whose file is missing "
                "from the share. Scan the folder to clear it, then upload again",
            )
        return dest, True
    ext = os.path.splitext(filename)[1].lower()
    return get_library_files_dir() / f"{uuid.uuid4().hex}{ext}", False


def _unique_external_name(ext_dir: Path, filename: str, held: frozenset[str] = frozenset()) -> str:
    """``filename``, or the first free ``<stem> (n)<suffix>`` variant — free on the share and of every library row
    (``held``, :func:`_held_names`).

    Splits on the COMPOUND extension, so re-slicing ``Bidoof.3mf`` yields
    ``Bidoof (2).gcode.3mf`` rather than ``Bidoof.gcode (2).3mf``.

    ⚠️ Uploads answer a collision with a 409, which is right for a file the user
    has just chosen to send. A slice is not that: re-slicing the same source
    with different settings is routine, and by the time the name is known the
    run has already spent minutes of CPU — refusing to store it throws that
    away. Overwriting is worse still: the target is somebody's NAS and the file
    being replaced may not even be ours.
    """
    stem = filename[: -len(".gcode.3mf")] if filename.endswith(".gcode.3mf") else Path(filename).stem
    suffix = ".gcode.3mf" if filename.endswith(".gcode.3mf") else Path(filename).suffix
    candidate = filename
    counter = 2
    # ⚠️ Bounded. A directory holding 999 re-slices of one model is
    # pathological, and an unbounded loop here would hang the request on a
    # mount that lies about exists() — some SMB shares do, under contention.
    #
    # safe_join_under rather than ``ext_dir / candidate``: the filename derives
    # from a name read out of a 3MF, so even the first probe must not be able to
    # stat its way outside the mount.
    while (candidate in held or safe_join_under(ext_dir, candidate, http=False).exists()) and counter < 1000:
        candidate = f"{stem} ({counter}){suffix}"
        counter += 1
    return candidate


def _resolve_slice_destination(
    target_folder: LibraryFolder | None,
    out_filename: str,
    *,
    managed_suffix: str = ".gcode.3mf",
    held: frozenset[str] = frozenset(),
) -> tuple[Path, bool, str | None]:
    """Where a slice result should be written: ``(path, is_external, reason)``.

    ``reason`` is None on the normal paths, and otherwise names why an external
    folder could not receive the file — so the caller can say so instead of
    quietly filing it elsewhere.

    ⚠️ Slicing a file that lives on an external mount used to store the output
    in the managed library dir unconditionally, while giving the new row the
    external folder's id. The file therefore appeared in the right folder in the
    UI and never arrived on the share — the one place the user was looking, and
    the reason it could not be reproduced from the web UI at all. Uploads
    learned this in ``_resolve_upload_destination``; slicing was the last write
    path still assuming managed storage.

    ⚠️ Unlike an upload, a failure here does NOT raise. The bytes exist and cost
    real time to produce, so an unwritable target falls back to managed storage
    with a reason attached rather than discarding the slice.
    """
    managed = get_library_files_dir() / f"{uuid.uuid4().hex}{managed_suffix}"
    if target_folder is None or not target_folder.is_external:
        return managed, False, None

    if target_folder.external_readonly:
        return managed, False, "external_readonly"
    if not target_folder.external_path:
        return managed, False, "external_no_path"

    ext_dir = Path(target_folder.external_path)
    if not ext_dir.exists() or not ext_dir.is_dir():
        return managed, False, "external_unreachable"
    if not os.access(ext_dir, os.W_OK):
        return managed, False, "external_not_writable"

    try:
        dest = safe_join_under(ext_dir, _unique_external_name(ext_dir, out_filename, held), http=False)
    except PathTraversalError:
        # The name reached us from a 3MF on disk, so this is defensive rather
        # than expected — but a name that escapes the mount must land in managed
        # storage, never outside it.
        return managed, False, "external_invalid_name"
    return dest, True, None


#: The refusal of a transfer whose declaration the library's row of the same bytes contradicts.
SWAP_SOURCE_CONFLICT = (
    "The library already holds this file under a different plate-swap declaration than this archive's, so it was "
    "not saved again. The library's file was left as it is."
)


def _write_upload(path: Path, content: bytes) -> None:
    """Write an upload's bytes; a worker thread's job (``store_library_upload``), never the event loop's."""
    with open(path, "wb") as f:
        f.write(content)


#: One read of a received upload while it is copied to its staging file: memory per upload, whatever its size.
SPOOL_CHUNK_BYTES = 1024 * 1024


def spool_upload(source, target: Path) -> int:
    """Copy a received upload (a binary stream) into a staging file; returns its size. A worker thread's job.

    The library takes every upload from a file on disk (``store_library_upload``): an upload is never held whole
    in memory, whatever its size (OrcaBamDude P7, 2026-11-08: two 505 MiB connector uploads took ~1 GiB).
    """
    size = 0
    with open(target, "wb") as out:
        while chunk := source.read(SPOOL_CHUNK_BYTES):
            out.write(chunk)
            size += len(chunk)
    return size


def _file_head(path: Path) -> bytes:
    """The first bytes of a staged upload: what the magic-byte check reads (``validate_print_file_upload``)."""
    with open(path, "rb") as handle:
        return handle.read(16)


def _adopt_staged(path: Path, staged: Path) -> int:
    """Put a file an importer streamed to a staging file at its library path; returns its size.

    The staging file lies outside library storage, so this — a worker thread's job, owned by
    ``upload_writes`` like every initial write — is the only moment the import touches it. A rename
    when both are on one filesystem, a copy otherwise; the staging file is gone either way.
    A copy that fails half-way (a full disk) leaves no partial file at the library path.
    """
    size = staged.stat().st_size
    try:
        os.replace(staged, path)
    except OSError:
        try:
            shutil.copyfile(staged, path)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        staged.unlink(missing_ok=True)
    return size


def _stored_file_path(abs_path: Path, is_external: bool) -> str:
    """Produce the value to persist in ``LibraryFile.file_path``.

    External files store the absolute mount path directly (same shape as scan
    produces), so ``to_absolute_path`` round-trips through its
    ``is_absolute()`` fast path. Managed files store a path relative to
    ``base_dir`` for portability.
    """
    return str(abs_path) if is_external else to_relative_path(abs_path)


async def _free_row_name(db, folder_id: int | None, filename: str, access) -> str:
    """``filename``, or the first ``<stem> (n)<suffix>`` no active file of that folder carries that ``access`` sees.

    A managed file's name on disk is a UUID, so two rows of one folder may share a display name; a file BamDude
    generates must not add a second "jar.3mf" beside the first, which the operator could not tell apart. Only
    names the actor can see count: a "(2)" for a hidden file would tell them that file exists.
    """
    stem, suffix = Path(filename).stem, Path(filename).suffix
    in_folder = LibraryFile.folder_id.is_(None) if folder_id is None else LibraryFile.folder_id == folder_id
    taken = set(
        await db.scalars(
            select(LibraryFile.filename).where(
                LibraryFile.deleted_at.is_(None),
                in_folder,
                LibraryFile.filename.startswith(stem, autoescape=True),
                visible_clause(access),
            )
        )
    )
    candidate, counter = filename, 2
    while candidate in taken and counter < 1000:
        candidate = f"{stem} ({counter}){suffix}"
        counter += 1
    return candidate


async def _guard_ingest(db, authority, folder, *, allow_readonly: bool = False):
    from backend.app.services.domain_authority import guard

    _, principal = await guard(db, authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
    if folder is not None:
        expected = (folder.id, folder.is_external, folder.external_path)
        current = await db.scalar(
            select(LibraryFolder)
            .where(LibraryFolder.id == folder.id)
            .options(selectinload(LibraryFolder.products))
            .execution_options(populate_existing=True)
        )
        if current is None or (current.id, current.is_external, current.external_path) != expected:
            raise HTTPException(409, {"code": "destination_changed"})
        if current.is_external and current.external_readonly and not allow_readonly:
            raise HTTPException(403, "Cannot upload to a read-only external folder")
        folder = current
    return folder, principal


async def _discard_ingest_stage(file_path, thumbnail_path=None):
    def discard():
        if file_path is not None:
            file_path.unlink(missing_ok=True)
        if thumbnail_path:
            thumbnail = to_absolute_path(thumbnail_path)
            if thumbnail is not None:
                thumbnail.unlink(missing_ok=True)

    await preview_disk(discard)


async def save_3mf_bytes_to_library(
    db: AsyncSession,
    *,
    content: bytes | None,
    filename: str,
    folder: LibraryFolder | None = None,
    created_by_id: int | None = None,
    source_type: str | None = None,
    source_url: str | None = None,
    extra_metadata: dict | None = None,
    commit: bool = True,
    declared_swap: bool | None = None,
    authority=None,
    credential_snapshots=(),
    publication_check=None,
    destination: Literal["upload", "unique"] = "upload",
    swap_origin: Literal["generated"] | None = None,
    staged: Path | None = None,
) -> IngestResult:
    """Persist raw 3MF / gcode bytes as a ``LibraryFile`` row.

    ``staged`` (with ``content=None``) is a file a model import streamed to disk
    outside library storage: it is adopted instead of written, so a large file is
    never held in memory. Everything else is the same door.

    Used by automated sources that already hold the full file in memory —
    MakerWorld import (`source_type="makerworld"`, source_url=canonical URL)
    and slicer output (`source_type="sliced"`, source_url=NULL). Multipart
    uploads from the browser stay on the existing ``upload_file`` path,
    which has its own ``UploadFile``-specific plumbing.

    Returns an :class:`IngestResult`. ⚠️ **Use ``result.file``** — on a
    ``deduped`` or ``restored`` outcome it is a row this call did not create,
    and carrying on with anything else silently opts out of deduplication.

    Two independent short-circuits reach ``deduped``. ``source_url`` is the
    MakerWorld hot path: a re-import of the same plate must not download and
    repack on every click. Content is the general one, and it is separate on
    purpose — two different MakerWorld profiles can produce byte-identical 3MFs.

    ⚠️ This used to return ``(row, was_existing)``, and that flag meant two
    different things depending on which branch set it: on the URL path it meant
    "this IS the existing row", on the hash path merely "one exists somewhere",
    while a second row was created regardless. The outcome enum is the whole
    answer now.

    ``declared_swap`` is a TRANSFER's declaration (save archive to library,
    swap-source-lifecycle spec r4 §4): the bytes' known fact, never inferred
    from ``filename``. Left at ``None`` the bytes are a NEW external file and
    their basename is classified. With a declaration, a library row that
    already holds the same bytes under another one is a 409
    ``swap_source_conflict``: that row is not rewritten, and the copy written
    for the comparison is removed.

    ``destination="unique"`` is for a file BamDude generated itself (an assembled
    project): it never answers a taken name with a refusal and never overwrites.
    On a writable external folder it takes the first free ``<stem> (n).3mf`` on
    the share; a folder that cannot take it (read-only, unreachable) gets the
    file in managed storage instead, with ``IngestResult.fallback_reason`` saying
    why; in managed storage the ROW's name is made free within its folder.
    ``swap_origin="generated"`` declares such bytes False whatever they are called.
    """

    if source_url:
        # URL reuse needs no incoming bytes. This read is only a probe: it may
        # neither repair storage nor authorize the answer after a later await.
        # Like content reuse, it looks only at rows the actor may see: a hidden
        # import of the same address leaves this one to become a row of its own.
        try:
            probe = await db.scalar(
                LibraryFile.active()
                .where(
                    LibraryFile.source_url == source_url,
                    visible_clause(await read_access(db, user_id=created_by_id, authority=authority)),
                )
                .order_by(LibraryFile.id)
                .limit(1)
            )
            if probe is not None:
                await db.commit()
                folder, principal = await _guard_ingest(db, authority, folder)
                from backend.app.services.cloud_credentials import guard_snapshot

                for credential in credential_snapshots:
                    await guard_snapshot(db, credential)
                if publication_check is not None:
                    await publication_check(db, principal)
                current = await db.scalar(
                    LibraryFile.active()
                    .where(
                        LibraryFile.source_url == source_url,
                        visible_clause(await read_access(db, user_id=created_by_id, authority=authority)),
                    )
                    .order_by(LibraryFile.id)
                    .limit(1)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if current is None:
                    raise HTTPException(409, {"code": "source_changed"})
                if commit:
                    await db.commit()
                return IngestResult(file=current, outcome="deduped", superseded_name=filename)
        except BaseException:
            await db.rollback()
            raise

    file_type = detect_file_type(filename)

    fallback_reason = None
    if destination == "unique":
        file_path, is_external_upload, fallback_reason = _resolve_slice_destination(
            folder, filename, managed_suffix=Path(filename).suffix, held=await _held_names(db, folder)
        )
        if is_external_upload:
            filename = file_path.name  # the free name it got on the share
    else:
        file_path, is_external_upload = _resolve_upload_destination(folder, filename, await _held_names(db, folder))
    await db.commit()
    from backend.app.services.library_file_runtime import UploadWritesClosed, upload_writes

    ensure_library_file_service_ready()  # before the first byte: a refused file leaves nothing behind
    try:
        if staged is not None:
            content_size = await upload_writes.run(_adopt_staged, file_path, staged)
        else:
            await upload_writes.run(_write_upload, file_path, content)
            content_size = len(content)
    except UploadWritesClosed as exc:
        raise HTTPException(503, UPLOADS_CLOSED) from exc

    from backend.app.services.library_file_runtime import get_library_file_runtime

    try:
        file_hash = (await get_library_file_runtime().hash(file_path, root=file_path.parent))["digest"]
    except BaseException:
        await db.rollback()
        if not is_external_upload:
            # Managed storage: a UUID path only this upload wrote. On a share the path may hold another
            # process's file by the time the hash fails, so it is left there — a file on the share, which the
            # next scan reads like any other.
            await _discard_ingest_stage(file_path)
        raise

    try:
        prepared = await _prepare_library_source(file_path, filename)
        metadata: dict = prepared.metadata
        thumbnail_path = await _publish_prepared_thumbnail(prepared)

    except BaseException:
        await db.rollback()
        await _discard_ingest_stage(file_path)
        raise

    from backend.app.services.library_ingest import prepare_reuse

    try:
        presence = await prepare_reuse(
            db, content_hash=file_hash, access=await read_access(db, user_id=created_by_id, authority=authority)
        )
        folder, principal = await _guard_ingest(db, authority, folder, allow_readonly=destination == "unique")
        if principal is not None:
            created_by_id = principal.user.id
        from backend.app.services.cloud_credentials import guard_snapshot

        for credential in credential_snapshots:
            await guard_snapshot(db, credential)
        if publication_check is not None:
            await publication_check(db, principal)
        access = await read_access(db, user_id=created_by_id, authority=authority)
        if source_url:
            existing_by_url = await db.scalar(
                LibraryFile.active()
                .where(LibraryFile.source_url == source_url, visible_clause(access))
                .order_by(LibraryFile.id)
                .limit(1)
            )
            if existing_by_url is not None:
                if commit:
                    await db.commit()
                await _discard_ingest_stage(file_path, thumbnail_path)
                return IngestResult(file=existing_by_url, outcome="deduped", superseded_name=filename)
    except BaseException:
        await db.rollback()
        await _discard_ingest_stage(file_path, thumbnail_path)
        raise

    # The content decision, before any row is built. ``find_reusable_row`` is the
    # one place that answers it; this function used to answer it itself, as a
    # boolean the caller was invited to render as a badge while a second row was
    # created anyway.
    try:
        reusable = await find_reusable_row(
            db,
            content_hash=file_hash,
            access=access,
            presence=presence,
        )
    except BaseException:
        await db.rollback()
        await _discard_ingest_stage(file_path, thumbnail_path)
        raise
    if reusable is not None:
        existing, present = reusable
        if declared_swap is not None and swap_compatibility.library_fact(existing) is not declared_swap:
            # A transfer says what these bytes declare, and the library holds them
            # under the other answer. Neither is rewritten into the other: the
            # existing row stays as it is — not re-pointed either — and our copy goes.
            file_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=409,
                detail={"error": "swap_source_conflict", "message": SWAP_SOURCE_CONFLICT},
            )
        if present:
            # ⚠️ Our bytes are redundant and already written — delete them, or a
            # deduplication feature becomes an orphan-file generator.
            if commit:
                await db.commit()
            await _discard_ingest_stage(file_path, thumbnail_path)
            return IngestResult(file=existing, outcome="deduped", superseded_name=filename)
        # The row is missing only its BYTES, and we are holding them. Re-pointing
        # keeps its name, folder, notes, tags, products and print history; the
        # hash matched, so the content is identical — a restore, not a swap.
        existing.file_path = _stored_file_path(file_path, False)
        existing.file_size = content_size
        existing.fs_modified_at = None
        if commit:
            await db.commit()
            await db.refresh(existing)
        await _discard_ingest_stage(None, thumbnail_path)
        return IngestResult(file=existing, outcome="restored", superseded_name=filename)

    if extra_metadata:
        metadata = {**metadata, **extra_metadata}

    if swap_origin == "generated":
        swap_compatible, origin = False, "generated"  # we wrote these bytes: no swap sequence, whatever the name
    elif declared_swap is not None:
        swap_compatible, origin = declared_swap, "transferred"
    else:
        swap_compatible, origin = swap_compatibility.classify_external_name(filename), "classifier"
    if destination == "unique" and not is_external_upload:
        try:
            filename = await _free_row_name(db, folder.id if folder is not None else None, filename, access)
        except BaseException:
            await db.rollback()
            await _discard_ingest_stage(file_path, thumbnail_path)
            raise

    library_file = LibraryFile(
        folder_id=folder.id if folder is not None else None,
        is_external=is_external_upload,
        filename=filename,
        file_path=_stored_file_path(file_path, is_external_upload),
        file_type=file_type,
        skip_objects_supported=skip_objects_supported_from_metadata(metadata or None),
        file_size=content_size,
        file_hash=file_hash,
        thumbnail_path=thumbnail_path,
        file_metadata=_without_print_name(metadata) or None,
        created_by_id=created_by_id,
        source_type=source_type,
        source_url=source_url,
    )
    swap_compatibility.declare_ingest(library_file, swap_compatible, origin=origin)
    db.add(library_file)
    await db.flush()
    # After the flush, never in the constructor: the system-tag associations key
    # off ``library_file.id``. Writes the ``file_tags`` cache too — one writer.
    await sync_system_tags(db, library_file)
    # Inherit the folder's products + plant matching plate rows. Caller is
    # responsible for ``selectinload(LibraryFolder.products)`` on the
    # passed folder so this doesn't trip async lazy-load.
    await inherit_folder_products(db, library_file, folder)
    if commit:
        await db.commit()
        await db.refresh(library_file)

    return IngestResult(file=library_file, outcome="created", fallback_reason=fallback_reason)


class _MoveSkip(Exception):
    """Signalled by ``_move_file_bytes`` to skip a file with a user-visible reason.

    Carries an optional ``code`` for machine-friendly grouping (the front-end
    can localise it) and a fallback English ``reason`` for logs.
    """

    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def _resolve_source_disk_path(file: LibraryFile) -> Path | None:
    """Return the absolute on-disk path for an existing LibraryFile, or None
    if it can't be located (legacy DB row, deleted file, etc.)."""
    if file.is_external:
        return Path(file.file_path) if file.file_path else None
    return to_absolute_path(file.file_path)


def _move_file_bytes(file: LibraryFile, target_folder: LibraryFolder | None, held: frozenset[str] = frozenset()) -> str:
    """Physically relocate ``file``'s bytes to match ``target_folder``.

    Used by the move endpoint when source/target straddle the
    managed↔external boundary (upstream #1112 follow-up — the prior
    implementation updated the DB row's ``folder_id`` but never moved the
    bytes, so a file moved to an external SMB folder showed up in the UI but
    not on the NAS).

    Returns the new ``file_path`` value to persist (relative for managed
    targets, absolute for external targets — matches the upload + scan paths).
    Raises ``_MoveSkip`` for any condition that would make the move unsafe
    (target unwritable, filename collision, source missing).

    Copy-then-unlink ordering: a partial copy followed by a failed unlink
    leaves both source and dest on disk — safer than the symmetric "rename or
    move" which would lose the source if the target write didn't complete on a
    flaky mount. The DB row stays pointed at the source until the caller
    commits the new ``file_path``.
    """
    src = _resolve_source_disk_path(file)
    if not src or not src.exists():
        raise _MoveSkip("source_missing", "source file missing on disk")

    target_is_external = target_folder is not None and target_folder.is_external

    if target_is_external:
        if target_folder.external_readonly:
            raise _MoveSkip("target_readonly", "target external folder is read-only")
        if not target_folder.external_path:
            raise _MoveSkip("target_misconfigured", "target external folder has no path")
        ext_dir = Path(target_folder.external_path)
        if not ext_dir.exists() or not ext_dir.is_dir():
            raise _MoveSkip("target_inaccessible", f"target path not accessible: {ext_dir}")
        if not os.access(ext_dir, os.W_OK):
            raise _MoveSkip("target_unwritable", f"target path not writable: {ext_dir}")
        dest = (ext_dir / file.filename).resolve()
        try:
            dest.relative_to(ext_dir.resolve())
        except ValueError:
            raise _MoveSkip("invalid_filename", f"unsafe filename: {file.filename!r}") from None
        if dest.exists():
            raise _MoveSkip("name_collision", f"a file named {file.filename!r} already exists in target")
        if dest.name in held:
            # A row whose file vanished from the share still holds this place until a scan clears it.
            raise _MoveSkip(
                "name_collision",
                f"a library entry whose file is missing from the share holds {file.filename!r}; scan the folder",
            )
        try:
            shutil.copy2(src, dest)
        except OSError as e:
            with contextlib.suppress(OSError):
                dest.unlink(missing_ok=True)
            raise _MoveSkip("copy_failed", f"copy failed: {e}") from e
    else:
        # → managed (root or non-external folder): generate a fresh UUID
        # filename in the internal store so we don't collide with another file
        # that happens to share ``filename``.
        ext = src.suffix.lower()
        dest = get_library_files_dir() / f"{uuid.uuid4().hex}{ext}"
        try:
            shutil.copy2(src, dest)
        except OSError as e:
            with contextlib.suppress(OSError):
                dest.unlink(missing_ok=True)
            raise _MoveSkip("copy_failed", f"copy failed: {e}") from e

    # Copy succeeded — unlink the original. Failure here leaves an orphan on
    # disk but the DB row is consistent against the new dest.
    try:
        src.unlink(missing_ok=True)
    except OSError as e:
        logger.warning(
            "Move: copied %s -> %s but couldn't remove source: %s",
            src,
            dest,
            e,
        )

    return _stored_file_path(dest, is_external=target_is_external)


def extract_gcode_thumbnail(file_path: Path) -> bytes | None:
    """Extract embedded thumbnail from gcode file.

    Supports PrusaSlicer/BambuStudio format:
    ; thumbnail begin WxH SIZE
    ; base64data...
    ; thumbnail end
    """
    try:
        thumbnail_data = None
        in_thumbnail = False
        thumbnail_lines = []
        best_size = 0

        with open(file_path, errors="ignore") as f:
            # Only read first 50KB for performance (thumbnails are at the start)
            content = f.read(50000)

        for line in content.split("\n"):
            line = line.strip()

            # Check for thumbnail start
            if line.startswith("; thumbnail begin"):
                in_thumbnail = True
                thumbnail_lines = []
                # Parse dimensions: "; thumbnail begin 300x300 12345"
                match = re.search(r"(\d+)x(\d+)", line)
                if match:
                    width = int(match.group(1))
                    # Prefer larger thumbnails (up to 300px)
                    if width > best_size and width <= 300:
                        best_size = width
                continue

            # Check for thumbnail end
            if line.startswith("; thumbnail end"):
                if in_thumbnail and thumbnail_lines:
                    try:
                        # Decode the base64 data
                        b64_data = "".join(thumbnail_lines)
                        decoded = base64.b64decode(b64_data)
                        # Only keep if this is the best size or first valid thumbnail
                        if thumbnail_data is None or best_size > 0:
                            thumbnail_data = decoded
                    except (binascii.Error, ValueError):
                        pass  # Skip thumbnail with invalid base64 data
                in_thumbnail = False
                thumbnail_lines = []
                continue

            # Collect thumbnail data
            if in_thumbnail and line.startswith(";"):
                # Remove the leading "; " or ";"
                data_line = line[1:].strip()
                if data_line:
                    thumbnail_lines.append(data_line)

        return thumbnail_data
    except Exception as e:
        logger.warning("Failed to extract gcode thumbnail: %s", e)
        return None


def create_image_thumbnail(file_path: Path, thumbnails_dir: Path, max_size: int = 256) -> str | None:
    """Create a thumbnail from an image file.

    For small images, copies directly. For larger images, resizes.
    Returns the thumbnail path or None on failure.
    """
    try:
        from PIL import Image

        thumb_filename = f"{uuid.uuid4().hex}.png"
        thumb_path = (
            thumbnails_dir / thumb_filename
        )  # SEC-PATH-OK: thumb_filename is a server-generated uuid4().hex + parsed extension

        with Image.open(file_path) as img:
            # Convert to RGB if necessary (for PNG with transparency, etc.)
            if img.mode in ("RGBA", "LA", "P"):
                # Create white background for transparency
                background = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                background.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")

            # Resize if larger than max_size
            if img.width > max_size or img.height > max_size:
                img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)

            img.save(thumb_path, "PNG", optimize=True)

        return str(thumb_path)
    except ImportError:
        # PIL not installed, just copy the file if it's small enough
        logger.warning("PIL not installed, copying image as thumbnail")
        try:
            file_size = file_path.stat().st_size
            if file_size < 500000:  # Less than 500KB
                thumb_filename = f"{uuid.uuid4().hex}{file_path.suffix}"
                thumb_path = (
                    thumbnails_dir / thumb_filename
                )  # SEC-PATH-OK: thumb_filename is a server-generated uuid4().hex + parsed extension
                shutil.copy2(file_path, thumb_path)
                return str(thumb_path)
        except OSError:
            pass  # File inaccessible; fall through to return None
        return None
    except Exception as e:
        logger.warning("Failed to create image thumbnail: %s", e)
        return None


# Supported image extensions for thumbnails
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}


# ============ Folder Endpoints ============


@router.get("/folders", response_model=list[FolderTreeItem])
@router.get("/folders/", response_model=list[FolderTreeItem])
async def list_folders(
    response: Response,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Get the folders the caller sees as a tree structure (N56), each with what the
    caller may do to it."""
    counted = _files_visible_to(*auth_result)
    actor = FolderActor(*auth_result)
    rights = _folder_rights(actor.user)
    index = await _folder_index_for(db, actor, rights)
    visible = visible_folder_ids(index, actor)
    # Prevent browser caching of folder list
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"

    # Load products via M2M selectinload (one extra IN-list query
    # rather than per-folder lazy fetch).
    result = await db.execute(
        select(LibraryFolder).options(selectinload(LibraryFolder.products)).order_by(LibraryFolder.name)
    )
    folders_orm = [folder for folder in result.scalars().all() if visible is None or folder.id in visible]

    # Files each folder HAS — the trash excluded.
    #
    # ⚠️ ``deleted_at`` is what "in the bin" means here: the row stays, the
    # bytes stay, and the file can be restored, so the count has to exclude it
    # explicitly rather than relying on the row being gone. Without this a
    # folder emptied into the trash still read its old number and never reached
    # zero, disagreeing with what opening it showed.
    #
    # ⚠️ The two other endpoints that report this number already filtered it,
    # and so did the activity query below — whose comment claimed to share this
    # one's WHERE clause. Keep all four together.
    file_counts_result = await db.execute(
        select(LibraryFile.folder_id, func.count(LibraryFile.id))
        .where(LibraryFile.folder_id.isnot(None), LibraryFile.deleted_at.is_(None), counted)
        .group_by(LibraryFile.folder_id)
    )
    file_counts = dict(file_counts_result.all())

    # Latest immediate-child file activity per folder (#1770). Sibling of the
    # file_counts subquery — same WHERE clause, MAX() instead of COUNT(id).
    # Descendants are folded in afterwards, over the linked tree (#2680).
    latest_file_activity_result = await db.execute(
        select(LibraryFile.folder_id, func.max(_FILE_ACTIVITY))
        .where(LibraryFile.folder_id.isnot(None), LibraryFile.deleted_at.is_(None), counted)
        .group_by(LibraryFile.folder_id)
    )
    latest_file_activity = dict(latest_file_activity_result.all())

    # Build tree structure
    folder_map = {}
    root_folders = []

    for folder in folders_orm:
        latest_activity_at = folder_activity_at(folder, latest_file_activity.get(folder.id))
        folder_item = FolderTreeItem(
            id=folder.id,
            name=folder.name,
            parent_id=folder.parent_id,
            products=_product_refs(folder.products),
            is_external=folder.is_external,
            external_path=folder.external_path,
            external_readonly=folder.external_readonly,
            file_count=file_counts.get(folder.id, 0),
            latest_activity_at=latest_activity_at,
            children=[],
            **_access_fields(index, folder, actor, rights),
        )
        folder_map[folder.id] = folder_item

    # Link children to parents
    for folder in folders_orm:
        folder_item = folder_map[folder.id]
        if folder.parent_id is None:
            root_folders.append(folder_item)
        elif folder.parent_id in folder_map:
            folder_map[folder.parent_id].children.append(folder_item)

    # Fold the whole subtree into each folder's activity (#2680). #1770 stopped
    # at immediate children, which reads as "this folder has not been touched in
    # months" for a parent whose files all live one level down — the normal shape
    # of an imported model, and the normal shape of an external mount.
    #
    # Iterative post-order rather than recursion: an external folder is a
    # user-supplied mount point, so its depth is whatever the filesystem says,
    # and a scan of a deep tree must not depend on the interpreter's stack limit.
    for root in root_folders:
        stack: list[tuple[FolderTreeItem, bool]] = [(root, False)]
        while stack:
            node, children_done = stack.pop()
            if not children_done:
                stack.append((node, True))
                stack.extend((child, False) for child in node.children)
                continue
            for child in node.children:
                if child.latest_activity_at is None:
                    continue
                if node.latest_activity_at is None or child.latest_activity_at > node.latest_activity_at:
                    node.latest_activity_at = child.latest_activity_at

    return root_folders


@router.get("/folders/by-product/{product_id}", response_model=list[FolderResponse])
async def get_folders_by_product(
    product_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Get the folders linked to a specific product (via the M2M pivot) that the
    caller sees (N56)."""
    counted = _files_visible_to(*auth_result)
    actor = FolderActor(*auth_result)
    rights = _folder_rights(actor.user)
    index = await _folder_index_for(db, actor, rights)
    visible = visible_folder_ids(index, actor)
    result = await db.execute(
        select(LibraryFolder)
        .join(product_folders, product_folders.c.library_folder_id == LibraryFolder.id)
        .where(product_folders.c.product_id == product_id)
        .options(selectinload(LibraryFolder.products))
        .order_by(LibraryFolder.name)
    )
    folders_orm = [f for f in result.scalars().unique().all() if visible is None or f.id in visible]

    folders = []
    for folder in folders_orm:
        # Get file count + latest file activity (#1770) in one trip
        agg_result = await db.execute(
            select(
                func.count(LibraryFile.id),
                func.max(_FILE_ACTIVITY),
            ).where(
                LibraryFile.folder_id == folder.id,
                LibraryFile.deleted_at.is_(None),
                counted,
            )
        )
        file_count, latest_file = agg_result.one()
        file_count = file_count or 0
        latest_activity_at = folder_activity_at(folder, latest_file)

        folders.append(
            FolderResponse(
                id=folder.id,
                name=folder.name,
                parent_id=folder.parent_id,
                products=_product_refs(folder.products),
                is_external=folder.is_external,
                external_path=folder.external_path,
                external_readonly=folder.external_readonly,
                external_show_hidden=folder.external_show_hidden,
                file_count=file_count,
                latest_activity_at=latest_activity_at,
                created_at=folder.created_at,
                updated_at=folder.updated_at,
                **_access_fields(index, folder, actor, rights),
            )
        )

    return folders


@router.post("/folders", response_model=FolderResponse)
@router.post("/folders/", response_model=FolderResponse)
async def create_folder(
    data: FolderCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Create a new folder, owned by whoever makes it (N56) — inside a folder they may
    write to; under an external parent it is the share's, shared and ownerless."""
    # A folder born linked to products asks ``products:update`` too (WS-13 E13 B01) —
    # first, and the products are read before anything is made (LIB-02): inside an
    # external parent the folder is a directory on the share, and a refusal after the
    # ``mkdir`` would leave one behind that no row describes.
    if data.product_ids:
        await creds.check(_products_update)
    product_rows = await _resolve_products_for_assign(db, data.product_ids)
    actor = await request_actor(request, db, current_user)
    parent: LibraryFolder | None = None
    # Verify parent exists if specified, and that the actor may add to it (N56)
    if data.parent_id is not None:
        parent = await get_writable_folder(db, data.parent_id, actor, missing="Parent folder not found")
        # The freshly linked external is AUTO-SELECTED, so "New folder" right after
        # linking lands here (measured live 2026-08-28).
        if parent.is_external:
            folder = await make_external_subfolder(parent, data.name)
            folder.products = product_rows
            db.add(folder)
            await db.commit()
            access = await _folder_access(db, folder, actor)
            return FolderResponse(
                **access,
                id=folder.id,
                name=folder.name,
                parent_id=folder.parent_id,
                products=_product_refs(folder.products),
                is_external=True,
                external_path=folder.external_path,
                external_readonly=folder.external_readonly,
                external_show_hidden=folder.external_show_hidden,
                file_count=0,
                latest_activity_at=folder_activity_at(folder),
                created_at=folder.created_at,
                updated_at=folder.updated_at,
            )

    owner_id, shared = new_folder_owner(parent, actor)
    folder = LibraryFolder(
        name=data.name,
        parent_id=data.parent_id,
        created_by_id=owner_id,
        shared=shared,
    )
    # A brand-new folder has no files yet, so there is nothing for the sync to
    # mirror: only ``product_folders`` is written, and the ORM owns that side.
    folder.products = product_rows
    db.add(folder)
    await db.commit()
    # Avoid db.refresh on the M2M relationship — async refresh of a
    # relationship attribute trips MissingGreenlet under FastAPI's
    # request loop. We've set ``folder.products`` explicitly above and
    # the session is configured with ``expire_on_commit=False``, so the
    # in-session list is the authoritative final state.
    access = await _folder_access(db, folder, actor)

    return FolderResponse(
        **access,
        id=folder.id,
        name=folder.name,
        parent_id=folder.parent_id,
        products=_product_refs(folder.products),
        is_external=folder.is_external,
        external_path=folder.external_path,
        external_readonly=folder.external_readonly,
        external_show_hidden=folder.external_show_hidden,
        file_count=0,
        # New folder has no files yet — the helper falls back to the folder's
        # own timestamp, matching the list-route semantics (#1770).
        latest_activity_at=folder_activity_at(folder),
        created_at=folder.created_at,
        updated_at=folder.updated_at,
    )


@router.get("/folders/{folder_id}", response_model=FolderResponse)
async def get_folder(
    folder_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Get a folder by ID; a folder the caller does not see is 404 (N56)."""
    counted = _files_visible_to(*auth_result)
    actor = FolderActor(*auth_result)
    await get_visible_folder(db, folder_id, actor)
    result = await db.execute(
        select(LibraryFolder).options(selectinload(LibraryFolder.products)).where(LibraryFolder.id == folder_id)
    )
    folder = result.scalar_one_or_none()

    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")

    # Get file count + latest file activity (#1770) in one trip
    agg_result = await db.execute(
        select(
            func.count(LibraryFile.id),
            func.max(_FILE_ACTIVITY),
        ).where(
            LibraryFile.folder_id == folder_id,
            LibraryFile.deleted_at.is_(None),
            counted,
        )
    )
    file_count, latest_file = agg_result.one()
    file_count = file_count or 0
    latest_activity_at = folder_activity_at(folder, latest_file)

    return FolderResponse(
        id=folder.id,
        name=folder.name,
        parent_id=folder.parent_id,
        products=_product_refs(folder.products),
        is_external=folder.is_external,
        external_path=folder.external_path,
        external_readonly=folder.external_readonly,
        external_show_hidden=folder.external_show_hidden,
        file_count=file_count,
        latest_activity_at=latest_activity_at,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
        **await _folder_access(db, folder, actor),
    )


_README_BYTES_CAP = 512 * 1024  # 512 KiB — model descriptions don't need more
_README_PREFERRED_STEMS = ("readme", "description")


@router.get("/folders/{folder_id}/readme", response_model=FolderReadmeResponse)
async def get_folder_readme(
    folder_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Return the first markdown description file for a folder (#1268).

    Picks ``README.md`` / ``readme.md`` / ``description.md`` first (any case),
    otherwise the alphabetically-first ``*.md`` in the folder. 404 when no
    markdown file is present so the FE can hide the side panel.
    """
    user, can_read_all = auth_result

    # A folder the caller does not see is 404, like a missing one (N56).
    await get_visible_folder(db, folder_id, FolderActor(user, can_read_all))

    query = LibraryFile.active().where(
        LibraryFile.folder_id == folder_id,
        func.lower(LibraryFile.filename).like("%.md"),
    )
    if user is not None and not can_read_all:
        query = query.where(owner_scope_clause(user.id))
    result = await db.execute(query)
    candidates = result.scalars().all()
    if not candidates:
        raise HTTPException(status_code=404, detail="No markdown description in folder")

    def sort_key(f: LibraryFile) -> tuple[int, str]:
        stem = os.path.splitext(f.filename.lower())[0]
        try:
            return (_README_PREFERRED_STEMS.index(stem), f.filename.lower())
        except ValueError:
            return (len(_README_PREFERRED_STEMS), f.filename.lower())

    pick = sorted(candidates, key=sort_key)[0]

    abs_path = to_absolute_path(pick.file_path)
    if not abs_path or not abs_path.exists():
        raise HTTPException(status_code=404, detail="Markdown file missing on disk")

    try:
        raw = abs_path.read_bytes()
    except OSError as e:
        logger.warning("Folder readme read failed for %s: %s", abs_path, e)
        raise HTTPException(status_code=500, detail="Could not read markdown file") from None

    truncated = len(raw) > _README_BYTES_CAP
    if truncated:
        raw = raw[:_README_BYTES_CAP]
    # `errors="replace"` so a single bad byte never blanks the panel.
    content = raw.decode("utf-8", errors="replace")

    return FolderReadmeResponse(filename=pick.filename, content=content, truncated=truncated)


@router.put("/folders/{folder_id}", response_model=FolderResponse)
async def update_folder(
    folder_id: int,
    data: FolderUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_UPDATE_ALL,
            Permission.LIBRARY_UPDATE_OWN,
        )
    ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Update a folder.

    ``library:update_all`` changes any folder. With ``library:update_own`` the owner
    renames their folder, moves it into a folder they may write to and shares it
    (N56, owner decision D3); a product link stays ``library:update_all``'s. An
    external folder is always shared.
    """
    editor, can_modify_all = auth_result
    # ``library:update_all`` reaches every folder, seen or not; everyone else only one
    # they see — another is 404, like a missing one.
    actor = await request_actor(request, db, editor)
    if not can_modify_all:
        await get_visible_folder(db, folder_id, actor)
    # Eager-load products up front so the response build at the end
    # doesn't trigger a lazy fetch outside the async context.
    result = await db.execute(
        select(LibraryFolder).options(selectinload(LibraryFolder.products)).where(LibraryFolder.id == folder_id)
    )
    folder = result.scalar_one_or_none()

    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")

    products_change = data.product_ids is not None and set(data.product_ids) != {p.id for p in folder.products}
    renaming = data.name is not None and data.name != folder.name
    moving_asked = data.parent_id is not None and (data.parent_id or None) != folder.parent_id
    sharing = data.shared is not None and data.shared != bool(folder.shared)
    if sharing and folder.is_external:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "folder_external_shared",
                "message": "An external folder is always shared.",
            },
        )
    if not can_modify_all:
        if products_change:
            raise HTTPException(status_code=403, detail="Linking folders to products requires library:update_all")
        if (renaming or moving_asked) and not can_rename_folder(folder, editor, modify_all=False):
            raise HTTPException(status_code=403, detail="Only the folder's owner can rename or move it")
        if sharing and not can_share_folder(folder, editor, modify_all=False):
            raise HTTPException(status_code=403, detail="Only the folder's owner can share it")
        if moving_asked and data.parent_id:
            # The new parent: one the editor may add to — 404 unseen (the same answer
            # as a missing parent below), 403 only seen.
            try:
                await get_writable_folder(db, data.parent_id, actor)
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                raise HTTPException(
                    status_code=404,
                    detail={"error": "folder_parent_not_found", "message": "Parent folder not found"},
                ) from None

    # An explicit product list that CHANGES the folder's set asks ``products:update`` too
    # (WS-13 E13 B01, LIB-03), before any field is written; the same set is library work.
    if products_change:
        await creds.check(_products_update)

    # Every check before the first field is written (G11 U3, upstream #3306).
    moving = False
    new_parent_id: int | None = None
    if data.parent_id is not None:
        new_parent_id = data.parent_id or None  # 0 means the root
        # ⚠️ A move is a read-decide-write over the WHOLE tree: two opposite moves
        # (A under B, B under A) each pass a cycle check that read before the
        # other wrote, and both folders then vanish from the tree. So the writer
        # is taken first — SQLite's single write lock, on PostgreSQL every folder
        # row in id order (NO KEY: an upload into a folder is not held up) — and
        # the folder and its would-be ancestors are read only after it.
        await take_write_lock(db, LibraryFolder.__table__, folder_id)
        await db.execute(select(LibraryFolder.id).order_by(LibraryFolder.id).with_for_update(key_share=True))
        await db.refresh(folder, attribute_names=["name", "parent_id", "is_external"])
        # The parent it already has is no move: a client may send the whole form back.
        moving = new_parent_id != folder.parent_id

    if moving:
        # An external folder is a directory of its share: the scanner walks
        # ``parent_id`` down from the mount point, so a subfolder moved out is
        # filed a second time by the next scan, and a mount point is placed by
        # mounting it.
        if folder.is_external:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "folder_external_fixed",
                    "message": "An external folder and its subfolders cannot be moved.",
                },
            )
        if new_parent_id == folder_id:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "folder_own_subtree",
                    "message": "A folder cannot be moved into itself or one of its subfolders.",
                },
            )
        if new_parent_id is not None:
            parent_row = (
                await db.execute(
                    select(LibraryFolder.parent_id, LibraryFolder.is_external).where(LibraryFolder.id == new_parent_id)
                )
            ).first()
            if parent_row is None:
                raise HTTPException(
                    status_code=404,
                    detail={"error": "folder_parent_not_found", "message": "Parent folder not found"},
                )
            # A row under an external folder must be a real directory there
            # (``create_folder`` makes one); a moved row would be a phantom.
            if parent_row.is_external:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": "folder_parent_external",
                        "message": "A folder cannot be moved into an external folder.",
                    },
                )
            seen = {new_parent_id}
            current_id = parent_row.parent_id
            while current_id is not None and current_id not in seen:
                if current_id == folder_id:
                    raise HTTPException(
                        status_code=400,
                        detail={
                            "error": "folder_own_subtree",
                            "message": "A folder cannot be moved into itself or one of its subfolders.",
                        },
                    )
                seen.add(current_id)
                parent_result = await db.execute(select(LibraryFolder.parent_id).where(LibraryFolder.id == current_id))
                current_id = parent_result.scalar()

    if data.name is not None and data.name != folder.name and folder.is_external and folder.parent_id is not None:
        # The scanner knows a subfolder of a share by its PATH; a new name here
        # would change the row alone and the tree would name a directory the
        # share does not have. A mount point's name is only our label for it.
        under_external = await db.scalar(select(LibraryFolder.is_external).where(LibraryFolder.id == folder.parent_id))
        if under_external:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "folder_external_rename",
                    "message": "A subfolder of an external folder cannot be renamed here. "
                    "Rename the directory itself and scan the folder again.",
                },
            )

    if data.name is not None:
        folder.name = data.name

    if sharing:
        folder.shared = data.shared

    if moving:
        folder.parent_id = new_parent_id

    # Replace the folder's product list AND cascade it to every child file, so
    # that linking a folder to a product backfills the file→product pivot for
    # each file it contains. ``apply_folder_products`` owns all three sides —
    # the folder's own link, the children's, and the plates — precisely so this
    # route cannot write half of them (see its docstring on ordering).
    if data.product_ids is not None:
        try:
            await apply_folder_products(db, folder_id=folder_id, product_ids=data.product_ids)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e)) from None

    await db.commit()

    # Re-fetch with selectinload after commit. Even with
    # ``expire_on_commit=False``, accessing ``server_default`` columns
    # like ``updated_at`` after a SQLAlchemy-tracked UPDATE expires
    # those attributes via ``populate_existing``, which then tries to
    # lazy-load outside the greenlet under FastAPI's request loop —
    # MissingGreenlet. A fresh select with eager products avoids the
    # stale-attribute trap entirely.
    refreshed = (
        await db.execute(
            select(LibraryFolder).options(selectinload(LibraryFolder.products)).where(LibraryFolder.id == folder_id)
        )
    ).scalar_one()

    # Get file count + latest file activity (#1770) in one trip — of the files
    # the editor may see, as every other folder answer counts them.
    counted = _files_visible_to(editor, editor is None or editor.has_permission(Permission.LIBRARY_READ_ALL.value))
    agg_result = await db.execute(
        select(
            func.count(LibraryFile.id),
            func.max(_FILE_ACTIVITY),
        ).where(
            LibraryFile.folder_id == folder_id,
            LibraryFile.deleted_at.is_(None),
            counted,
        )
    )
    file_count, latest_file = agg_result.one()
    file_count = file_count or 0
    latest_activity_at = folder_activity_at(refreshed, latest_file)

    return FolderResponse(
        id=refreshed.id,
        name=refreshed.name,
        parent_id=refreshed.parent_id,
        products=_product_refs(refreshed.products),
        is_external=refreshed.is_external,
        external_path=refreshed.external_path,
        external_readonly=refreshed.external_readonly,
        external_show_hidden=refreshed.external_show_hidden,
        file_count=file_count,
        latest_activity_at=latest_activity_at,
        created_at=refreshed.created_at,
        updated_at=refreshed.updated_at,
        **await _folder_access(db, refreshed, actor),
    )


async def _restricted_folder_delete_blocker(db: AsyncSession, folder: LibraryFolder, user: User | None) -> str | None:
    """Why a ``library:delete_own`` user may NOT delete this folder, or None if they may
    — ``library_folder_access.folder_delete_blocker`` (N56, #1781) over a fresh index.

    ⚡ Ours diverges from upstream: a folder's filing link is the ``product_folders``
    pivot, not a column, so "linked" is asked of the pivot, for the whole subtree.
    """
    return folder_delete_blocker(await load_folder_index(db), folder, user, delete_all=False)


@router.delete("/folders/{folder_id}")
async def delete_folder(
    folder_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_DELETE_ALL,
            Permission.LIBRARY_DELETE_OWN,
        )
    ),
):
    """Delete a folder and all its contents (cascade).

    ``library:delete_all`` deletes any folder. With ``library:delete_own`` the owner
    deletes their folder when everything in it — folders and files, trashed ones
    too — is theirs, not external and not linked to a product (N56); a folder
    without an owner only when it is truly empty (#1781). A folder the caller does
    not see is 404. See ``library_folder_access.folder_delete_blocker``.
    """
    from backend.app.services.library_delete_cleanup import finish
    from backend.app.services.library_delete_scope import (
        changed,
        guard_delete_actor,
        library_delete_scope,
        selected_files,
    )

    proofs, folders = await selected_files(db, folder_ids=[folder_id])
    try:
        async with library_delete_scope(
            db, proofs, first=lambda session: guard_delete_actor(session, auth_result), folder_proofs=folders
        ):
            fresh, fresh_folders = await selected_files(db, folder_ids=[folder_id])
            if fresh != proofs or fresh_folders != folders:
                raise changed()
            result = await db.execute(select(LibraryFolder).where(LibraryFolder.id == folder_id))
            folder = result.scalar_one_or_none()

            if not folder:
                raise HTTPException(status_code=404, detail="Folder not found")

            user, can_modify_all = auth_result
            if not can_modify_all:
                sees_all = user is not None and user.has_permission(Permission.LIBRARY_READ_ALL.value)
                await get_visible_folder(db, folder_id, FolderActor(user, sees_all))
                blocker = await _restricted_folder_delete_blocker(db, folder, user)
                if blocker:
                    raise HTTPException(status_code=403, detail=blocker)

            await _trash_folder_contents(db, folder_id)

            # The folder row itself goes; folders have no trash of their own. Its files
            # were detached above, so the CASCADE has nothing left to take.
            from backend.app.services.content_delete_rows import folder_rows

            await folder_rows(db, [proof.id for proof in folders])
            await db.delete(folder)
            await db.commit()

            return {"status": "success", "message": "Folder deleted"}
    finally:
        await finish(db)


async def _trash_folder_contents(db: AsyncSession, folder_id: int) -> int:
    """Send every file in a folder tree to the trash. Returns how many.

    Depth first, and it must run BEFORE the folder row is deleted:
    ``library_files.folder_id`` is ``ON DELETE CASCADE``, so a file trashed
    while still attached would be deleted along with its folder and the trip to
    the trash would be theatre. ``trash_or_purge`` detaches each one.

    Does not commit -- the caller owns the transaction, and a folder delete has
    to be one.
    """
    trashed = 0

    children = (await db.execute(select(LibraryFolder.id).where(LibraryFolder.parent_id == folder_id))).all()
    for (child_id,) in children:
        trashed += await _trash_folder_contents(db, child_id)

    files = (await db.execute(LibraryFile.active().where(LibraryFile.folder_id == folder_id))).scalars().all()
    for file in files:
        await library_trash_service.trash_or_purge(db, file, detach_folder=True)
        trashed += 1

    # ⚠️ Files ALREADY in the trash are detached too, and nothing else: the
    # cascade would take their rows with the folder and the trash would lose
    # them (restore answered 404 — a file binned before its folder, or binned
    # by the same bulk request). Their delete already happened: deleted_at
    # stays, so their retention runs from it, and they are not counted again.
    binned = (
        await db.execute(
            select(LibraryFile).where(LibraryFile.folder_id == folder_id, LibraryFile.deleted_at.is_not(None))
        )
    ).scalars()
    for file in binned:
        file.folder_id = None

    return trashed


# ============ M2M product unlink ============

# These endpoints exist purely to drop a single (folder/file, product)
# pivot row without read-modify-write on the whole product list. Used by
# the product detail page's "remove from this product" affordance.


@router.delete("/folders/{folder_id}/products/{product_id}", status_code=204)
async def unlink_folder_from_product(
    folder_id: int,
    product_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = Depends(require_permission(Permission.LIBRARY_UPDATE_ALL)),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Remove the (folder, product) pivot row. Idempotent: 404 only when
    the folder doesn't exist; missing pivot is treated as already-gone.
    Removing a link that is there asks ``products:update`` too (WS-13 E13 B01,
    LIB-03); an absent one changes nothing and asks nothing more."""
    result = await db.execute(
        select(LibraryFolder).options(selectinload(LibraryFolder.products)).where(LibraryFolder.id == folder_id)
    )
    folder = result.scalar_one_or_none()
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")

    remaining = [p.id for p in folder.products if p.id != product_id]
    if len(remaining) == len(folder.products):
        return  # Idempotent: already not linked.
    await creds.check(_products_update)

    # Same door as the folder PUT: the folder's own link, every child file's
    # link and the plates all move together.
    await apply_folder_products(db, folder_id=folder_id, product_ids=remaining)
    await db.commit()


@router.delete("/files/{file_id}/products/{product_id}", status_code=204)
async def unlink_file_from_product(
    file_id: int,
    product_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_UPDATE_ALL,
            Permission.LIBRARY_UPDATE_OWN,
        )
    ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Remove the (file, product) pivot row. Idempotent: missing pivot
    treated as already-gone. Removing a link that is there asks
    ``products:update`` too (WS-13 E13 B01, LIB-03)."""
    user, can_modify_all = auth_result

    result = await db.execute(
        select(LibraryFile).options(selectinload(LibraryFile.products)).where(LibraryFile.id == file_id)
    )
    file = result.scalar_one_or_none()
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    if not can_modify_all and file.created_by_id != user.id:
        raise HTTPException(status_code=403, detail="You can only update your own files")

    remaining = [p.id for p in file.products if p.id != product_id]
    if len(remaining) == len(file.products):
        return  # Idempotent.
    await creds.check(_products_update)

    # The sync owns ``product_files`` — never assign the collection here, or
    # the ORM re-INSERTs the row the sync already wrote (product_sync docstring).
    await sync_product_for_file(db, library_file_id=file.id, product_ids=remaining)
    await db.commit()


# ============ External Folder Endpoints ============

# Blocked system directories that cannot be mounted
_BLOCKED_PREFIXES = (
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/boot",
    "/sbin",
    "/bin",
    "/usr/sbin",
    "/usr/bin",
    "/lib",
    "/etc",
)

# Supported file extensions for external folder scanning
_SCANNABLE_EXTENSIONS = {
    ".3mf",
    ".gcode",
    ".gcode.3mf",
    ".stl",
    ".obj",
    ".step",
    ".stp",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    # Markdown is scannable so an external folder's README survives a rescan.
    # Without it the scan treats an existing README.md row as "no longer on
    # disk" and DELETES it, taking the folder's documentation with it (#2520).
    ".md",
}


def _validate_external_path(path_str: str) -> Path:
    """Validate an external path is safe to mount."""
    path = Path(path_str).resolve()

    if not path.is_absolute():
        raise HTTPException(status_code=400, detail="Path must be absolute")

    for prefix in _BLOCKED_PREFIXES:
        if str(path).startswith(prefix):
            raise HTTPException(status_code=400, detail=f"Cannot mount system directory: {prefix}")

    if not path.exists():
        raise HTTPException(status_code=400, detail=f"Path does not exist: {path}")

    if not path.is_dir():
        raise HTTPException(status_code=400, detail=f"Path is not a directory: {path}")

    # Check readability
    if not os.access(path, os.R_OK):
        raise HTTPException(status_code=400, detail=f"Path is not readable: {path}")

    return path


@router.post("/folders/external", response_model=FolderResponse)
async def create_external_folder(
    data: ExternalFolderCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    # ⚠️ Mounting names a directory of the HOST: an administrator's act, never
    # ``library:upload`` (Operators hold it) — upstream b7d7c8250.
    current_user: User | None = Depends(require_permission(Permission.SETTINGS_UPDATE)),
):
    """Create an external folder that points to a host directory."""
    resolved = _validate_external_path(data.external_path)

    # Check no other external folder already points to this path
    existing = await db.execute(
        select(LibraryFolder).where(
            LibraryFolder.is_external.is_(True),
            LibraryFolder.external_path == str(resolved),
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="An external folder already exists for this path")

    # Verify parent exists if specified
    if data.parent_id is not None:
        parent_result = await db.execute(select(LibraryFolder).where(LibraryFolder.id == data.parent_id))
        if not parent_result.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="Parent folder not found")

    folder = LibraryFolder(
        name=data.name,
        parent_id=data.parent_id,
        is_external=True,
        external_path=str(resolved),
        external_readonly=data.readonly,
        external_show_hidden=data.show_hidden,
        # A mount is everyone's and stays so (N56 §5.5): its ownerless files are
        # shared by the file rule, so a private mount would hide nothing.
        created_by_id=None,
        shared=True,
    )
    db.add(folder)
    await db.commit()
    await db.refresh(folder)

    return FolderResponse(
        **await _folder_access(db, folder, await request_actor(request, db, current_user)),
        id=folder.id,
        name=folder.name,
        parent_id=folder.parent_id,
        products=[],
        is_external=True,
        external_path=folder.external_path,
        external_readonly=folder.external_readonly,
        external_show_hidden=folder.external_show_hidden,
        file_count=0,
        # Newly-created external folder hasn't been scanned yet, so there is no
        # on-disk mtime either — the helper falls back to updated_at (#1770).
        latest_activity_at=folder_activity_at(folder),
        created_at=folder.created_at,
        updated_at=folder.updated_at,
    )


@router.post("/folders/{folder_id}/scan")
async def scan_external_folder(
    folder_id: int,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
):
    """Start a scan of an external folder and return straight away.

    ⚠️ **This used to do the work and answer with counts.** It walked the share,
    wrote every row and only then replied — holding SQLite's write lock the
    whole time, so on a NAS mount anything else that tried to write failed with
    ``database is locked`` after fifteen seconds. The answer shape changed
    because the old one could only be produced by keeping the request open for
    the entire scan, which was the bug.

    The work now lives in ``services/library_scan``; progress arrives on the
    WebSocket and the job row can be polled.
    """
    from backend.app.services.library_scan import active_job_id, start_scan

    result = await db.execute(select(LibraryFolder).where(LibraryFolder.id == folder_id))
    folder = result.scalar_one_or_none()
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")
    if not folder.is_external or not folder.external_path:
        raise HTTPException(status_code=400, detail="Not an external folder")

    # ⚠️ Reachability is NOT checked here. On a hung mount `exists()` blocks, and
    # blocking this handler is what the whole change exists to stop — the worker
    # asks the same question in a thread and fails the job with the reason.
    existing = await active_job_id(db, folder_id)
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"a scan of this folder is already running (job {existing})",
        )

    job_id = await start_scan(folder_id, user.id if user else None, authority=await creds.capture())
    return JSONResponse(status_code=202, content={"job_id": job_id, "status": "queued"})


@router.get("/scan-jobs/{job_id}")
async def get_scan_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    _: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """One scan's state.

    For a client that missed the socket or reloaded mid-scan — the events are
    the fast path, not the only one.

    Asked with the folder routes' own gate: the job describes a folder (its
    error text may name the share's path, which a folder answer shows too), so
    whoever reads folders reads it — the legacy ``library:read`` alone opens no
    folder and no job. A job whose folder is gone is a 404 like a missing one
    (SQLite runs no FK action, the row outlives its folder).
    """
    from backend.app.models.library_scan import LibraryScanJob

    job = await db.get(LibraryScanJob, job_id)
    if job is None or await db.scalar(select(LibraryFolder.id).where(LibraryFolder.id == job.folder_id)) is None:
        raise HTTPException(status_code=404, detail="Scan job not found")
    return {
        "id": job.id,
        "folder_id": job.folder_id,
        "status": job.status,
        "files_total": job.files_total,
        "files_seen": job.files_seen,
        "files_added": job.files_added,
        "files_updated": job.files_updated,
        "files_removed": job.files_removed,
        "folders_added": job.folders_added,
        "folders_removed": job.folders_removed,
        "skipped_deletions": job.skipped_deletions,
        "error": job.error,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


@router.get("/files", response_model=None)
@router.get("/files/", response_model=None)
async def list_files(
    response: Response,
    request: Request,
    folder_id: int | None = None,
    product_id: int | None = None,
    include_root: bool = True,
    internal_only: bool = False,
    external_only: bool = False,
    recursive: bool = False,
    folder_scope: bool = False,
    # #1268 — cross-cutting user-tag filter. AND semantics: a file must
    # carry EVERY selected tag. Non-empty tag_ids normally bypasses the
    # folder / project / include_root scope (tags are orthogonal), unless
    # folder_scope explicitly requests their intersection.
    tag_ids: list[int] = Query(default_factory=list),
    q: str | None = Query(None, description="Substring match over filename OR the parsed print name"),
    file_type: str | None = Query(None, description="Exact match on file_type (3mf/gcode/stl/...)"),
    unprinted_only: bool = Query(
        False,
        description=(
            "Only files with zero successful print completions. A file attempted "
            "and failed still counts as unprinted – same agreed meaning as the "
            "print_count field on the response rows."
        ),
    ),
    username: str | None = Query(None, description="Substring match on the uploader's username"),
    sort_by: str | None = Query(
        None,
        description=(
            "name/date/size/type, each with an _asc or _desc suffix. 'date' sorts "
            "by the same fs_modified_at-or-updated_at activity timestamp the list "
            "renders (#2680), never bare created_at. Omitted entirely, the legacy "
            "plain-filename ordering applies unchanged; any explicit value "
            "(including 'name_asc') maps through the sort dict below, falling back "
            "to name_asc on anything unrecognized."
        ),
    ),
    page: int | None = Query(None, ge=1, description="Omit entirely for the legacy flat-array response"),
    per_page: int = Query(50, ge=1, le=200),
    all: bool = Query(False, description="With page set, skip pagination and return every matching row"),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
) -> list[FileListResponse] | LibraryFileListPage:
    """List files, optionally filtered by folder or product.

    Args:
        folder_id: Filter by folder ID. If None and include_root=True, returns root files.
        product_id: Return all files across folders linked to this product (bulk fetch, avoids N+1).
        include_root: If True and folder_id is None, returns files at root level.
                     If False and folder_id is None, returns all files.
        internal_only: Restrict the result to files in managed storage (`is_external=False`).
                       Used by the File Manager's "All Files" sidebar entry so a linked NAS
                       with hundreds of files doesn't drown the user's own uploads (#1621).
        external_only: Restrict the result to files under external folders
                       (`is_external=True`) — the symmetric combined view for users with
                       multiple linked external sources (#1621).
        recursive: When combined with ``folder_id``, also include files in every
                   descendant subfolder (#1268). Implemented via a recursive CTE
                   that walks ``library_folders.parent_id``. Default off so
                   existing callers (folder browsing, etc.) keep their narrow
                   single-folder semantics.
        folder_scope: Intersect an active ``tag_ids`` filter with the folder
                      scope instead of treating tags as cross-cutting.

    Server-driven list (task 1, 2026-08-29 — mirrors ``ArchiveService.list_archives``):
    every clause below is appended to ``filters``, a plain list of SQLAlchemy
    conditions ANDed together, so the SAME list drives both the page SELECT and
    the ``meta.total`` COUNT. ``page`` is the compat switch — omit it and every
    filter above still narrows the same way, but the response stays today's flat
    ``list[FileListResponse]`` (any caller that predates this change never sends
    ``page``); pass it and the response becomes
    ``{"items": [...], "meta": {total, current_page, per_page, last_page}}``.
    ``sort_by`` omitted (not merely defaulted to ``"name_asc"``) keeps today's
    plain ``ORDER BY filename`` too — see the sort-selection block below for why
    that has to be its own branch.
    """
    if internal_only and external_only:
        raise HTTPException(
            status_code=400,
            detail="internal_only and external_only are mutually exclusive",
        )
    # Trash bin (#1008): exclude soft-deleted rows from the main listing.
    # Users manage trashed files via /library/trash endpoints instead.
    user, can_read_all = auth_result
    filters: list = [LibraryFile.deleted_at.is_(None)]

    if user is not None and not can_read_all:
        filters.append(owner_scope_clause(user.id))
        if folder_id is not None:
            # A folder the caller does not see is 404, like a missing one (N56).
            await get_visible_folder(db, folder_id, FolderActor(user, can_read_all))

    if tag_ids:
        # #1268 — cross-cutting AND filter: the file must carry EVERY requested
        # tag. Expressed as an id-membership subquery (COUNT(DISTINCT tag_id)
        # per file, matched against the requested count) instead of a JOIN +
        # GROUP BY on the outer query — same result set, but it composes into
        # ``filters`` (and therefore into ``count_query`` below) instead of
        # forcing its own group-by/having onto every row this endpoint
        # returns. Tags normally ignore folder_id / product_id / include_root,
        # but ``folder_scope`` explicitly asks for their intersection. The
        # ownership filter above always applies.
        unique_tag_ids = list(dict.fromkeys(tag_ids))
        tag_matches = (
            select(LibraryFileTag.file_id)
            .where(LibraryFileTag.tag_id.in_(unique_tag_ids))
            .group_by(LibraryFileTag.file_id)
            .having(func.count(distinct(LibraryFileTag.tag_id)) == len(unique_tag_ids))
        )
        filters.append(LibraryFile.id.in_(tag_matches))
    if not tag_ids or folder_scope:
        if folder_id is not None and recursive:
            # Walk the subtree starting at folder_id and collect every descendant
            # id. Recursive CTE works on both SQLite (>=3.8.3, shipped 2014) and
            # Postgres without dialect branching.
            roots = (
                select(LibraryFolder.id)
                .where(LibraryFolder.id == folder_id)
                .cte(name="folder_descendants", recursive=True)
            )
            descendants = roots.union_all(select(LibraryFolder.id).join(roots, LibraryFolder.parent_id == roots.c.id))
            filters.append(LibraryFile.folder_id.in_(select(descendants.c.id)))
        elif folder_id is not None:
            filters.append(LibraryFile.folder_id == folder_id)
        elif product_id is not None:
            # A file participates in a product either via the direct file→product
            # pivot OR via the folder→product pivot of its containing folder. Union
            # the two so the product detail page surfaces both groups in one query.
            direct_files = select(product_files.c.library_file_id).where(product_files.c.product_id == product_id)
            inherited_files = (
                select(LibraryFile.id)
                .join(LibraryFolder, LibraryFile.folder_id == LibraryFolder.id)
                .join(product_folders, product_folders.c.library_folder_id == LibraryFolder.id)
                .where(product_folders.c.product_id == product_id)
            )
            filters.append(LibraryFile.id.in_(direct_files.union(inherited_files)))
        elif include_root:
            filters.append(LibraryFile.folder_id.is_(None))

    if internal_only:
        filters.append(LibraryFile.is_external.is_(False))
    elif external_only:
        filters.append(LibraryFile.is_external.is_(True))

    # q — substring match over filename OR the parsed print name (client
    # parity: FileManagerPage's search bar matches the same two fields).
    # print_name lives only inside the ``file_metadata`` JSON blob, never a
    # column, so it's extracted the same way ``LibraryFile.is_printable``
    # extracts ``has_sliced_gcode`` — portable across SQLite and PostgreSQL.
    if q and q.strip():
        term = f"%{q.strip()}%"
        filters.append(
            or_(
                LibraryFile.filename.ilike(term),
                LibraryFile.file_metadata["print_name"].as_string().ilike(term),
            )
        )

    if file_type:
        filters.append(LibraryFile.file_type == file_type)

    # unprinted_only — successful completions only. print_count increments
    # ONLY on a successful queue completion (see the column docstring in
    # models/library.py); a file attempted and failed is still 0, i.e.
    # unprinted. Must agree exactly with the print_count value FileListResponse
    # ships below — the frontend badge and this filter read the same number.
    if unprinted_only:
        filters.append(LibraryFile.print_count == 0)

    # username — substring match against the uploader's username.
    # created_by_id can be NULL (deleted user, or a pre-#206 row); those never
    # match a non-empty filter, same as the client's
    # ``f.created_by_username && …includes(query)`` guard.
    if username and username.strip():
        uterm = f"%{username.strip()}%"
        filters.append(LibraryFile.created_by_id.in_(select(User.id).where(User.username.ilike(uterm))))

    # Sorting — mirrors the frontend's four sort fields (FileManagerPage.tsx),
    # each with an _asc/_desc suffix.
    #
    # ⚠️ ``sort_by`` omitted entirely is NOT the same as ``sort_by=name_asc``
    # explicitly requested, even though ``name_asc`` is the "natural" default:
    # ``name_asc`` maps to ``COALESCE(print_name, filename)``, which reorders
    # any row that HAS a print_name (common, not an edge case) relative to
    # today's plain ``ORDER BY filename``. A bare legacy call — the only kind
    # every existing caller has ever made — must keep exactly that plain
    # ordering, so the omitted case is its own branch rather than folding into
    # the sort-dict default.
    if sort_by is None:
        sort_column, sort_dir = LibraryFile.filename, "asc"
    else:
        sort_key, _, sort_dir = sort_by.rpartition("_")
        sort_column = _LIBRARY_FILE_SORT_COLUMNS.get(sort_key)
        if sort_column is None or sort_dir not in ("asc", "desc"):
            sort_column, sort_dir = _LIBRARY_FILE_SORT_COLUMNS["name"], "asc"
    # ⚠️ Stable tiebreak — this list PAGES (same rule as
    # ArchiveService.list_archives): rows sharing a sort key have no defined
    # order between two queries, so paging a low-cardinality sort (e.g.
    # type_asc across a library that's mostly one file type) could repeat or
    # skip a row on page 2. ``id`` is unique and never NULL. Applies on BOTH
    # branches above — the legacy path never had a defined tiebreak either,
    # and adding one there only affects ties, never the field-set/shape the
    # legacy-pin test cares about.
    order_clauses = [sort_column.asc() if sort_dir == "asc" else sort_column.desc(), LibraryFile.id.desc()]

    paginate = page is not None
    if paginate and all:
        offset, limit = 0, None
    elif paginate:
        offset, limit = (page - 1) * per_page, per_page
    else:
        offset, limit = 0, None

    total = None
    if paginate:
        # Total count over the SAME filters list — never the whole table.
        count_query = select(func.count()).select_from(LibraryFile).where(*filters)
        total = (await db.execute(count_query)).scalar() or 0

    # Also eagerly load the M2M products collection so each
    # FileListResponse can carry product_ids without an N+1.
    query = (
        select(LibraryFile)
        .options(
            selectinload(LibraryFile.created_by),
            selectinload(LibraryFile.products),
            selectinload(LibraryFile.tags),
        )
        .where(*filters)
        .order_by(*order_clauses)
        .offset(offset)
    )
    if limit is not None:
        query = query.limit(limit)
    result = await db.execute(query)
    # No branch here joins the outer query any more (tag_ids matches via an
    # id subquery above), so plain LibraryFile rows never duplicate — no
    # ``.unique()`` needed on the ORM identity map.
    files = result.scalars().all()

    # Get duplicate counts
    hash_counts = {}
    if files:
        hashes = [f.file_hash for f in files if f.file_hash]
        if hashes:
            # Trashed files are excluded — they are not a "source of truth" for
            # dedup; a duplicate badge against a trashed sibling is misleading.
            dup_result = await db.execute(
                select(LibraryFile.file_hash, func.count(LibraryFile.id))
                .where(
                    LibraryFile.file_hash.in_(hashes),
                    LibraryFile.deleted_at.is_(None),
                    # Another user's copy of the same bytes is not the caller's to count.
                    _files_visible_to(user, can_read_all),
                )
                .group_by(LibraryFile.file_hash)
            )
            hash_counts = {h: c - 1 for h, c in dup_result.all()}  # -1 to exclude self

    # Notes counts (gh#3) - single grouped query, no N+1.
    notes_counts: dict[int, int] = {}
    if files:
        from backend.app.models.library_file_note import LibraryFileNote

        note_result = await db.execute(
            select(LibraryFileNote.library_file_id, func.count(LibraryFileNote.id))
            .where(LibraryFileNote.library_file_id.in_([f.id for f in files]))
            .group_by(LibraryFileNote.library_file_id)
        )
        notes_counts = dict(note_result.all())

    # Photo counts (m233) — one grouped query, like the notes.
    from backend.app.services import library_file_photos

    photo_counts = await library_file_photos.counts(db, [f.id for f in files])
    from backend.app.core.printer_scope import request_printer_scope
    from backend.app.services.version_lag import lag_for_files

    lags = await lag_for_files(db, [f.id for f in files], request_printer_scope(request))
    from backend.app.services.library_versions import version_dates

    version_at = await version_dates(db, [f.id for f in files])

    # Prevent browser caching of file list
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"

    file_list = []
    for f in files:
        # Extract key metadata for display
        print_name = None
        print_time = None
        filament_grams = None
        sliced_for_model = None
        object_count = None
        is_multi_plate = False
        can_relayout = False
        filament_types: list[str] = []
        plate_summaries: list[PlateSummary] = []
        if f.file_metadata:
            print_name = f.file_metadata.get("print_name")
            print_time = f.file_metadata.get("print_time_seconds")
            filament_grams = f.file_metadata.get("filament_used_grams")
            sliced_for_model = f.file_metadata.get("sliced_for_model")
            printable_objects = f.file_metadata.get("printable_objects")
            if isinstance(printable_objects, dict):
                object_count = len(printable_objects)
            # ``is_multi_plate`` is pre-computed at upload + by m023 backfill
            # so the frontend can gate the carousel without an extra /plates
            # fetch per single-plate file.
            is_multi_plate = bool(f.file_metadata.get("is_multi_plate"))
            can_relayout = f.file_metadata.get("assembled") is True
            filament_types = split_types(f.file_metadata.get("filament_type"))

            # The card shows ONE plate at a time (vault
            # 60-specs/library-multiplate-card-spec §5), so the figures at the
            # top of the row are plate 1's - never a sum across plates. 0.4.1
            # summed them, which described a whole-file print nobody makes,
            # next to a picture of plate 1. Read from the cached slice when it
            # exists: it is sorted by index, whereas the top-level snapshot is
            # whichever gcode entry the ZIP listed first. A figure the slice
            # lacks keeps the snapshot's - never erased by None.
            plates = cached_plates(f.file_metadata)
            if plates:
                first = plate_summary(plates[0])
                if first["print_time_seconds"] is not None:
                    print_time = first["print_time_seconds"]
                if first["filament_used_grams"] is not None:
                    filament_grams = first["filament_used_grams"]
                if first["object_count"] is not None:
                    object_count = first["object_count"]
                if first["filament_types"]:
                    filament_types = first["filament_types"]
                if is_multi_plate and len(plates) > 1:
                    plate_summaries = [PlateSummary(**plate_summary(p)) for p in plates]

        file_list.append(
            FileListResponse(
                version_lag=lags.get(f.id),
                version_at=version_at.get(f.id),
                id=f.id,
                folder_id=f.folder_id,
                product_ids=[p.id for p in f.products],
                is_external=f.is_external,
                filename=f.filename,
                file_type=f.file_type,
                file_tags=answered_file_tags(f),
                file_size=f.file_size,
                thumbnail_path=f.thumbnail_path,
                duplicate_count=hash_counts.get(f.file_hash, 0) if f.file_hash else 0,
                created_by_id=f.created_by_id,
                created_by_username=f.created_by.username if f.created_by else None,
                created_at=f.created_at,
                fs_modified_at=f.fs_modified_at,
                print_name=print_name,
                print_time_seconds=print_time,
                filament_used_grams=filament_grams,
                object_count=object_count,
                skip_objects_supported=f.skip_objects_supported,
                sliced_for_model=sliced_for_model,
                plan_eligible=is_plan_eligible(f.file_type),
                # Only a row with a valid content hash declares anything; no file is read to answer.
                **swap_compatibility.wire_fields(swap_compatibility.library_fact(f)),
                is_multi_plate=is_multi_plate,
                can_relayout=can_relayout,
                filament_types=filament_types,
                plate_summaries=plate_summaries,
                source_type=f.source_type,
                source_url=f.source_url,
                external_url=f.external_url,
                photos_count=photo_counts.get(f.id, 0),
                notes_count=notes_counts.get(f.id, 0),
                print_count=f.print_count,
                # USER tags only. ``LibraryFile.tags`` spans both kinds since
                # m128 — system tags are rows in the same association table —
                # but the frontend renders this field as green user pills, so
                # leaking them here would put a second "3MF" pill on every card
                # beside the badge that already says it. System tags reach the
                # client through ``file_tags`` above: associations serve
                # queries, the column serves rendering.
                tags=[TagSummary(id=t.id, name=t.name) for t in f.tags if not t.is_system],
            )
        )

    if paginate:
        import math

        last_page = 1 if all else max(1, math.ceil(total / per_page))
        return LibraryFileListPage(
            items=file_list,
            meta=PaginationMeta(
                total=total,
                current_page=1 if all else page,
                per_page=(total or 1) if all else per_page,
                last_page=last_page,
            ),
        )

    return file_list


# =====================================================================
# Server-side slicing (B.4 — Phase 1.D of 0.5.x cycle)
# =====================================================================
# Three helpers + the library-side slice route. The archive-side slice
# route lives in archives.py and reuses ``slice_and_persist_as_archive``
# below. Order: helpers first because ``slice_library_file`` and the
# archive route both call into them.


def _source_plate_colours(model_bytes: bytes) -> list[str]:
    """Per-slot colours the source 3MF was designed with, or ``[]``.

    Read from ``project_settings.config`` rather than ``slice_info.config``:
    the latter records the colour the file was LAST SLICED with, which for a
    source that never carried one is the slicer's own #00AE42 — the exact
    value #2977 is about, so it would be a circular fallback. STL and
    mesh-only 3MF sources have no project settings and yield ``[]``.
    """
    from io import BytesIO

    try:
        with zipfile.ZipFile(BytesIO(model_bytes), "r") as zf:
            return [str(f.get("color") or "") for f in extract_project_filaments_from_3mf(zf)]
    except (zipfile.BadZipFile, OSError, ValueError):
        return []


def _preset_default_colour(profile: dict) -> str:
    """A filament preset's own ``default_filament_colour``, or ``""``.

    OrcaSlicer's third-party vendor profiles carry it; Bambu Studio's bundled
    BBL filament profiles carry it nowhere, which is why it is one link in the
    chain and never the whole fix. Read here and rewritten as
    ``filament_colour`` because the CLI does not read it itself (measured:
    Bambu Studio consumes it in the GUI when a project is created).
    """
    return first_slicer_string(profile.get("default_filament_colour")) or ""


def _patch_filament_colours(
    filament_jsons: list[str],
    requested: list[str],
    model_bytes: bytes,
) -> list[str]:
    """Write ``filament_colour`` onto each resolved filament profile (upstream 4f10d155, #2977).

    Per slot, first non-empty of: the caller's explicit colour (the slice
    dialog's per-slot control), the preset's own ``default_filament_colour``,
    the colour the source 3MF's plate was designed with. All three empty leaves
    the slot untouched rather than guessing — the slicer's default is then still
    wrong, but it is the same wrong value the file would have had anyway.

    ⚠️ This records a colour; it decides no routing. A job printed in another
    colour than the one recorded is ranked lower by the dispatcher, never
    refused, unless the job itself forces colour matching.

    Returns a new list; a profile that is not parseable JSON is passed through
    unchanged — a colour is not worth failing a slice that would succeed.
    """
    source_colours = _source_plate_colours(model_bytes) if filament_jsons else []
    patched: list[str] = []
    for i, raw in enumerate(filament_jsons):
        try:
            profile = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Filament colour skipped for slot %d: profile is not valid JSON", i + 1)
            patched.append(raw)
            continue
        if not isinstance(profile, dict):
            patched.append(raw)
            continue
        colour = (
            (requested[i].strip() if i < len(requested) and requested[i] else "")
            or _preset_default_colour(profile)
            or (source_colours[i].strip() if i < len(source_colours) and source_colours[i] else "")
        )
        if not colour:
            patched.append(raw)
            continue
        # One-element array: the shape the CLI uses for every other
        # per-filament field, and the one a ``--load-filaments`` profile is
        # parsed as. A bare string passes the JSON parser but not the config
        # deserialiser.
        profile["filament_colour"] = [colour]
        patched.append(json.dumps(profile))
    return patched


def _patch_process_bed_type(process_json: str, bed_type: str) -> str:
    """Overwrite ``curr_bed_type`` in a process-profile JSON before
    forwarding to the slicer sidecar.

    The slicer CLI reads the build-plate type from the process profile's
    ``curr_bed_type`` field. When the user picks a non-default plate in
    the SliceModal (upstream Bambuddy #1337), we patch the resolved JSON
    in place rather than asking them to clone the preset just to switch
    a plate. Returns the original string unchanged when the JSON can't
    be parsed or isn't a dict — the slicer will then run with whatever
    the preset originally specified, which is the safe fall-back path.
    """
    try:
        profile = json.loads(process_json)
    except json.JSONDecodeError:
        logger.warning("Bed-type override skipped: process profile is not valid JSON")
        return process_json
    if not isinstance(profile, dict):
        return process_json
    profile["curr_bed_type"] = bed_type
    return json.dumps(profile)


def _declined_source_keys(offered: list[DesignOverride], requested: list[str] | None) -> set[str]:
    """Settings the file offered and the caller left unticked (upstream b1f5ec96, #2942).

    The slice dialog lists what the designer changed and applies only the keys
    that are switched on, so the answer to "which of these does this slice
    want" is already in the request. This reads the other half — the ones on
    offer and turned down — which the support carry-over must not put back.

    ``requested`` of ``None`` is a caller that predates the per-key choice (or
    an API consumer that never sends it — Slicer Pipelines) and so cannot have
    declined anything; an empty list is one that was shown the file's settings
    and took none. Collapsing the two is what made an emptied list
    indistinguishable from an old client, and only one of them means no.
    """
    if requested is None:
        return set()
    return {override.key for override in offered} - set(requested)


def _process_filament_slots(
    process_json: str,
    source_3mf_bytes: bytes,
    plate_id: int = 1,
    preset_values: dict | None = None,
    slot_map: SlotMap | None = None,
) -> set[int] | None:
    """The support, region-picker and prime-tower slots of the settings the slice runs with (upstream #3736).

    The process JSON names only part of them – a standard preset is an
    ``inherits`` stub, a local or cloud one names what it changes – so its own
    keys are laid over ``preset_values``, what the picked preset resolves to on
    the slice's sidecar (:func:`_resolved_process_values`; the Slice dialog's
    panel shows the same values). The #1881 carry, the design picks and the
    dialog's own settings are all written into the JSON, so they win. Without
    ``preset_values`` (a sidecar that cannot resolve the preset), the source
    3MF's own settings for those keys stand in – a Bambu Studio region picker
    only when its designer picked it (:func:`file_slot_settings`) – as the
    dialog's do then. What an object on ``plate_id`` sets for itself is laid
    over the result, as the slicer lays it (:func:`plate_process_slots`): the
    dialog replaces the project's settings, never an object's own. Older key
    names count under their current ones. ``None`` when the process JSON can't
    be read, and the caller then reads the file alone.

    ``slot_map`` (slots added before the mixes, G01·Н §13): the numbers read
    from the file – its objects' settings, its own settings without a preset –
    are put in the slice's numbering; the preset's and the dialog's are the
    slice's already.

    Reads the 3MF: a caller on the event loop runs this in a thread.
    """
    from io import BytesIO

    try:
        process_cfg = json.loads(process_json)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(process_cfg, dict):
        return None
    objects = []
    file_cfg: dict | None = None
    try:
        with zipfile.ZipFile(BytesIO(source_3mf_bytes), "r") as zf:
            objects = [
                (renumbered_slot_settings(own, slot_map), [renumbered_slot_settings(part, slot_map) for part in parts])
                for own, parts in plate_object_slot_settings(zf, plate_id)
            ]
            if preset_values is None:
                file_cfg = read_project_settings(zf)
    except ZIP_READ_ERRORS:
        pass
    return plate_process_slots(_process_slot_values(process_cfg, file_cfg, preset_values, slot_map), objects)


def _process_slot_values(
    process_cfg: dict, file_cfg: dict | None, preset_values: dict | None, slot_map: SlotMap | None
) -> dict[str, object]:
    """The process slot keys a slice runs with: the process JSON over what its preset resolves to, or –
    a preset the sidecar cannot resolve – over the file's own settings (:func:`file_slot_settings`) put
    in the slice's numbering. The JSON's and the preset's numbers are the slice's already."""
    merged: dict[str, object] = {}
    if preset_values is None and file_cfg is not None:
        src_cfg = renumbered_slot_settings(file_slot_settings(file_cfg), slot_map)
        merged.update({k: src_cfg[k] for k in PROCESS_SLOT_KEYS if k in src_cfg})
    for layer in (preset_values or {}, process_cfg):
        layer = normalise_slot_keys(layer)
        merged.update({k: layer[k] for k in PROCESS_SLOT_KEYS if k in layer})
    return merged


#: The process keys naming a slot that a project with mixes renumbered by the slicer gets written into
#: its process JSON (G01·Н §13): the copy's own are the process preset's, laid in before the renumbering.
GLOBAL_SLOT_KEYS = (
    "support_filament",
    "support_interface_filament",
    "wall_filament",
    "sparse_infill_filament",
    "solid_infill_filament",
)


def _with_global_slot_keys(
    process_json: str, source_3mf_bytes: bytes, preset_values: dict | None, slot_map: SlotMap
) -> tuple[str, set[str]]:
    """``process_json`` naming every global slot key (§13), with the keys it did not name before.

    The values are the ones the farm read the slots by (:func:`_process_slot_values`): the slicer cuts
    a renumbered copy whose own global keys are dead, so none is left for it to take from there. A key
    nothing names is the slicers' default, ``0`` (the object's own filament). Reads the 3MF only for a
    preset the sidecar cannot resolve; a caller on the event loop runs this in a thread.
    """
    from io import BytesIO

    try:
        process_cfg = json.loads(process_json)
    except json.JSONDecodeError:
        return process_json, set()
    if not isinstance(process_cfg, dict):
        return process_json, set()
    file_cfg = None
    if preset_values is None:
        try:
            with zipfile.ZipFile(BytesIO(source_3mf_bytes), "r") as zf:
                file_cfg = read_project_settings(zf)
        except ZIP_READ_ERRORS:
            file_cfg = None
    values = _process_slot_values(process_cfg, file_cfg, preset_values, slot_map)
    own = normalise_slot_keys(process_cfg)
    written = {key for key in GLOBAL_SLOT_KEYS if key not in own}
    for key in GLOBAL_SLOT_KEYS:
        process_cfg[key] = _slot_number_text(values.get(key))
    logger.info("Slot keys written for the renumbered slice: %s", {key: process_cfg[key] for key in GLOBAL_SLOT_KEYS})
    return json.dumps(process_cfg), written


def _slot_number_text(value: object) -> str:
    """A slot key's value as the process JSON writes it; anything that is no slot number is ``"0"``."""
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, bool):
        return "0"
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return "0"
    return str(number) if number >= 0 else "0"


async def _resolved_process_values(service, process_json: str) -> dict | None:
    """What the slice's process preset resolves to on the slice's own sidecar, or ``None`` when it cannot say.

    The sidecar flattens the preset's ``inherits`` chain (``POST
    /profiles/resolve``), as it does for the Slice dialog's panel
    (``GET /slicer/preset-values``). A sidecar too old for it, a preset it
    cannot resolve, or one that does not answer gives ``None``: the slot count
    then reads the file's settings instead, as the dialog does.
    """
    from backend.app.services.slicer_api import SlicerApiUnavailableError

    try:
        resolved = await service.resolve_profile(process_json, "process")
    except SlicerApiUnavailableError:
        return None
    return resolved.values if isinstance(resolved.values, dict) else None


def _patch_process_support_settings(
    process_json: str,
    source_3mf_bytes: bytes,
    declined: set[str] | frozenset[str] = frozenset(),
    slot_map: SlotMap | None = None,
) -> str:
    """Overlay the source 3MF's support configuration onto the process JSON.

    ``declined`` names keys the caller offered the user as the file's own
    (#2622) and that the user unticked, which this carry must then not
    reinstate behind their back (#2942). Empty for a source that offers nothing
    — a file without ``different_settings_to_system`` (an export older than the
    field) has nothing to tick, so #1881's carry still applies — and for a client
    that predates the per-key ticks. BamDude's dialog pre-ticks the designer's
    intent, so by default a file with supports on still switches them on; only
    an explicit untick stands this down.

    Only fires on 3MF sources — STL / STEP don't carry ``project_settings.
    config``. Silently no-ops when the source doesn't have the config, has
    a malformed one, or when the process JSON isn't parseable — the slice
    then runs with the process preset's own defaults, which is the safe
    fall-back for both this bug and the pre-fix behaviour.

    ``slot_map`` (slots added before the file's mixes, G01·Н §13): the slots the file names are put in
    the slice's numbering, once – the slicer then cuts a copy it renumbered itself.
    """
    from io import BytesIO

    try:
        with zipfile.ZipFile(BytesIO(source_3mf_bytes), "r") as zf:
            src_cfg = read_project_settings(zf)
    except ZIP_READ_ERRORS:
        return process_json

    try:
        process_cfg = json.loads(process_json)
    except json.JSONDecodeError:
        return process_json
    if not isinstance(process_cfg, dict):
        return process_json

    # ⚠️ The carry is ONE-WAY: a source can switch supports ON, never off
    # (``support_carry``, which the Slice dialog lays over the preset too).
    #
    # The original rule was "source wins in both directions", and the off
    # direction is the one nobody asked for: a downloaded model nearly always
    # ships ``enable_support: 0``, so slicing one against a custom preset that
    # deliberately enabled supports stripped them straight back out — the
    # preset said on and normal(auto), the slice came back disabled and
    # tree(auto).
    #
    # Nothing is lost by not carrying the off direction. Every preset Bambu
    # ships has supports off, so a preset that has them ON is a deliberate
    # choice by whoever wrote it, and a file that wants supports still gets
    # them along with its slot assignments.
    carried = {
        key: value
        for key, value in renumbered_slot_settings(support_carry(src_cfg), slot_map).items()
        if key not in declined
    }
    if not carried:
        return process_json
    process_cfg.update(carried)
    # Logged because this is the one layer of the process JSON the user cannot
    # see coming: the slice dialog shows the picked preset's values, so a
    # carried key silently disagrees with what was on screen.
    logger.info(
        "Carried support settings from the source 3MF onto the process preset: %s",
        dict(sorted(carried.items())),
    )

    return json.dumps(process_cfg)


def _read_3mf_entry(zip_path: Path, entry: str) -> bytes | None:
    """Raw bytes of an entry inside a 3MF (ZIP), or ``None`` when the file
    isn't a parseable zip / lacks that entry / on any IO error. Used to lift
    a source archive's per-plate render onto a re-sliced archive (#1493) —
    the slicer CLI often doesn't emit a fresh ``Metadata/plate_N.png``."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            if entry not in zf.namelist():
                return None
            return zf.read(entry)
    except (zipfile.BadZipFile, OSError, KeyError):
        return None


def _preset_printer_model(printer_json: str, *, allow_preset_name: bool = True) -> str | None:
    """Read the model from the printer profile resolved for this request."""
    try:
        data = json.loads(printer_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    raw = data.get("printer_model")
    if not raw and allow_preset_name:
        raw = data.get("printer_settings_id") or data.get("name")
    return canonical_printer_model(raw) if isinstance(raw, str) else None


# The sidecar prefixes the slicer CLI's own ``error_string`` with this when the
# CLI ran and *rejected* the job for a content reason (off-bed object, filament
# / printer incompatibility, ...). Its presence in a 5xx body means the chosen
# printer / process / filament preset were applied and the slicer said no —
# retrying with the 3MF's embedded settings would then only "succeed" by
# silently reverting to the source file's original printer, masking the real
# problem. Such failures must reach the user instead of triggering the
# embedded-settings fallback.
_SLICER_REJECTION_MARKER = "Slicing failed with error from slicer:"

# The CLI writes its real diagnostic to stdout/stderr on the ``[error]`` level.
# Format is ``[<timestamp>] [error] run <NNNN>: <message>`` (or sometimes
# without the ``run NNNN:`` prefix). The bracketed timestamp is optional; the
# ``[error]`` tag is what we anchor on. Used to recover the actual rejection
# reason for the ``error_string: "The input preset file is invalid and can not
# be parsed."`` case (#1851) — the CLI emits that generic placeholder for every
# -5 exit including real preset-compat rejections, and the per-incident
# specifics only live in the stdout dump.
_CLI_ERROR_LINE_RE = re.compile(r"\[error\]\s*(?:run\s+\d+:\s*)?(.+?)\s*$", re.MULTILINE)

# The placeholder ``error_string`` Bambu Studio writes to result.json for any
# ``--load-settings`` parse / compat rejection (-5 exit). When the sidecar
# surfaces this, the real reason lives in the stdout ``[error]`` line that we
# mine via _CLI_ERROR_LINE_RE.
_INPUT_PRESET_INVALID_PLACEHOLDER = "The input preset file is invalid and can not be parsed."


def _is_arrange_failure(error_text: str) -> bool:
    """Did the slicer fail in its arrange pass (upstream #3945)?

    Bambu Studio exits 235 with "An error occurred when auto-arranging object(s)." and logs
    ``arrange failed: ...`` when it finds no bed position for an object; either half is enough.
    """
    return "auto-arranging object" in error_text or "arrange failed" in error_text


def _arrange_failed(exc) -> bool:
    """Did the slicer fail in its arrange pass? By the number when the sidecar (7) gave one.

    A coded refusal (``SlicerCliRefusal``) is an arrange failure only as
    ``CLI_OBJECT_ARRANGE_FAILED``, read through the mirror of the slicer's table
    (the number alone means different things in the two slicers); its ``str()``
    is our sentence, never read for a decision. An older sidecar's refusal keeps
    the text rule.
    """
    from backend.app.services.slicer_api import SlicerCliRefusal
    from backend.app.services.slicer_cli_refusals import constant_name

    if isinstance(exc, SlicerCliRefusal):
        return constant_name(exc.slicer, exc.code) == "CLI_OBJECT_ARRANGE_FAILED"
    return _is_arrange_failure(str(exc))


def _slicer_rejection_message(error_text: str) -> str | None:
    """Extract the slicer's own rejection reason from a sidecar error string,
    or ``None`` when the failure isn't a content rejection.

    A rejection means the CLI accepted our presets, ran, and refused the job —
    a re-slice with the 3MF's embedded settings would then only "succeed" by
    silently reverting to the source file's original printer, masking the real
    problem (#1851). Only marker-carrying failures return a reason; genuine
    sidecar / CLI crashes (no marker) return ``None`` so the caller's
    embedded-settings fallback still fires.

    When the sidecar's ``error_string`` is Bambu Studio's generic
    "The input preset file is invalid and can not be parsed." placeholder
    (#1851) — emitted for every -5 exit, including the actual preset-compat
    rejections whose real reason is logged to stdout as
    ``[error] run NNNN: <diagnostic>`` — prefer the stdout ``[error]`` line so
    the user sees which preset clashed with which printer.

    Adapted to BamDude's sidecar wire shape: our ``_format_sidecar_error`` joins
    the sidecar's ``message`` / ``details`` fields with " — ", so the trim + the
    placeholder check tolerate that separator in addition to upstream's ": ".
    """
    if _SLICER_REJECTION_MARKER not in error_text:
        return None
    reason = error_text.split(_SLICER_REJECTION_MARKER, 1)[1]
    # Mine the stdout/stderr dump for a more specific CLI diagnostic before we
    # trim it off below. Done first so the lookup window covers the full
    # response, not just the headline.
    cli_diagnostic_match = _CLI_ERROR_LINE_RE.search(reason)
    cli_diagnostic = cli_diagnostic_match.group(1).strip() if cli_diagnostic_match else None
    # Trim the sidecar's trailing exit-code note and any stderr/stdout dump.
    # The " — Slicer process failed" / " — stderr:" / " — stdout:" variants cover
    # BamDude's ``_format_sidecar_error`` join; the ":"/"\n" variants cover the
    # single-field (upstream) shape.
    for cut in (
        ": Slicer process failed",
        " – Slicer process failed",
        "\nstderr:",
        "\nstdout:",
        " – stderr:",
        " – stdout:",
    ):
        idx = reason.find(cut)
        if idx != -1:
            reason = reason[:idx]
    reason = reason.strip() or None
    # When the headline is Bambu Studio's catch-all placeholder, the real reason
    # is in the stdout ``[error]`` line. Substitute it — the placeholder by
    # itself tells the user nothing about why their slice was rejected. Match on
    # ``startswith`` too so any residual join-junk that survived the trim (our
    # " — " separator) doesn't defeat the substitution.
    if cli_diagnostic and (
        reason is None
        or reason == _INPUT_PRESET_INVALID_PLACEHOLDER
        or reason.startswith(_INPUT_PRESET_INVALID_PLACEHOLDER)
    ):
        return cli_diagnostic
    return reason


async def refuse_unsliceable_request(db: AsyncSession, request) -> None:
    """Refuse a slice that cannot run: a bed plate its slicer lacks (422), an installed slicer that is not there (503).

    Asked at the request, before the job is queued: the same refusal inside
    the job would reach the user as a failed slice minutes later. A slicer
    that is only starting passes: the job waits for it.
    """
    from backend.app.services.local_slicer.runtime import PASSING
    from backend.app.services.slicer_routing import refuse_bed_type_for_slicer, refuse_unready, resolve_slicer

    target = await resolve_slicer(db, slicer_override=request.slicer, wait=False)
    refuse_bed_type_for_slicer(request.bed_type, target.kind)
    if target.source == "installed" and target.state not in PASSING:
        refuse_unready(target)


def _request_for_slots(request, keep: int):
    """``request`` with its first ``keep`` filament slots only – the one place a slice drops slots.

    Every per-slot list goes together: the profiles, colours, requested sides and per-slot settings,
    so the nozzle plan reads one entry per filament the slice keeps. Two callers: a project with
    mixes keeps its physical and added slots (G01·Н §15: an old request, or a saved pipeline, that
    sent a profile for every project slot – the mix rows included – would otherwise read as added
    slots); a project without mixes drops the added slots nothing prints with (§13, upstream #3826).
    """
    if keep < 1 or len(request.filament_presets) <= keep:
        return request
    update: dict = {"filament_presets": request.filament_presets[:keep]}
    for key in ("filament_colours", "filament_map", "filament_overrides", "filament_design_overrides"):
        values = getattr(request, key)
        if values:
            update[key] = values[:keep]
    return request.model_copy(update=update)


def _plates_printed(
    source: bytes,
    plate: int | None,
    process_json: str | None,
    preset_values: dict | None,
    slot_map: SlotMap | None = None,
) -> dict[int, set[int] | None]:
    """The slots each sliced plate prints, mixes and their components included – every plate of a slice of all.

    ``process_json`` ``None``: the file's own support and region slots (the slice as designed).
    A plate whose slots cannot be read is ``None``. ``slot_map``: in the slice's numbering (§13).
    """
    from backend.app.services.slicer_3mf_convert import count_plates_in_3mf, plate_used_slots

    plates = list(range(1, count_plates_in_3mf(source) + 1)) if plate == 0 else [plate or 1]
    printed: dict[int, set[int] | None] = {}
    for number in plates:
        support = (
            _process_filament_slots(process_json, source, number, preset_values, slot_map)
            if process_json is not None
            else None
        )
        printed[number] = plate_used_slots(source, number, support, slot_map)
    return printed


def _empty_plates_print_nothing(
    source: bytes, plates_printed: dict[int, set[int] | None]
) -> dict[int, set[int] | None]:
    """A plate the file places no object on prints no mix (``empty_plates``) – not every slot.

    The plate lists and the Slice dialog give such a plate no mix, so the preview and the door judge
    none there either (review r4, F1). Only the mix check reads it so; the slice keeps reading an
    unknown plate as every slot (``plate_used_slots``).
    """
    if all(slots is not None for slots in plates_printed.values()):
        return plates_printed
    from io import BytesIO

    try:
        with zipfile.ZipFile(BytesIO(source)) as zf:
            empty = empty_plates(zf)
    except ZIP_READ_ERRORS:
        return plates_printed
    return {plate: set() if slots is None and plate in empty else slots for plate, slots in plates_printed.items()}


def _in_file_numbers(
    plates_printed: dict[int, set[int] | None], slot_map: SlotMap | None
) -> dict[int, set[int] | None]:
    """The printed slots of each plate by their number IN THE FILE (a mix's identity, §10); added slots left out."""
    if slot_map is None:
        return plates_printed
    return {
        plate: None if slots is None else {old for slot in slots if (old := slot_map.old(slot)) is not None}
        for plate, slots in plates_printed.items()
    }


def _union_of(plates_printed: dict[int, set[int] | None]) -> set[int] | None:
    """Every slot the sliced plates print; ``None`` when a plate, or the plate count, is unknown."""
    if not plates_printed or any(slots is None for slots in plates_printed.values()):
        return None
    return set().union(*(slots for slots in plates_printed.values() if slots is not None))


async def _apply_filament_settings(
    service, request, plan, filament_jsons: list[str], original: bytes | None
) -> tuple[list[str], dict[int, set[str]]]:
    """Each slot's carried designer values and typed values, written into its filament profile
    (G01·Н §12): profile → the file's value → the typed one, into the variant(s) the slot prints
    with by ``plan``. The designer's values are read from the ORIGINAL file by its slot. Returns
    the profiles and, per slot, the keys written (for Studio's record of the project's changes)."""
    from backend.app.services.filament_overrides import (
        NULLABLE_KEYS,
        DesignValue,
        apply_filament_overrides,
        slot_flows,
        slot_sides,
        variant_indices,
    )
    from backend.app.services.slicer_api import SlicerApiUnavailableError

    count = len(filament_jsons)
    typed_all = list(request.filament_overrides or [])
    picked_all = list(request.filament_design_overrides or [])
    for kind, given in (("typed", typed_all), ("designer", picked_all)):
        if len(given) > count:
            logger.warning(
                "Ignoring %s filament settings for %d slot(s) past the %d filament(s) of the slice",
                kind,
                len(given) - count,
                count,
            )
    offered = (
        await asyncio.to_thread(extract_design_filament_overrides, original)
        if original is not None and any(picked_all[:count])
        else {}
    )
    flows = slot_flows(plan)
    printer_values = plan.printer_values if plan is not None else None
    profiles = list(filament_jsons)
    written: dict[int, set[str]] = {}
    for slot in range(1, count + 1):
        typed = typed_all[slot - 1] if slot - 1 < len(typed_all) else None
        picked = picked_all[slot - 1] if slot - 1 < len(picked_all) else None
        from_file = {item.key: item for item in offered.get(slot, [])}
        values: dict[str, object] = {}
        for key in picked or []:
            item = from_file.get(key)
            if item is None:
                logger.info("Filament %d: the file does not change %s; not carried", slot, key)
                continue
            values[key] = DesignValue(item.value, item.by_variant)
        if isinstance(typed, dict):
            values.update(typed)
        if not values:
            continue
        base = None
        try:
            base = (await service.resolve_profile(profiles[slot - 1], "filament")).values
        except SlicerApiUnavailableError:
            base = None
        variants = variant_indices(base, printer_values, slot_sides(plan, slot), flows) if base is not None else None
        before = profiles[slot - 1]
        profiles[slot - 1], warnings = apply_filament_overrides(
            before, values, variants, frozenset(base) | NULLABLE_KEYS if base is not None else None, base
        )
        for warning in warnings:
            logger.warning("Filament %d setting not applied – %s", slot, warning)
        written[slot] = changed_process_keys(before, profiles[slot - 1])
        logger.info(
            "Filament %d: %s written into variant(s) %s",
            slot,
            sorted(written[slot]),
            variants if variants is not None else "all",
        )
    return profiles, written


async def _component_types(service, filament_jsons: list[str], file_mixes: ProjectMixes) -> dict[int, str]:
    """The ``filament_type`` of the profile picked for each slot a mix is made of (Studio's check of a mix).

    A profile that does not name it (a bundled preset sent by name) is resolved on the slice's
    sidecar; one it cannot resolve stays unknown and is not checked.
    """
    from backend.app.services.slicer_3mf_convert import profile_filament_type
    from backend.app.services.slicer_api import SlicerApiUnavailableError

    last = min(file_mixes.physical, len(filament_jsons))
    components = sorted({c for mix in file_mixes.mixes for c in mix.components if 1 <= c <= last})
    types: dict[int, str] = {}
    for slot in components:
        kind = profile_filament_type(filament_jsons[slot - 1])
        if kind is None:
            try:
                resolved = await service.resolve_profile(filament_jsons[slot - 1], "filament")
            except SlicerApiUnavailableError:
                resolved = None
            values = resolved.values if resolved is not None and isinstance(resolved.values, dict) else {}
            kind = profile_filament_type(json.dumps({"filament_type": values.get("filament_type")}))
        if kind:
            types[slot] = kind
    return types


async def _renumbered_copy(
    service,
    path_bytes: bytes,
    model_filename: str,
    *,
    slot_map: SlotMap,
    project_slots: int,
    printer_json: str,
    process_json: str,
    filament_jsons: list[str],
) -> bytes:
    """The copy the slicer cuts when slots were added to a project with mixes (G01·Н §13, §14).

    Bambu Studio's own renumbering of ``path_bytes`` (the copy after the dialog's edits and the mixes'
    colours) on the slice's sidecar, without slicing; then what it resets is put back by the same map.
    A result without the project's slots and the added ones is a sidecar that did not renumber: refused.
    """
    colours = {
        slot: colour for slot, profile in enumerate(filament_jsons, start=1) if (colour := _profile_colour(profile))
    }
    remap = await asyncio.to_thread(remap_for_slice, path_bytes, slot_map, colours)
    logger.info(
        "Renumbering %s for %d added filament(s): old → new %s", model_filename, slot_map.added, list(remap.old_to_new)
    )
    copy_bytes = await service.remap_filaments(
        path_bytes,
        model_filename,
        printer_json=printer_json,
        process_json=process_json,
        filament_jsons=filament_jsons,
        remap=remap,
    )
    got = await asyncio.to_thread(remapped_slot_count, copy_bytes)
    if got != project_slots + slot_map.added:
        logger.warning(
            "The sidecar's renumbering of %s has %s filament(s), not %d: refused",
            model_filename,
            got,
            project_slots + slot_map.added,
        )
        raise remap_refusal("remap_result")
    return await asyncio.to_thread(restore_after_remap, copy_bytes, path_bytes, slot_map)


def _added_slot_profiles(
    filament_jsons: list[str], colours: list[str], first_added: int
) -> tuple[list[str], list[AddedFilament]]:
    """The profiles with each added slot's colour on it – the slots from index ``first_added`` (G01·Н §13).

    The slot's colour is the dialog's, else the preset's own, else white – never the file's, which has
    no such slot (in a project with mixes the file's slot there is a mix) – and the profile and the
    project agree on it. A profile that is no JSON object pads with slot 1's values, still a config
    the CLI reads.
    """
    profiles = list(filament_jsons)
    added: list[AddedFilament] = []
    for i in range(first_added, len(profiles)):
        try:
            profile = json.loads(profiles[i])
        except json.JSONDecodeError:
            profile = None
        if not isinstance(profile, dict):
            added.append(AddedFilament(profile={}, colour="#FFFFFF"))
            continue
        colour = (
            (colours[i].strip() if i < len(colours) and colours[i] else "")
            or _preset_default_colour(profile)
            or "#FFFFFF"
        )
        profile["filament_colour"] = [colour]
        profiles[i] = json.dumps(profile)
        added.append(AddedFilament(profile=profile, colour=colour))
    return profiles, added


def _profile_colour(profile_json: str) -> str | None:
    """The colour ``_patch_filament_colours`` wrote on a filament profile, or ``None``."""
    try:
        profile = json.loads(profile_json)
    except (json.JSONDecodeError, TypeError):
        return None
    value = profile.get("filament_colour") if isinstance(profile, dict) else None
    if isinstance(value, list):
        value = value[0] if value else None
    return value.strip() or None if isinstance(value, str) else None


def _with_process_value(process_json: str, key: str, value: str) -> str:
    """``process_json`` with ``key`` set; an unparseable JSON is passed through, as every process patch does."""
    try:
        process = json.loads(process_json)
    except json.JSONDecodeError:
        return process_json
    if not isinstance(process, dict):
        return process_json
    process[key] = value
    return json.dumps(process)


async def _run_slicer_with_fallback(
    db: AsyncSession,
    *,
    model_bytes: bytes,
    model_filename: str,
    request,  # SliceRequest — typed loosely so the import doesn't shadow upload's local
    current_user_id: int | None = None,
    job_id: int | None = None,
    ingest_authority=None,
    credential_snapshots=None,
    target_printer_id: int | None = None,
    stop: Literal["plan", "mixes"] | None = None,
    plate_of: tuple[int, int] | None = None,
    target: SlicerTarget | None = None,
):
    """Validate presets, dispatch to the right sidecar, run the slicer with
    the auto-fallback for 3MF inputs whose ``--load-settings`` path crashes
    the CLI. Returns ``(SliceResult, used_embedded_settings: bool)``. Raises
    :class:`HTTPException` for any caller-facing error.

    ``current_user_id`` is needed to resolve **cloud** presets — the cloud
    token is per-user. For the legacy / local-only path it can be left
    ``None``.

    ``job_id``: when set, a request_id is generated and a parallel poller
    pushes the sidecar's --pipe-fed progress events onto
    :meth:`SliceDispatchService.set_progress` so the UI's persistent toast
    can show "Generating G-code (75%)" instead of just elapsed time. Pass
    ``None`` for synchronous routes that aren't tracked by the dispatcher.

    ``target_printer_id``: the printer the slice is for (an archive's own); the nozzle
    plan reads it first when it is one the plan may read (``services/slice_nozzle_plan``).

    ``target``: the slicer the job has already found for all its plates; without it the
    request's own is found here.

    ``stop``: instead of slicing, ``"plan"`` returns the nozzle plan once it is made (None
    for the slice as designed) – the Slice dialog's plan preview asks the same plan, after the
    same preparation, as the slice it previews; ``"mixes"`` returns the file's
    :class:`MixFacts` before the plan (G01·Н §11): no printer state, no CLI.

    ``plate_of``: ``(N, M)`` when this slice is plate N of the project's M, sliced one after
    another into files of their own (``services/slice_per_plate``) – the progress names it.
    """
    from backend.app.services.preset_resolver import resolve_preset_ref
    from backend.app.services.slicer_api import (
        SlicerApiServerError,
        SlicerApiUnavailableError,
        SlicerCliRefusal,
        SlicerInputError,
        SlicerTimeoutError,
        get_stall_timeout_seconds,
    )
    from backend.app.services.slicer_routing import (
        refuse_bed_type_for_slicer,
        refuse_unready,
        resolve_slicer,
    )

    is_3mf = model_filename.lower().endswith(".3mf")
    # "Slice as designed" (upstream #2611): honour the file's embedded
    # project_settings.config instead of the picked profile triplet. Only
    # meaningful for a 3MF that actually carries embedded settings; the UI gates
    # the toggle on the picked printer matching the design's target, so this path
    # never re-targets across printer models.
    embedded_mode = bool(request.use_embedded_settings and is_3mf)

    user: User | None = None
    if ingest_authority is not None:
        from backend.app.services.domain_authority import fresh

        principal = await fresh(db, ingest_authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
        if principal is not None and current_user_id == principal.user.id:
            user = principal.user
    elif current_user_id is not None:
        raise HTTPException(401, "Immutable slice authority is required")

    # Bambu Studio's mixed filaments (G01·Н), read once from the file in its own numbering.
    file_mixes: ProjectMixes | None = await asyncio.to_thread(read_project_mixes, model_bytes) if is_3mf else None
    if file_mixes is not None:
        if not file_mixes.follow_physical and (not embedded_mode or request.added_slots):
            raise order_refusal()
        keep = file_mixes.physical + request.added_slots
        if len(request.filament_presets) > keep:
            logger.info(
                "Slice request names %d filament slots; slicing the first %d", len(request.filament_presets), keep
            )
        request = _request_for_slots(request, keep)
    # Slots added to a project with mixes go in before the mixes, by the slicer's own renumbering (G01·Н §13):
    # every slot number the farm reads of the file goes through this map, and the slicer cuts the copy it
    # renumbered. The slice as designed adds nothing.
    slot_map: SlotMap | None = None
    if file_mixes is not None and request.added_slots and not embedded_mode:
        if len(request.filament_presets) < file_mixes.physical + request.added_slots:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"The slice adds {request.added_slots} filament(s) after the file's {file_mixes.physical} "
                    f"but names only {len(request.filament_presets)} filament(s)."
                ),
            )
        if file_mixes.colour_slots != file_mixes.slots:
            raise remap_refusal("colour_count")
        slot_map = SlotMap(file_mixes.physical, request.added_slots)

    presets: dict[str, str] = {}
    filament_jsons: list[str] = []
    refs = {
        "printer": request.printer_preset,
        "process": request.process_preset,
    }
    for slot, ref in refs.items():
        assert ref is not None, "schema validator guarantees PresetRef is set"
        presets[slot] = await resolve_preset_ref(db, user, ref, slot, credential_snapshots=credential_snapshots)
    # Multi-color: resolve each filament slot in plate order. The schema
    # validator backfills ``filament_presets`` from the legacy singular
    # field for older single-color callers, so this list is non-empty.
    for ref in request.filament_presets:
        assert ref is not None, "schema validator guarantees filament list is non-None"
        filament_jsons.append(
            await resolve_preset_ref(db, user, ref, "filament", credential_snapshots=credential_snapshots)
        )

    # Give every slot its colour before anything else touches the list, so the
    # unused-slot substitution below propagates a complete profile rather than
    # one that still has to be patched afterwards (upstream 4f10d155, #2977).
    filament_jsons = _patch_filament_colours(filament_jsons, request.filament_colours, model_bytes)
    if slot_map is not None:
        # The file's slot there is a mix: an added slot never takes its colour.
        filament_jsons, _added = _added_slot_profiles(filament_jsons, request.filament_colours, slot_map.physical)
    # The profiles as chosen, before the unused-slot substitution below: a mix's colour and its
    # check read the filaments a person picked for its components.
    chosen_filaments = list(filament_jsons)

    process_as_selected = presets["process"]

    # Bed-type override (upstream Bambuddy #1337): patch
    # ``curr_bed_type`` onto the resolved process JSON so the slicer's
    # config pass picks up the user's pick instead of whatever the
    # process preset defaults to. Without this, slicing an STL of
    # ABS onto a process preset whose default is "Cool Plate" fails
    # with ``Plate 1: Cool Plate does not support filament 1``. The
    # ``bedType`` form field we already send to the sidecar is a
    # belt-and-suspenders second path — JSON patch wins because it
    # lands the value before the slicer reads it, regardless of
    # whether the sidecar fork honours ``bedType`` on its side.
    if request.bed_type:
        presets["process"] = _patch_process_bed_type(presets["process"], request.bed_type)

    # Slicer routing — per-request override on the SliceRequest wins over
    # the global preferred_slicer setting; per-install URL setting wins
    # over the SLICER_API_URL / BAMBU_STUDIO_API_URL env defaults from
    # core/config.py.
    if target is None:
        target = await resolve_slicer(db, slicer_override=request.slicer)
    chosen = target.kind
    refuse_bed_type_for_slicer(request.bed_type, chosen)
    if slot_map is not None and chosen != "bambu_studio":
        # OrcaSlicer's CLI has no renumbering (§13): a slot added there would take a mix's number.
        raise remap_refusal("orca")
    refuse_unready(target)

    # Forward original 3MF bytes — stripping Metadata/project_settings.config
    # / model_settings.config / slice_info.config / cut_information.xml looks
    # tempting (the theory being --load-settings would then take precedence
    # cleanly) but breaks the CLI: model_settings.config carries the plate
    # definitions the CLI needs to map ``--slice N`` to a real plate, and
    # slice_info / project_settings supply baseline config the CLI's
    # StaticPrintConfig pass needs at all. Stripping any of them caused the
    # CLI to silently exit immediately after "Initializing
    # StaticPrintConfigs" — exit code 0, no result.json, no stderr — which
    # Node's child_process treated as failure and the slice service then
    # masked by falling back to slice_without_profiles using the un-stripped
    # bytes (and the source's embedded printer). Net effect: every 3MF slice
    # with profiles silently produced wrong-printer output. Forwarding the
    # original bytes lets --load-settings override the specific fields the
    # user changed (printer/process/filament) while the embedded plate /
    # model definitions remain intact.
    primary_bytes = model_bytes
    mixes_edited: frozenset[int] = frozenset()
    if is_3mf:
        # Strip "-1" inherit-from-parent sentinels from
        # Metadata/project_settings.config so the CLI's StaticPrintConfig
        # range validator accepts the file (upstream #1201). Surgical —
        # keeps the config present, just removes the offending keys; the
        # supplied --load-settings (and the fallback's embedded values for
        # keys we didn't touch) still drive the slice.
        # A file we sliced before carries the slicer's unescaped
        # model_settings.config, which the CLI refuses to load (upstream #3898).
        # Both rewrite the whole zip, which takes seconds for a large one: in a thread.
        primary_bytes = await asyncio.to_thread(
            lambda raw: repair_3mf_model_settings(sanitize_project_settings_sentinels(raw)), primary_bytes
        )
    # Objects turned or moved in the dialog (upstream #3971), for this slice only: into the copy every
    # path slices, and before the copies of the plate, which repeat the object as it was turned. The
    # previews stopped on the way ask nothing about where an object stands.
    placement = effective_edits(request) if stop is None else []
    if placement:
        try:
            primary_bytes = await apply_edits(primary_bytes, model_filename, placement)
        except PlacementError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if request.mix_edits:
        # A mix tuned in the dialog (G01·Н §10), for this slice only: into the copy every path
        # slices – profiles, as designed and the crash fallback alike – never the file.
        primary_bytes, mixes_edited = await asyncio.to_thread(apply_mix_edits, primary_bytes, list(request.mix_edits))
    if request.copies > 1 and stop is None:
        # Copies of the plate (upstream #3865), into the copy every path slices. They lie on top of each
        # other until the slicer arranges them, which is forced on below; no preview asks about them.
        if not is_3mf:
            raise HTTPException(
                status_code=400,
                detail='Copies are for 3MF files. Use "Assemble project" to put several copies of a model on a plate.',
            )
        try:
            primary_bytes = await asyncio.to_thread(repeat_plate, primary_bytes, request.plate or 1, request.copies)
        except PlateCopiesError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if is_3mf:
        # #1881: preserve the source 3MF's support configuration on top of
        # the picked process preset. Bambu's shipped process presets set
        # `enable_support: 0` by default (supports are a per-print, not
        # per-quality, decision); `--load-settings` is authoritative so
        # without patching, the source's `enable_support: 1` + support-slot
        # assignments get discarded and the slice comes out single-material
        # with a PVA slot loaded but never used.
        #
        # Bounded by the dialog's ticks (#2942): the designer's settings are read
        # once, the keys the user was offered and left unticked are declined,
        # and the carry stands down for those. A source that offers no per-key
        # choice, or a caller that sends no list, keeps the carry whole.
        # Read from the file in its own numbering, and put in the slice's by the map once (§13).
        design_offered = shift_design_overrides(extract_design_process_overrides(primary_bytes), slot_map)
        declined_from_file = _declined_source_keys(design_offered, request.design_overrides)
        presets["process"] = _patch_process_support_settings(
            presets["process"], primary_bytes, declined=declined_from_file, slot_map=slot_map
        )

        # Carry the designer's own process tweaks onto the picked preset (#2622).
        # BambuStudio records exactly which keys deviate from the system preset,
        # so a MakerWorld author's five walls / 100 % infill / 0.1 mm first layer
        # survive a re-slice for another printer instead of being flattened by
        # --load-settings. Opt-in per key: only the keys the caller names are
        # applied, and only if the source really lists them as changed. Runs
        # AFTER the support patch so an explicit design pick wins over the
        # blanket support carry-over.
        if request.design_overrides:
            presets["process"] = apply_design_overrides(
                presets["process"],
                design_offered,
                request.design_overrides,
            )

    # ⚠️ The user's own edits from the slice dialog's settings panel. Applied
    # LAST, and for every model type — not just 3MF: unlike the two patches
    # above this reads nothing out of the source file, it is what the user
    # typed. Last write wins, so an explicit choice beats both the carried
    # support config and the designer's tweaks.
    if request.process_overrides:
        presets["process"] = apply_process_overrides(presets["process"], request.process_overrides)

    used_embedded_settings = False
    # Bounds silence rather than total slicing time (#2730), so a heavy model
    # that keeps reporting progress runs to completion however long it takes.
    service = target.service(timeout_seconds=await get_stall_timeout_seconds(db))
    if slot_map is not None:
        # A sidecar that says it is older than the renumbering would slice instead of renumbering; one
        # that does not answer is checked by what its renumbering gives back.
        from backend.app.services.slicer_api import SIDECAR_REMAP_VERSION

        answered, version = await service.health_version()
        if answered and (version is None or version < SIDECAR_REMAP_VERSION):
            await service.close()
            raise remap_refusal("sidecar_outdated")
    progress_request_id: str | None = None
    progress_callback = None
    if job_id is not None:
        from uuid import uuid4

        from backend.app.services.slice_dispatch import slice_dispatch as _dispatch

        progress_request_id = str(uuid4())

        def _on_progress(snapshot: dict) -> None:
            if plate_of is not None:
                snapshot = {**snapshot, "multi_plate_index": plate_of[0], "multi_plate_count": plate_of[1]}
            _dispatch.set_progress(job_id, snapshot)

        progress_callback = _on_progress

    # #1493: cross-nozzle-class re-slice (single <-> dual). Forward the
    # sidecar's --arrange so BambuStudio repositions objects for the target
    # bed and reconciles the embedded project_settings.config against the new
    # printer — otherwise the source's coordinate layout lands in the target's
    # per-nozzle dead zone or trips the multi-extruder geometry pipeline.
    # Only on a true class crossing; same-printer slices keep the user's layout.
    cross_class_arrange = False
    source_model = target_model = None
    if is_3mf:
        from backend.app.services.slicer_3mf_convert import extract_source_printer_model
        from backend.app.utils.printer_models import is_dual_nozzle_model

        source_model = canonical_printer_model(extract_source_printer_model(primary_bytes))
        target_model = _preset_printer_model(presets["printer"])
        if source_model and target_model and is_dual_nozzle_model(source_model) != is_dual_nozzle_model(target_model):
            logger.info(
                "Cross-nozzle-class re-slice (%s -> %s): enabling --arrange",
                source_model,
                target_model,
            )
            cross_class_arrange = True

    # ⚠️ UNION, not replacement: the cross-class case is a correctness measure
    # (the source's coordinate layout lands in the target's dead zone without
    # it), and a user who did not tick the box must not switch it off.
    arrange = cross_class_arrange or request.auto_arrange or request.copies > 1

    # The arrange added for a class crossing can fail on its own (upstream #3945): the X2D's second
    # extruder stops 20.5 mm short of the left edge, so a 240 mm object from an A1 has no room in the
    # area both extruders reach and the CLI gives up "auto-arranging object(s)", while the object's own
    # position slices and prints. That slice is retried as laid out. An arrange the user ticked is
    # theirs, so its failure is reported; copies need theirs, as laid out they are stacked.
    arrange_forced = cross_class_arrange and not request.auto_arrange and request.copies == 1

    # The project was made for another printer model, whose bed may differ.
    other_printer = bool(
        is_3mf and not embedded_mode and source_model and target_model and source_model != target_model
    )

    async def _laid_out(model: bytes, plate: int | None) -> tuple[bytes, str]:
        """The model as it goes to a slicer that arranges nothing (``object_placement.laid_out``)."""
        if not placement and not other_printer:
            return model, model_filename
        values, slots = preset_values, {}
        if other_printer:
            if values is None:
                values = await _resolved_process_values(service, presets["process"])
            slots = await asyncio.to_thread(_plates_printed, model, plate, presets["process"], values, slot_map)
        try:
            return await laid_out(
                model,
                source_bytes=model_bytes,
                service=service,
                slicer=chosen,
                model_filename=model_filename,
                edits=placement,
                plate=plate,
                printer_json=None if embedded_mode else presets["printer"],
                process_json=presets["process"],
                process_values=values,
                filament_jsons=filament_jsons,
                slots=slots,
                other_printer=other_printer,
            )
        except PlacementError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def _keep_layout_if_arrange_fails(slice_call, *, layout_plate: int | None, **kwargs):
        try:
            return await slice_call(**kwargs)
        except SlicerApiServerError as exc:
            if not (arrange_forced and kwargs.get("arrange") and _arrange_failed(exc)):
                raise
            if any(moves(edit) for edit in placement):
                # The arrange was to take the place of the person's moves; the file as laid out would
                # bring them back unasked.
                raise
            kwargs["model_bytes"], _ = await _laid_out(kwargs["model_bytes"], layout_plate)
            logger.warning(
                "Automatic arrange for the %s -> %s re-slice failed (%s); slicing the original layout",
                source_model,
                target_model,
                exc,
            )
            return await slice_call(**{**kwargs, "arrange": False})

    # SliceModal submits a filament pick per slot, but each plate uses only a
    # subset, and Bambu Studio refuses every loaded filament profile made for
    # another printer, the plate's or not (exit -5, upstream #2628). Replace
    # unused-slot entries with the lowest used slot's pick first. No plate is
    # plate 1 (the sidecar slices ``--slice 1``); slice-all (0) uses every
    # slot; the slice as designed loads no filament profile at all.
    plan_slots: dict[int, set[int] | None] | None = None
    # The file's own physical slots: the slots past them were added in the Slice dialog (G01·Н §13).
    file_slots: int | None = None
    if is_3mf and not embedded_mode:
        file_slots = (
            file_mixes.physical
            if file_mixes is not None
            else await asyncio.to_thread(project_filament_count, primary_bytes) or None
        )
    adds_slots = file_mixes is None and file_slots is not None and len(filament_jsons) > file_slots
    # The preview of a slice into one file per plate: each plate is planned alone, as it will be sliced.
    apart: list[int] = []
    if stop == "plan" and is_3mf and not embedded_mode:
        apart, _ = await asyncio.to_thread(plates_sliced_apart, primary_bytes, model_filename, request)
    # What the process preset resolves to: the plate's slots read it, a project with mixes takes
    # its sublayer value from it on every slice with profiles, of one plate or all, and an added
    # slot stays when the settings print with it.
    preset_values: dict | None = None
    if is_3mf and not embedded_mode and (request.plate != 0 or apart or file_mixes is not None or adds_slots):
        preset_values = await _resolved_process_values(service, presets["process"])
    # A slot added to a project without mixes (G01·Н §13, upstream #3826): one nothing prints with
    # is dropped with its side and settings, before the plate and the nozzle plan read the lists;
    # one that stays is padded into the project settings the CLI counts its filaments by. A project
    # with mixes takes its added slots through the slicer's own renumbering instead (§14).
    unpadded_bytes: bytes | None = None
    if adds_slots:
        process_slots = await asyncio.to_thread(
            _process_filament_slots, presets["process"], primary_bytes, request.plate or 1, preset_values
        )
        keep = slot_count_for_slice(file_slots, process_slots, len(filament_jsons))
        if keep < len(filament_jsons):
            logger.info(
                "Slice keeps %d of %d filaments: the project has %d and the process settings print with "
                "none of the slots past that",
                keep,
                len(filament_jsons),
                file_slots,
            )
            filament_jsons = filament_jsons[:keep]
            chosen_filaments = chosen_filaments[:keep]
            request = _request_for_slots(request, keep)
        if keep > file_slots:
            filament_jsons, added = _added_slot_profiles(filament_jsons, request.filament_colours, file_slots)
            unpadded_bytes = primary_bytes
            primary_bytes = await asyncio.to_thread(pad_project_filaments, primary_bytes, added)
    if is_3mf and request.plate != 0 and not embedded_mode:
        from backend.app.services.slicer_3mf_convert import plate_used_slots, substitute_unused_plate_filaments

        plate = request.plate or 1

        def _plate_filaments(process_json: str, items: list[str]) -> tuple[list[str], set[int] | None]:
            # The support and region slots of the settings the slice runs with, not
            # of the file: a support slot picked in the slice dialog is in no file,
            # and one the dialog or an unticked design key switched off is still in
            # it (upstream #3736). The nozzle plan places the plate's filaments by the same slots.
            support_slots = _process_filament_slots(process_json, primary_bytes, plate, preset_values, slot_map)
            return (
                substitute_unused_plate_filaments(primary_bytes, plate, items, support_slots, slot_map=slot_map),
                plate_used_slots(primary_bytes, plate, support_slots, slot_map=slot_map),
            )

        # Both read the whole 3MF: in a thread.
        filament_jsons, used_slots = await asyncio.to_thread(_plate_filaments, presets["process"], filament_jsons)
        plan_slots = {plate: used_slots}
    elif apart:
        plan_slots = await asyncio.to_thread(
            _plates_printed, primary_bytes, 0, presets["process"], preset_values, slot_map
        )
        plan_slots = {plate: slots for plate, slots in plan_slots.items() if plate in apart}

    # All plates, sliced one by one and merged, where one ``--slice 0`` cannot do it (#1493):
    # - arrange is PROJECT-WIDE: one call would lay every plate's objects out on a single bed. Whose
    #   arrange it is – a class crossing's or a ticked box – and which settings drive the slice change
    #   nothing about that.
    # - both slicers refuse the whole project over a plate with nothing on it (upstream #3971). It is
    #   left out: there is nothing to print on it.
    filled_plates: list[int] = []
    slice_each = False
    if request.plate == 0 and request.export_3mf and is_3mf:
        filled_plates, plate_count = await asyncio.to_thread(printed_plates, primary_bytes)
        slice_each = arrange or len(filled_plates) < plate_count
        if slice_each and not filled_plates:
            await service.close()
            raise HTTPException(
                status_code=400,
                detail="The project has no plates to slice: nothing stands on any of them, or the file could not be read.",
            )

    async def _slice_every_plate(slice_call, **kwargs):
        """``slice_call(plate_num, …)`` for every plate with something on it, merged into one 3MF."""
        from backend.app.services.slicer_3mf_convert import merge_plate_3mfs
        from backend.app.services.slicer_api import SliceResult

        logger.info("Slicing %d of %d plates one by one, then merging them", len(filled_plates), plate_count)

        def _plate_progress(plate_num: int):
            if progress_callback is None:
                return None
            return lambda snapshot: progress_callback(
                {**snapshot, "multi_plate_index": plate_num, "multi_plate_count": plate_count}
            )

        parts: list[tuple[int, SliceResult]] = []
        for plate_num in filled_plates:
            part = await _keep_layout_if_arrange_fails(
                functools.partial(slice_call, plate_num),
                layout_plate=plate_num,
                # A person sliced every plate: a refusal names the plate it stopped at.
                name_plate=True,
                on_progress=_plate_progress(plate_num),
                **kwargs,
            )
            parts.append((plate_num, part))
        # Rewrites whole zips (the base's repair among them): in a thread. The source gives the pictures
        # an arranged plate comes back without.
        merged = await asyncio.to_thread(
            merge_plate_3mfs, [(n, part.content) for n, part in parts], source_3mf_bytes=kwargs["model_bytes"]
        )
        return SliceResult(
            content=merged,
            print_time_seconds=sum(part.print_time_seconds for _, part in parts),
            filament_used_g=sum(part.filament_used_g for _, part in parts),
            filament_used_mm=sum(part.filament_used_mm for _, part in parts),
        )

    async def _slice_as_designed(source: bytes):
        """With the settings of the file itself – no ``--load-settings``."""
        kwargs = {
            "model_bytes": source,
            "model_filename": model_filename,
            "export_3mf": request.export_3mf,
            "arrange": arrange,
            "orient": request.auto_orient,
            "bed_type": request.bed_type,
            "request_id": progress_request_id,
        }
        if slice_each:
            return await _slice_every_plate(
                lambda plate_num, **kw: service.slice_without_profiles(plate=plate_num, **kw), **kwargs
            )
        return await _keep_layout_if_arrange_fails(
            service.slice_without_profiles,
            layout_plate=request.plate,
            plate=request.plate,
            name_plate=request.plate == 0,
            on_progress=progress_callback,
            **kwargs,
        )

    # The nozzles the file is cut for (G01·П1) are decided by ONE function, once per slice:
    # the flow per extruder and a filament map per sliced plate. The slice as designed plans
    # nothing – the file keeps its own.
    single_plate = request.plate if request.plate is not None else 1
    plan = None

    # Mixed filaments (G01·Н §9–§11): Studio's check of every mix the slice prints, the mix's colour
    # on the colours each path cuts with, and the sublayer value the slice runs with.
    profile_bytes = primary_bytes
    sublayer_from_chain = False
    filament_changes: dict[int, set[str]] = {}
    if stop == "mixes" and file_mixes is None:
        return MixFacts(())
    if file_mixes is not None:
        plates_printed = (
            dict(plan_slots)
            if plan_slots
            else await asyncio.to_thread(
                _plates_printed,
                primary_bytes,
                request.plate,
                None if embedded_mode else presets["process"],
                preset_values,
                slot_map,
            )
        )
        plates_printed = await asyncio.to_thread(_empty_plates_print_nothing, primary_bytes, plates_printed)
        printed = _union_of(plates_printed)

        def _in_slice(slot: int) -> int:
            return slot_map.new(slot) if slot_map is not None else slot

        types = file_mixes.types if embedded_mode else await _component_types(service, chosen_filaments, file_mixes)
        broken = {
            mix.slot: mix for mix in broken_mixes(file_mixes.mixes, file_mixes.physical, types, file_mixes.diameters)
        }
        for mix in broken.values():
            printed_here = printed is None or _in_slice(mix.slot) in printed
            # The renumbering checks every mix of the project, printed or not (§13); the preview shows a
            # printed one with its check, and the slice door refuses it from there.
            if (printed_here or slot_map is not None) and not (stop == "mixes" and printed_here):
                raise broken_refusal(mix)
        broken_slots = frozenset(broken)
        # The slice as designed and the crash fallback cut with the file's colours (§11).
        primary_bytes = await asyncio.to_thread(
            lambda data: recolour_mixes(data, {}, edited=mixes_edited, broken=broken_slots), primary_bytes
        )
        profile_bytes = primary_bytes
        prints_a_mix = printed is None or any(_in_slice(mix.slot) in printed for mix in file_mixes.mixes)
        if not embedded_mode:
            final_colours = {
                slot: colour
                for slot, profile in enumerate(chosen_filaments[: file_mixes.physical], start=1)
                if (colour := _profile_colour(profile))
            }
            profile_bytes = await asyncio.to_thread(
                lambda data: recolour_mixes(data, final_colours, edited=mixes_edited, broken=broken_slots),
                primary_bytes,
            )
        typed = None if embedded_mode else (request.process_overrides or {}).get(SUBLAYER_KEY)
        designer = (
            next((item.value for item in design_offered if item.key == SUBLAYER_KEY), None)
            if not embedded_mode and SUBLAYER_KEY in (request.design_overrides or [])
            else None
        )
        sublayer = effective_sublayer(
            typed=typed,
            designer=designer,
            chain=(preset_values or {}).get(SUBLAYER_KEY),
            chain_resolved=preset_values is not None,
            project=file_mixes.sublayer,
            as_designed=embedded_mode,
        )
        if stop == "mixes":
            return await asyncio.to_thread(
                mix_facts,
                primary_bytes if embedded_mode else profile_bytes,
                _in_file_numbers(plates_printed, slot_map),
                broken,
                sublayer,
                file_mixes.variable_layer_height,
            )
        if not embedded_mode and prints_a_mix and sublayer is not None:
            # Written, so the CLI never takes the project's unmarked value (M4b, M4d).
            presets["process"] = _with_process_value(presets["process"], SUBLAYER_KEY, "1" if sublayer else "0")
            sublayer_from_chain = typed is None and designer is None

    # The copy the slicer renumbers keeps dead global slot keys (§13): every one is written, as read.
    slot_keys_written: set[str] = set()
    if slot_map is not None:
        presets["process"], slot_keys_written = await asyncio.to_thread(
            _with_global_slot_keys, presets["process"], primary_bytes, preset_values, slot_map
        )

    def _nozzle_fields(filament_map: list[int] | None, *, own_hotends: bool = False) -> dict:
        fields: dict = {}
        if filament_map is not None:
            fields["filament_map"] = filament_map
        if plan is not None and plan.flow is not None:
            fields["nozzle_volume_type"] = list(plan.flow)
        if plan is not None and plan.rack is not None:
            fields["hotend_rack"] = replace(plan.rack, filaments=None) if own_hotends else plan.rack
        return fields

    async def _with_map_retry(plan_plate: int, **kwargs):
        """Slice with the plan's map; a map only the spools placed is retried as the plate's
        own (upstream ``map_was_planned``), never one a person or a nozzle size decided. The
        hotends of a direct rack are placed by spools alone: the retry leaves them to the slicer."""
        sent = plan.map_for(plan_plate) if plan is not None else None
        try:
            return await service.slice_with_profiles(**kwargs, **_nozzle_fields(sent))
        except SlicerApiServerError as exc:
            if plan is not None and plan.rack is not None and plan.rack.filaments is not None:
                logger.warning(
                    "The slicer failed %s with the filaments on hotends %s (%s); retrying with its own choice",
                    model_filename,
                    plan.rack.filaments,
                    exc,
                )
                return await service.slice_with_profiles(**kwargs, **_nozzle_fields(sent, own_hotends=True))
            if plan is None or not plan.retry_allowed(plan_plate):
                raise
            retry = plan.retry_map(plan_plate)
            logger.warning(
                "The slicer failed %s with filament map %s (%s); retrying with %s",
                model_filename,
                sent,
                exc,
                retry if retry is not None else "no filament map",
            )
            return await service.slice_with_profiles(**kwargs, **_nozzle_fields(retry))

    try:
        if not embedded_mode:
            from backend.app.services.printer_manager import printer_manager
            from backend.app.services.slice_nozzle_plan import build_plan

            if apart:
                plan_plates = apart
            elif slice_each:
                plan_plates = filled_plates
            else:
                plan_plates = [single_plate]
            plan = await build_plan(
                db,
                service=service,
                slicer=chosen,
                printer_json=presets["printer"],
                filament_jsons=filament_jsons,
                filament_colours=request.filament_colours,
                request=request,
                source_3mf=primary_bytes if is_3mf else None,
                plates=plan_plates,
                authority=ingest_authority,
                printer_manager=printer_manager,
                target_printer_id=target_printer_id,
                plate_slots=plan_slots,
                file_slots=file_slots,
                slot_map=slot_map,
            )
            for line in plan.log:
                logger.info("Slice nozzle plan for %s: %s", model_filename, line)
        if stop == "plan":
            return plan
        if not embedded_mode and (request.filament_overrides or request.filament_design_overrides):
            filament_jsons, filament_changes = await _apply_filament_settings(
                service, request, plan, filament_jsons, model_bytes if is_3mf else None
            )
        if slot_map is not None and file_mixes is not None:
            profile_bytes = await _renumbered_copy(
                service,
                profile_bytes,
                model_filename,
                slot_map=slot_map,
                project_slots=file_mixes.slots,
                printer_json=presets["printer"],
                process_json=presets["process"],
                filament_jsons=filament_jsons,
            )
        # Where the slicer arranges nothing, the objects are checked against the bed – and put on it, when
        # the project was made for another printer. ``primary_bytes`` stays on the file's own bed: the
        # retry with the file's own settings slices for that printer.
        sent_name = model_filename
        if not arrange:
            profile_bytes, sent_name = await _laid_out(profile_bytes, request.plate)
        try:
            if embedded_mode:
                # No --load-settings: feed the CLI the file's own
                # project_settings.config untouched so the designer's tweaks
                # (walls, infill, …) drive the slice. The bytes are already
                # sentinel-sanitised above, the same bytes the crash-fallback
                # uses. The resolved presets go unused here.
                result = await _slice_as_designed(profile_bytes)
                used_embedded_settings = True
            elif slice_each:
                result = await _slice_every_plate(
                    lambda plate_num, **kwargs: _with_map_retry(plate_num, plate=plate_num, **kwargs),
                    model_bytes=profile_bytes,
                    model_filename=model_filename,
                    printer_profile_json=presets["printer"],
                    process_profile_json=presets["process"],
                    filament_profile_jsons=filament_jsons,
                    export_3mf=True,
                    arrange=arrange,
                    orient=request.auto_orient,
                    bed_type=request.bed_type,
                    request_id=progress_request_id,
                )
            else:
                result = await _keep_layout_if_arrange_fails(
                    functools.partial(_with_map_retry, single_plate),
                    layout_plate=request.plate,
                    model_bytes=profile_bytes,
                    model_filename=sent_name,
                    printer_profile_json=presets["printer"],
                    process_profile_json=presets["process"],
                    filament_profile_jsons=filament_jsons,
                    plate=request.plate,
                    name_plate=request.plate == 0,
                    export_3mf=request.export_3mf,
                    arrange=arrange,
                    orient=request.auto_orient,
                    bed_type=request.bed_type,
                    request_id=progress_request_id,
                    on_progress=progress_callback,
                )
        except SlicerApiServerError as exc:
            # #1851: when the slicer CLI ran and rejected the job for a content
            # reason (off-bed object, filament/printer incompatibility, ...),
            # the chosen printer/process/filament *were* applied. Falling back
            # to the 3MF's embedded settings would silently re-slice for the
            # source file's original printer and hide the real problem — surface
            # the CLI's own reason instead. Only genuine sidecar/CLI crashes
            # (no rejection marker) fall through to the embedded-settings retry.
            if request.copies > 1 and _arrange_failed(exc):
                # The slicer says no more than that it could not arrange: with copies that is their number.
                logger.info("%d copies of plate %d were not arranged: %s", request.copies, single_plate, exc)
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"The slicer could not arrange {request.copies} copies on the plate: they may not all fit. "
                        "Try fewer copies."
                    ),
                ) from exc
            if isinstance(exc, SlicerCliRefusal):
                # The sidecar (7) named the CLI's number: a refusal of the content, always.
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            rejection = _slicer_rejection_message(str(exc))
            if rejection:
                raise HTTPException(status_code=400, detail=rejection) from exc
            if not is_3mf or embedded_mode:
                # embedded_mode already sliced with the file's own settings —
                # there is nothing to fall back TO, so surface the server error
                # (the outer handler turns it into a 502) instead of re-running
                # the identical embedded slice.
                raise
            if slot_map is not None:
                # The file's own settings after a renumbering (§13): the CLI renumbered only the support
                # pair globally, so the file's wall and infill slots would name the added slot.
                logger.warning(
                    "Slicer CLI failed %s (%s); not retrying with embedded settings: its filaments were renumbered",
                    model_filename,
                    exc,
                )
                raise
            if plan is not None and not plan.embedded_retry_allowed:
                # The file's own settings would drop a side a person picked or a nozzle size
                # closed, or a flow a person named (G01·П1 §9): the failure is reported.
                logger.warning(
                    "Slicer CLI failed %s (%s); not retrying with embedded settings: they would drop the nozzle plan",
                    model_filename,
                    exc,
                )
                raise
            from backend.app.utils.printer_models import PRINTER_MODEL_MAP

            # Standard refs are stubs named after bundled profiles. A custom
            # preset's editable label alone cannot prove its printer model.
            retry_model = _preset_printer_model(
                presets["printer"], allow_preset_name=request.printer_preset.source == "standard"
            )
            if source_model != retry_model or source_model not in PRINTER_MODEL_MAP.values():
                # An automatic retry must not publish a slice for a different
                # printer, or guess from two absent or unrecognised models.
                raise
            logger.warning(
                "Slicer CLI rejected --load-settings for %s (%s); retrying with embedded settings",
                model_filename,
                exc,
            )
            # Forward the same request_id + callback so the toast's live
            # progress keeps updating across the fallback retry instead of
            # going blank for the rest of the slice. Use the sanitised
            # bytes — the embedded-settings path also reads the same
            # project_settings.config and the same range validator runs
            # there too, so without sanitisation the fallback would die
            # on the same sentinel error (#1201). The SliceModal flags the
            # difference to the user via used_embedded_settings. A file padded for added slots
            # goes as it was: this path loads no filament profile for them to describe (#3826).
            retry_bytes = unpadded_bytes if unpadded_bytes is not None else primary_bytes
            result = await _slice_as_designed(await moves_kept(retry_bytes, placement, as_designed=True))
            used_embedded_settings = True
    except SlicerInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SlicerApiServerError as exc:
        # A refusal the CLI made by its number (the embedded-settings retry's, the
        # renumbering's) is the slicer's decision about the content, not a gateway failure.
        status = 400 if isinstance(exc, SlicerCliRefusal) else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except SlicerTimeoutError as exc:
        # 504, not 502: the slicer answered, we stopped waiting. There is no
        # base SlicerApiError handler on this route, so without this the timeout
        # would escape as a 500 with no message at all.
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except SlicerApiUnavailableError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        await service.close()

    # The CLI writes model_settings.config with unescaped quotes when given
    # settings files (BambuStudio#9699, upstream #3898). Stored repaired, so
    # Bambu Studio and our own readers can open the file.
    if request.export_3mf:
        result = result._replace(content=await asyncio.to_thread(repair_3mf_model_settings, result.content))

    # Backstop for upstream #2838. Only the standard tier, and only when the
    # presets we sent were actually used: there the sidecar resolved a bundled
    # preset by name and the bundle guarantees the start G-code, so its absence
    # is a sidecar defect we can name. A cloud, local or Orca-cloud preset
    # carries its own start G-code, and the embedded-settings fallback prints
    # the source file's — both are the user's to author, and refusing them here
    # would be us second-guessing a profile we did not resolve.
    if (
        not used_embedded_settings
        and request.printer_preset is not None
        and request.printer_preset.source == "standard"
        and start_gcode_is_missing(result.content, export_3mf=bool(request.export_3mf))
    ):
        logger.error(
            "Slice for printer preset %r came back without start G-code (%s); refusing it",
            request.printer_preset.id,
            "3mf" if request.export_3mf else "gcode",
        )
        raise HTTPException(
            status_code=502,
            detail=missing_start_gcode_message(request.printer_preset.id, installed=target.source == "installed"),
        )

    # A filament preset the sidecar's bundle cannot resolve is not an error
    # there — the CLI inherits nothing and slices with its own defaults, so a
    # PETG pick comes back as PLA at 200 C (upstream 4f10d155). Warned rather
    # than refused: the file prints, and the user may have meant a profile
    # their sidecar image predates. Skipped on the embedded-settings path,
    # which sends no filament profiles for the bundle to resolve.
    if not used_embedded_settings:
        unresolved = unresolved_filament_slots(result.content, export_3mf=bool(request.export_3mf))
        if unresolved:
            logger.warning(
                "%s",
                unresolved_filament_message(unresolved, [ref.id for ref in request.filament_presets]),
            )

    if chosen == "bambu_studio" and request.export_3mf and not used_embedded_settings:
        from backend.app.api.routes.slicer_presets import is_stock_bambu_preset, is_stock_bambu_process

        changes = changed_process_keys(process_as_selected, presets["process"])
        if sublayer_from_chain:
            # Written from the profile chain or the slicer's default: no change of the person's or the
            # designer's, so a re-slice for another printer never takes it as the designer's (§10).
            changes.discard(SUBLAYER_KEY)
        # The global slot keys written for a renumbered slice that nobody set (§13): the same.
        changes -= slot_keys_written
        if changes and await is_stock_bambu_process(db, user, request.process_preset):
            result = result._replace(content=await asyncio.to_thread(record_process_changes, result.content, changes))
        stock_filaments = {
            slot: keys
            for slot, keys in filament_changes.items()
            if keys
            and slot - 1 < len(request.filament_presets)
            and await is_stock_bambu_preset(db, user, request.filament_presets[slot - 1], "filament")
        }
        if stock_filaments:
            result = result._replace(
                content=await asyncio.to_thread(record_filament_changes, result.content, stock_filaments)
            )

    return result, used_embedded_settings


async def _plates_to_redraw(request, sliced: bytes, source: bytes) -> list[int]:
    """The plates whose picture, carried over from the source, shows what this slice changed."""
    plates = set(await preview_disk(recoloured_plates, sliced, source))
    if placement := effective_edits(request):
        plates |= await preview_disk(edited_plates, source, placement)
    if request.copies > 1:
        plates.add(request.plate or 1)
    return sorted(plates)


async def slice_and_persist(
    db: AsyncSession,
    *,
    model_bytes: bytes,
    model_filename: str,
    folder_id: int | None,
    extra_metadata: dict | None,
    request,  # SliceRequest
    current_user_id: int | None,
    job_id: int | None = None,
    ingest_authority=None,
    source_proof=None,
    folder_actor: FolderActor | None = None,
    plate_of: tuple[int, int] | None = None,
    target: SlicerTarget | None = None,
):
    """Slice a model and save the result as a new ``LibraryFile`` in
    ``folder_id`` (same folder as the source by convention).

    ``folder_actor``: who the job was accepted for (N56). The result goes into
    ``folder_id`` only while that actor may still write there — asked when the result
    is published, never at accept — else into the root.

    Always exports as ``.gcode.3mf`` so the existing library thumbnail
    pipeline works on the new file. Plain ``.gcode`` would have no embedded
    thumbnail to extract.
    """
    from backend.app.schemas.slicer import SliceResponse

    library_request = request.model_copy(update={"export_3mf": True})

    credential_snapshots = []
    result, used_embedded_settings = await _run_slicer_with_fallback(
        db,
        model_bytes=model_bytes,
        model_filename=model_filename,
        request=library_request,
        current_user_id=current_user_id,
        job_id=job_id,
        ingest_authority=ingest_authority,
        credential_snapshots=credential_snapshots,
        plate_of=plate_of,
        target=target,
    )

    # The sidecar CLI doesn't render preview thumbnails when fed a bare
    # STL — the resulting .gcode.3mf has no Metadata/plate_1.png and the
    # library card shows an empty tile. Inject the source STL's
    # thumbnail (rendering one on the fly when the source row has none
    # yet) so the sliced row carries a real preview. Hash + write below
    # use the post-injection bytes so file_hash matches what's on disk.
    sliced_bytes = result.content
    source_lib_file_id = (extra_metadata or {}).get("sliced_from_library_file_id")
    preview_source = None
    if source_lib_file_id is not None:
        src_row = (
            await db.execute(LibraryFile.active().where(LibraryFile.id == source_lib_file_id))
        ).scalar_one_or_none()
        if src_row is not None:
            preview_source = PreviewSource.capture(
                src_row, authority=ingest_authority, permission=Permission.LIBRARY_UPLOAD.value
            )
    # Slicer job updates have their own commits; this is the source-read owner
    # boundary. Never hold its connection through the local preview service.
    await db.commit()
    sliced_bytes = await sliced_preview(
        db,
        sliced_bytes,
        model_bytes=model_bytes,
        # An STL turned for this slice looks different from its library file, whose picture would be taken.
        source=None if effective_edits(request) else preview_source,
        redraw=await _plates_to_redraw(request, sliced_bytes, model_bytes),
    )

    # ⚠️ ``model_filename`` can be built from the source's embedded
    # ``print_name``, which is free text. Managed storage names the file after
    # a UUID and never sees this, but the library row shows it either way — and
    # a "/" in it is a path separator, not a character.
    base_name = model_filename.rsplit(".", 1)[0]
    safe_base = safe_path_component(base_name, fallback="sliced", max_bytes=MAX_FILENAME_BYTES - len(b".gcode.3mf"))
    out_filename = f"{safe_base}.gcode.3mf"
    # Write next to the source when the source lives on an external mount. The
    # folder is loaded here rather than passed in because every caller already
    # has only the id.
    target_folder: LibraryFolder | None = None
    if folder_id is not None and folder_actor is not None:
        # The source's folder may have gone private, or gone, while the job ran (N56).
        folder_id = await result_folder_id(db, folder_id, folder_actor)
    if folder_id is not None:
        folder_result = await db.execute(select(LibraryFolder).where(LibraryFolder.id == folder_id))
        target_folder = folder_result.scalar_one_or_none()
    out_path, out_is_external, external_fallback = _resolve_slice_destination(
        target_folder, out_filename, held=await _held_names(db, target_folder)
    )
    if out_is_external:
        # _unique_external_name may have suffixed it; the library row has to
        # show the name the file actually has on the share, or the two drift.
        out_filename = out_path.name
    if external_fallback:
        logger.warning(
            "Slice output for %s stored in managed library instead of external folder %s: %s",
            model_filename,
            target_folder.external_path if target_folder else None,
            external_fallback,
        )
    # Last-resort plate-thumbnail fill: the BS/Orca sidecar CLIs skip
    # plate_N.png in headless --export-3mf, so STEP/STP sources, preview-less
    # 3MF sources, and plates 2..N of multi-plate slices land here with no
    # thumbnail. The STL-source injection above already covers plate_1 for
    # library-STL slices (higher fidelity) — this checker skips any plate that
    # already has a PNG, so it only fills the blanks. Best-effort: returns the
    # bytes unchanged on any render error, so a slice never fails on a thumb.
    await db.commit()  # release destination lookup before file preparation
    # A new library file's initial write, owned like every other (``upload_writes``): a
    # restore drains it before replacing the storage, or refuses.
    from backend.app.services.library_file_runtime import UploadWritesClosed, upload_writes

    try:
        await upload_writes.run(_write_upload, out_path, sliced_bytes)
    except UploadWritesClosed as exc:
        raise HTTPException(503, UPLOADS_CLOSED) from exc

    prepared = await _prepare_library_source(out_path, out_filename)
    thumbnail_relative = await _publish_prepared_thumbnail(prepared)
    parsed_metadata = prepared.metadata
    filament_g = await _sliced_grams(out_path, result.filament_used_g)

    # Drop the embedded ``print_name`` (see _without_print_name) so the sliced
    # row's display falls back to its ".gcode.3mf" filename instead of the
    # source file's project title, which would make the two indistinguishable.
    metadata: dict = dict(_without_print_name(parsed_metadata) or {})
    metadata.update(
        {
            "print_time_seconds": result.print_time_seconds,
            "filament_used_g": filament_g,
            "filament_used_mm": result.filament_used_mm,
        }
    )
    if used_embedded_settings:
        metadata["used_embedded_settings"] = True
    if extra_metadata:
        metadata.update(extra_metadata)

    # Slicing the same source twice with the same settings yields the same
    # bytes, so this path produces duplicates readily. ``find_reusable_row`` is
    # the one place that decides; an existing row is returned as-is, keeping its
    # name, folder and print history.
    sliced_hash = prepared.digest
    from backend.app.services.cloud_credentials import guard_snapshot
    from backend.app.services.domain_authority import guard
    from backend.app.services.library_ingest import prepare_reuse

    try:
        presence = await prepare_reuse(
            db, content_hash=sliced_hash, access=await read_access(db, authority=ingest_authority)
        )
        _, principal = await guard(db, ingest_authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
        if principal is not None:
            current_user_id = principal.user.id
        for credential in credential_snapshots:
            await guard_snapshot(db, credential)
        # The products a project assembled here, or a ready 3MF of DrukArmy's, is in now: what is sliced of it is a
        # copy of what stands in them already, so it goes there without the right to change them (specs
        # drukarmy-prepare §4, drukarmy-files §2).
        project_products: set[int] = set()
        if source_proof is not None:
            row = await db.scalar(
                LibraryFile.active().where(LibraryFile.id == source_proof.id).execution_options(populate_existing=True)
            )
            if not source_proof.matches(row):
                raise HTTPException(409, {"code": "source_changed"})
            (await read_access(db, authority=ingest_authority)).ensure(row)
            if is_assembled(row.file_metadata) or (
                row.file_type == "3mf" and await drukarmy_files.is_theirs(db, row.id)
            ):
                project_products = await linked_product_ids(db, row.id)
        reusable = await find_reusable_row(
            db,
            content_hash=sliced_hash,
            presence=presence,
            access=await read_access(db, user_id=current_user_id, authority=ingest_authority),
        )
    except BaseException:
        out_path.unlink(missing_ok=True)
        await db.rollback()
        raise
    if reusable is not None:
        existing, present = reusable
        if present:
            # ⚠️ The sliced bytes are already written — remove them, or a
            # deduplication feature becomes an orphan-file generator.
            out_path.unlink(missing_ok=True)
            not_joined = False
            if existing.created_by_id == current_user_id:
                await join_products(db, existing.id, project_products)
            elif project_products:
                not_joined = bool(project_products - await linked_product_ids(db, existing.id))
            await db.commit()
            return SliceResponse(
                library_file_id=existing.id,
                name=existing.filename,
                not_joined=not_joined,
                print_time_seconds=result.print_time_seconds,
                filament_used_g=filament_g,
                filament_used_mm=result.filament_used_mm,
                used_embedded_settings=used_embedded_settings,
                external_write_fallback=external_fallback,
            )

    new_file = LibraryFile(
        folder_id=folder_id,
        filename=out_filename,
        is_external=out_is_external,
        file_path=_stored_file_path(out_path, out_is_external),
        # Sliced output is a ``.gcode.3mf`` zip with embedded G-code, but the
        # user-facing meaning is "ready-to-print G-code" — using ``"gcode"``
        # gives it the same badge as plain .gcode files and distinguishes it
        # from un-sliced ``.3mf`` source models. ``compute_file_tags`` adds
        # both ``gcode`` AND ``3mf`` tags so the composite badge restores
        # the visual distinction in the UI.
        file_type="gcode",
        skip_objects_supported=skip_objects_supported_from_metadata(metadata),
        file_size=len(sliced_bytes),
        file_hash=sliced_hash,
        thumbnail_path=thumbnail_relative,
        file_metadata=metadata,
        source_type="sliced",
        created_by_id=current_user_id,
    )
    # Our own slicer bakes no swap sequence, whatever the model was called.
    swap_compatibility.declare_ingest(new_file, False, origin="generated")
    db.add(new_file)
    await db.flush()
    await sync_system_tags(db, new_file)
    # Inherit the target folder's products + plant matching plate rows so a
    # sliced ``.gcode.3mf`` lands in the product's recipe automatically.
    # ``slice_and_persist`` doesn't load the folder itself — fetch with
    # selectinload so the inherit helper doesn't trip async lazy-load.
    if folder_id is not None:
        target_folder_for_inherit = (
            await db.execute(
                select(LibraryFolder).where(LibraryFolder.id == folder_id).options(selectinload(LibraryFolder.products))
            )
        ).scalar_one_or_none()
        if target_folder_for_inherit is not None:
            await inherit_folder_products(db, new_file, target_folder_for_inherit)
    await join_products(db, new_file.id, project_products)
    await db.commit()
    # No refresh: expire_on_commit=False keeps id/filename accessible, and
    # refreshing here flakes under pytest-xdist when teardown of a sibling
    # test races the SELECT. Upstream Bambuddy b42aaca5.

    return SliceResponse(
        library_file_id=new_file.id,
        name=new_file.filename,
        print_time_seconds=result.print_time_seconds,
        filament_used_g=filament_g,
        filament_used_mm=result.filament_used_mm,
        used_embedded_settings=used_embedded_settings,
        external_write_fallback=external_fallback,
    )


async def slice_and_persist_as_archive(
    db: AsyncSession,
    *,
    model_bytes: bytes,
    model_filename: str,
    request,  # SliceRequest
    source_archive,  # PrintArchive — hint kept loose to avoid cyclic import
    current_user_id: int | None,
    job_id: int | None = None,
    ingest_authority=None,
    source_proof=None,
    plate_of: tuple[int, int] | None = None,
    target: SlicerTarget | None = None,
):
    """Slice a model and save the result as a new ``PrintArchive`` row,
    inheriting printer / makerworld metadata from the source archive —
    never its order. Always exports as a ``.gcode.3mf`` so the existing thumbnail
    and plates infrastructure works on the new archive."""
    import copy
    from types import SimpleNamespace

    from backend.app.schemas.slicer import SliceArchiveResponse

    # Keep scalar provenance across release/re-slice; do not lazy-load an
    # expired source archive after the long-running preview attempt.
    source_archive = SimpleNamespace(
        **{
            name: copy.deepcopy(getattr(source_archive, name))
            for name in (
                "id",
                "printer_id",
                "file_path",
                "extra_data",
                "filament_type",
                "filament_color",
                "sliced_for_model",
                "print_name",
                "layer_height",
                "nozzle_diameter",
                "makerworld_url",
                "designer",
            )
        }
    )

    archive_request = request.model_copy(update={"export_3mf": True})

    credential_snapshots = []
    result, used_embedded_settings = await _run_slicer_with_fallback(
        db,
        model_bytes=model_bytes,
        model_filename=model_filename,
        request=archive_request,
        job_id=job_id,
        current_user_id=current_user_id,
        ingest_authority=ingest_authority,
        credential_snapshots=credential_snapshots,
        target_printer_id=source_archive.printer_id,
        plate_of=plate_of,
        target=target,
    )

    await db.commit()
    redraw = await _plates_to_redraw(request, result.content, model_bytes)
    result = result._replace(content=await sliced_preview(db, result.content, redraw=redraw))

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    printer_folder = str(source_archive.printer_id) if source_archive.printer_id is not None else "unassigned"

    # ⚠️ ``model_filename`` is built from the archive's display name, which comes
    # from the 3MF's own metadata — whatever the model's author typed. A "/" in
    # it is a path SEPARATOR: both joins below silently gain a level,
    # ``mkdir(parents=True)`` makes the one the folder implied, and the file's
    # own join then lands on a parent nobody created. The containment check does
    # not catch it — the deeper path is still under archive_dir, so it passes
    # and fails afterwards on ENOENT.
    #
    # Reduced to a single component first, leaving room for the prefix and the
    # extension wrapped around it.
    base_name = model_filename.rsplit(".", 1)[0]
    reserve = max(len(f"{timestamp}__sliced".encode()), len(b".gcode.3mf"))
    safe_base = safe_path_component(
        base_name, fallback=f"archive_{source_archive.id}", max_bytes=MAX_FILENAME_BYTES - reserve
    )
    out_filename = f"{safe_base}.gcode.3mf"
    archive_subdir = f"{timestamp}_{safe_base}_sliced"

    # The reduction is what makes both joins single-component; these stay as the
    # backstop that says so, and would catch a future edit reaching around it.
    archive_dir = safe_join_under(app_settings.archive_dir, printer_folder, archive_subdir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    out_path = safe_join_under(archive_dir, out_filename)
    # See slice_and_persist: the BS/Orca sidecar CLIs don't embed plate_N.png
    # in headless --export-3mf, so a re-sliced archive often has no thumbnail.
    # Render + inject server-side (SliceResult is a NamedTuple, so _replace).
    # No-op when the slicer did embed (desktop Studio); best-effort on error.
    # The write is the slice job's: a restore closes slice_dispatch and waits for each job's end, and
    # preview_disk joins this thread even when the job is cancelled -- storage is never replaced under it.
    await preview_disk(out_path.write_bytes, result.content)

    # Thumbnail for the new archive card. Priority: (1) the source archive's
    # own ``plate_{N}.png`` (the GUI render of the plate being re-sliced —
    # closest to "what's printing"; with --arrange the layout may differ
    # slightly but objects/colours match) – unless this slice changed what it
    # shows (``redraw``) –, else (2) the ThreeMFParser fallback
    # on the sliced output. BS CLI often leaves the per-plate preview empty on
    # a re-slice, so without (1) the card falls through to unrelated cover art
    # (#1493 follow-up). Failures don't fail the slice.
    plate_num = request.plate or 1
    thumbnail_path: str | None = None
    parsed_metadata: dict = {}

    src_3mf_path = app_settings.base_dir / source_archive.file_path
    source_plate_bytes = None
    if plate_num not in redraw:
        source_plate_bytes = await preview_disk(_read_3mf_entry, src_3mf_path, f"Metadata/plate_{plate_num}.png")
    if source_plate_bytes:
        thumb_dest = archive_dir / "thumbnail.png"
        thumb_dest.write_bytes(source_plate_bytes)
        thumbnail_path = str(thumb_dest.relative_to(app_settings.base_dir))

    try:
        parser = ThreeMFParser(str(out_path), plate_number=plate_num)
        parsed = await preview_disk(parser.parse)
        if thumbnail_path is None:
            thumb_data = parsed.get("_thumbnail_data")
            thumb_ext = parsed.get("_thumbnail_ext", ".png")
            if thumb_data:
                thumb_dest = archive_dir / f"thumbnail{thumb_ext}"
                thumb_dest.write_bytes(thumb_data)
                thumbnail_path = str(thumb_dest.relative_to(app_settings.base_dir))
        parsed_metadata = {k: v for k, v in parsed.items() if not k.startswith("_")}
    except Exception as exc:
        logger.warning("Failed to parse sliced 3MF metadata for %s: %s", out_filename, exc)

    filament_g = await _sliced_grams(out_path, result.filament_used_g)
    metadata = dict(source_archive.extra_data) if source_archive.extra_data else {}
    # A re-slice is a new artifact, never the source's physical print run.
    from backend.app.services.print_run_metadata import without_run_identity

    metadata = without_run_identity(metadata)
    metadata.update(parsed_metadata)
    metadata.update(
        {
            "sliced_from_archive_id": source_archive.id,
            "print_time_seconds": result.print_time_seconds,
            "filament_used_g": filament_g,
            "filament_used_mm": result.filament_used_mm,
        }
    )
    if used_embedded_settings:
        metadata["used_embedded_settings"] = True

    # Prefer the actually-used filament list from the sliced output's
    # slice_info.config (parsed_metadata.filament_* — only entries with
    # used_g > 0). Falling back to the source_archive's list would
    # surface every project-wide AMS slot, including ones the picked
    # plate doesn't use.
    new_filament_type = parsed_metadata.get("filament_type") or source_archive.filament_type
    new_filament_color = parsed_metadata.get("filament_color") or source_archive.filament_color

    # When the user re-slices for a different printer model than the source,
    # the source's printer_id no longer represents where the new archive can
    # be reprinted. The archive card and reprint modal read printer_id first
    # and only fall back to sliced_for_model when it's None, so leaving the
    # inherited id makes a cross-model re-slice display the source printer's
    # name. Clear it on cross-model re-slice (mirrors the sliced_for_model
    # copy below). Upstream Bambuddy c0c07bc5.
    new_target_model = parsed_metadata.get("sliced_for_model") or source_archive.sliced_for_model
    is_cross_model_reslice = (
        new_target_model is not None
        and source_archive.sliced_for_model is not None
        and new_target_model != source_archive.sliced_for_model
    )
    new_printer_id = None if is_cross_model_reslice else source_archive.printer_id
    sliced_hash = await preview_disk(lambda: hashlib.sha256(result.content).hexdigest())

    # ⚠️ Never the source's order (WS-13 E13 ARC-09): this row is a sliced file, not a
    # print — under an order it would add its time and grams to the order's figures.
    from backend.app.services.cloud_credentials import guard_snapshot
    from backend.app.services.domain_authority import guard

    try:
        await db.commit()
        _, principal = await guard(db, ingest_authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
        if principal is not None:
            current_user_id = principal.user.id
        for credential in credential_snapshots:
            await guard_snapshot(db, credential)
        if source_proof is not None:
            current_source = await db.scalar(
                PrintArchive.active()
                .where(PrintArchive.id == source_proof[0])
                .execution_options(populate_existing=True)
            )
            if (
                current_source is None
                or (
                    current_source.id,
                    current_source.recovery_identity,
                    current_source.file_path,
                    current_source.source_3mf_path,
                )
                != source_proof
            ):
                raise HTTPException(409, {"code": "source_changed"})
            if principal is not None:
                permissions = principal.user.get_permissions()
                from backend.app.core.auth import authorize_api_key

                if principal.api_key is not None:
                    await authorize_api_key(db, principal.api_key, [Permission.ARCHIVES_READ_ALL])
                elif (
                    Permission.ARCHIVES_READ_ALL.value not in permissions
                    and current_source.created_by_id != principal.user.id
                ):
                    raise HTTPException(404, "Archive not found")
    except BaseException:
        out_path.unlink(missing_ok=True)
        await db.rollback()
        raise

    new_archive = PrintArchive(
        printer_id=new_printer_id,
        created_by_id=current_user_id,
        filename=out_filename,
        file_path=str(out_path.relative_to(app_settings.base_dir)),
        file_size=len(result.content),
        content_hash=sliced_hash,
        source_content_hash=sliced_hash,
        thumbnail_path=thumbnail_path,
        # Inherit identity from the source archive so the new entry shows up
        # alongside its sibling in the archives list; one file per plate names
        # the plate (``base_name`` has it already), or every card reads the same.
        print_name=(source_archive.print_name or base_name)
        + (f" - plate {plate_of[0]}" if plate_of and source_archive.print_name else "")
        + " (re-sliced)",
        print_time_seconds=result.print_time_seconds,
        filament_used_grams=filament_g or None,
        filament_type=new_filament_type,
        filament_color=new_filament_color,
        layer_height=source_archive.layer_height,
        nozzle_diameter=source_archive.nozzle_diameter,
        sliced_for_model=source_archive.sliced_for_model,
        makerworld_url=source_archive.makerworld_url,
        designer=source_archive.designer,
        # Sliced-but-not-printed: keep status default ("completed") so it
        # surfaces in the normal archives list, but do not stamp
        # started/completed_at — the user hasn't actually printed it yet.
        extra_data=metadata,
        skip_objects_supported=skip_objects_supported_from_metadata(metadata),
    )
    # Our own slicer output carries no baked swap sequence, whatever the source
    # declared: the record copied along with the source's metadata is replaced,
    # not inherited (swap-source-lifecycle spec r4 §4).
    swap_compatibility.write_archive_fact(new_archive, False)
    db.add(new_archive)
    await db.commit()
    await db.refresh(new_archive)

    return SliceArchiveResponse(
        archive_id=new_archive.id,
        name=new_archive.print_name or out_filename,
        print_time_seconds=result.print_time_seconds,
        # The weight the archive holds, read from the sliced file (upstream #3764).
        filament_used_g=filament_g,
        filament_used_mm=result.filament_used_mm,
        used_embedded_settings=used_embedded_settings,
    )


def _plan_preview(plan) -> SlicePlanPreview:
    """The preview of a plan: its facts as the plan made them, nothing decided here."""
    if plan is None:
        return SlicePlanPreview()
    profile = plan.profile
    count = profile.count if profile is not None else len(plan.flow or ())
    extruders = []
    for extruder in range(1, count + 1):
        side = None
        if profile is not None and profile.count == 2:
            mqtt = profile.physical_map[extruder - 1]
            side = "left" if mqtt == 1 else "right" if mqtt == 0 else None
        if plan.flow is not None:
            source, printer_id = plan.flow_sources[extruder - 1] if plan.flow_sources else ("person", None)
            flow = plan.flow[extruder - 1]
        elif plan.rack is not None:
            source, printer_id, flow = "rack", plan.rack.printer_id, None
        else:
            source, printer_id, flow = "none", None, None
        extruders.append(
            SlicePlanExtruder(
                extruder=extruder,
                side=side,
                flow=flow,
                source=source,
                printer_id=printer_id,
                printer_name=plan.printer_names.get(printer_id) if printer_id is not None else None,
            )
        )
    from backend.app.services.filament_overrides import slot_sides

    decisions = [plan.maps[plate] for plate in sorted(plan.maps)]
    filaments = []
    hotends = (plan.rack.filaments if plan.rack is not None else None) or ()
    for index in range(max([len(hotends), *(len(d.reasons) for d in decisions)])):
        # A per-plate loop has a map per plate: a filament shows the side they all agree on.
        sides = {d.sent[index] if d.sent is not None else None for d in decisions}
        reasons = {d.reasons[index] for d in decisions if index < len(d.reasons)}
        hotend = hotends[index] if index < len(hotends) else None
        if hotend is not None:
            reasons = {"spool" if index + 1 in plan.rack.by_spool else None}
        # Where its typed filament settings go: the slice's own rule, so the tab shows that variant.
        written = slot_sides(plan, index + 1)
        filaments.append(
            SlicePlanFilament(
                index=index + 1,
                side=sides.pop() if len(sides) == 1 else None,
                reason=reasons.pop() if len(reasons) == 1 else None,
                sides=sorted(written) if written is not None else None,
                hotend=hotend,
                hotend_flow=plan.rack.volume_types[hotend - 1] if hotend is not None else None,
            )
        )
    every_plate = plan.maps.get(0)
    return SlicePlanPreview(
        extruders=extruders,
        filaments=filaments,
        closed_sides=sorted(set().union(*(d.closed for d in decisions))),
        all_plates_note=bool(
            every_plate is not None
            and every_plate.sent is not None
            and ("person" in every_plate.steps or every_plate.own_plate_map)
        ),
    )


async def slice_plan_preview(
    db: AsyncSession,
    *,
    model_bytes: bytes,
    model_filename: str,
    request,
    current_user_id: int | None,
    ingest_authority,
    target_printer_id: int | None = None,
) -> SlicePlanPreview:
    """What the slice with this body would send about the printers' nozzles: the same
    preparation and the same plan as the slice (``_run_slicer_with_fallback(stop="plan")``).
    A refusal on the way is said in the reader's language, as the preview's answer. Both slice
    doors export a 3MF, which is what sends an arranged slice of all plates plate by plate."""
    from backend.app.i18n.api_errors import refusal_language, translate_detail

    try:
        plan = await _run_slicer_with_fallback(
            db,
            model_bytes=model_bytes,
            model_filename=model_filename,
            request=request.model_copy(update={"export_3mf": True}),
            current_user_id=current_user_id,
            ingest_authority=ingest_authority,
            credential_snapshots=[],
            target_printer_id=target_printer_id,
            stop="plan",
        )
    except HTTPException as exc:
        detail = translate_detail(exc.detail, refusal_language())
        return SlicePlanPreview(refusal=detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False))
    return _plan_preview(plan)


async def _mix_facts(db: AsyncSession, *, model_bytes, model_filename, request, current_user_id, ingest_authority):
    """The slice's preparation for its path, stopped before the nozzle plan (G01·Н §11)."""
    return await _run_slicer_with_fallback(
        db,
        model_bytes=model_bytes,
        model_filename=model_filename,
        request=request.model_copy(update={"export_3mf": True}),
        current_user_id=current_user_id,
        ingest_authority=ingest_authority,
        credential_snapshots=[],
        stop="mixes",
    )


def _mix_preview(facts: MixFacts) -> SliceMixPreview:
    return SliceMixPreview(
        plates=[
            SliceMixPreviewPlate(
                plate=plate.plate,
                mixes=[
                    SliceMixPreviewMix(
                        slot=mix.slot,
                        components=list(mix.components),
                        colour=mix.colour,
                        ratios=list(mix.ratios),
                        gradient=mix.gradient,
                        curve=mix.curve,
                        per_part=mix.per_part,
                        broken=broken.reason if broken is not None else None,
                    )
                    for mix, broken in plate.mixes
                ],
                sublayer=plate.sublayer,
                variable_layer_height=plate.variable_layer_height,
            )
            for plate in facts.plates
        ]
    )


async def slice_mix_preview(
    db: AsyncSession, *, model_bytes, model_filename, request, current_user_id, ingest_authority
) -> SliceMixPreview:
    """The Slice dialog's mix preview: per sliced plate the mixes it prints on the body's path – colour,
    shares after the edits, Studio's check – the sublayer value and the variable layer height. Facts of the
    file and the body, never of printers; a refusal on the way is the answer's, in the reader's language."""
    from backend.app.i18n.api_errors import refusal_language, translate_detail

    try:
        facts = await _mix_facts(
            db,
            model_bytes=model_bytes,
            model_filename=model_filename,
            request=request,
            current_user_id=current_user_id,
            ingest_authority=ingest_authority,
        )
    except HTTPException as exc:
        return _mix_preview_refusal(exc, translate_detail(exc.detail, refusal_language()))
    return _mix_preview(facts)


def _mix_preview_refusal(exc: HTTPException, detail: object) -> SliceMixPreview:
    """A refusal met on the way: its sentence, and the code and facts of one that has them (a mix's
    names its slot IN THE FILE; the dialog says it again with the number it shows, §10)."""
    if isinstance(exc, MixRefusal):
        return SliceMixPreview(refusal=str(detail), refusal_code=exc.code, refusal_facts=dict(exc.facts))
    if isinstance(detail, dict) and isinstance(detail.get("error"), str):
        facts = {key: value for key, value in detail.items() if key not in ("error", "message")}
        message = detail.get("message")
        return SliceMixPreview(
            refusal=message if isinstance(message, str) else json.dumps(detail, ensure_ascii=False),
            refusal_code=detail["error"],
            refusal_facts=facts,
        )
    return SliceMixPreview(refusal=detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False))


async def refuse_mix_problems(
    db: AsyncSession, *, model_bytes, model_filename, request, current_user_id, ingest_authority
) -> None:
    """A slice door's check of a file with mixes, before its job is queued (G01·Н §9).

    A physical slot after a mix, or a broken mix a sliced plate prints, refuses 422 with
    ``{"error", "message", …}`` so the open dialog says it with the number it shows. Any other
    refusal on the way is the job's to meet and report.
    """
    if not model_filename.lower().endswith(".3mf"):
        return
    if await asyncio.to_thread(read_project_mixes, model_bytes) is None:
        return
    try:
        facts = await _mix_facts(
            db,
            model_bytes=model_bytes,
            model_filename=model_filename,
            request=request,
            current_user_id=current_user_id,
            ingest_authority=ingest_authority,
        )
    except MixRefusal as refusal:
        raise refusal.as_json() from refusal
    except HTTPException:
        return
    for plate in facts.plates:
        for _mix, broken in plate.mixes:
            if broken is not None:
                raise broken_refusal(broken).as_json()


@dataclass(frozen=True)
class _LibrarySliceSource:
    request: Any
    lib_file: LibraryFile
    ingest_authority: Any
    model_bytes: bytes
    model_filename: str
    user_id: int | None
    actor: Any
    scope: Any


async def _library_slice_source(
    file_id: int,
    request_body: dict,
    http_request: Request,
    db: AsyncSession,
    *,
    current_user: User | None,
    api_key_cloud_owner: User | None,
) -> _LibrarySliceSource:
    """The slice door's checks and its file, for the slice and for its plan's preview alike:
    the body, the file the caller may read, its type, its bytes and the captured authority.
    Ends the request's transaction before the bytes are read."""
    from backend.app.schemas.slicer import SliceRequest

    # Validate the body via the schema explicitly so the route's loose
    # ``dict`` annotation doesn't bypass the validator's preset normalisation
    # + multi-slot promotion logic.
    try:
        request = SliceRequest.model_validate(request_body)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await refuse_unsliceable_request(db, request)

    src_result = await db.execute(LibraryFile.active().where(LibraryFile.id == file_id))
    lib_file = src_result.scalar_one_or_none()
    # Per-row ownership gate (IDOR fix): LIBRARY_UPLOAD alone let a READ_OWN
    # caller slice another user's model by raw id even though GET on that id
    # returned 404 — the sliced output was then attributed to and downloadable
    # by the requester. API-key / auth-disabled callers (current_user is None)
    # keep can_read_all=True — no per-row identity.
    from backend.app.api.routes.library_thumbnail_jobs import request_authority
    from backend.app.core.auth import acting_user, library_name_scope

    actor = await acting_user(http_request, db, current_user)
    scope = await library_name_scope(http_request, db, actor)
    if not file_name_visible(lib_file, actor, scope):
        raise HTTPException(404, "File not found")
    ingest_authority = await request_authority(http_request, current_user)

    src_lower = (lib_file.filename or "").lower()
    if src_lower.endswith(".step") or src_lower.endswith(".stp"):
        # ⚠️ Neither slicer's CLI can load a STEP: OrcaSlicer and BambuStudio
        # both answer "Unknown file format. Input file must have .stl, .obj,
        # .amf(.xml) extension." Accepting the job here meant reading the file,
        # converting it and uploading it before the sidecar rejected it as
        # unparseable — which reads as a corrupt model rather than an
        # unsupported format. Say so before any of that happens.
        #
        # Open in Slicer is unaffected and still hands a STEP to the desktop
        # application, which opens it fine. That was always the working path.
        raise HTTPException(
            status_code=400,
            detail=(
                "STEP files cannot be sliced here. The OrcaSlicer and Bambu Studio command-line "
                "slicers load only STL and 3MF – open the STEP in your slicer and export it as "
                "one of those first."
            ),
        )
    if not (src_lower.endswith(".stl") or src_lower.endswith(".3mf")):
        raise HTTPException(status_code=400, detail="Source file must be STL or 3MF")

    src_path = to_absolute_path(lib_file.file_path)
    if not src_path or not src_path.exists():
        raise HTTPException(status_code=404, detail="Source file missing on disk")

    # Capture inputs the bg task needs — the request DB session is closed
    # before the background task runs.
    await db.commit()
    model_bytes = await preview_disk(src_path.read_bytes)
    # A print file from Studio or the printer has no model left to slice (upstream #4065).
    if await asyncio.to_thread(printed_3mf_without_model, model_bytes):
        raise HTTPException(status_code=400, detail=PRINTED_3MF_WITHOUT_MODEL_DETAIL)

    # JWT user wins; fall back to the API key's owner so a cloud-scoped key
    # spends *that* user's token (#1182). The id is what the bg task needs —
    # it re-loads the User in its own session to look up cloud creds.
    cloud_token_user = current_user or api_key_cloud_owner
    user_id = cloud_token_user.id if cloud_token_user else None

    # If the source has a ``print_name`` in its metadata (BambuStudio always
    # sets this; OrcaSlicer often leaves it blank), derive the sliced
    # output's filename from it instead of the raw filename. The source
    # row's display already prefers print_name, so the sliced row's
    # filename ("Piggo the piggy bank.gcode.3mf") will match the source's
    # display name ("Piggo the piggy bank") with the gcode extension added.
    src_print_name = None
    if lib_file.file_metadata:
        candidate = lib_file.file_metadata.get("print_name")
        if isinstance(candidate, str) and candidate.strip():
            src_print_name = candidate.strip()
    src_ext = Path(lib_file.filename).suffix.lower() or ".3mf"
    model_filename = f"{src_print_name}{src_ext}" if src_print_name else lib_file.filename
    return _LibrarySliceSource(request, lib_file, ingest_authority, model_bytes, model_filename, user_id, actor, scope)


@router.post("/files/{file_id}/slice", status_code=202)
async def slice_library_file(
    file_id: int,
    request_body: dict,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Enqueue a slice job for a library file. Returns 202 + job_id; the
    slice runs in the background, the caller polls ``GET /slice-jobs/{id}``.

    When the caller authenticates via API key, ``current_user`` is None.
    ``api_key_cloud_owner`` resolves to the key's owner *only* when
    ``can_access_cloud=True`` is set on that key — that lets cloud presets
    referenced by the slice request (printer/process/filament IDs in the
    ``cloud:...`` form) bind to the owner's per-user Bambu Cloud token.
    Without an owner, the slicer falls through to local + bundled presets;
    cloud-only presets fail upstream with the existing "preset not found"
    error (#1182).
    """
    from backend.app.core.database import async_session
    from backend.app.services.slice_dispatch import (
        http_exception_to_job_error,
        slice_dispatch,
    )

    source = await _library_slice_source(
        file_id, request_body, http_request, db, current_user=current_user, api_key_cloud_owner=api_key_cloud_owner
    )
    request, lib_file, ingest_authority = source.request, source.lib_file, source.ingest_authority
    model_bytes, model_filename, user_id = source.model_bytes, source.model_filename, source.user_id
    actor, scope = source.actor, source.scope
    await refuse_mix_problems(
        db,
        model_bytes=model_bytes,
        model_filename=model_filename,
        request=request,
        current_user_id=user_id,
        ingest_authority=ingest_authority,
    )
    folder_id = lib_file.folder_id
    source_lib_file_id = lib_file.id
    from backend.app.services.library_identity import LibraryIdentity

    # The row the caller chose (A32): checked again before the result is published.
    source_proof = LibraryIdentity.capture(lib_file)

    async def _run(job_id: int):
        async with async_session() as task_db:
            try:
                responses = await slice_each_plate(
                    lambda part: slice_and_persist(
                        task_db,
                        model_bytes=model_bytes,
                        model_filename=part.name,
                        folder_id=folder_id,
                        extra_metadata={"sliced_from_library_file_id": source_lib_file_id},
                        request=part.request,
                        current_user_id=user_id,
                        job_id=job_id,
                        ingest_authority=ingest_authority,
                        source_proof=source_proof,
                        folder_actor=folder_actor,
                        plate_of=part.plate_of,
                        target=part.target,
                    ),
                    model_bytes,
                    model_filename,
                    request,
                    task_db,
                )
            except HTTPException as exc:
                raise http_exception_to_job_error(exc) from exc
        response = responses[0]
        if len(responses) > 1:
            response = response.model_copy(
                update={
                    "library_file_ids": [r.library_file_id for r in responses],
                    "used_embedded_settings": any(r.used_embedded_settings for r in responses),
                    # A share can go away between two plates: any file stored elsewhere is said.
                    "external_write_fallback": next(
                        (r.external_write_fallback for r in responses if r.external_write_fallback), None
                    ),
                    "not_joined": any(r.not_joined for r in responses),
                }
            )
        return response.model_dump()

    # Who the result is filed for (N56): the folder is decided when it is published.
    folder_actor = FolderActor(actor, scope == "all")
    await db.commit()
    job = await slice_dispatch.enqueue(
        kind="library_file",
        source_id=lib_file.id,
        source_name=lib_file.filename,
        owner_id=actor.id if actor else None,
        authority=ingest_authority.capture,
        run=_run,
    )
    return {
        "job_id": job.id,
        "status": job.status,
        "status_url": f"/api/v1/slice-jobs/{job.id}",
    }


@router.post("/files/{file_id}/slice-plan", response_model=SlicePlanPreview)
async def slice_plan_library_file(
    file_id: int,
    request_body: dict,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD, Permission.PRINTERS_READ)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """What a slice of this file with this body would send about the printers' nozzles – the
    Slice dialog's preview (G01·П1 §11): the slice door's rights, file and body, the same plan.
    The answer is printer facts, so it also needs the right to read printers, as
    ``/slicer/loaded-filaments`` does. A refusal of the plan is the answer's ``refusal``; a
    refusal of the door is the door's."""
    source = await _library_slice_source(
        file_id, request_body, http_request, db, current_user=current_user, api_key_cloud_owner=api_key_cloud_owner
    )
    return await slice_plan_preview(
        db,
        model_bytes=source.model_bytes,
        model_filename=source.model_filename,
        request=source.request,
        current_user_id=source.user_id,
        ingest_authority=source.ingest_authority,
    )


@router.post("/files/{file_id}/slice-mixes", response_model=SliceMixPreview)
async def slice_mixes_library_file(
    file_id: int,
    request_body: dict,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """What a slice of this file with this body would do with its mixed filaments – the Slice
    dialog's mix preview (G01·Н §11): the slice door's rights, file and body. The answer is facts
    of the file and the body, never of printers, so the slice right alone admits it."""
    source = await _library_slice_source(
        file_id, request_body, http_request, db, current_user=current_user, api_key_cloud_owner=api_key_cloud_owner
    )
    return await slice_mix_preview(
        db,
        model_bytes=source.model_bytes,
        model_filename=source.model_filename,
        request=source.request,
        current_user_id=source.user_id,
        ingest_authority=source.ingest_authority,
    )


async def slice_geometry_preview(
    http_request: Request,
    *,
    source: tuple[str, int],
    model_bytes: bytes,
    model_filename: str,
    request,
    current_user_id: int | None,
    ingest_authority,
    target_printer_id: int | None = None,
) -> Response:
    """The Slice dialog's exact preview (upstream #3971): what the slicer makes of this body – where it puts and
    how it turns the objects – as the 3MF it answers with. Nothing is stored and no job is made.

    ``source`` is the kind and id of the row. The caller has passed the slice door and ended its transaction:
    the slice runs on a session of its own, one preview at a time, shared by callers who ask for the same thing
    at the same moment, and stops when the last of them leaves.
    """
    from backend.app.services.geometry_preview import (
        GeometryPreviewClosed,
        GeometryPreviewQueueFull,
        geometry_preview_cache,
    )

    if not model_filename.lower().endswith((".stl", ".3mf")):
        raise HTTPException(status_code=400, detail="Source file must be STL or 3MF")
    request = request.model_copy(update={"export_3mf": True, "one_file_per_plate": False})
    key = geometry_preview_cache.key(
        source_kind=source[0],
        source_id=source[1],
        user_id=current_user_id,
        # Who asks: the presets and printers a slice may read are theirs.
        scope_key=repr(ingest_authority),
        model_bytes=model_bytes,
        model_sha256=await asyncio.to_thread(lambda: hashlib.sha256(model_bytes).hexdigest()),
        model_filename=model_filename,
        request=request,
    )

    async def compute(own_db: AsyncSession) -> bytes:
        result, _ = await _run_slicer_with_fallback(
            own_db,
            model_bytes=model_bytes,
            model_filename=model_filename,
            request=request,
            current_user_id=current_user_id,
            ingest_authority=ingest_authority,
            target_printer_id=target_printer_id,
        )
        return result.content

    async def left() -> None:
        while (await http_request.receive()).get("type") != "http.disconnect":
            pass

    preview = asyncio.ensure_future(geometry_preview_cache.get_or_compute(key, compute))
    leaving = asyncio.ensure_future(left())
    try:
        await asyncio.wait({preview, leaving}, return_when=asyncio.FIRST_COMPLETED)
        if not preview.done():
            return Response(status_code=499)  # nobody reads it
        content, shared = await preview
    except GeometryPreviewQueueFull as exc:
        raise HTTPException(
            status_code=503,
            detail="Too many previews are waiting for the slicer. Try again in a moment.",
            headers={"Retry-After": "1"},
        ) from exc
    except GeometryPreviewClosed as exc:
        raise HTTPException(503, "Slicing is unavailable during restore") from exc
    except MixRefusal as refusal:
        raise refusal.as_json() from refusal
    finally:
        # Cancelling this caller's wait stops the slice only when nobody else waits for it.
        for task in (preview, leaving):
            if not task.done():
                task.cancel()
    return Response(
        content,
        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel",
        headers={"X-Geometry-Preview-Cache": "hit" if shared else "miss"},
    )


@router.post("/files/{file_id}/geometry-preview")
async def preview_library_file_geometry(
    file_id: int,
    request_body: dict,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """What the slicer would make of this file with this body: the slice door's rights, file and body
    (``slice_geometry_preview``)."""
    source = await _library_slice_source(
        file_id, request_body, http_request, db, current_user=current_user, api_key_cloud_owner=api_key_cloud_owner
    )
    await db.commit()
    return await slice_geometry_preview(
        http_request,
        source=("library_file", file_id),
        model_bytes=source.model_bytes,
        model_filename=source.model_filename,
        request=source.request,
        current_user_id=source.user_id,
        ingest_authority=source.ingest_authority,
    )


def _queue_step_thumbnail(library_file: LibraryFile, authority) -> dict:
    """After the commit and never waiting for CAD: a receipt for a NEW STEP file's picture, or the closed reason
    none was queued — a warning, never a rollback of the file (spec §4.1). ``authority`` is the door's explicit
    descriptor; None is authority_missing, never the system."""
    from backend.app.services.library_preview_jobs import Refusal, StepSource, get_library_preview_jobs

    service = get_library_preview_jobs()
    try:
        if service is None:
            raise Refusal("unavailable")
        receipt = service.enqueue(StepSource.capture(library_file), authority, "auto")
    except Refusal as refused:
        logger.warning("STEP thumbnail not queued for library file %s: %s", library_file.id, refused.code)
        return {
            "jobs_epoch": service.epoch if service is not None else None,
            "receipt_id": None,
            "state": None,
            "error_code": refused.code,
        }
    return {"jobs_epoch": service.epoch, **service.describe(receipt)}


def _ticket(job: dict | None):
    return None if job is None else ThumbnailJobTicket(**{k: job.get(k) for k in ThumbnailJobTicket.model_fields})


async def render_picture(db: AsyncSession, file: LibraryFile, authority, *, pause_budget=None) -> dict | None:
    """The picture of a stored mesh or PDF, after its bytes are committed: drawn here, or for a STEP file asked for
    in the background — the ticket is the answer. Any other type has its picture from its own bytes."""
    if is_cad_preview(file.file_type):
        return _queue_step_thumbnail(file, authority)
    # One picture rendered by the preview child, attached by main. A PDF (its first page) has no smallest usable
    # size of a mesh's kind.
    mesh = file.file_type in ("stl", "obj") and file.file_size >= MIN_USABLE_STL_BYTES
    if not (mesh or is_pdf_preview(file.file_type)):
        return None
    # The bytes are durable, including product/folder inheritance. No checked-out
    # connection during admission, file transfer or rendering.
    source = PreviewSource.capture(file, authority=authority, permission=Permission.LIBRARY_UPLOAD.value)
    try:
        if pause_budget is None:
            await generate_library_preview(db, source)
        else:
            await generate_library_preview(db, source, pause_budget=pause_budget)
    except asyncio.CancelledError:
        # The mesh was committed before preview. Cancellation cannot undo
        # it; let open clients learn about the durable row best-effort.
        from backend.app.core.websocket import ws_manager
        from backend.app.services.preview_artifacts import owned

        try:
            await owned(
                asyncio.wait_for(ws_manager.send_library_file_added({"id": source.id, "filename": source.filename}), 2)
            )
        except Exception:
            pass
        raise
    except Exception:
        logger.warning("Preview skipped for saved library file %s", source.id, exc_info=True)
    return None


async def store_library_upload(
    db: AsyncSession,
    *,
    filename: str,
    staged: Path,
    target_folder: LibraryFolder | None,
    generate_stl_thumbnails: bool = True,
    created_by_id: int | None = None,
    authority=None,
    preview_pause_budget=None,
    reuse: bool = True,
    on_created: Callable[[AsyncSession, LibraryFile], Awaitable[None]] | None = None,
) -> IngestResult:
    """Put an uploaded file in the library. Returns an :class:`IngestResult`.

    ``reuse=False`` – the file becomes a row of its own, whatever the library holds with the same
    bytes: a folder that must be whole is filled this way (DrukArmy's files). ``on_created`` writes
    what is to stand with the new row in the row's own transaction.

    ⚠️ **Use ``result.file``** — on a ``deduped`` or ``restored`` outcome it is
    a row this call did not create, and carrying on with anything else
    silently opts out of deduplication.

    Everything that makes an upload a library file: destination, magic-byte
    validation, disk write, SHA-256, duplicate detection, thumbnails, per-plate
    cache, sliced-by-content flag, swap detection, tags, folder-project
    inheritance.

    Extracted so the Telegram bot's document handler and the HTTP route are the
    same code. A second implementation would have started identical and drifted
    — which is precisely how this codebase once had three different readings of
    ``.gcode.3mf`` (see ``library_helpers``).

    ⚠️ Lives here rather than under ``services/`` because it leans on a dozen
    module-private helpers of this route (``_resolve_upload_destination``,
    ``_clean_3mf_metadata``, ``_stored_file_path``, thumbnail generators…).
    Moving those too would be a far larger change than the one this feature
    needs; the callers importing it from a route module is the smaller wrong.

    ⚠️ Raises ``HTTPException`` — the messages are written for a human to read,
    and the bot shows ``e.detail`` verbatim rather than inventing a second
    vocabulary for the same rejections.

    A NEW STEP/STP file asks for its picture in the background after the commit, with ``authority`` — the door's
    explicit actor descriptor (spec §5); a deduplicated or restored file asks for nothing.

    ``staged`` is the upload already on disk, in a file the caller wrote OUTSIDE library storage (a staging file:
    ``model_import.new_staging_file`` under ``staging()``, or a door's own). The upload is never held whole in
    memory (OrcaBamDude P7, 2026-11-08: two 505 MiB connector uploads took ~1 GiB): the magic-byte check reads its
    first bytes, and the file is moved to its library path -- a rename on one filesystem, a copy otherwise -- by the
    owned initial write (``upload_writes``). The caller's staging block removes whatever is left of it.
    """
    file_type = detect_file_type(filename)
    folder_id = target_folder.id if target_folder else None

    file_path, is_external_upload = _resolve_upload_destination(
        target_folder, filename, await _held_names(db, target_folder)
    )

    # Validation sniffs magic bytes, so it reads the staged file's first bytes; the file
    # reaches its library path only after the checks pass (#1401).
    validate_print_file_upload(filename, await asyncio.to_thread(_file_head, staged))
    await db.commit()
    # Off the event loop: written here, a large file held every request, socket push and MQTT callback for seconds
    # (a 505 MiB upload froze the server for ~2 s, OrcaBamDude P7 risk audit 2026-11-08).
    from backend.app.services.library_file_runtime import UploadWritesClosed, upload_writes

    ensure_library_file_service_ready()  # before the first byte: a refused upload leaves nothing behind
    try:
        content_size = await upload_writes.run(_adopt_staged, file_path, staged)
    except UploadWritesClosed as exc:
        raise HTTPException(503, UPLOADS_CLOSED) from exc

    from backend.app.services.library_file_runtime import get_library_file_runtime

    try:
        file_hash = (await get_library_file_runtime().hash(file_path, root=file_path.parent))["digest"]
    except BaseException:
        await db.rollback()
        if not is_external_upload:
            # Managed storage: a UUID path only this upload wrote. On a share the path may hold another
            # process's file by the time the hash fails, so it is left there — a file on the share, which the
            # next scan reads like any other.
            await _discard_ingest_stage(file_path)
        raise

    try:
        prepared = await _prepare_library_source(file_path, filename)
        metadata = prepared.metadata
        thumbnail_path = await _publish_prepared_thumbnail(prepared)

    except BaseException:
        await db.rollback()
        await _discard_ingest_stage(file_path)
        raise

    from backend.app.services.library_ingest import prepare_reuse

    try:
        presence = None
        if reuse:
            presence = await prepare_reuse(
                db, content_hash=file_hash, access=await read_access(db, user_id=created_by_id, authority=authority)
            )
        target_folder, principal = await _guard_ingest(db, authority, target_folder)
        if principal is not None:
            created_by_id = principal.user.id
    except BaseException:
        await db.rollback()
        await _discard_ingest_stage(file_path, thumbnail_path)
        raise

    # The content decision, before any row is built. Only active rows count — a
    # trashed sibling was deleted by the user and must not pin a fresh upload to
    # it. ``find_reusable_row`` is the one place that answers this; this function
    # used to answer it separately, as an id it returned and acted on in no way.
    try:
        reusable = None
        if reuse:
            reusable = await find_reusable_row(
                db,
                content_hash=file_hash,
                presence=presence,
                access=await read_access(db, user_id=created_by_id, authority=authority),
            )
    except BaseException:
        await db.rollback()
        await _discard_ingest_stage(file_path, thumbnail_path)
        raise
    if reusable is not None:
        existing, present = reusable
        if present:
            # ⚠️ Our bytes are redundant and already on disk — delete them, or a
            # deduplication feature becomes an orphan-file generator.
            await db.commit()
            await _discard_ingest_stage(file_path, thumbnail_path)
            return IngestResult(file=existing, outcome="deduped", superseded_name=filename)
        # The row is missing only its BYTES, and we are holding them. Re-pointing
        # keeps its name, folder, notes, tags, products and print history; the
        # hash matched, so the content is identical — a restore, not a swap.
        existing.file_path = _stored_file_path(file_path, False)
        existing.file_size = content_size
        existing.fs_modified_at = None
        await db.commit()
        await db.refresh(existing)
        await _discard_ingest_stage(None, thumbnail_path)
        return IngestResult(file=existing, outcome="restored", superseded_name=filename)

    # A new external file declares a baked swap sequence by its basename: ".swap."
    # (older / custom tooling) or ".swaps." (what swaplist.app emits on export).
    swap_compatible = swap_compatibility.classify_external_name(filename)

    # Create database entry (managed files store relative paths for
    # portability; external files store the absolute mount path — same
    # shape scan produces).
    library_file = LibraryFile(
        folder_id=folder_id,
        is_external=is_external_upload,
        filename=filename,
        file_path=_stored_file_path(file_path, is_external_upload),
        file_type=file_type,
        skip_objects_supported=skip_objects_supported_from_metadata(metadata if metadata else None),
        file_size=content_size,
        file_hash=file_hash,
        thumbnail_path=thumbnail_path,
        file_metadata=_without_print_name(metadata) if metadata else None,
        created_by_id=created_by_id,
    )
    swap_compatibility.declare_ingest(library_file, swap_compatible, origin="classifier")
    db.add(library_file)
    await db.flush()
    # What stands with the row comes first: a file of DrukArmy's is known as one before its folder's products join.
    if on_created is not None:
        await on_created(db, library_file)
    await sync_system_tags(db, library_file)
    # Inherit the target folder's products + plant matching plate rows so a
    # 3MF dropped into a product-tagged folder shows up in the product's
    # recipe automatically.
    await inherit_folder_products(db, library_file, target_folder)
    await db.commit()
    thumbnail_job = None
    if generate_stl_thumbnails:
        thumbnail_job = await render_picture(db, library_file, authority, pause_budget=preview_pause_budget)
    await db.refresh(library_file)

    # Tell open browsers the library changed. ``library_file_added`` was
    # already handled on the frontend and already sent by the virtual printer
    # — but the VP has its own ``_save_to_library`` and was the ONLY caller, so
    # every other way a file arrives (browser upload, Telegram, an API client)
    # left every open tab stale until someone hit refresh. This is the shared
    # helper behind those paths, which makes it the one place that covers them
    # all without double-notifying the VP.
    #
    # Best-effort by design: a socket problem must never fail an upload that
    # already committed.
    try:
        from backend.app.core.websocket import ws_manager

        await ws_manager.send_library_file_added({"id": library_file.id, "filename": library_file.filename})
    except Exception:
        logger.debug("library_file_added broadcast failed", exc_info=True)

    return IngestResult(file=library_file, outcome="created", thumbnail_job=thumbnail_job)


@router.post("/files", response_model=FileUploadResponse)
@router.post("/files/", response_model=FileUploadResponse)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    folder_id: int | None = None,
    generate_stl_thumbnails: bool = Query(default=True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
):
    """Upload a file to the library."""
    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    try:
        if not file.filename:
            raise HTTPException(status_code=400, detail="Filename is required")

        filename = file.filename
        # Reject FAT32/exFAT-illegal names at the upload boundary so they never
        # reach FTP dispatch and fail with an obscure 553 (upstream #1540).
        try:
            validate_print_filename(filename)
        except InvalidFilenameError as e:
            raise HTTPException(status_code=400, detail=str(e))
        # Verify folder exists if specified. Eager-load .products so a
        # subsequent ``inherit_folder_products`` call doesn't trip the
        # async lazy-load — the file inherits the folder's products so the
        # plate recipe auto-fills.
        target_folder: LibraryFolder | None = None
        if folder_id is not None:
            # Only into a folder the uploader may add to (N56): 404 unseen, 403 only seen.
            await get_writable_folder(db, folder_id, await request_actor(request, db, current_user))
            folder_result = await db.execute(
                select(LibraryFolder).where(LibraryFolder.id == folder_id).options(selectinload(LibraryFolder.products))
            )
            target_folder = folder_result.scalar_one_or_none()
            if not target_folder:
                raise HTTPException(status_code=404, detail="Folder not found")

        # Writable external folders write through to the mount so the
        # file is visible outside BamDude (upstream #1112); everything
        # else lands under the internal library dir with a UUID-scoped
        # filename. Resolved BEFORE the content validation below so
        # folder-permission rejections (403 read-only, 400 missing
        # path, 409 collision) still surface before any "bad file
        # format" 400 — preserves existing error ordering / tests.
        from backend.app.services.model_import import new_staging_file, staging, storage_full

        async with staging(await asyncio.to_thread(new_staging_file)) as staged:
            try:
                await asyncio.to_thread(spool_upload, file.file, staged)
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise storage_full() from exc
                raise
            result = await store_library_upload(
                db,
                filename=filename,
                staged=staged,
                target_folder=target_folder,
                generate_stl_thumbnails=generate_stl_thumbnails,
                created_by_id=current_user.id if current_user else None,
                authority=await request_authority(request, current_user),
            )
        library_file = result.file

        return FileUploadResponse(
            id=library_file.id,
            filename=library_file.filename,
            file_type=library_file.file_type,
            file_tags=library_file.file_tags or [],
            file_size=library_file.file_size,
            thumbnail_path=library_file.thumbnail_path,
            # ``duplicate_of`` was a hint beside a row that got created anyway.
            # It now describes what actually happened, so the client can say
            # which file was used instead of the one that was sent.
            duplicate_of=library_file.id if result.outcome != "created" else None,
            outcome=result.outcome,
            superseded_name=result.superseded_name,
            metadata=library_file.file_metadata,
            thumbnail_job=_ticket(result.thumbnail_job),
        )
    except HTTPException:
        raise
    except LibraryFileServiceUnavailable:
        raise  # the app's handler answers it 503 with what to do
    except Exception as e:
        logger.error("Upload failed for %s: %s", file.filename, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")


@router.post("/files/extract-zip", response_model=ZipExtractResponse)
async def extract_zip_file(
    request: Request,
    file: UploadFile = File(...),
    folder_id: int | None = Query(default=None),
    preserve_structure: bool = Query(default=True),
    create_folder_from_zip: bool = Query(default=False),
    generate_stl_thumbnails: bool = Query(default=True),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.LIBRARY_UPLOAD)),
):
    """Upload and extract a ZIP file to the library.

    Args:
        file: The ZIP file to extract
        folder_id: Target folder ID (None = root)
        preserve_structure: If True, recreate folder structure from ZIP; if False, extract all files flat
        create_folder_from_zip: If True, create a folder named after the ZIP file and extract into it
        generate_stl_thumbnails: If True, generate thumbnails for STL files
    """
    import tempfile

    from backend.app.api.routes.library_thumbnail_jobs import request_authority
    from backend.app.services.library_preview_jobs import REQUEST_LIMIT

    authority = await request_authority(request, current_user)
    step_results: list[tuple[ZipExtractResult, LibraryFile]] = []
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Only ZIP files are supported")

    # Who the ZIP's folders are made for, and where they may go (N56).
    actor = await request_actor(request, db, current_user)
    # Verify target folder exists if specified. Eager-load .products so the
    # inherit-on-create path below doesn't trip the async lazy-load.
    if folder_id is not None:
        await get_writable_folder(db, folder_id, actor, missing="Target folder not found")
        folder_result = await db.execute(
            select(LibraryFolder).where(LibraryFolder.id == folder_id).options(selectinload(LibraryFolder.products))
        )
        target_folder = folder_result.scalar_one_or_none()
        if not target_folder:
            raise HTTPException(status_code=404, detail="Target folder not found")
        if target_folder.is_external and target_folder.external_readonly:
            raise HTTPException(status_code=403, detail="Cannot extract ZIP to a read-only external folder")

    # A service that cannot take the files refuses before the archive is received or its folder made.
    ensure_library_file_service_ready()

    # Save ZIP to temp file -- streamed, in a worker thread: the archive is never held whole in memory.
    def _receive_zip() -> str:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".zip") as tmp:
            try:
                shutil.copyfileobj(file.file, tmp, SPOOL_CHUNK_BYTES)
            except BaseException:
                tmp.close()
                os.unlink(tmp.name)
                raise
            return tmp.name

    try:
        tmp_path = await asyncio.to_thread(_receive_zip)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save ZIP file: {str(e)}")

    extracted_files: list[ZipExtractResult] = []
    # Files whose content the library already holds. Counted rather than
    # reported per-file: a ZIP of fifty plates that are all already here should
    # say so once, not fifty times.
    skipped_duplicates = 0
    errors: list[ZipExtractError] = []
    folders_created = 0
    folder_cache: dict[str, int] = {}  # path -> folder_id
    picture_pause = PreviewPauseBudget()  # one bound for every picture of this ZIP on a backup's pause

    # If create_folder_from_zip is True, create a folder named after the ZIP file
    zip_folder_id = folder_id
    logger.info(
        f"ZIP extraction: create_folder_from_zip={create_folder_from_zip}, folder_id={folder_id}, filename={file.filename}"
    )
    from backend.app.services.domain_authority import guard

    await db.commit()
    if create_folder_from_zip and file.filename:
        await guard(db, authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
        # Remove .zip extension to get folder name
        zip_folder_name = file.filename[:-4] if file.filename.lower().endswith(".zip") else file.filename
        # A folder of that name the uploader may add to, or a new one of theirs —
        # never someone's private folder that happens to share the name (N56).
        zip_folder, made = await writable_folder_named(
            db, zip_folder_name, folder_id or None, actor, system=False, managed_only=False
        )
        await db.commit()  # Commit folder creation immediately
        zip_folder_id = zip_folder.id
        if made:
            folders_created += 1
            logger.info("Created new folder '%s' with id=%s", zip_folder_name, zip_folder_id)
        else:
            logger.info("Reusing existing folder '%s' with id=%s", zip_folder_name, zip_folder_id)

    await db.commit()
    try:
        with zipfile.ZipFile(tmp_path, "r") as zf:
            # Filter out directories and hidden/system files
            file_list = [
                name
                for name in zf.namelist()
                if not name.endswith("/")
                and not name.startswith("__MACOSX")
                and not os.path.basename(name).startswith(".")
            ]

            upload_user_id = current_user.id if current_user else None
            for zip_path in file_list:
                pending_folders = {}
                new_folder_count = 0
                try:
                    await guard(db, authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
                    # Determine target folder (use zip_folder_id as base if create_folder_from_zip was used)
                    target_folder_id = zip_folder_id

                    if preserve_structure:
                        # Get directory path from ZIP
                        dir_path = os.path.dirname(zip_path)
                        if dir_path:
                            # Create folder structure
                            parts = dir_path.split("/")
                            current_parent = zip_folder_id
                            current_path = ""

                            for part in parts:
                                if not part:
                                    continue
                                current_path = f"{current_path}/{part}" if current_path else part

                                if current_path in folder_cache:
                                    current_parent = folder_cache[current_path]
                                else:
                                    # The segment's folder the uploader may add to, or
                                    # a new one of theirs (N56) — never someone's private
                                    # folder of that name.
                                    segment, made = await writable_folder_named(
                                        db, part, current_parent or None, actor, system=False, managed_only=False
                                    )
                                    current_parent = segment.id
                                    if made:
                                        new_folder_count += 1

                                    pending_folders[current_path] = current_parent

                            target_folder_id = current_parent

                    await db.commit()
                    folder_cache.update(pending_folders)
                    folders_created += new_folder_count
                    per_file_folder = None
                    if target_folder_id is not None:
                        per_file_folder = await db.scalar(
                            select(LibraryFolder)
                            .where(LibraryFolder.id == target_folder_id)
                            .options(selectinload(LibraryFolder.products))
                        )
                    filename = os.path.basename(zip_path)
                    file_type = detect_file_type(filename)
                    from backend.app.services.model_import import new_staging_file, staging

                    # The member is inflated straight into a staging file, never into memory.
                    async with staging(await asyncio.to_thread(new_staging_file)) as staged:

                        def _extract(member=zip_path, target=staged) -> int:
                            with zf.open(member) as source:
                                return spool_upload(source, target)

                        await asyncio.to_thread(_extract)
                        result = await store_library_upload(
                            db,
                            filename=filename,
                            staged=staged,
                            target_folder=per_file_folder,
                            generate_stl_thumbnails=generate_stl_thumbnails and not is_cad_preview(file_type),
                            created_by_id=upload_user_id,
                            authority=authority,
                            preview_pause_budget=picture_pause,
                        )
                    library_file = result.file
                    if result.outcome == "deduped":
                        skipped_duplicates += 1
                        continue
                    extracted_files.append(
                        ZipExtractResult(filename=filename, file_id=library_file.id, folder_id=library_file.folder_id)
                    )
                    if is_cad_preview(file_type) and generate_stl_thumbnails and result.outcome == "created":
                        step_results.append((extracted_files[-1], library_file))

                except Exception as e:
                    logger.error("Failed to extract %s: %s", zip_path, e)
                    errors.append(ZipExtractError(filename=os.path.basename(zip_path), error=str(e)))
                    # Rollback the failed file but continue with others
                    await db.rollback()

        # The ZIP's own STL/OBJ pictures are done: only now its STEP files ask, a bounded number of them.
        for index, (item, row) in enumerate(step_results):
            if index < REQUEST_LIMIT:
                item.thumbnail_job = _ticket(_queue_step_thumbnail(row, authority))
            else:
                item.thumbnail_job = ThumbnailJobTicket(error_code="queue_full")
        return ZipExtractResponse(
            extracted=len(extracted_files),
            skipped_duplicates=skipped_duplicates,
            folders_created=folders_created,
            files=extracted_files,
            errors=errors,
        )

    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="Invalid or corrupted ZIP file")
    except LibraryFileServiceUnavailable:
        raise  # the app's handler answers it 503 with what to do
    except Exception as e:
        logger.error("ZIP extraction failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"ZIP extraction failed: {str(e)}")
    finally:
        # Clean up temp file
        try:
            os.unlink(tmp_path)
        except OSError:
            pass  # Best-effort temp file cleanup; ignore if already removed


# ============ STL Thumbnail Batch Generation ============


@router.post("/generate-stl-thumbnails", response_model=BatchThumbnailResponse)
async def batch_generate_stl_thumbnails(
    request: BatchThumbnailRequest,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_UPDATE_ALL,
            Permission.LIBRARY_UPDATE_OWN,
        )
    ),
):
    """Generate thumbnails for STL / OBJ files and PDFs (their first page) in batch.

    ``library:update_all`` works on any file. ``library:update_own`` works on the
    caller's own files only — whatever the selection names (upstream #2990: the
    button was offered to such a user and the route answered 403); the picture is
    then published under that right, onto a row that is still theirs.

    Can generate thumbnails for:
    - Specific file IDs (file_ids)
    - All STL files in a folder (folder_id)
    - All STL files missing thumbnails (all_missing=True)
    """
    authority = await creds.capture()
    results: list[BatchThumbnailResult] = []
    query = LibraryFile.active().where(LibraryFile.file_type.in_(INLINE_PREVIEW_TYPES))
    if request.file_ids:
        # An explicit STEP id is answered, never lost as processed=0: it renders only through the background jobs.
        query = LibraryFile.active().where(
            LibraryFile.file_type.in_(INLINE_PREVIEW_TYPES + CAD_PREVIEW_TYPES), LibraryFile.id.in_(request.file_ids)
        )
    elif request.folder_id is not None:
        query = query.where(LibraryFile.folder_id == request.folder_id)
        if request.all_missing:
            query = query.where(LibraryFile.thumbnail_path.is_(None))
    elif request.all_missing:
        query = query.where(LibraryFile.thumbnail_path.is_(None))
    else:
        return BatchThumbnailResponse(processed=0, succeeded=0, failed=0, results=[])

    user, can_modify_all = auth_result
    owner_id = None if can_modify_all or user is None else user.id
    permission = Permission.LIBRARY_UPDATE_ALL if owner_id is None else Permission.LIBRARY_UPDATE_OWN
    if owner_id is not None:
        query = query.where(LibraryFile.created_by_id == owner_id)

    rows = (await db.execute(query)).scalars().all()
    cad_files = [(row.id, row.filename) for row in rows if is_cad_preview(row.file_type)]
    sources = [
        PreviewSource.capture(row, authority=authority, permission=permission.value, owner_id=owner_id)
        for row in rows
        if not is_cad_preview(row.file_type)
    ]
    # This route owns only an auth/selection read transaction.
    await db.commit()
    picture_pause = PreviewPauseBudget()  # one bound for the whole batch on a backup's pause
    for file_id, filename in cad_files:
        results.append(
            BatchThumbnailResult(
                file_id=file_id,
                filename=filename,
                success=False,
                error="STEP thumbnails are generated in the background",
                error_code="use_thumbnail_jobs",
            )
        )
    for source in sources:
        success = False
        error = "Thumbnail generation failed"
        error_code = None
        try:
            path = to_absolute_path(source.file_path)
            size = await preview_disk(lambda path=path: path.stat().st_size if path else 0)
            if size < MIN_USABLE_STL_BYTES and not is_pdf_preview(source.file_type):
                error, error_code = "File too small to contain a usable mesh", "too_small"
            else:
                success = await generate_library_preview(db, source, pause_budget=picture_pause)
        except FileNotFoundError:
            error, error_code = "File not found on disk", "file_missing"
        except Exception:
            logger.warning("Preview skipped for library file %s", source.id, exc_info=True)
        results.append(
            BatchThumbnailResult(
                file_id=source.id,
                filename=source.filename,
                success=success,
                error=None if success else error,
                error_code=None if success else error_code,
            )
        )
    succeeded = sum(item.success for item in results)
    return BatchThumbnailResponse(
        processed=len(results), succeeded=succeeded, failed=len(results) - succeeded, results=results
    )


# ============ Queue Operations ============
# NOTE: These routes must be defined BEFORE /files/{file_id} to avoid path parameter conflicts


@router.get("/grouping-metadata", response_model=list[LibraryGroupingMetadata])
async def get_library_grouping_metadata(
    ids: str = Query(..., description="Comma-separated library file ids"),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Grouping metadata for a whole selection, in one query.

    ``/files/{id}/plates`` answers the same question per file by opening the
    3MF; a 60-file selection would be 60 disk reads before a single dialog
    opened. Everything here already sits in ``file_metadata``.

    Unknown ids are skipped rather than 404ing the batch — a selection can
    outlive a deletion, and failing the whole pre-flight over one stale id
    would strand the operator with no way to queue the rest.
    """
    user, can_read_all = auth_result

    try:
        wanted = [int(part) for part in ids.split(",") if part.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="ids must be comma-separated integers") from None
    if not wanted:
        return []

    result = await db.execute(select(LibraryFile).where(LibraryFile.id.in_(wanted)))
    rows = [r for r in result.scalars().all() if _library_file_visible(r, user, can_read_all)]

    answer: list[LibraryGroupingMetadata] = []
    for row in rows:
        meta = row.file_metadata or {}
        plates: list[LibraryGroupingPlate] = []
        for plate in meta.get("plates") or []:
            if not isinstance(plate, dict) or plate.get("index") is None:
                continue
            types = sorted(
                str(f.get("type")) for f in (plate.get("filaments") or []) if isinstance(f, dict) and f.get("type")
            )
            plates.append(
                LibraryGroupingPlate(
                    index=int(plate["index"]),
                    filament_types=types,
                    bed_type=plate.get("bed_type"),
                )
            )
        answer.append(
            LibraryGroupingMetadata(
                file_id=row.id,
                filename=row.filename,
                sliced_for_model=meta.get("sliced_for_model"),
                nozzle_diameter=meta.get("nozzle_diameter"),
                bed_type=meta.get("bed_type"),
                plates=plates,
            )
        )
    return answer


@router.get("/files/{file_id}/plates")
async def get_library_file_plates(
    file_id: int,
    project_plates: bool = False,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Get available plates from a multi-plate 3MF library file.

    Returns a list of plates with their index, name, thumbnail availability,
    and filament requirements. For single-plate exports, returns a single plate.

    ``project_plates`` (the Slice dialog) also names the plates of a project that only its settings know: an
    unsliced one without pictures. The others leave it out – products and orders hold such a file as one plate.
    """
    user, can_read_all = auth_result

    # Get the library file
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    file_path = Path(app_settings.base_dir) / lib_file.file_path
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    # Only 3MF files have plates
    if not lib_file.filename.lower().endswith(".3mf"):
        return {
            "file_id": file_id,
            "filename": lib_file.filename,
            "plates": [],
            "is_multi_plate": False,
            "build_volume": None,
        }

    # Printer / process preset names the 3MF was prepared with — used by the
    # SliceModal to default its dropdowns (#1325). A single cheap read of
    # Metadata/project_settings.config; failures yield None so the modal falls
    # back to its own defaults. Done outside the fast/slow plate split so both
    # return paths carry it.
    embedded_presets: dict[str, str | None] = {"printer": None, "process": None}
    # The bed the file was prepared for, for the preview grid (upstream #3813).
    build_volume: dict[str, float] | None = None
    # ... and the filament preset it names for each slot, offered the same way.
    embedded_filaments: list[str | None] = []
    # Process settings the designer changed away from the stock preset (#2622).
    # Offered in the SliceModal so a cross-printer re-slice can carry them
    # instead of silently losing them to the picked process profile. Read from
    # the ZIP already being opened for the embedded preset names — one open, two
    # answers, and both degrade to "nothing to offer" on any parse failure.
    design_overrides: list[dict] = []
    design_filament_overrides: dict[str, list[dict]] = {}
    # Which slicer wrote those settings: a value the two read differently is sent only to that one.
    design_slicer: str | None = None
    # The slicers that leave the objects where the file puts them; another one places them itself (#3971).
    places_kept_by: list[str] | None = None
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            build_volume = extract_build_volume_from_3mf(zf)
            embedded_presets = extract_embedded_presets_from_3mf(zf)
            embedded_filaments = extract_embedded_filament_presets_from_3mf(zf)
            if _PROJECT_SETTINGS_PATH in zf.namelist():
                try:
                    project_config = json.loads(zf.read(_PROJECT_SETTINGS_PATH).decode("utf-8"))
                    design_overrides = [o._asdict() for o in overrides_from_config(project_config)]
                    # The filament side, per file slot (G01·Н §12): the Filament tab offers them by key.
                    design_filament_overrides = {
                        str(slot): [o._asdict() for o in items]
                        for slot, items in filament_overrides_from_config(project_config).items()
                    }
                except (ValueError, OSError, KeyError):
                    design_overrides = []
                    design_filament_overrides = {}
            design_slicer = file_slicer(zf)
            places_kept_by = slicers_keeping_places(zf)
    except Exception:
        pass
    # The plates that keep their own (Manual) filament map: a map sent for every plate overrides them
    # (G01·П1 §11). Unreadable is none.
    from backend.app.services.slicer_3mf_convert import plate_manual_maps

    manual_maps = await asyncio.to_thread(plate_manual_maps, file_path)

    # Fast path: read pre-computed plates from the library file's JSON
    # metadata (populated at upload time + by m023 backfill). No ZIP open.
    cached_plates = (lib_file.file_metadata or {}).get("plates") if isinstance(lib_file.file_metadata, dict) else None
    if isinstance(cached_plates, list) and cached_plates:
        plates = [
            {
                **p,
                "thumbnail_url": (
                    f"/api/v1/library/files/{file_id}/plate-thumbnail/{p.get('index')}"
                    if p.get("has_thumbnail")
                    else None
                ),
                "manual_filament_map": p.get("index") in manual_maps,
            }
            for p in cached_plates
        ]
        plates = await asyncio.to_thread(with_plate_mixes, plates, file_path)
        return {
            "file_id": file_id,
            "filename": lib_file.filename,
            "plates": plates,
            "is_multi_plate": len(plates) > 1,
            "build_volume": build_volume,
            "embedded_printer": embedded_presets["printer"],
            "embedded_process": embedded_presets["process"],
            "embedded_filaments": embedded_filaments,
            "design_overrides": design_overrides,
            "design_filament_overrides": design_filament_overrides,
            "design_slicer": design_slicer,
            "places_kept_by": places_kept_by,
        }

    # Slow path: open ZIP + parse. Used for files uploaded before m023 ran,
    # or as a safety net after a corrupted JSON column. Result is NOT
    # written back here — the migration / upload-time hook owns persistence.
    plates: list[dict] = []
    try:
        from backend.app.services.archive import parse_plates_from_3mf

        with zipfile.ZipFile(file_path, "r") as zf:
            raw_plates = parse_plates_from_3mf(zf, project_plates=project_plates)
        for p in raw_plates:
            plates.append(
                {
                    **p,
                    "thumbnail_url": (
                        f"/api/v1/library/files/{file_id}/plate-thumbnail/{p['index']}" if p["has_thumbnail"] else None
                    ),
                    "manual_filament_map": p.get("index") in manual_maps,
                }
            )
    except Exception as e:
        logger.warning("Failed to parse plates from library file %s: %s", file_id, e)
    plates = await asyncio.to_thread(with_plate_mixes, plates, file_path)

    return {
        "file_id": file_id,
        "filename": lib_file.filename,
        "plates": plates,
        "is_multi_plate": len(plates) > 1,
        "build_volume": build_volume,
        "embedded_printer": embedded_presets["printer"],
        "embedded_process": embedded_presets["process"],
        "embedded_filaments": embedded_filaments,
        "design_overrides": design_overrides,
        "design_filament_overrides": design_filament_overrides,
        "design_slicer": design_slicer,
        "places_kept_by": places_kept_by,
    }


@router.get("/files/{file_id}/plate-objects", response_model=PlateObjectsResponse)
async def get_library_file_plate_objects(
    file_id: int,
    plate: int = 1,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Objects on a plate, for the read-only preview. No skip action.

    Read live from the 3MF rather than from ``file_metadata``: the preview must
    be right even for rows the m114 backfill could not reach, and this is one
    user-initiated request, not a list render.
    """
    from backend.app.services.archive import build_plate_objects_payload

    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    file_path = Path(app_settings.base_dir) / lib_file.file_path
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found on disk")

    return build_plate_objects_payload(file_path.read_bytes(), plate)


# ============ Model card (spec §Decisions 5) ============
#
# The card is READ-ONLY here. ``ThreeMFCardParser.update_metadata`` writes into
# a 3MF and belongs to the archive, which owns its copy of the file; a library
# file is the operator's original and is never written into (spec §Risks).
#
# Two serving routes, split by what a browser would DO with the bytes:
#
# * ``card-file`` is the ``<img src>`` surface. It takes a media token in the
#   URL (audit D9 a2; the camera stream token before) and hands out PICTURES and
#   nothing else — a credential that rides in a URL ends up in logs and history,
#   and a bill of materials is a document about somebody's business.
# * ``card-download`` is the bearer surface for everything else, under the same
#   ownership permission as ``/card`` itself.
#
# Both parse OFF THE EVENT LOOP and use ``list_auxiliaries``, which walks the
# ZIP's central directory only: the membership check must not inflate and
# regex-scan a megabyte of ``3D/3dmodel.model`` once per picture on the page.


def _card_route(file_id: int, category: str, name: str, zip_path: str) -> str:
    """The route that can actually serve this member.

    Both halves of the serving rule, so the url never promises what the route
    would refuse: a picture CATEGORY, and a member we can name as an image (a
    designer's stray ``.txt`` in ``Model Pictures/`` is a download like any
    other document).
    """
    renderable = category in CARD_PICTURE_CATEGORIES and content_type_for(name).startswith("image/")
    leaf = "card-file" if renderable else "card-download"
    return f"/api/v1/library/files/{file_id}/{leaf}/{quote(zip_path)}"


def _card_payload(card, file_id: int) -> CardResponse:
    """``CardData`` on the wire, each auxiliary carrying the url that serves it.

    The url is built here rather than on the frontend for two reasons: the ZIP
    path needs percent-encoding (folder names carry spaces — ``Model Pictures``
    — and the filenames are the designer's, not ours), and WHICH of the two
    routes serves a member is a server-side rule the frontend should not have to
    re-derive from the category.

    ⚠️ **Field by field, never by reflecting ``model_fields`` over the
    dataclass.** That form read whatever name the SCHEMA happened to carry off
    whatever the parser happened to hold, so the two sides could drift in either
    direction unnoticed: a schema-only field answered with its default (a silent
    drop), a dataclass-only field never reached the wire at all, and an
    attribute set on the instance by anything else would have ridden along the
    moment the schema grew a matching name. Spelled out, this list IS the
    contract, and the parity test in ``test_library_card_api.py`` fails the
    moment either side grows a field the other does not have — instead of an
    operator meeting a silently empty column or a 500.
    """
    return CardResponse(
        title=card.title,
        description=card.description,
        designer=card.designer,
        designer_user_id=card.designer_user_id,
        license=card.license,
        copyright=card.copyright,
        creation_date=card.creation_date,
        modification_date=card.modification_date,
        origin=card.origin,
        profile_title=card.profile_title,
        profile_description=card.profile_description,
        profile_cover=card.profile_cover,
        profile_user_id=card.profile_user_id,
        profile_user_name=card.profile_user_name,
        design_model_id=card.design_model_id,
        design_profile_id=card.design_profile_id,
        design_region=card.design_region,
        auxiliaries={
            category: [
                CardAuxOut(
                    name=entry.name,
                    zip_path=entry.zip_path,
                    size=entry.size,
                    url=_card_route(file_id, category, entry.name, entry.zip_path),
                )
                for entry in entries
            ]
            for category, entries in card.auxiliaries.items()
        },
        error=card.error,
    )


async def _card_member(
    db: AsyncSession,
    file_id: int,
    zip_path: str,
    *,
    categories: tuple[str, ...] | None,
    lib_file: LibraryFile | None = None,
) -> tuple[bytes, str, str]:
    """``(bytes, media type, the designer's own filename)`` for one listed member.

    ⚠️ **Only a member the card LISTED is ever served, and only from a category
    the caller's surface is allowed to hand out.** The client names the ZIP path,
    so without this the route is an arbitrary read of every file an operator ever
    uploaded — ``3D/3dmodel.model``, the sliced G-code, anything a crafted 3MF
    hides beside them. Membership of the card's own listing is also what makes
    traversal moot: a name that is not in the list is a 404 whatever it looks like.

    ``categories=None`` means every category the card knows.
    """
    if lib_file is None:
        lib_file = (await db.execute(LibraryFile.active().where(LibraryFile.id == file_id))).scalar_one_or_none()
        if lib_file is None:
            raise HTTPException(status_code=404, detail="File not found")

    file_path = to_absolute_path(lib_file.file_path)
    if file_path is None or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found on disk")

    parser = ThreeMFCardParser(file_path)
    auxiliaries = await asyncio.to_thread(parser.list_auxiliaries)
    wanted = auxiliaries.keys() if categories is None else categories
    entry = next(
        (e for category in wanted for e in auxiliaries.get(category, []) if e.zip_path == zip_path),
        None,
    )
    if entry is None:
        raise HTTPException(status_code=404, detail="Not a file of this model card")
    # The ZIP's declared UNCOMPRESSED size, checked before a byte is inflated —
    # every one of these paths buffers the whole member in memory.
    if exceeds_attachment_limit(entry.size):
        raise HTTPException(status_code=413, detail=f"That file is larger than {attachment_limit()} bytes")

    payload = await asyncio.to_thread(parser.read, zip_path)
    if payload is None:
        raise HTTPException(status_code=404, detail="Not a file of this model card")
    return payload[0], payload[1], entry.name


@router.get("/files/{file_id}/order-candidates", response_model=list[OrderCandidateOut])
async def get_library_file_order_candidates(
    file_id: int,
    plate_index: int = Query(0, ge=0, description="Slicer plate index; 0 = the whole file"),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
    _: User | None = Depends(require_permission(Permission.ORDERS_READ)),
):
    """Which orders this plate could be filed under, best first (spec pass 7).

    The Print and auto-queue dialogs default to the first candidate that still
    needs the plate and let the operator change it; the plan block passes its
    own line and shows no picker, because it IS the line.

    Two permissions, both required: the ownership-scoped LIBRARY read decides
    whether the caller may see this FILE at all (404 otherwise, exactly as
    ``/card`` answers), and ``orders:read`` because the answer names orders,
    their customers' work and how much of it is left. A caller who may read the
    library but not the orders gets 403 and learns nothing about either.

    Reads only, and reads nothing about any printer — choosing whose order a
    print belongs to is a question about parts.
    """
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    return [
        OrderCandidateOut(
            project_id=c.project_id,
            project_code=code_for("order", c.project_id),
            project_name=c.project_name,
            project_line_id=c.project_line_id,
            product_id=c.product_id,
            product_name=c.product_name,
            outstanding_prints=c.outstanding_prints,
            priority=c.priority,
            deadline=c.deadline,
            created_at=c.created_at,
            line_material=c.line_material,
            line_mode=c.line_mode,
            line_configuration=c.line_configuration,
        )
        # The file itself, not its id: the visibility check above has just read
        # the row, and the service would otherwise SELECT it a second time.
        for c in await order_candidates(db, lib_file, plate_index)
    ]


@router.post("/files/parts-preview", response_model=PartsPreviewResponse)
async def preview_parts_of_files(
    data: PartsPreviewRequest,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
    _: User | None = Depends(require_permission(Permission.PRODUCTS_READ)),
):
    """What the selected files make, unified by part — step 1 of the library
    wizard (spec 2026-09-06, Slice C). Read-only. ``products:read`` beside the
    library read because the answer names a catalogue product.

    Same ownership-scoped read split as ``/files/{file_id}/order-candidates``:
    a ``read_own`` caller must not enumerate another user's files through this
    batch endpoint, so each loaded file is re-checked with
    ``_library_file_visible`` and a rejected one is a 404, exactly as a
    single-file route would answer."""
    user, can_read_all = auth_result
    try:
        preview = await order_from_files.parts_preview(
            db, data.file_ids, visible=lambda f: _library_file_visible(f, user, can_read_all)
        )
    except order_from_files.FileNotFound:
        raise HTTPException(status_code=404, detail="Library file not found")
    except order_from_files.NotPlannable:
        raise HTTPException(status_code=400, detail="Only 3MF files can be planned")
    catalog = preview.catalog_product
    # The product's STANDARD kit — the one the order will get (spec
    # workshop-product-variants, rule 22), not the parts of every option.
    catalog_kit = []
    if catalog is not None:
        defaults = (await default_options(db, [catalog.id])).get(catalog.id, {})
        catalog_kit = counted(standard_composition(list(catalog.parts), set(defaults.values())))
    return PartsPreviewResponse(
        files=[
            PreviewFileOut(
                id=f.id,
                filename=f.filename,
                sliced_for_model=f.sliced_for_model,
                plates=[PreviewPlateOut(**p.__dict__) for p in f.plates],
            )
            for f in preview.files
        ],
        parts=[
            PreviewPartOut(name_key=p.name_key, name=p.name, yields=[PreviewYieldOut(**y.__dict__) for y in p.yields])
            for p in preview.parts
        ],
        catalog_product=(
            PreviewCatalogProductOut(
                id=catalog.id,
                name=catalog.name,
                parts=[
                    PreviewCatalogPartOut(id=part.id, name=part.name, qty_per_unit=per) for part, per in catalog_kit
                ],
            )
            if catalog is not None
            else None
        ),
    )


@router.get("/files/{file_id}/card", response_model=CardResponse)
async def get_library_file_card(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """The model card of a library file, parsed from the file itself.

    Not from ``file_metadata``: that carries only ``designer`` and
    ``print_name``, and the card is the designer's whole description of the
    thing. One user-initiated request per opened dialog, not a list render — and
    even so the parse runs in a thread, because it inflates and scans the model.
    """
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    file_path = to_absolute_path(lib_file.file_path)
    if file_path is None or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found on disk")
    card = await asyncio.to_thread(ThreeMFCardParser(file_path).parse)
    return _card_payload(card, file_id)


@router.get("/files/{file_id}/card-file/{zip_path:path}")
async def get_library_file_card_file(
    file_id: int,
    zip_path: str,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _LIBRARY_MEDIA_READ,
):
    """A PICTURE out of the card's auxiliaries, for an ``<img src>``.

    Pictures only (``CARD_PICTURE_CATEGORIES``): a bill of materials or an
    assembly PDF is not served here just because it happens to be in the same
    ZIP — those go through ``card-download`` and a bearer token. The products
    route makes the same split for the same reason.

    Media token or headers (audit D9 a2) because an ``<img>`` cannot carry an
    Authorization header — ``/card-file/`` is in ``main.py``'s
    ``PUBLIC_API_PATTERNS`` so the request reaches this gate at all. It used to
    take the camera stream token, which checked no ownership; the media token
    names its user, so this is now owner-scoped like ``/card`` beside it.
    """
    user, can_read_all = auth_result
    _ensure_library_file_visible(await db.get(LibraryFile, file_id), user, can_read_all)
    data, media_type, _name = await _card_member(db, file_id, zip_path, categories=CARD_PICTURE_CATEGORIES)
    if not media_type.startswith("image/"):
        # A picture folder is a folder, not a promise. Whatever a designer put in
        # it that we cannot name as an image is a download, not something this
        # surface renders from our own origin.
        raise HTTPException(status_code=404, detail="Not a file of this model card")
    # ``private``: one operator's file behind a token, never a shared cache's to
    # keep. An hour is safe — these bytes change only when the file does.
    return Response(content=data, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/files/{file_id}/card-download/{zip_path:path}")
async def get_library_file_card_download(
    file_id: int,
    zip_path: str,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """The bill of materials, the assembly guide, anything else the card lists.

    Bearer-authenticated under the same ownership permission as ``/card``, and
    it gives the designer's own filename back. Pictures are reachable here too —
    a download of one is a legitimate thing to want.

    ⚠️ Fail-closed by its own dependency, and that stays load-bearing:
    ``zip_path`` is client text. ``auth_middleware`` used to match
    ``PUBLIC_API_PATTERNS`` as a SUBSTRING of the whole path, so a member named
    ``.../thumbnail.png`` made it wave the request through; the patterns are
    anchored regexes now and it refuses first. Both layers say no —
    ``require_ownership_permission`` answers 401 with no credentials, so nothing
    is served even if a future entry re-opens the path.
    """
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    data, media_type, name = await _card_member(db, file_id, zip_path, categories=None, lib_file=lib_file)
    return Response(
        content=data,
        media_type=media_type,
        headers={
            # ⚠️ Never an f-string here. ``name`` is a filename a STRANGER chose
            # inside a 3MF somebody downloaded: Starlette encodes headers as
            # latin-1, so a Cyrillic name is a 500, and a quote in the name
            # breaks out of the quoted parameter. ``build_content_disposition``
            # is the RFC 6266 form the rest of the codebase already uses.
            "Content-Disposition": build_content_disposition(name),
            "Cache-Control": "private",
        },
    )


@router.get("/files/{file_id}/plate-thumbnail/{plate_index}")
async def get_library_file_plate_thumbnail(
    file_id: int,
    plate_index: int,
    view: str = "plate",
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _LIBRARY_MEDIA_READ,
):
    """Get the thumbnail image for a specific plate from a library file.

    ``view=top`` serves the top-down render the object-preview markers are
    positioned against. Media token or headers, owner-scoped (audit D9 a2).
    """
    from starlette.responses import Response

    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    file_path = Path(app_settings.base_dir) / lib_file.file_path
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            # No fallback chain for the top view, unlike printers.py: that route
            # degrades through plate_N/thumbnail so a camera card always shows
            # something, but here the image carries markers positioned in
            # top-down space. A ¾ render would place them convincingly on the
            # wrong parts — a missing image is recoverable, a lying one is not.
            thumb_path = f"Metadata/top_{plate_index}.png" if view == "top" else f"Metadata/plate_{plate_index}.png"
            if thumb_path in zf.namelist():
                data = zf.read(thumb_path)
                return Response(content=data, media_type="image/png")
    except Exception:
        pass  # Archive unreadable or thumbnail missing; fall through to 404

    raise HTTPException(status_code=404, detail=f"Thumbnail for plate {plate_index} not found")


async def _try_preview_slice_filaments(
    db: AsyncSession,
    *,
    kind: str,
    source_id: int,
    plate_id: int,
    file_path: Path,
    request_id: str | None = None,
) -> list[dict] | None:
    """Run a preview slice via the user's configured sidecar. Same shape as
    the matching helper in archives.py — see that module for rationale.

    ``request_id``: when supplied, forwarded to the sidecar so the
    SliceModal's inline spinner + toast can poll the matching progress
    endpoint and show "Generating G-code (45%)" for the preview as well.

    The preview always uses the global ``preferred_slicer`` setting (no
    per-request override): the modal calls this BEFORE the user has chosen
    a slicer, just to discover which AMS slots the plate touches. Routing
    by the user's pick would mean two preview slices on different sidecars
    if the user switches the radio.
    """
    from backend.app.services.slice_preview import get_preview_filaments
    from backend.app.services.slicer_routing import resolve_slicer

    target = await resolve_slicer(db)
    if target.base_url is None:
        return None

    try:
        file_bytes = file_path.read_bytes()
    except OSError:
        return None
    from backend.app.services.slicer_api import get_stall_timeout_seconds

    return await get_preview_filaments(
        kind=kind,
        source_id=source_id,
        plate_id=plate_id,
        file_bytes=file_bytes,
        file_name=file_path.name,
        target=target,
        request_id=request_id,
        timeout_seconds=await get_stall_timeout_seconds(db),
    )


@router.get("/files/{file_id}/capabilities")
async def get_library_file_capabilities(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Viewer capabilities for a library file.

    Tab visibility is driven by ``file_tags`` (m036) — the canonical
    identity vocabulary the rest of the file manager already uses:

    - ``gcode`` tag → G-code preview tab is meaningful (raw .gcode OR
      sliced .gcode.3mf).
    - ``project`` (unsliced .3mf project package) OR ``geometry`` (raw
      mesh / CAD source — STL / OBJ / STEP) → 3D model tab is
      meaningful.
    - Sliced .gcode.3mf carries ``gcode`` + ``3mf`` but NOT ``project``
      (the slicer rasterised the mesh into G-code lines), so it shows
      only the G-code tab. This mirrors the archive route's policy of
      not duplicating the mesh under "3D Model" when the bytes the
      user would see there are already painted by the gcode preview.

    Build volume + filament colours are parsed from the 3MF container
    (when one exists) so the bed grid + extrusion colours under the
    preview match the source. Non-container rows (.gcode / .stl /
    .obj / .step) fall back to the X1/P1/A1 default volume and an
    empty colour list — the file format itself carries no machine
    config to extract.
    """
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    tags = set(file.file_tags or [])
    has_gcode = "gcode" in tags
    has_model = "project" in tags or "geometry" in tags

    # 3MF container? Worth parsing for build_volume + filament_colors.
    # Includes both unsliced .3mf (carries ``3mf`` tag) and sliced
    # .gcode.3mf (carries ``gcode`` + ``3mf``).
    has_3mf_container = "3mf" in tags
    default_volume = {"x": 256, "y": 256, "z": 256}

    if not has_3mf_container:
        answer = {
            "has_model": has_model,
            "has_gcode": has_gcode,
            "has_source": False,
            "build_volume": default_volume,
            "filament_colors": [],
        }
        from backend.app.services.library_view_mesh import view_mesh_state

        state = view_mesh_state(file)
        if state is not None:
            # a STEP file is shown through its view mesh (spec step-3d-viewer-mesh §6) — by its type, whatever
            # its cached tags say
            answer["has_model"] = True
            answer["view_mesh"] = state
        return answer

    abs_path = to_absolute_path(file.file_path)
    if not abs_path or not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    try:
        caps = extract_3mf_capabilities(primary_path=abs_path)
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="Invalid 3MF file") from exc

    return {
        # Tag-based, not probe-based — sliced .gcode.3mf with embedded
        # mesh entries should still hide the 3D tab per the policy
        # documented above.
        "has_model": has_model,
        "has_gcode": has_gcode,
        # Library files have no separate "source 3MF" sidecar — the row
        # IS the source. Always False here so the frontend doesn't try
        # to fetch a non-existent /source endpoint.
        "has_source": False,
        "build_volume": caps.build_volume,
        "filament_colors": caps.filament_colors,
    }


@router.get("/files/{file_id}/filament-requirements")
async def get_library_file_filament_requirements(
    file_id: int,
    plate_id: int | None = None,
    request_id: str | None = None,
    full_slots: bool = False,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Get filament requirements from a library file.

    Parses the 3MF file to extract filament slot IDs, types, colors, and usage.
    This enables AMS slot assignment when printing from the file manager.

    Args:
        file_id: The library file ID
        plate_id: Optional plate index to get filaments for a specific plate
        full_slots: Return one entry per *project* slot rather than only the
            slots the plate consumes. See
            :func:`~backend.app.utils.threemf_tools.expand_to_project_slots`.
            **Only the slice modal wants this** — print-time AMS matching must
            keep the used-only list, or a job asks for spools it never touches.
        request_id: forwarded to the sidecar's preview-slice fallback for
            unsliced project files; lets the SliceModal's inline spinner +
            toast poll matching live progress.
    """
    from backend.app.services.dialog_filaments import finish_plate_filaments, mark_used, read_plate_filaments

    user, can_read_all = auth_result
    # Get the library file
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    # Get the full file path
    file_path = Path(app_settings.base_dir) / lib_file.file_path

    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    # Only 3MF files have parseable filament info
    if not lib_file.filename.lower().endswith(".3mf"):
        return {
            "file_id": file_id,
            "filename": lib_file.filename,
            "plate_id": plate_id,
            "filaments": [],
            **mix_fields(None, full_slots),
        }

    filaments: list[dict] = []
    plate = None
    track_switch_plan = None
    object_slot_settings: list[dict[str, object]] = []
    project_slot_settings: dict[str, object] = {}

    # The whole file is read in worker threads (``services/dialog_filaments``), the
    # one awaited step between the halves being the preview slice of a plate whose
    # unsliced file names no filament.
    try:
        plate = await asyncio.to_thread(read_plate_filaments, file_path, plate_id, full_slots)
        filaments = plate.filaments
        object_slot_settings = plate.object_slot_settings
        project_slot_settings = plate.project_slot_settings
        if plate.needs_preview:
            preview = await _try_preview_slice_filaments(
                db,
                kind="library_file",
                source_id=file_id,
                plate_id=plate_id,
                file_path=file_path,
                request_id=request_id,
            )
            if preview is not None:
                mark_used(filaments, {f["slot_id"] for f in preview})
        track_switch_plan = await asyncio.to_thread(finish_plate_filaments, file_path, filaments, plate_id, plate_id)
    except Exception as e:
        logger.warning("Failed to parse filament requirements from library file %s: %s", file_id, e)

    from backend.app.services.filament_intake import enrich_family_filament_rows

    filaments = await enrich_family_filament_rows(db, filaments)
    return {
        "file_id": file_id,
        "filename": lib_file.filename,
        "plate_id": plate_id,
        "filaments": filaments,
        **mix_fields(plate, full_slots),
        "track_switch_plan": track_switch_plan,
        "object_slot_settings": object_slot_settings,
        "project_slot_settings": project_slot_settings,
    }


_LIBRARY_READ_ALL = require_permission(Permission.LIBRARY_READ_ALL)
_LIBRARY_READ_OWN = require_permission(Permission.LIBRARY_READ_OWN)
# Print now with copies puts them all in the printer's queue: the queue's own create right, asked
# before the file is copied (G03 D7.6), never left to the publication after it.
_QUEUE_CREATE = require_permission(Permission.QUEUE_CREATE)


@router.post("/files/{file_id}/print")
async def print_library_file(
    file_id: int,
    printer_id: int,
    body: FilePrintRequest | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_permission(Permission.PRINTERS_CONTROL)),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Dispatch a library file for send/start on a printer.

    The actual send/start work is handled asynchronously by background
    dispatch so the UI can continue immediately.

    Only sliced files can be printed: ``.gcode``, ``.gcode.3mf``, or a 3MF that
    holds sliced G-code whatever it is called (upstream #2993).
    """
    from backend.app.models.printer import Printer
    from backend.app.services.background_dispatch import DispatchEnqueueRejected, background_dispatch
    from backend.app.services.printer_manager import printer_manager

    # Use defaults if no body provided
    if body is None:
        body = FilePrintRequest()

    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    lib_file = result.scalar_one_or_none()

    # Printing a file is reading it (WS-13 E13 LIB-09): the library's own read, as its
    # other doors ask it — someone else's file, or one in the trash, is the same 404 as a
    # missing one.
    reads_all = await creds.allows(_LIBRARY_READ_ALL)
    if not (reads_all or await creds.allows(_LIBRARY_READ_OWN)) or not _library_file_visible(
        lib_file, current_user, reads_all
    ):
        raise HTTPException(status_code=404, detail="File not found")

    # Pre-flight: an older library row may pre-date rename/upload validation and
    # carry a FAT32-illegal name. Refuse here with an actionable 400 pointing at
    # rename, instead of an obscure FTP 553 mid-dispatch (upstream #1540).
    try:
        validate_print_filename(lib_file.filename)
    except InvalidFilenameError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Get the full file path
    file_path = Path(app_settings.base_dir) / lib_file.file_path

    # Validate file is sliced — by name, or by what the 3MF holds: the file
    # manager offers Print for a sliced ``Foo.3mf`` (its tag follows the content).
    # A project saved as ``Foo.gcode.3mf`` is refused on its content (upstream #3435).
    refusal = await sliced_source_refusal(
        lib_file.filename,
        file_path,
        file_metadata=lib_file.file_metadata,
        may_have_changed=bool(lib_file.is_external),
    )
    if refusal is not None:
        raise HTTPException(
            status_code=400,
            detail=UNSLICED_PROJECT_DETAIL if refusal == UNSLICED_PROJECT_DETAIL else NOT_SLICED_DETAIL,
        )

    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    # Removing the file once it has started deletes it: the library's own delete right (N07). This door
    # took the flag without asking it.
    if body.cleanup_library_after_dispatch:
        from backend.app.services.library_cleanup_rights import ensure_may_remove

        await ensure_may_remove(db, creds, current_user, lib_file)

    # Get printer
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    # Check printer is connected
    if not printer_manager.is_connected(printer_id):
        raise HTTPException(status_code=400, detail="Printer is not connected")

    # Under an order: the Workshop's filing right (``Fф``), then the one check every
    # door of new work asks — the order exists, the line is its own (naming only the
    # line names the order), and the order is open (WS-13 E13 O10, O21). Asked once
    # here, before both the queue and the direct-dispatch branch below.
    if body.project_id is not None or body.project_line_id is not None:
        await ensure_may_file_future(creds)
    effective_project_id, _ = await resolve_link(db, body.project_id, body.project_line_id)

    plate_name = body.plate_name
    if not plate_name and body.plate_id is not None:
        plate_name = f"Plate {body.plate_id}"

    dispatch_source_name = lib_file.filename
    if plate_name:
        dispatch_source_name = f"{lib_file.filename} • {plate_name}"

    # Swap macros are decided after the copy, from the declaration the captured
    # bytes confirm, by the dispatcher and the queue writer (swap-source-lifecycle
    # spec r4 §8) -- not from this row before the copy, which is only a preview.

    # Print-Now quantity handling:
    # * quantity == 1 → direct dispatch (no queue items, fastest path).
    # * quantity > 1 → route ALL copies through the queue, so the whole
    #   batch is visible in one place and there's no split between an
    #   "invisible" primary running via background_dispatch and queued
    #   siblings. The scheduler picks them up one by one.
    qty = max(1, body.quantity or 1)

    if qty > 1:
        from backend.app.services.library_cleanup_rights import removal_identity
        from backend.app.services.queue_batch import enqueue_batch_copies

        await creds.check(_QUEUE_CREATE)
        items, batch_id = await enqueue_batch_copies(
            db,
            authority=await creds.capture(),
            printer_id=printer_id,
            count=qty,
            library_file_id=file_id,
            plate_id=body.plate_id,
            ams_mapping=body.ams_mapping,
            nozzle_rack_choice=body.nozzle_rack_choice,
            bed_levelling=body.bed_levelling,
            flow_cali=body.flow_cali,
            layer_inspect=body.layer_inspect,
            timelapse=body.timelapse,
            timelapse_storage=body.timelapse_storage,
            use_ams=body.use_ams,
            feed_policy=body.feed_policy,
            force_color_match=bool(body.force_color_match),
            allow_base_material_match=body.allow_base_material_match,
            manual_mapping=body.manual_mapping,
            filament_overrides=[o.model_dump() for o in body.filament_overrides] if body.filament_overrides else None,
            nozzle_offset_cali=body.nozzle_offset_cali,
            mesh_mode_fast_check=body.mesh_mode_fast_check,
            gcode_injection=body.gcode_injection,
            execute_swap_macros=body.execute_swap_macros,
            swap_macro_events=body.swap_macro_events,
            selected_macro_ids=body.selected_macro_ids,
            created_by_id=current_user.id if current_user else None,
            project_id=effective_project_id,
            project_line_id=body.project_line_id,
            # Validated at the top of this handler, so the order-line filing
            # inside does not read it again.
            library_file=lib_file,
            cleanup_identity=removal_identity(lib_file) if body.cleanup_library_after_dispatch else None,
        )
        if not items:
            # The printer has no queue row at all — a broken install. "Queued, 0 copies" was a
            # success for nothing (G03 D7.7); the plan's enqueue says the same.
            raise HTTPException(status_code=409, detail="That printer has no queue")
        return {
            "status": "queued",
            "printer_id": printer_id,
            "archive_id": None,
            "filename": lib_file.filename,
            "dispatch_job_id": None,
            "dispatch_position": None,
            "batch_id": batch_id,
            "queued_copies": len(items),
        }

    try:
        dispatch_result = await background_dispatch.dispatch_print_library_file(
            authority=await creds.capture(),
            file_id=file_id,
            filename=dispatch_source_name,
            printer_id=printer_id,
            printer_name=printer.name,
            options=body.model_dump(exclude_none=True, exclude={"cleanup_library_after_dispatch"}),
            project_id=effective_project_id,
            project_line_id=body.project_line_id,
            requested_by_user_id=current_user.id if current_user else None,
            requested_by_username=current_user.username if current_user else None,
            cleanup_library_after_dispatch=body.cleanup_library_after_dispatch,
        )
    except DispatchEnqueueRejected as e:
        raise HTTPException(status_code=409, detail=e.detail()) from e

    return {
        "status": "dispatched",
        "printer_id": printer_id,
        "archive_id": None,
        "filename": lib_file.filename,
        "dispatch_job_id": dispatch_result["dispatch_job_id"],
        "dispatch_position": dispatch_result["dispatch_position"],
        "batch_id": None,
        "queued_copies": 0,
    }


# ============ File Detail Endpoints ============


@router.get("/files/{file_id}", response_model=FileResponseSchema)
async def get_file(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
    # Last and optional: the update doors answer through this route, called from Python.
    request: Request = None,
):
    """Get a file by ID with full details."""
    user, can_read_all = auth_result
    result = await db.execute(
        select(LibraryFile)
        .options(
            selectinload(LibraryFile.created_by),
            selectinload(LibraryFile.products),
        )
        .where(LibraryFile.id == file_id)
    )
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    # Get folder name
    folder_name = None
    if file.folder_id:
        folder_result = await db.execute(select(LibraryFolder.name).where(LibraryFolder.id == file.folder_id))
        folder_name = folder_result.scalar()

    # Get duplicates
    duplicates = []
    duplicate_count = 0
    if file.file_hash:
        # Trashed siblings are excluded from the duplicates panel — they're
        # already deleted from the user's perspective.
        dup_result = await db.execute(
            select(LibraryFile, LibraryFolder.name)
            .outerjoin(LibraryFolder, LibraryFile.folder_id == LibraryFolder.id)
            .where(
                LibraryFile.file_hash == file.file_hash,
                LibraryFile.id != file.id,
                LibraryFile.deleted_at.is_(None),
                # …nor named: its file name and folder are that user's (G11 U4).
                _files_visible_to(user, can_read_all),
            )
        )
        for dup_file, dup_folder_name in dup_result.all():
            duplicates.append(
                FileDuplicate(
                    id=dup_file.id,
                    filename=dup_file.filename,
                    folder_id=dup_file.folder_id,
                    folder_name=dup_folder_name,
                    created_at=dup_file.created_at,
                )
            )
        duplicate_count = len(duplicates)

    # Extract key metadata fields
    print_name = None
    print_time = None
    filament_grams = None
    sliced_for_model = None
    object_count = None
    if file.file_metadata:
        print_name = file.file_metadata.get("print_name")
        print_time = file.file_metadata.get("print_time_seconds")
        filament_grams = file.file_metadata.get("filament_used_grams")
        sliced_for_model = file.file_metadata.get("sliced_for_model")
        printable_objects = file.file_metadata.get("printable_objects")
        if isinstance(printable_objects, dict):
            object_count = len(printable_objects)

    from backend.app.services import library_file_photos

    photos_count = (await library_file_photos.counts(db, [file.id])).get(file.id, 0)
    from backend.app.schemas.library import ImportOrigin
    from backend.app.services import library_import_meta

    origin = await library_import_meta.for_file(db, file.id)
    from backend.app.core.printer_scope import request_printer_scope
    from backend.app.services.version_lag import lag_for_files

    lag = (await lag_for_files(db, [file.id], request_printer_scope(request))).get(file.id)
    from backend.app.services.library_versions import version_dates

    version_at = (await version_dates(db, [file.id])).get(file.id)
    from backend.app.services import drukarmy_files

    return FileResponseSchema(
        version_lag=lag,
        version_at=version_at,
        drukarmy=await drukarmy_files.is_theirs(db, file.id),
        id=file.id,
        folder_id=file.folder_id,
        folder_name=folder_name,
        products=_product_refs(file.products),
        filename=file.filename,
        file_path=file.file_path,
        file_type=file.file_type,
        file_size=file.file_size,
        file_hash=file.file_hash,
        thumbnail_path=file.thumbnail_path,
        metadata=file.file_metadata,
        last_printed_at=file.last_printed_at,
        duplicates=duplicates if duplicates else None,
        duplicate_count=duplicate_count,
        created_by_id=file.created_by_id,
        created_by_username=file.created_by.username if file.created_by else None,
        created_at=file.created_at,
        updated_at=file.updated_at,
        fs_modified_at=file.fs_modified_at,
        print_name=print_name,
        print_time_seconds=print_time,
        filament_used_grams=filament_grams,
        object_count=object_count,
        skip_objects_supported=file.skip_objects_supported,
        sliced_for_model=sliced_for_model,
        **swap_compatibility.wire_fields(swap_compatibility.library_fact(file)),
        can_relayout=bool(file.file_metadata) and file.file_metadata.get("assembled") is True,
        source_type=file.source_type,
        source_url=file.source_url,
        external_url=file.external_url,
        photos_count=photos_count,
        import_origin=ImportOrigin(
            source_type=origin.source_type,
            title=origin.title,
            creator=origin.creator,
            license=origin.license,
            url=origin.canonical_url,
        )
        if origin is not None
        else None,
    )


# --- an operator's swap declaration of this source (swap-source-declaration spec r3 §4-5) -------------------------


_SWAP_DECLARATION_READ = require_ownership_permission(Permission.LIBRARY_READ_ALL, Permission.LIBRARY_READ_OWN)
_SWAP_DECLARATION_UPDATE = require_ownership_permission(Permission.LIBRARY_UPDATE_ALL, Permission.LIBRARY_UPDATE_OWN)


async def _swap_declaration_caller(request: Request, db: AsyncSession, read, update):
    from backend.app.services import swap_source_declarations as declarations

    actor = await declarations.actor_for(request, db, read[0] or update[0])
    return actor, declarations.Rights(read_all=read[1], update_all=update[1])


@router.post("/files/{file_id}/swap-declaration/inspect")
async def inspect_swap_declaration(
    file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_READ),
    update: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_UPDATE),
):
    """Copy what a reprint would read, check it is printable, discard the copy: its hash, its current effective
    swap fact and the revision a declaration must match. Needs the read AND the update right of this source."""
    from backend.app.services import swap_source_declarations as declarations

    actor, rights = await _swap_declaration_caller(request, db, read, update)
    return await declarations.inspect("library", file_id, actor=actor, rights=rights)


@router.put("/files/{file_id}/swap-declaration")
async def declare_swap_source(
    file_id: int,
    body: SwapDeclarationRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_READ),
    update: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_UPDATE),
):
    """Declare whether the inspected bytes carry their own plate-swap sequence -- only those very bytes, under the
    revision they were inspected at; anything that moved since is a 409 and nothing is written."""
    from backend.app.services import swap_source_declarations as declarations

    actor, rights = await _swap_declaration_caller(request, db, read, update)
    return await declarations.declare(
        "library",
        file_id,
        value=body.value,
        expected_sha256=body.expected_sha256,
        expected_revision=body.expected_revision,
        operation_id=str(body.operation_id),
        actor=actor,
        rights=rights,
    )


@router.get("/files/{file_id}/swap-declaration/history")
async def swap_declaration_history(
    file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_READ),
):
    """The current declaration's chain of operations -- through this source only."""
    from backend.app.services import swap_source_declarations as declarations

    actor = await declarations.actor_for(request, db, read[0])
    rights = declarations.Rights(read_all=read[1], update_all=False)
    return await declarations.history("library", file_id, actor=actor, rights=rights)


_SWAP_REFRESH_QUEUE_READ = require_ownership_permission(Permission.QUEUE_READ_ALL, Permission.QUEUE_READ_OWN)
_SWAP_REFRESH_QUEUE_UPDATE = require_ownership_permission(Permission.QUEUE_UPDATE_ALL, Permission.QUEUE_UPDATE_OWN)


@router.get("/files/{file_id}/swap-declaration/jobs")
async def swap_declaration_jobs(
    file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_READ),
    update: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_UPDATE),
    queue_read: tuple[User | None, bool] = Depends(_SWAP_REFRESH_QUEUE_READ),
    queue_update: tuple[User | None, bool] = Depends(_SWAP_REFRESH_QUEUE_UPDATE),
):
    """The pending and failed jobs linked to this source the caller may see, each with its revision and whether the
    current declaration may be applied to it. None is selected: a refresh names its jobs."""
    from backend.app.core.printer_scope import request_printer_scope
    from backend.app.services import swap_job_refresh

    actor, rights = await _swap_declaration_caller(request, db, read, update)
    return await swap_job_refresh.candidates(
        "library",
        file_id,
        actor=actor,
        rights=rights,
        job_rights=swap_job_refresh.JobRights(read_all=queue_read[1], update_all=queue_update[1]),
        printer_scope=request_printer_scope(request),
    )


@router.post("/files/{file_id}/swap-declaration/jobs/refresh")
async def refresh_swap_declaration_jobs(
    file_id: int,
    body: SwapRefreshRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_READ),
    update: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_UPDATE),
    queue_read: tuple[User | None, bool] = Depends(_SWAP_REFRESH_QUEUE_READ),
    queue_update: tuple[User | None, bool] = Depends(_SWAP_REFRESH_QUEUE_UPDATE),
):
    """Write the source's current declaration into the named jobs' snapshots -- every one, or none. Not a Retry: a
    failed job stays failed."""
    from backend.app.core.printer_scope import request_printer_scope
    from backend.app.services import swap_job_refresh

    actor, rights = await _swap_declaration_caller(request, db, read, update)
    return await swap_job_refresh.refresh(
        "library",
        file_id,
        declaration_id=str(body.declaration_id),
        source_revision=body.source_revision,
        jobs=[swap_job_refresh.JobRef(job.kind, job.id, job.revision) for job in body.jobs],
        operation_id=str(body.operation_id),
        actor=actor,
        rights=rights,
        job_rights=swap_job_refresh.JobRights(read_all=queue_read[1], update_all=queue_update[1]),
        printer_scope=request_printer_scope(request),
    )


@router.put("/files/{file_id}", response_model=FileResponseSchema)
async def update_file(
    file_id: int,
    data: FileUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_UPDATE_ALL,
            Permission.LIBRARY_UPDATE_OWN,
        )
    ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Update a file's metadata."""
    user, can_modify_all = auth_result

    result = await db.execute(
        select(LibraryFile).options(selectinload(LibraryFile.products)).where(LibraryFile.id == file_id)
    )
    file = result.scalar_one_or_none()

    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    # Ownership check
    if not can_modify_all:
        if file.created_by_id != user.id:
            raise HTTPException(status_code=403, detail="You can only update your own files")

    # Verify the target folder exists; a move inherits its product list, so moving
    # a file into a product-linked folder backfills the file→product pivot, and
    # moving it into an unlinked folder clears it (replace semantics).
    target_folder: LibraryFolder | None = None
    if data.folder_id:
        # Only into a folder the editor may add to (N56); ``library:update_all``
        # moves into any folder, as before.
        if not can_modify_all and data.folder_id != file.folder_id:
            await get_writable_folder(db, data.folder_id, await request_actor(request, db, user))
        folder_result = await db.execute(
            select(LibraryFolder)
            .options(selectinload(LibraryFolder.products))
            .where(LibraryFolder.id == data.folder_id)
        )
        target_folder = folder_result.scalar_one_or_none()
        if not target_folder:
            raise HTTPException(status_code=404, detail="Folder not found")

    # The product list this PUT ends with, decided before anything is written: a
    # change of links asks ``products:update`` too (WS-13 E13 B01) — for an explicit
    # list or a move, only when the set it ends with differs from the file's (LIB-03)
    # — and a refusal leaves the file as it was. ``None`` = links untouched.
    desired_product_ids: list[int] | None = None
    if data.product_ids is not None:
        # Explicit product_ids override wins over the folder-inherited list; only a
        # list that changes the file's set asks (LIB-03).
        if set(data.product_ids) != {p.id for p in file.products}:
            await creds.check(_products_update)
        desired_product_ids = [p.id for p in await _resolve_products_for_assign(db, data.product_ids)]
    elif data.folder_id is not None:
        # Moving to root (``0``) clears product links — root has no folder, so
        # nothing to inherit from.
        desired_product_ids = [p.id for p in target_folder.products] if target_folder else []
        if set(desired_product_ids) != {p.id for p in file.products}:
            await creds.check(_products_update)

    if data.filename is not None:
        # Reject the full FAT32/exFAT-illegal set (Bambu-Studio parity), not just
        # path separators — otherwise names like ``L|R.3mf`` flow through to FTP
        # upload and fail at ``553 Could not create file`` far from this rename
        # action (upstream Bambuddy #1540).
        try:
            validate_print_filename(data.filename)
        except InvalidFilenameError as e:
            raise HTTPException(status_code=400, detail=str(e))
        file.filename = data.filename
        # No print_name to keep in sync — library files display by filename,
        # and _without_print_name strips the embedded 3MF Title on import (#1489).

    if data.folder_id is not None:
        file.folder_id = data.folder_id or None

    # One call, on the final list: the sync owns ``product_files`` and the
    # plates both, so the collection is never assigned here. The refresh puts
    # the in-session collection back in step with what the sync just wrote —
    # without it the re-fetch below reads the identity map's stale copy.
    if desired_product_ids is not None:
        await sync_product_for_file(db, library_file_id=file.id, product_ids=desired_product_ids)
        await db.refresh(file, ["products"])

    await db.commit()

    # Return full response (reuse get_file logic — it does its own
    # selectinload, so we don't need a refresh here). Bypass get_file's
    # ownership gate — the caller already passed update_file's ownership
    # gate above, so we re-fetch + serialise directly instead of
    # re-evaluating a read gate that a LIBRARY_UPDATE_OWN-only user might
    # not satisfy.
    return await get_file(file_id, db, auth_result=(None, True), request=request)


# The longest link a file keeps. The column is wider (m232); this is the rule.
EXTERNAL_URL_MAX_LENGTH = 2000


def _clean_external_url(value: str | None) -> str | None:
    """The operator's link as it is stored: trimmed, ``None`` when empty, and
    refused unless it is an http(s) address with a host.

    The server never fetches it, so this is not an SSRF guard: it keeps a
    ``javascript:`` or ``data:`` address — which a click would RUN — out of an
    ``href``, and a control character out of anything that prints the value.
    A Unicode FORMAT character (a bidi override, a zero-width space, a soft
    hyphen — category ``Cf``) is refused too: with one, a link can display as
    another address than the one a click opens.
    """
    text = (value or "").strip()
    if not text:
        return None
    if len(text) > EXTERNAL_URL_MAX_LENGTH:
        raise HTTPException(422, "The link is too long: 2000 characters at most.")
    refusal = HTTPException(422, "The link must be a web address that starts with http:// or https://.")
    if any(ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf") for ch in text):
        raise refusal
    try:
        parts = urlsplit(text)
        host = parts.hostname
    except ValueError:
        raise refusal from None
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise refusal
    return text


@router.put("/files/{file_id}/external-url", response_model=FileResponseSchema)
async def set_file_external_url(
    file_id: int,
    data: FileExternalUrlUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(
        require_ownership_permission(Permission.LIBRARY_READ_ALL, Permission.LIBRARY_READ_OWN)
    ),
    update: tuple[User | None, bool] = Depends(
        require_ownership_permission(Permission.LIBRARY_UPDATE_ALL, Permission.LIBRARY_UPDATE_OWN)
    ),
):
    """Set or clear the operator's own link on a file (m232).

    Two questions, in this order: may the caller SEE the file (a hidden, trashed
    or missing one is the same 404 — the write must not confirm an id), then may
    they EDIT it (their own, or any with ``library:update_all``).
    """
    user, can_read_all = read
    _, can_update_all = update
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)
    if not can_update_all and (user is None or file.created_by_id != user.id):
        raise HTTPException(status_code=403, detail="You can only update your own files")

    file.external_url = _clean_external_url(data.external_url)
    await db.commit()
    from backend.app.core.websocket import ws_manager

    await ws_manager.send_library_file_details_changed(file_id)
    # As ``update_file``: the caller passed both gates above.
    return await get_file(file_id, db, auth_result=(None, True), request=request)


@router.delete("/files/{file_id}")
async def delete_file(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_DELETE_ALL,
            Permission.LIBRARY_DELETE_OWN,
        )
    ),
):
    """Move a file to the trash (soft-delete, #1008).

    Bytes + thumbnail stay on disk so a user can restore the file from
    Settings → Library Trash. After the configured retention window
    (default 30 days) the background sweeper hard-deletes both the row
    and the bytes. External files bypass the trash entirely — their
    bytes live outside BamDude's control, so there's nothing to restore.
    Queue items keep referencing the trashed row; printing items block
    the soft-delete so we never yank the file mid-job.
    """
    from backend.app.services.library_delete_cleanup import finish
    from backend.app.services.library_delete_scope import (
        changed,
        guard_delete_actor,
        library_delete_scope,
        selected_files,
    )

    proofs, folders = await selected_files(db, file_ids=[file_id])
    try:
        async with library_delete_scope(
            db, proofs, first=lambda session: guard_delete_actor(session, auth_result), folder_proofs=folders
        ):
            fresh, fresh_folders = await selected_files(db, file_ids=[file_id])
            if fresh != proofs or fresh_folders != folders:
                raise changed()
            user, can_modify_all = auth_result

            # Use the active() filter so a row already in the trash returns 404 — the
            # caller should be hitting the trash endpoints to manage it instead.
            result = await db.execute(LibraryFile.active().where(LibraryFile.id == file_id))
            file = result.scalar_one_or_none()

            if not file:
                raise HTTPException(status_code=404, detail="File not found")

            # Ownership check
            if not can_modify_all:
                if file.created_by_id != user.id:
                    raise HTTPException(status_code=403, detail="You can only delete your own files")

            # Block delete if any queue item referencing this file is currently
            # printing — pulling the file out from under a live job is unsafe
            # regardless of the trash bin (the file is still on disk but we'd
            # break the audit trail).
            queue_items_result = await db.execute(
                select(PrintQueueItem).where(PrintQueueItem.library_file_id == file.id)
            )
            queue_items = list(queue_items_result.scalars().all())
            printing_blockers = [qi for qi in queue_items if qi.status == "printing"]
            if printing_blockers:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": "file_in_use",
                        "message": "Cannot delete file: a queue item is currently printing. Wait for or stop the print first.",
                        "queue_item_ids": [qi.id for qi in printing_blockers],
                    },
                )

            # One definition of what deleting a file means, shared with the bulk and
            # folder routes -- they used to disagree, and three of the four destroyed
            # the file outright.
            trashed = await library_trash_service.trash_or_purge(db, file)
            await db.commit()
            if trashed:
                return {"status": "success", "message": "File moved to trash", "trashed": True}
            return {"status": "success", "message": "File deleted", "trashed": False}
    finally:
        await finish(db)


# ============ File Content Endpoints ============


@router.get("/files/{file_id}/delete-impact")
async def get_library_file_delete_impact(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_DELETE_ALL,
            Permission.LIBRARY_DELETE_OWN,
        )
    ),
):
    """Describe queued work that deleting this library file would affect.

    The delete route still owns the actual refusal for a live print. This
    read-only pre-flight lets its confirmation say which pending jobs already
    own their bytes and which legacy jobs would be cancelled.
    """
    from backend.app.services.queue_source_release import delete_impact

    user, can_modify_all = auth_result
    result = await db.execute(LibraryFile.active().where(LibraryFile.id == file_id))
    file = result.scalar_one_or_none()
    if file is None:
        raise HTTPException(status_code=404, detail="File not found")
    if not can_modify_all and (user is None or file.created_by_id != user.id):
        raise HTTPException(status_code=403, detail="You can only delete your own files")

    impact = await delete_impact(db, library_file_ids=[file.id])
    currently_printing = (
        await db.scalar(
            select(func.count())
            .select_from(PrintQueueItem)
            .where(
                PrintQueueItem.library_file_id == file.id,
                PrintQueueItem.status.in_(("printing", "paused")),
            )
        )
    ) or 0
    return {
        "currently_printing": int(currently_printing),
        "pending_queue_items": impact.pending_total,
        "pending_self_contained": impact.self_contained,
        "pending_needs_original": impact.needs_original,
    }


@router.get("/files/{file_id}/download")
async def download_file(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Download a file."""
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    abs_path = to_absolute_path(file.file_path)
    if not abs_path or not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    return FastAPIFileResponse(
        str(abs_path),
        filename=file.filename,
        media_type="application/octet-stream",
    )


def _view_mesh_refusal(state: str) -> HTTPException:
    """A STEP file whose view mesh may not be shown: 404 naming the reader predicate's state (spec §6). The
    frontend branches on ``error``; the sentence is for people."""
    if state == "stale":
        return HTTPException(
            404, detail={"error": "stale", "message": "This model's view mesh was made for other bytes."}
        )
    if state == "too_large":
        return HTTPException(404, detail={"error": "too_large", "message": "This model is too large for a view mesh."})
    if state == "source_unverified":
        return HTTPException(
            404,
            detail={
                "error": "source_unverified",
                "message": "This file's contents are not verified yet; scan its folder again.",
            },
        )
    return HTTPException(404, detail={"error": "missing", "message": "This model has no view mesh yet."})


@router.get("/files/{file_id}/view-mesh")
async def get_library_file_view_mesh(
    file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """The mesh a STEP file's thumbnail was drawn from, as a binary STL for the 3D viewer (spec
    step-3d-viewer-mesh §6). The download's rule, asked first; then the one reader predicate. Never the CAD file."""
    from backend.app.services.library_view_mesh import resolve_view_mesh, view_mesh_state

    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)
    state = view_mesh_state(file)
    if state is None:
        raise HTTPException(404, "File not found")
    if state != "ready":
        raise _view_mesh_refusal(state)
    path = await asyncio.to_thread(resolve_view_mesh, file.view_mesh_path)
    if path is None:
        if not await asyncio.to_thread(_stored_mesh_inside_thumbnails, file.view_mesh_path):
            logger.warning("Library view_mesh_path_outside the thumbnails directory: file=%s", file.id)
        raise _view_mesh_refusal("missing")
    tag = hashlib.sha256(f"{file.view_mesh_identity}|{path.name}".encode()).hexdigest()[:32]
    headers = {"ETag": f'"{tag}"', "Cache-Control": "private, no-cache"}
    offered = request.headers.get("if-none-match", "")
    if any(item.strip().removeprefix("W/") in (f'"{tag}"', "*") for item in offered.split(",") if item.strip()):
        return Response(status_code=304, headers=headers)
    return FastAPIFileResponse(str(path), media_type="model/stl", headers={**headers, "Content-Disposition": "inline"})


def _stored_mesh_inside_thumbnails(stored: str | None) -> bool:
    """Whether a stored mesh path names a place inside the thumbnails directory at all (it may simply be gone)."""
    target = to_absolute_path(stored)
    if target is None:
        return True
    try:
        return target.resolve().is_relative_to(get_library_thumbnails_dir().resolve())
    except (OSError, RuntimeError, ValueError):
        return False


@router.post("/files/{file_id}/slicer-token")
async def create_library_slicer_token(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Create a short-lived download token for opening files in slicer applications.

    Slicer protocol handlers (bambustudioopen://, orcaslicer://) cannot send
    auth headers, so they use this token in the URL path instead.
    """
    from backend.app.core.auth import create_slicer_download_token

    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    token = await create_slicer_download_token("library", file_id, authority=await creds.capture())
    return {"token": token}


@router.get("/files/{file_id}/dl/{token}/{filename}")
async def download_library_file_for_slicer(
    file_id: int,
    token: str,
    filename: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Download a library file using a slicer download token.

    Token-authenticated (no auth headers needed). The token is short-lived and
    file-bound, created by POST /files/{file_id}/slicer-token, and redeemable
    for the rest of its TTL rather than once — the slicer is a separate process
    that may fetch the URL more than once (upstream #3029).
    Filename is at the end of the URL so slicers can detect the file format.
    """
    from backend.app.services.domain_authority import slicer_principal

    principal = await slicer_principal(token, "library", file_id, request=request)
    file = await db.scalar(LibraryFile.active().where(LibraryFile.id == file_id))
    access = await read_access(db, authority=principal.capture)
    if file is None or not access.allows(file):
        raise HTTPException(404, "File not found")

    abs_path = to_absolute_path(file.file_path)
    if not abs_path or not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    return FastAPIFileResponse(
        str(abs_path),
        filename=file.filename,
        media_type="application/octet-stream",
    )


@router.get("/files/{file_id}/thumbnail")
async def get_thumbnail(
    file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _LIBRARY_MEDIA_READ,
):
    """Get a file's thumbnail — media token or headers, owner-scoped (audit D9 a2).

    A trashed file keeps its picture for the trash list, to whoever may see it.
    """
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all, include_trashed=True)

    binding = dict(getattr(request.state, "live_media_binding", {}))
    binding["include_trashed"] = True
    request.state.live_media_binding = binding

    abs_thumb_path = to_absolute_path(file.thumbnail_path)
    if not abs_thumb_path or not abs_thumb_path.exists():
        raise HTTPException(status_code=404, detail="Thumbnail not found")

    # Detect media type from extension
    thumb_ext = abs_thumb_path.suffix.lower()
    media_types = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }
    media_type = media_types.get(thumb_ext, "image/png")

    return FastAPIFileResponse(str(abs_thumb_path), media_type=media_type)


# What ``/files/{id}/image`` serves: the picture types every browser draws in an
# ``<img>``. Deliberately narrower than the thumbnailer's list — no TIFF (only
# Safari decodes it) — and never SVG, which is a document a browser would run.
_VIEWABLE_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


@router.get("/files/{file_id}/image")
async def get_image(
    file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _LIBRARY_MEDIA_READ,
):
    """The full picture of an image file, for the File Manager's viewer.

    Media token or headers, owner-scoped like the thumbnail beside it. It is
    NOT a download route behind a URL token: anything that is not a picture
    type is the same 404 as a missing file, so a model or a G-code file still
    needs the bearer ``/download``.
    """
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    media_type = _VIEWABLE_IMAGE_TYPES.get(Path(file.filename).suffix.lower())
    if media_type is None:
        raise HTTPException(404, "File not found")

    abs_path = to_absolute_path(file.file_path)
    if not abs_path or not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    return FastAPIFileResponse(str(abs_path), media_type=media_type, headers={"Cache-Control": "private, max-age=300"})


@router.get("/files/{file_id}/gcode")
async def get_gcode(
    file_id: int,
    plate_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Get gcode for a file (for preview).

    For multi-plate sliced 3MFs the caller passes ``plate_id`` to fetch
    a specific plate's gcode (``Metadata/plate_{N}.gcode``). Without
    ``plate_id`` we fall back to the first gcode entry — preserves the
    original single-plate behaviour for callers (e.g. printer dispatch)
    that don't know about the plates UI.
    """
    user, can_read_all = auth_result
    result = await db.execute(select(LibraryFile).where(LibraryFile.id == file_id))
    file = _ensure_library_file_visible(result.scalar_one_or_none(), user, can_read_all)

    abs_path = to_absolute_path(file.file_path)
    if not abs_path or not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    # Branch by container, not by primary file_type — sliced 3MFs collapse
    # to file_type='gcode' (m035) but are still zip containers and need
    # the embedded-gcode extraction path. Filename suffix is the only
    # cheap way to tell raw .gcode from .gcode.3mf without opening the
    # bytes (and the bytes can be huge).
    is_3mf_container = file.filename.lower().endswith(".3mf")
    if file.file_type == "gcode" and not is_3mf_container:
        return FastAPIFileResponse(str(abs_path), media_type="text/plain")
    elif is_3mf_container:
        try:
            with zipfile.ZipFile(str(abs_path), "r") as zf:
                gcode_files = [n for n in zf.namelist() if n.endswith(".gcode")]
                if not gcode_files:
                    raise HTTPException(status_code=404, detail="No gcode found in 3MF file")

                target_name: str | None = None
                if plate_id is not None:
                    expected_suffix = f"plate_{plate_id}.gcode"
                    target_name = next(
                        (n for n in gcode_files if n.lower().endswith(expected_suffix)),
                        None,
                    )
                    if target_name is None:
                        raise HTTPException(
                            status_code=404,
                            detail=f"Plate {plate_id} gcode not found in 3MF",
                        )
                else:
                    target_name = gcode_files[0]

                gcode_content = zf.read(target_name)
                from fastapi.responses import Response

                return Response(content=gcode_content, media_type="text/plain")
        except zipfile.BadZipFile:
            raise HTTPException(status_code=400, detail="Invalid 3MF file")
    else:
        raise HTTPException(status_code=400, detail="Unsupported file type")


# ============ Bulk Operations ============


@router.post("/files/move")
async def move_files(
    data: FileMoveRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_UPDATE_ALL,
            Permission.LIBRARY_UPDATE_OWN,
        )
    ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Move multiple files to a folder.

    Cross-boundary moves (managed ↔ external, or external ↔ external)
    physically relocate the bytes — see ``_move_file_bytes``. Same-boundary
    moves stay DB-only because the file's on-disk location doesn't depend on
    which managed folder owns it.

    Files not owned by the user are skipped (unless user has ``*_all``
    permission). Each skip carries a structured reason so the UI can surface
    "5 of 10 files were skipped: 3 had filename collisions on the NAS, 2 are
    no longer on disk" rather than a blank "skipped: 5".
    """
    user, can_modify_all = auth_result

    # Capture the destination folder's M2M product list so moved files inherit
    # it (replace semantics). Empty list when moving to root or to a folder
    # that isn't linked to any product.
    target_folder: LibraryFolder | None = None
    target_product_rows: list[Product] = []
    if data.folder_id is not None:
        # Only into a folder the user may add to (N56); ``library:update_all`` moves
        # into any folder, as before.
        if not can_modify_all:
            await get_writable_folder(db, data.folder_id, await request_actor(request, db, user))
        folder_result = await db.execute(
            select(LibraryFolder)
            .options(selectinload(LibraryFolder.products))
            .where(LibraryFolder.id == data.folder_id)
        )
        target_folder = folder_result.scalar_one_or_none()
        if not target_folder:
            raise HTTPException(status_code=404, detail="Folder not found")
        if target_folder.is_external and target_folder.external_readonly:
            raise HTTPException(status_code=403, detail="Cannot move files to a read-only external folder")
        target_product_rows = list(target_folder.products)

    target_product_ids = [p.id for p in target_product_rows]
    target_is_external = target_folder is not None and target_folder.is_external
    held = await _held_names(db, target_folder) if target_is_external else frozenset()

    # A move replaces each file's product links with the target's, so a batch in
    # which any file the loop below would move ends with a different set asks
    # ``products:update`` too (WS-13 E13 B01) — before the first file moves, so a
    # refusal moves nothing. The two skips decided up front (not the owner, a
    # read-only source) are left out; a later byte-move skip is not foreseen, so
    # its file may ask for a change that then does not happen — a refusal errs
    # on the safe side.
    candidates = (
        (
            await db.execute(
                select(LibraryFile).options(selectinload(LibraryFile.folder)).where(LibraryFile.id.in_(data.file_ids))
            )
        )
        .scalars()
        .all()
    )
    moving = [
        f.id
        for f in candidates
        if (can_modify_all or f.created_by_id == user.id)
        and not (f.is_external and f.folder is not None and f.folder.external_readonly)
    ]
    current_links = await _product_ids_of_files(db, moving)
    if any(links != set(target_product_ids) for links in current_links.values()):
        await creds.check(_products_update)

    moved = 0
    skipped = 0
    skipped_reasons: list[dict] = []

    for file_id in data.file_ids:
        result = await db.execute(
            select(LibraryFile).options(selectinload(LibraryFile.folder)).where(LibraryFile.id == file_id)
        )
        file = result.scalar_one_or_none()
        if not file:
            continue

        # Ownership check
        if not can_modify_all and file.created_by_id != user.id:
            skipped += 1
            skipped_reasons.append({"file_id": file_id, "code": "not_owner", "reason": "not the file owner"})
            continue

        # No bytes need to move when both ends are managed (same-boundary).
        if not file.is_external and not target_is_external:
            file.folder_id = data.folder_id
            await sync_product_for_file(db, library_file_id=file.id, product_ids=target_product_ids)
            moved += 1
            continue

        # Block moves out of a read-only external mount. The user only has
        # read access to the source, and a move is semantically a delete on
        # the source — which a read-only mount can't fulfil. Without this
        # guard we'd succeed at copying to the target, fail to unlink the
        # source, and the same file would now exist in two places (with the
        # DB pointing at only one).
        if file.is_external and file.folder is not None and file.folder.external_readonly:
            skipped += 1
            skipped_reasons.append(
                {"file_id": file_id, "code": "source_readonly", "reason": "source is on a read-only external folder"}
            )
            continue

        # Otherwise relocate the bytes, then update the DB row to match.
        try:
            new_file_path = _move_file_bytes(file, target_folder, held)
        except _MoveSkip as e:
            skipped += 1
            skipped_reasons.append({"file_id": file_id, "code": e.code, "reason": e.reason})
            continue

        file.is_external = target_is_external
        file.folder_id = data.folder_id
        file.file_path = new_file_path
        # External rows historically carry ``file_hash=None`` (scan skips
        # hashing). When pulling an external file into managed storage,
        # compute the hash so dedup detection works for future uploads of the
        # same content.
        if not target_is_external and file.file_hash is None:
            try:
                abs_path = to_absolute_path(new_file_path)
                if abs_path:
                    file.file_hash = calculate_file_hash(abs_path)
            except OSError:
                pass  # leave hash null; dedup just won't match this row
        await sync_product_for_file(db, library_file_id=file.id, product_ids=target_product_ids)
        moved += 1

    await db.commit()

    return {
        "status": "success",
        "moved": moved,
        "skipped": skipped,
        "skipped_reasons": skipped_reasons,
    }


@router.post("/bulk-delete", response_model=BulkDeleteResponse)
async def bulk_delete(
    data: BulkDeleteRequest,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_DELETE_ALL,
            Permission.LIBRARY_DELETE_OWN,
        )
    ),
):
    """Delete multiple files and/or folders.

    Files not owned by the user are skipped (unless user has *_all permission).
    """
    from backend.app.services.library_delete_cleanup import finish
    from backend.app.services.library_delete_scope import (
        changed,
        guard_delete_actor,
        library_delete_scope,
        selected_files,
    )

    proofs, folders = await selected_files(db, file_ids=data.file_ids, folder_ids=data.folder_ids)
    try:
        async with library_delete_scope(
            db, proofs, first=lambda session: guard_delete_actor(session, auth_result), folder_proofs=folders
        ):
            fresh, fresh_folders = await selected_files(db, file_ids=data.file_ids, folder_ids=data.folder_ids)
            if fresh != proofs or fresh_folders != folders:
                raise changed()
            user, can_modify_all = auth_result
            deleted_files = 0
            deleted_folders = 0
            skipped_files = 0

            # Delete files first
            for file_id in data.file_ids:
                # active(): a row already in the trash is not deleted again. Managing
                # it is what the trash endpoints are for.
                result = await db.execute(LibraryFile.active().where(LibraryFile.id == file_id))
                file = result.scalar_one_or_none()
                if file:
                    # Ownership check
                    if not can_modify_all and file.created_by_id != user.id:
                        skipped_files += 1
                        continue

                    # Skip files that are currently being printed by a queue item —
                    # cascading the file delete now would orphan the live print row.
                    # See single-file delete_file for the full reasoning.
                    queue_items_result = await db.execute(
                        select(PrintQueueItem).where(PrintQueueItem.library_file_id == file.id)
                    )
                    queue_items = list(queue_items_result.scalars().all())
                    if any(qi.status == "printing" for qi in queue_items):
                        logger.info("bulk_delete: skipping file %s — queue item currently printing", file.id)
                        skipped_files += 1
                        continue

                    await library_trash_service.trash_or_purge(db, file)
                    deleted_files += 1

            # Delete folders. Without *_all a user takes only what DELETE
            # /folders/{id} would let them (#1781, N56), asked through the same
            # function so the two doors cannot drift apart; a folder they do not see
            # is skipped like one that does not exist.
            visible: set[int] | None = None
            if data.folder_ids and not can_modify_all:
                sees_all = user is not None and user.has_permission(Permission.LIBRARY_READ_ALL.value)
                visible = visible_folder_ids(await load_folder_index(db), FolderActor(user, sees_all))
            for folder_id in data.folder_ids:
                result = await db.execute(select(LibraryFolder).where(LibraryFolder.id == folder_id))
                folder = result.scalar_one_or_none()
                if folder and visible is not None and folder.id not in visible:
                    continue
                if folder and not can_modify_all and await _restricted_folder_delete_blocker(db, folder, user):
                    continue
                if folder:
                    # Same door, same answer as DELETE /folders/{id}: the files inside
                    # go to the trash, detached so the CASCADE cannot take them.
                    deleted_files += await _trash_folder_contents(db, folder_id)
                    from backend.app.services.content_delete_rows import folder_rows

                    _, removed_folders = await selected_files(db, folder_ids=[folder.id])
                    await folder_rows(db, [proof.id for proof in removed_folders])
                    await db.delete(folder)
                    deleted_folders += 1

            await db.commit()

            return BulkDeleteResponse(
                deleted_files=deleted_files, deleted_folders=deleted_folders, skipped_files=skipped_files
            )
    finally:
        await finish(db)


# ============ Stats Endpoint ============


@router.get("/stats")
async def get_library_stats(
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.LIBRARY_READ_ALL,
            Permission.LIBRARY_READ_OWN,
        )
    ),
):
    """Get library statistics."""
    # Without LIBRARY_READ_ALL the stats reflect only the caller's own files —
    # match what the file list endpoint shows so the numbers stay consistent.
    user, can_read_all = auth_result
    file_filters = []
    if user is not None and not can_read_all:
        file_filters.append(owner_scope_clause(user.id))

    # ⚠️ Counts exclude the trash; the SIZE below does not, deliberately.
    # "How many files do I have" and "how much disk is this using" are different
    # questions and the bin answers them differently: a binned file is not in
    # the library any more, but its bytes are still on the disk until the
    # sweeper takes them. Reporting the count including the bin was the same
    # oversight the folder tree had — a folder emptied into it never reached
    # zero.
    live_files = [*file_filters, LibraryFile.deleted_at.is_(None)]

    # Total files
    total_files_result = await db.execute(select(func.count(LibraryFile.id)).where(*live_files))
    total_files = total_files_result.scalar() or 0

    # Total folders: the ones the caller sees (N56)
    visible = (
        visible_folder_ids(await load_folder_index(db), FolderActor(user, can_read_all)) if not can_read_all else None
    )
    if visible is None:
        total_folders_result = await db.execute(select(func.count(LibraryFolder.id)))
        total_folders = total_folders_result.scalar() or 0
    else:
        total_folders = len(visible)

    # Total size
    total_size_result = await db.execute(select(func.sum(LibraryFile.file_size)).where(*file_filters))
    total_size = total_size_result.scalar() or 0

    # Files by type
    type_result = await db.execute(
        select(LibraryFile.file_type, func.count(LibraryFile.id)).where(*live_files).group_by(LibraryFile.file_type)
    )
    files_by_type = dict(type_result.all())

    # Disk space info
    library_dir = get_library_dir()
    try:
        disk_stat = shutil.disk_usage(library_dir)
        disk_free_bytes = disk_stat.free
        disk_total_bytes = disk_stat.total
        disk_used_bytes = disk_stat.used
    except OSError:
        disk_free_bytes = 0
        disk_total_bytes = 0
        disk_used_bytes = 0

    return {
        "total_files": total_files,
        "total_folders": total_folders,
        "total_size_bytes": total_size,
        "files_by_type": files_by_type,
        "disk_free_bytes": disk_free_bytes,
        "disk_total_bytes": disk_total_bytes,
        "disk_used_bytes": disk_used_bytes,
    }
