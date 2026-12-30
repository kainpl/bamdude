import asyncio
import errno
import hashlib
import io
import json
import logging
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes._table_export_grant import (
    canonical_query,
    check_bound,
    download_query,
    export_grant_requirements,
    grant_user_id,
    made_or_failed,
    mint_export_link,
)
from backend.app.api.routes._workshop_rights import ensure_may_file, ensure_may_file_future
from backend.app.api.routes.media_downloads import NativeDownloadFailure
from backend.app.core import case_folding
from backend.app.core.auth import (
    RequestCredentials,
    RequirePermission,
    request_credentials,
    require_media_download_grant,
    require_media_ownership_permission,
    require_ownership_permission,
    require_permission,
)
from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.db_dialect import is_postgres
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import (
    in_request_scope,
    request_printer_scope,
    user_scope,
    where as printer_scope_where,
)
from backend.app.core.timezones import client_timezone, zone_key, zone_named
from backend.app.core.websocket import ws_manager
from backend.app.i18n.api_errors import refusal_language, translate_sentence
from backend.app.models.archive import PrintArchive
from backend.app.models.archive_part import PrintArchivePart
from backend.app.models.product import ProductPart
from backend.app.models.project_line import ProjectLine
from backend.app.models.user import User
from backend.app.schemas.archive import (
    HAND_SET_STATUSES,
    AppliedPatch,
    ArchiveExportDownload,
    ArchiveExportRequest,
    ArchiveFilterOptions,
    ArchiveResponse,
    ArchiveUpdate,
    PaginatedArchiveResponse,
    PaginationMeta,
    ReprintRequest,
)
from backend.app.schemas.plate_objects import PlateObjectsResponse
from backend.app.schemas.project import StockMovedOut
from backend.app.schemas.slicer import SliceMixPreview, SlicePlanPreview
from backend.app.schemas.swap_declaration import SwapDeclarationRequest, SwapRefreshRequest
from backend.app.services import (
    archive_listing,
    archive_outcome,
    archive_parts,
    archive_total_cost,
    meter_watch,
    part_stock,
    swap_compatibility,
    table_export,
)
from backend.app.services.archive import ArchiveService, resolve_display_stem
from backend.app.services.archive_defects import DefectsWrite, record_defects
from backend.app.services.archive_write_scope import archive_write_scope, locked_print
from backend.app.services.design_settings import (
    filament_overrides_from_config,
    file_slicer,
    overrides_from_config,
    slicers_keeping_places,
)
from backend.app.services.dialog_filaments import mix_fields
from backend.app.services.export import write_archive_export
from backend.app.services.library_helpers import (
    names_carry_sliced_gcode,
    sliced_gcode_in_3mf,
    sliced_gcode_members,
    sliced_plates_in_3mf,
)
from backend.app.services.threemf_capabilities import (
    PRINTED_ARCHIVE_WITHOUT_MODEL_DETAIL,
    extract_3mf_capabilities,
    printed_3mf_without_model,
)
from backend.app.utils.archive_paths import find_photo, photos_dir_for
from backend.app.utils.filename import InvalidFilenameError, validate_print_filename
from backend.app.utils.http import build_content_disposition
from backend.app.utils.mixed_filaments import with_plate_mixes
from backend.app.utils.threemf_tools import (
    extract_build_volume_from_3mf,
    extract_embedded_presets_from_3mf,
)

logger = logging.getLogger(__name__)

# Path of the embedded slicer config inside a BambuStudio / OrcaSlicer 3MF.
_PROJECT_SETTINGS_PATH = "Metadata/project_settings.config"

router = APIRouter(prefix="/archives", tags=["archives"])


def _safe_filename(name: str) -> str:
    """Sanitize upload filename to prevent path traversal."""
    return Path(name.replace("\\", "/")).name


def _use_fts_search() -> bool:
    """The tsvector branch is wrong exactly where the ilike branch is RIGHT: a
    chosen collation folds ``ilike`` (core/case_folding.py) and not the m001
    tsvector, so a folding search must skip the index. With no collation
    neither folds, and the GIN index with its ranking is still the faster
    half of a search that is ASCII-only either way — FTS stays on. Reads
    ``pg_fold_collation`` (the compiler's switch), deliberately not
    ``pg_native_folds``: the two differ exactly in the no-collation case."""
    return is_postgres() and case_folding.pg_fold_collation is None


def _ensure_archive_visible(
    archive: "PrintArchive | None",
    user: User | None,
    can_read_all: bool,
    *,
    include_trashed: bool = False,
) -> "PrintArchive":
    """Per-archive visibility gate for ownership-scoped reads (security #2).

    Returns ``archive`` if the caller may see it; raises 404 otherwise. Single
    enforcement point for every detail / download / sub-resource route so a row
    can't leak through a less-guarded sibling.

    - Missing or soft-deleted (``deleted_at``) → 404.
    - A calibration print's row (``services/archive_listing``) → 404: it is the
      run's identity, not an archive entry, for every caller.
    - ``can_read_all=True`` (caller has ARCHIVES_READ_ALL) → returned.
    - Otherwise the caller has _OWN only: a row they don't own → 404 (NOT 403 —
      403 leaks "this id exists"; 404 is indistinguishable from a bad id, which
      was the IDOR PoC vector). Ownerless rows (``created_by_id is None``)
      require ALL — fail-closed.

    ``include_trashed`` lets a soft-deleted row through the first check only —
    the trash list shows each deleted print with its picture — never past the
    ownership rule.
    """
    if not archive_listing.is_listed(archive) or (archive.deleted_at is not None and not include_trashed):
        raise HTTPException(404, "Archive not found")
    if can_read_all:
        return archive
    if user is None or archive.created_by_id is None or archive.created_by_id != user.id:
        raise HTTPException(404, "Archive not found")
    return archive


# The pictures and the video of an archive (audit D9 a2): a media token in the
# URL — an ``<img>`` / ``<video>`` cannot send a header — or the ordinary
# headers, and either way the same ownership rule as every other archive read.
# The operator's photos are NOT behind it (``get_photo``): notifications link
# them for services that fetch without credentials.
async def _archive_media_read(
    request: Request,
    auth_result: tuple[User | None, bool] = Depends(
        require_media_ownership_permission(Permission.ARCHIVES_READ_ALL, Permission.ARCHIVES_READ_OWN)
    ),
):
    # N62 (D5): print history belongs to the printer that made it — the gate asked the archive's
    # printer of this caller's scope, and the live proof asks it again while the bytes go out.
    binding = dict(getattr(request.state, "live_media_binding", {}))
    binding["resource_printer_scope"] = True
    request.state.live_media_binding = binding
    return auth_result


_ARCHIVE_MEDIA_READ = Depends(_archive_media_read)


def _parse_applied_patches(raw: str | None) -> list[AppliedPatch] | None:
    """Decode the ``applied_patches`` TEXT column into a list for response — identifiers and descriptor objects
    as stored; NULL, empty, broken or non-array JSON is None."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, list) else None


def _parse_preheat_note(raw: str | None) -> dict | None:
    """The stored preheat note (upstream #3839); a value that is not a JSON object is none."""
    if not raw:
        return None
    try:
        note = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return note if isinstance(note, dict) else None


def _object_count(archive: PrintArchive) -> int | None:
    """How many printable objects the archived plate carried, or None.

    ``extra_data["printable_objects"]`` is what the 3MF parse left behind — a
    dict keyed by the firmware's ``identify_id``, so its length is the truthful
    instance count. None (not 0) when the archive has no object metadata at
    all: an older row, or a 3MF that carried none, is "unknown", and the list
    renders the line for a hand-typed defective count instead.
    """
    objects = (archive.extra_data or {}).get("printable_objects")
    return len(objects) if isinstance(objects, dict | list) else None


async def _wear_row_counts(db: AsyncSession, archive_ids: list[int]) -> dict[int, int]:
    """How many accessory and part rows each listed print has (m318), in one query for the page."""
    from backend.app.models.print_wear_row import PrintWearRow

    if not archive_ids:
        return {}
    rows = await db.execute(
        select(PrintWearRow.archive_id, func.count())
        .where(PrintWearRow.archive_id.in_(archive_ids))
        .group_by(PrintWearRow.archive_id)
    )
    return dict(rows.all())


def archive_to_response(
    archive: PrintArchive,
    duplicates: list[dict] | None = None,
    duplicate_count: int = 0,
    duplicate_sequence: int = 0,
    original_archive_id: int | None = None,
    part_rows: list[PrintArchivePart] | None = None,
    cost_is_full_print: bool = False,
    stock_not_followed: bool = False,
    defects_already_used: int = 0,
    wear_rows: list | None = None,
    wear_rows_count: int | None = None,
) -> dict:
    """Convert archive model to response dict with computed fields."""
    energy_fields = meter_watch.energy_wire_fields(archive.extra_data, archive.energy_kwh)
    total = archive_total_cost.total_cost(archive.cost, archive.energy_cost, archive.wear_cost)
    data = {
        "cost_is_full_print": cost_is_full_print,
        "stock_not_followed": stock_not_followed,
        "defects_already_used": defects_already_used,
        "id": archive.id,
        "printer_id": archive.printer_id,
        "project_id": archive.project_id,
        "project_line_id": archive.project_line_id,
        "project_name": archive.project.name if archive.project else None,
        "project_status": archive.project.status if archive.project else None,
        "project_color": archive.project.color if archive.project else None,
        "library_file_id": archive.library_file_id,
        "filename": archive.filename,
        "file_path": archive.file_path,
        "file_size": archive.file_size,
        "content_hash": archive.content_hash,
        "source_content_hash": archive.source_content_hash,
        "applied_patches": _parse_applied_patches(archive.applied_patches),
        "preheat_note": _parse_preheat_note(archive.preheat_note),
        "effective_hash": archive.source_content_hash or archive.content_hash,
        "thumbnail_path": archive.thumbnail_path,
        "timelapse_path": archive.timelapse_path,
        "source_3mf_path": archive.source_3mf_path,
        "f3d_path": archive.f3d_path,
        "duplicates": duplicates,
        "duplicate_count": duplicate_count if duplicates is None else len(duplicates),
        "duplicate_sequence": duplicate_sequence,
        "original_archive_id": original_archive_id,
        "print_name": archive.print_name,
        "print_time_seconds": archive.print_time_seconds,
        "filament_used_grams": archive.filament_used_grams,
        "filament_type": archive.filament_type,
        "filament_color": archive.filament_color,
        "layer_height": archive.layer_height,
        "total_layers": archive.total_layers,
        "nozzle_diameter": archive.nozzle_diameter,
        "bed_temperature": archive.bed_temperature,
        "bed_type": archive.bed_type,
        "nozzle_temperature": archive.nozzle_temperature,
        "sliced_for_model": archive.sliced_for_model,
        # The plate that ran (m038). A key this dict leaves out falls back to
        # the schema's default — every archive read ``null`` and the model
        # viewer never pre-selected the printed plate (upstream #2796).
        "plate_index": archive.plate_index,
        "status": archive.status,
        "started_at": archive.started_at,
        "completed_at": archive.completed_at,
        # A copy without the internal swap record; the row keeps it (spec r4 §3).
        "extra_data": swap_compatibility.public_extra_data(archive.extra_data),
        "makerworld_url": archive.makerworld_url,
        "designer": archive.designer,
        "external_url": archive.external_url,
        "is_favorite": archive.is_favorite,
        "tags": archive.tags,
        "notes": archive.notes,
        "cost": archive.cost,
        # Only says what the stored figure is; no price is computed here (the rate rule stays the
        # trackers' alone).
        "cost_is_estimate": archive.cost is not None and archive.status == "printing",
        "photos": archive.photos,
        "failure_reason": archive.failure_reason,
        "quantity": archive.quantity,
        "defective_count": archive.defective_count,
        # ⚠️ Both of these are DEAD unless they are written here. The schema
        # says ``skip_objects_supported`` is "populated straight from the model
        # by from_attributes" — but this builder answers with a DICT, so a key
        # it does not set falls back to the field default and every archive
        # reported False and no objects. The archive list's object count and
        # its skip-objects badge (which is drawn only when the count is > 0)
        # were both invisible for it.
        "skip_objects_supported": archive.skip_objects_supported,
        "object_count": _object_count(archive),
        # Detail views only (part_rows passed in) — list callers leave this
        # [] rather than paying for a per-archive query on every page.
        "parts": (
            [
                {"id": p.id, "name": p.name, "name_key": p.name_key, "quantity": p.quantity, "defective": p.defective}
                for p in part_rows
            ]
            if part_rows is not None
            else []
        ),
        "energy_kwh": archive.energy_kwh,
        "energy_cost": archive.energy_cost,
        **energy_fields,
        # The one figure the archive shows — what of filament, energy and wear is known — and whether
        # it is exact; both from ``archive_total_cost``, which the «cost» sort orders by too.
        "total_cost": total,
        "total_cost_is_estimate": archive_total_cost.total_cost_is_estimate(
            total=total,
            status=archive.status,
            cost_is_full_print=cost_is_full_print,
            energy_status=energy_fields["energy_status"],
            wear_pending=bool(archive.wear_stamped) and not archive.wear_rows_done,
        ),
        "outcome_checked_at": archive.outcome_checked_at,
        "outcome_unchecked": archive_outcome.is_unchecked(archive),
        "wear_cost": archive.wear_cost,
        "wear_rate": archive.wear_rate,
        "wear_hours": archive.wear_hours,
        "wear_depreciation": archive.wear_depreciation,
        "wear_depreciation_hours": archive.wear_depreciation_hours,
        "wear_printer_cost": archive.wear_printer_cost,
        "wear_stamped": bool(archive.wear_stamped),
        # Detail views only: the accessories' and parts' rows behind the total (m318).
        "wear_rows": [
            {
                "instance_id": row.instance_id,
                "subject_code": row.subject_code,
                "subject_name": row.subject_name,
                "subject_serial": row.subject_serial,
                "basis": row.basis,
                "units": row.units,
                "amount": row.amount,
                "rate": row.rate,
                "restored": bool(row.restored),
            }
            for row in wear_rows or []
        ],
        # The list counts them for its page; a detail view has the rows themselves.
        "wear_rows_count": wear_rows_count if wear_rows_count is not None else len(wear_rows or []),
        # The declaration through its reader: a legacy False and a malformed
        # record are unknown, never the column's False (spec r4 §9).
        **swap_compatibility.wire_fields(swap_compatibility.archive_fact(archive).value),
        # ...and what a FUTURE reprint reads of its source, never mixed into the run's pair (T9 spec r3 §7).
        **swap_compatibility.source_wire_fields(archive),
        # Queue attribution (m019) + verbose error_message twin for failures.
        "queue_id": archive.queue_id,
        "batch_id": archive.batch_id,
        "error_message": translate_sentence(archive.error_message, refusal_language()),
        "created_at": archive.created_at,
        # User tracking (Issue #206)
        "created_by_id": archive.created_by_id,
        "created_by_username": archive.created_by.username if archive.created_by else None,
    }

    # Persisted at write time by the before_flush event (services/archive_time_metrics).
    data["actual_time_seconds"] = archive.actual_time_seconds
    data["time_accuracy"] = archive.time_accuracy

    return data


#: A print in one of these states has no "what it used" yet (running) or used all of it (done).
_FULL_FIGURE_NEVER = frozenset({"completed", "printing"})


async def _unmeasured_unfinished(db: AsyncSession, archives: list[PrintArchive]) -> set[int]:
    """The archives whose cost is the whole plate's, not this run's.

    A print that failed or was cancelled is re-priced at completion from what
    its spools actually gave (``usage_tracker``) — when that was measured. With
    no usage row in either ledger (no inventory spool on the slots, a start that
    never reached the printer) the row keeps the figure written at its start:
    one full print of the plate. The card says so instead of showing it as what
    the run cost. Two queries per page, none when the page holds no candidate.
    """
    candidates = [a.id for a in archives if a.status not in _FULL_FIGURE_NEVER and a.cost is not None]
    if not candidates:
        return set()
    from backend.app.models.spool_usage_history import SpoolUsageHistory
    from backend.app.services import spoolman_usage_history

    measured: set[int] = set(
        (
            await db.execute(
                select(SpoolUsageHistory.archive_id).where(SpoolUsageHistory.archive_id.in_(candidates)).distinct()
            )
        ).scalars()
    )
    # The Spoolman ledger is asked through its own module (its readers are a closed list).
    measured |= await spoolman_usage_history.archives_with_usage(db, candidates)
    return set(candidates) - measured


@router.get("/last-by-printer")
async def last_print_by_printer(
    request: Request,
    ids: list[int] = Query(min_length=1, max_length=100),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
) -> dict[int, dict]:
    """The newest archive of each named printer, for the printer cards' "last print" line.

    One request for the page instead of a one-row archive list per idle card. The same rows the
    list shows first: not trashed, and only the caller's own when it reads own archives only.
    A printer with no visible archive is left out, and so is one outside an API key's list --
    the list route refuses such a key's ``printer_id`` in the gate, which does not read ``ids``.
    """
    user, can_read_all = auth_result
    wanted = {pid for pid in ids if in_request_scope(request, pid)}
    if not wanted:
        return {}
    # A calibration print's row is not an archive entry (``archive_listing``): the last print is the last listed one.
    conditions = [
        PrintArchive.deleted_at.is_(None),
        archive_listing.listed_archive_clause(),
        PrintArchive.printer_id.in_(wanted),
    ]
    if user is not None and not can_read_all:
        conditions.append(PrintArchive.created_by_id == user.id)
    newest = (
        select(
            PrintArchive.id,
            func.row_number()
            .over(
                partition_by=PrintArchive.printer_id, order_by=(PrintArchive.created_at.desc(), PrintArchive.id.desc())
            )
            .label("rank"),
        )
        .where(*conditions)
        .subquery()
    )
    rows = await db.execute(
        select(
            PrintArchive.printer_id,
            PrintArchive.id,
            PrintArchive.print_name,
            PrintArchive.filename,
            PrintArchive.status,
            PrintArchive.completed_at,
        ).join(newest, and_(newest.c.id == PrintArchive.id, newest.c.rank == 1))
    )
    return {
        printer_id: {
            "id": archive_id,
            "print_name": print_name,
            "filename": filename,
            "status": status,
            "completed_at": completed_at,
        }
        for printer_id, archive_id, print_name, filename, status, completed_at in rows.all()
    }


@router.get("/", response_model=PaginatedArchiveResponse)
async def list_archives(
    request: Request,
    printer_id: int | None = None,
    project_id: int | None = None,
    library_file_id: int | None = Query(None, description="Only prints dispatched from this library file"),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    search: str | None = Query(None),
    collection: str | None = Query(None),
    material: str | None = Query(None),
    colors: str | None = Query(None, description="Comma-separated color hex values"),
    color_mode: str = Query("or", description="'or' or 'and'"),
    favorites_only: bool = Query(False),
    hide_failed: bool = Query(False),
    hide_duplicates: bool = Query(False),
    tag: str | None = Query(None),
    outcome: str | None = Query(None, description="'unchecked' – completed prints whose result nobody has checked yet"),
    sort_by: str = Query(
        "date-desc",
        description=(
            "date/name/size/printer-{asc,desc}, or what the print consumed: "
            "cost/energy/filament/duration-{asc,desc}. Unknown values fall back "
            "to date-desc rather than erroring – a stale bookmark should still "
            "open the page."
        ),
    ),
    page: int = Query(1, ge=1),
    per_page: int = Query(24, ge=1, le=200),
    all: bool = Query(False, description="When true, skip pagination and return every matching row"),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """List archived prints with server-side filtering, sorting and pagination."""
    user, can_read_all = auth_result
    visible_to_user_id = user.id if (user is not None and not can_read_all) else None
    service = ArchiveService(db)

    # Parse comma-separated colors
    color_list = [c.strip() for c in colors.split(",") if c.strip()] if colors else None

    offset = 0 if all else (page - 1) * per_page
    archives, total = await service.list_archives(
        printer_id=printer_id,
        project_id=project_id,
        library_file_id=library_file_id,
        date_from=date_from,
        date_to=date_to,
        search=search,
        collection=collection,
        material=material,
        colors=color_list,
        color_mode=color_mode,
        favorites_only=favorites_only,
        hide_failed=hide_failed,
        hide_duplicates=hide_duplicates,
        tag=tag,
        sort_by=sort_by,
        limit=None if all else per_page,
        offset=offset,
        visible_to_user_id=visible_to_user_id,
        tz=client_timezone(request),
        outcome=outcome,
        printer_scope=request_printer_scope(request),
    )

    # Get sets of duplicate hashes and duplicate (name, hash) pairs (efficient single queries).
    # The service returns *effective* hashes (COALESCE(source_content_hash, content_hash)) so
    # patched archives group with their unpatched ancestors. Page-side matching below must
    # therefore project each row to its effective hash too — `source_content_hash` first,
    # `content_hash` as defence fallback for any (post-m039) row that still has NULL source.
    # Only the hashes on this page are asked about: the unscoped pair of GROUP BYs walked the
    # whole table on every list request, the printer cards' one-row reads included.
    duplicate_hashes, duplicate_name_hash_pairs = await service.get_duplicate_hashes_and_names(
        {h for a in archives if (h := a.source_content_hash or a.content_hash)},
        printer_scope=request_printer_scope(request),
    )

    def _eff(archive: PrintArchive) -> str | None:
        return archive.source_content_hash or archive.content_hash

    # SQL-side equivalent for the secondary load query.
    eff_hash_col = func.coalesce(PrintArchive.source_content_hash, PrintArchive.content_hash)

    # Batch-load duplicate groups once for the current page keys.
    duplicate_hashes_in_page = {h for a in archives if (h := _eff(a)) and h in duplicate_hashes}
    duplicate_name_hash_keys_in_page = {
        (a.print_name.lower(), h)
        for a in archives
        if a.print_name and (h := _eff(a)) and (a.print_name.lower(), h) in duplicate_name_hash_pairs
    }

    duplicate_meta_by_archive_id: dict[int, tuple[int, int, int]] = {}

    if duplicate_hashes_in_page or duplicate_name_hash_keys_in_page:
        duplicate_group_conditions = []
        if duplicate_hashes_in_page:
            duplicate_group_conditions.append(eff_hash_col.in_(duplicate_hashes_in_page))
        if duplicate_name_hash_keys_in_page:
            name_hash_conditions = [
                and_(func.lower(PrintArchive.print_name) == name, eff_hash_col == hash_)
                for name, hash_ in duplicate_name_hash_keys_in_page
            ]
            duplicate_group_conditions.extend(name_hash_conditions)

        # N62: the original a copy points at is one the caller can open.
        group_scope = printer_scope_where(request_printer_scope(request), PrintArchive.printer_id)
        duplicate_group_rows = await db.execute(
            select(
                PrintArchive.id,
                PrintArchive.created_at,
                eff_hash_col.label("effective_hash"),
                func.lower(PrintArchive.print_name).label("print_name_lower"),
            ).where(
                or_(*duplicate_group_conditions),
                # A calibration print's row is never the original a copy points at (``archive_listing``).
                archive_listing.listed_archive_clause(),
                *([group_scope] if group_scope is not None else []),
            )
        )

        duplicate_groups_by_hash: dict[str, list[tuple[int, datetime]]] = defaultdict(list)
        duplicate_groups_by_name_hash: dict[tuple[str, str], list[tuple[int, datetime]]] = defaultdict(list)

        for archive_id, created_at, effective_hash, print_name_lower in duplicate_group_rows.all():
            if effective_hash and effective_hash in duplicate_hashes_in_page:
                duplicate_groups_by_hash[effective_hash].append((archive_id, created_at))
            if (
                print_name_lower
                and effective_hash
                and (print_name_lower, effective_hash) in duplicate_name_hash_keys_in_page
            ):
                duplicate_groups_by_name_hash[(print_name_lower, effective_hash)].append((archive_id, created_at))

        for group in duplicate_groups_by_hash.values():
            if len(group) < 2:
                continue
            group.sort(key=lambda x: x[1])
            original_id = group[0][0]
            duplicate_count = len(group) - 1
            for sequence, (archive_id, _) in enumerate(group):
                duplicate_meta_by_archive_id[archive_id] = (sequence, original_id, duplicate_count)

        # Keep hash-based grouping precedence; name/hash groups only fill missing items.
        for group in duplicate_groups_by_name_hash.values():
            if len(group) < 2:
                continue
            group.sort(key=lambda x: x[1])
            original_id = group[0][0]
            duplicate_count = len(group) - 1
            for sequence, (archive_id, _) in enumerate(group):
                duplicate_meta_by_archive_id.setdefault(archive_id, (sequence, original_id, duplicate_count))

    # Build response with duplicate sequence and original archive ID pre-computed
    data = []
    full_figures = await _unmeasured_unfinished(db, archives)
    wear_counts = await _wear_row_counts(db, [a.id for a in archives])

    for a in archives:
        a_eff = _eff(a)
        has_hash_dup = a_eff in duplicate_hashes if a_eff else False
        has_name_dup = bool(a.print_name and a_eff) and (a.print_name.lower(), a_eff) in duplicate_name_hash_pairs
        has_duplicate = has_hash_dup or has_name_dup

        # Pre-compute duplicate sequence and original archive ID
        duplicate_sequence = 0
        original_archive_id: int | None = None
        duplicate_count = 1 if has_duplicate else 0

        if has_duplicate and a.id in duplicate_meta_by_archive_id:
            duplicate_sequence, original_archive_id, duplicate_count = duplicate_meta_by_archive_id[a.id]

        data.append(
            archive_to_response(
                a,
                duplicate_count=duplicate_count,
                duplicate_sequence=duplicate_sequence,
                original_archive_id=original_archive_id,
                cost_is_full_print=a.id in full_figures,
                wear_rows_count=wear_counts.get(a.id, 0),
            )
        )

    import math

    if all:
        meta_page = 1
        meta_per_page = total or 1
        last_page = 1
    else:
        meta_page = page
        meta_per_page = per_page
        last_page = max(1, math.ceil(total / per_page))

    return PaginatedArchiveResponse(
        data=data,
        meta=PaginationMeta(
            total=total,
            current_page=meta_page,
            per_page=meta_per_page,
            last_page=last_page,
        ),
    )


@router.get("/filter-options", response_model=ArchiveFilterOptions)
async def get_archive_filter_options(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.ARCHIVES_READ),
):
    """Get distinct filter values for archive dropdowns (materials, colors, tags)."""
    service = ArchiveService(db)
    options = await service.get_filter_options(printer_scope=request_printer_scope(request))
    return ArchiveFilterOptions(**options)


@router.get("/search", response_model=list[ArchiveResponse])
async def search_archives(
    request: Request = None,
    q: str = Query(..., min_length=2, description="Search query"),
    printer_id: int | None = None,
    project_id: int | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Full-text search across archives.

    Searches print_name, filename, tags, notes, designer, and filament_type fields.
    Supports partial matches with wildcards (e.g., 'vor*' matches 'voron').
    """
    from sqlalchemy import text
    from sqlalchemy.orm import selectinload

    user, can_read_all = auth_result
    own_only = user is not None and not can_read_all
    # N62: the prints of the printers the caller reaches, and those bound to no printer.
    in_scope = printer_scope_where(request_printer_scope(request), PrintArchive.printer_id)
    search_term = q.strip()

    # Build dialect-specific FTS query
    fts_query = None
    fts_params: dict = {}
    if _use_fts_search():
        # PostgreSQL: tsvector + ts_query with prefix matching
        pg_term = " & ".join(f"{w}:*" for w in search_term.split() if w)
        fts_query = text("""
            SELECT id FROM print_archives
            WHERE search_vector @@ to_tsquery('simple', :search_term)
            ORDER BY ts_rank(search_vector, to_tsquery('simple', :search_term)) DESC
            LIMIT :limit OFFSET :offset
        """)
        fts_params = {"search_term": pg_term, "limit": limit + 100, "offset": 0}
    elif not is_postgres():
        # SQLite: FTS5 MATCH
        if not search_term.endswith("*"):
            search_term = f"{search_term}*"
        fts_query = text("""
            SELECT rowid FROM archive_fts
            WHERE archive_fts MATCH :search_term
            ORDER BY rank
            LIMIT :limit OFFSET :offset
        """)
        fts_params = {"search_term": search_term, "limit": limit + 100, "offset": 0}
    # else: a PostgreSQL database whose search folds through a collation — that
    # collation folds the ilike below and NOT the m001 tsvector, so the index
    # would answer a different question (and ``archive_fts`` is SQLite's table,
    # so there is nothing else to ask). The ilike search is the answer, reached
    # without a failing statement — on PostgreSQL one would abort the
    # transaction and take the fallback down with it. A database that folds
    # nothing at all is NOT here: neither branch folds then, so it keeps its
    # index and its ranking. See _use_fts_search.

    matched_ids: list[int] | None = None
    if fts_query is not None:
        try:
            # ⚠️ A SAVEPOINT, and never ``db.rollback()``: on PostgreSQL one
            # refused statement (a malformed ``to_tsquery`` — the search term is
            # the user's) aborts the whole transaction, so the ilike fallback
            # below would be refused too and a bad query string would 500
            # instead of falling back. Rolling the SESSION back would clear the
            # abort but expire every object this request has already loaded —
            # the authenticated user among them — and the next attribute read
            # would lazy-load from a sync context (MissingGreenlet). Rolling
            # back only the savepoint keeps both the session and its objects.
            async with db.begin_nested():
                result = await db.execute(fts_query, fts_params)
                rows = [row[0] for row in result.fetchall()]
            # Assigned only once the block has exited: leaving it (RELEASE
            # SAVEPOINT) can raise too, and a ``matched_ids`` already filled in
            # there would send the request down the index branch right after
            # logging that it is falling back. The log and the branch taken must
            # be the same story.
            matched_ids = rows
        except Exception as e:
            logger.warning("FTS search failed, falling back to LIKE search: %s", e)

    if matched_ids is None:
        # No usable index, or the index query failed: LIKE/ilike over the columns.
        like_pattern = f"%{q}%"
        query = (
            select(PrintArchive)
            .options(selectinload(PrintArchive.project))
            .where(
                (
                    (PrintArchive.print_name.ilike(like_pattern))
                    | (PrintArchive.filename.ilike(like_pattern))
                    | (PrintArchive.tags.ilike(like_pattern))
                    | (PrintArchive.notes.ilike(like_pattern))
                    | (PrintArchive.designer.ilike(like_pattern))
                    | (PrintArchive.filament_type.ilike(like_pattern))
                ),
                PrintArchive.deleted_at.is_(None),
                archive_listing.listed_archive_clause(),
            )
            .order_by(PrintArchive.created_at.desc())
        )

        if printer_id:
            query = query.where(PrintArchive.printer_id == printer_id)
        if project_id:
            query = query.where(PrintArchive.project_id == project_id)
        if status:
            query = query.where(PrintArchive.status == status)
        if own_only:
            query = query.where(PrintArchive.created_by_id == user.id)
        if in_scope is not None:
            query = query.where(in_scope)

        query = query.limit(limit).offset(offset)
        result = await db.execute(query)
        archives = result.scalars().all()
        full_figures = await _unmeasured_unfinished(db, archives)
        return [archive_to_response(a, cost_is_full_print=a.id in full_figures) for a in archives]

    if not matched_ids:
        return []

    # Fetch full archive records for matched IDs (excluding trashed).
    query = (
        select(PrintArchive)
        .options(selectinload(PrintArchive.project))
        .where(
            PrintArchive.id.in_(matched_ids),
            PrintArchive.deleted_at.is_(None),
            # A calibration print's row is not an archive entry (``archive_listing``).
            archive_listing.listed_archive_clause(),
        )
    )

    # Apply additional filters
    if printer_id:
        query = query.where(PrintArchive.printer_id == printer_id)
    if project_id:
        query = query.where(PrintArchive.project_id == project_id)
    if status:
        query = query.where(PrintArchive.status == status)
    if own_only:
        query = query.where(PrintArchive.created_by_id == user.id)
    if in_scope is not None:
        query = query.where(in_scope)

    result = await db.execute(query)
    archives_dict = {a.id: a for a in result.scalars().all()}

    # Preserve FTS ranking order and apply pagination
    ordered_archives = [archives_dict[id] for id in matched_ids if id in archives_dict]
    paginated = ordered_archives[offset : offset + limit]

    full_figures = await _unmeasured_unfinished(db, paginated)
    return [archive_to_response(a, cost_is_full_print=a.id in full_figures) for a in paginated]


@router.get("/cleanup/status")
async def archive_cleanup_status(
    _: User | None = RequirePermission(Permission.ARCHIVES_READ),
):
    """Status of the 3MF auto-cleanup loop.

    Returns: enabled flag, retention window, last run summary, next
    scheduled run time. Drives the "Archive cleanup" panel on the
    settings page so the operator can see the loop is alive without
    digging in logs.

    ``last_run.archives_cleared = -1`` is a restart-volatile sentinel —
    the persistent timestamp survived a process restart but the in-memory
    counts didn't. Frontend renders the timestamp without the count in
    that case.
    """
    from backend.app.services.archive_cleanup_service import archive_cleanup_service

    return await archive_cleanup_service.get_status()


@router.get("/cleanup/preview")
async def archive_cleanup_preview(
    days: int | None = Query(default=None, ge=1, le=3650),
    _: User | None = RequirePermission(Permission.ARCHIVES_READ),
):
    """Dry-run: how many archives would lose their 3MF right now?

    Reads the same skip rules as the live sweep but does not touch disk
    or DB. Without ``days`` uses the configured retention threshold; pass
    ``days=N`` for an ad-hoc preview at a different threshold (Archive
    page modal lets the operator override per-run).
    """
    from backend.app.services.archive_cleanup_service import archive_cleanup_service

    return await archive_cleanup_service.preview(override_days=days)


@router.post("/cleanup/run")
async def archive_cleanup_run(
    days: int | None = Query(default=None, ge=1, le=3650),
    _: User | None = RequirePermission(Permission.ARCHIVES_DELETE_ALL),
):
    """Trigger an immediate cleanup sweep, bypassing the daily cron.

    Returns the run summary (same shape as ``last_run`` in
    ``/cleanup/status``). Without ``days`` uses the configured retention
    threshold; ``days=N`` overrides for one ad-hoc run.
    """
    from backend.app.services.archive_cleanup_service import archive_cleanup_service

    result = await archive_cleanup_service.run_now(override_days=days)
    return result.as_dict()


@router.post("/search/rebuild-index")
async def rebuild_search_index(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Rebuild the full-text search index from existing archives.

    Use this if search results seem incomplete or incorrect.
    """
    from sqlalchemy import text

    try:
        if is_postgres():
            # PostgreSQL: re-trigger tsvector update for all rows
            await db.execute(text("UPDATE print_archives SET print_name = print_name"))
            await db.commit()
            result = await db.execute(text("SELECT COUNT(*) FROM print_archives WHERE search_vector IS NOT NULL"))
        else:
            # SQLite: clear and rebuild FTS5 index
            await db.execute(text("DELETE FROM archive_fts"))
            await db.execute(
                text("""
                INSERT INTO archive_fts(rowid, print_name, filename, tags, notes, designer, filament_type)
                SELECT id, print_name, filename, tags, notes, designer, filament_type
                FROM print_archives
            """)
            )
            await db.commit()
            result = await db.execute(text("SELECT COUNT(*) FROM archive_fts"))

        count = result.scalar() or 0
        return {"message": f"Search index rebuilt with {count} entries"}
    except Exception as e:
        logger.error("Failed to rebuild search index: %s", e)
        raise HTTPException(status_code=500, detail=f"Failed to rebuild index: {str(e)}")


@router.get("/compare")
async def compare_archives(
    archive_ids: str = Query(..., description="Comma-separated archive IDs (2-5)"),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Compare multiple archives side by side.

    Compares print settings, filament usage, and print times.
    Also analyzes correlation between settings and success/failure.

    Args:
        archive_ids: Comma-separated list of 2-5 archive IDs to compare
    """
    from backend.app.services.archive_comparison import ArchiveComparisonService

    user, can_read_all = auth_result

    # Parse and validate archive IDs
    try:
        ids = [int(id.strip()) for id in archive_ids.split(",")]
    except ValueError:
        raise HTTPException(400, "Invalid archive IDs format")

    if len(ids) < 2:
        raise HTTPException(400, "At least 2 archives required for comparison")
    if len(ids) > 5:
        raise HTTPException(400, "Maximum 5 archives can be compared at once")

    # Verify the caller may see every archive in the comparison — one not-owned
    # id would otherwise leak its full detail block. Raise the same 404 the
    # single-archive endpoint returns on the first miss.
    # A calibration print's row is not an archive entry for anybody (``archive_listing``).
    existing = await db.execute(
        select(
            PrintArchive.id,
            PrintArchive.created_by_id,
            PrintArchive.deleted_at,
            archive_listing.unlisted_column(),
        ).where(PrintArchive.id.in_(ids))
    )
    owners_by_id = {row.id: row for row in existing.all()}
    for archive_id in ids:
        row = owners_by_id.get(archive_id)
        if not archive_listing.is_listed(row):
            raise HTTPException(404, "Archive not found")
        if user is not None and not can_read_all and (row.deleted_at is not None or row.created_by_id != user.id):
            raise HTTPException(404, "Archive not found")

    service = ArchiveComparisonService(db)
    try:
        return await service.compare_archives(ids)
    except ValueError as e:
        raise HTTPException(400, str(e))


def _ownership_of(user: User) -> int | None:
    """Whose prints a person reads now: everyone's (``read_all``), their own (``read_own``), or none (403)."""
    if user.has_permission(Permission.ARCHIVES_READ_ALL.value):
        return None
    if user.has_permission(Permission.ARCHIVES_READ_OWN.value):
        return user.id
    raise NativeDownloadFailure(403, "Required permission is no longer granted")


@router.get("/export")
async def export_archives(
    request: Request,
    req: Annotated[ArchiveExportRequest, Query()],
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """The archive list as a CSV or Excel file — the list's own filters and sort, every row.

    The query parameters are ``GET /archives/``'s (no paging) plus the file's
    format and CSV locale. Calendar days are cut in the caller's zone
    (``X-Client-Timezone``). A browser saves the file by a one-time link
    instead (``POST /archives/export/link``).
    """
    user, can_read_all = auth_result
    path, filename = await write_archive_export(
        db,
        req,
        visible_to_user_id=user.id if (user is not None and not can_read_all) else None,
        printer_scope=request_printer_scope(request),
        tz=client_timezone(request),
    )
    return table_export.file_response(path, filename, req.format)


@router.post("/export/link")
async def archive_export_link(
    request: Request,
    req: ArchiveExportRequest,
    _auth: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """A one-time URL the browser saves the export by — a browser session only (403 for an API key).

    The URL carries the export's parameters and the caller's zone; the grant in
    it is bound to exactly those, and who may see what is read again when the
    file is made.
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return await mint_export_link(
        request,
        kind="archive",
        door="/archives/export/dl",
        filename=f"archives_export_{timestamp}.{req.format}",
        params={**req.model_dump(), "tz": zone_key(client_timezone(request))},
    )


@router.get("/export/dl/{grant}/{filename}")
async def archive_export_download(
    request: Request,
    grant: str,
    filename: str,
    redeemed: str | None = Depends(
        require_media_download_grant(export_grant_requirements("archive", ()), NativeDownloadFailure)
    ),
    db: AsyncSession = Depends(get_db),
):
    """The browser's native download of an archive export. One use; the grant names its parameters.

    No gate runs here — the grant is the credential — so the person's rights
    and printer scope are read now, from the person the grant names: a right
    lost since the link was made narrows the file or refuses it, never widens it.
    """
    req = download_query(ArchiveExportDownload, request)
    check_bound(redeemed, "archive", canonical_query(req.model_dump()))
    user = await db.get(User, grant_user_id(request))
    if user is None:
        raise NativeDownloadFailure(403, "Required permission is no longer granted")
    visible_to_user_id = _ownership_of(user)
    scope = await user_scope(db, user)
    if req.printer_id and scope is not None and req.printer_id not in scope:
        raise NativeDownloadFailure(404, "Printer not found")
    path, _name = await made_or_failed(
        lambda: write_archive_export(
            db, req, visible_to_user_id=visible_to_user_id, printer_scope=scope, tz=zone_named(req.tz)
        ),
        "archive",
    )
    return table_export.file_response(path, filename, req.format)


# Why an archive was left without its 3MF (``extra_data["no_3mf_reason"]``,
# audit D6), most urgent first: a refused file connection leads because it is
# the one fault nobody configured, and "not found" — the only one "Store sent
# files on external storage" answers — comes last. A row with no reason, or one
# this build does not know, ranks after all of them.
_NO_3MF_REASON_RANK = {"ftps_refused": 0, "auth_rejected": 1, "unreachable": 2, "not_found": 3}


@router.get("/no-3mf-warning")
async def no_3mf_warning(
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Whether any archive of the last 30 days was left without its 3MF, and why.

    ``has_fallback`` — some row carries ``no_3mf_available``. ``reasons`` — the
    distinct ``no_3mf_reason`` values of those rows, most urgent first, ``None``
    (no reason recorded) last; ``reason`` is the first of them. The Archives
    banner words itself by the reason (audit D6): a refused connection, a
    rejected access code or an unreachable printer is not the slicer-side
    "Store sent files on external storage" setting (install step 4), which the
    banner suggests only for a file that was looked for and not there.
    Dismissal is per reason, client-side in localStorage — which is why every
    reason is listed: one dismissed must not hide the next behind it.
    """
    user, can_read_all = auth_result
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    conditions = [
        PrintArchive.created_at >= cutoff,
        PrintArchive.deleted_at.is_(None),
        archive_listing.listed_archive_clause(),
        PrintArchive.extra_data.isnot(None),
    ]
    if user is not None and not can_read_all:
        conditions.append(PrintArchive.created_by_id == user.id)
    if (in_scope := printer_scope_where(request_printer_scope(request), PrintArchive.printer_id)) is not None:
        conditions.append(in_scope)
    result = await db.execute(select(PrintArchive.extra_data).where(*conditions))
    has_fallback = False
    reasons: set[str | None] = set()
    for (extra_data,) in result.all():
        if not (extra_data and extra_data.get("no_3mf_available")):
            continue
        has_fallback = True
        row_reason = extra_data.get("no_3mf_reason")
        reasons.add(row_reason if row_reason in _NO_3MF_REASON_RANK else None)
    ranked = sorted(reasons, key=lambda r: _NO_3MF_REASON_RANK.get(r, len(_NO_3MF_REASON_RANK)))
    return {"has_fallback": has_fallback, "reason": ranked[0] if ranked else None, "reasons": ranked}


@router.get("/tags")
async def get_all_tags(
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """List all unique tags with usage counts.

    Returns a list of tags sorted by count (descending), then by name.
    """
    user, can_read_all = auth_result
    # Query all archives with non-null tags
    tag_conditions = [
        PrintArchive.tags.isnot(None),
        PrintArchive.deleted_at.is_(None),
        archive_listing.listed_archive_clause(),
    ]
    if user is not None and not can_read_all:
        tag_conditions.append(PrintArchive.created_by_id == user.id)
    if (in_scope := printer_scope_where(request_printer_scope(request), PrintArchive.printer_id)) is not None:
        tag_conditions.append(in_scope)
    result = await db.execute(select(PrintArchive.tags).where(*tag_conditions))
    all_tags_rows = result.all()

    # Count occurrences of each tag
    tag_counts: dict[str, int] = {}
    for (tags_str,) in all_tags_rows:
        if tags_str:
            for tag in tags_str.split(","):
                tag = tag.strip()
                if tag:
                    tag_counts[tag] = tag_counts.get(tag, 0) + 1

    # Convert to list and sort by count (desc), then name (asc)
    tags_list = [{"name": name, "count": count} for name, count in tag_counts.items()]
    tags_list.sort(key=lambda x: (-x["count"], x["name"].lower()))

    return tags_list


@router.put("/tags/{tag_name}")
async def rename_tag(
    tag_name: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Rename a tag across all archives.

    Request body should contain {"new_name": "new tag name"}.
    Returns the count of affected archives.
    """
    body = await request.json()
    new_name = body.get("new_name", "").strip()

    if not new_name:
        raise HTTPException(400, "new_name is required")

    if new_name == tag_name:
        return {"affected": 0}

    # Find all archives containing the old tag — of the printers the caller reaches (N62 r1 B04):
    # the same tag on another team's prints stays as it is.
    in_scope = printer_scope_where(request_printer_scope(request), PrintArchive.printer_id)
    result = await db.execute(
        select(PrintArchive).where(
            PrintArchive.tags.isnot(None),
            archive_listing.listed_archive_clause(),
            *([in_scope] if in_scope is not None else []),
        )
    )
    archives = list(result.scalars().all())

    affected = 0
    for archive in archives:
        if not archive.tags:
            continue
        tags = [t.strip() for t in archive.tags.split(",")]
        if tag_name in tags:
            # Replace old tag with new tag
            new_tags = [new_name if t == tag_name else t for t in tags]
            # Remove duplicates while preserving order
            seen = set()
            unique_tags = []
            for t in new_tags:
                if t not in seen:
                    seen.add(t)
                    unique_tags.append(t)
            archive.tags = ", ".join(unique_tags)
            affected += 1

    await db.commit()
    return {"affected": affected}


@router.delete("/tags/{tag_name}")
async def delete_tag(
    tag_name: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Delete a tag from all archives the caller reaches (N62: another team's prints keep it).

    Returns the count of affected archives.
    """
    # Find all archives containing the tag
    in_scope = printer_scope_where(request_printer_scope(request), PrintArchive.printer_id)
    result = await db.execute(
        select(PrintArchive).where(
            PrintArchive.tags.isnot(None),
            archive_listing.listed_archive_clause(),
            *([in_scope] if in_scope is not None else []),
        )
    )
    archives = list(result.scalars().all())

    affected = 0
    for archive in archives:
        if not archive.tags:
            continue
        tags = [t.strip() for t in archive.tags.split(",")]
        if tag_name in tags:
            # Remove the tag
            new_tags = [t for t in tags if t != tag_name]
            archive.tags = ", ".join(new_tags) if new_tags else None
            affected += 1

    await db.commit()
    return {"affected": affected}


@router.get("/{archive_id}", response_model=ArchiveResponse)
async def get_archive(
    request: Request,
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Get a specific archive."""
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    # Find duplicates
    makerworld_id = archive.extra_data.get("makerworld_model_id") if archive.extra_data else None
    # Pass effective hash (source_content_hash ?? content_hash) so chain
    # siblings (patched variants of the same source) are matched as duplicates.
    duplicates = await service.find_duplicates(
        archive_id=archive.id,
        content_hash=archive.source_content_hash or archive.content_hash,
        print_name=archive.print_name,
        makerworld_model_id=makerworld_id,
        printer_scope=request_printer_scope(request),
        visible_to_user_id=user.id if (user is not None and not can_read_all) else None,
    )

    part_rows = (
        (
            await db.execute(
                select(PrintArchivePart)
                .where(PrintArchivePart.archive_id == archive.id)
                .order_by(PrintArchivePart.name_key)
            )
        )
        .scalars()
        .all()
    )

    from backend.app.models.print_wear_row import PrintWearRow

    wear_rows = (
        (await db.execute(select(PrintWearRow).where(PrintWearRow.archive_id == archive.id).order_by(PrintWearRow.id)))
        .scalars()
        .all()
    )

    return archive_to_response(
        archive,
        duplicates,
        part_rows=part_rows,
        cost_is_full_print=bool(await _unmeasured_unfinished(db, [archive])),
        wear_rows=wear_rows,
    )


@router.get("/{archive_id}/similar")
async def find_similar_archives(
    request: Request,
    archive_id: int,
    limit: int = 10,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Find archives with similar settings for comparison.

    Returns archives that match by:
    - Same print name (highest priority)
    - Same file content hash
    - Same filament type
    """
    from backend.app.services.archive_comparison import ArchiveComparisonService

    user, can_read_all = auth_result
    _ensure_archive_visible(await db.get(PrintArchive, archive_id), user, can_read_all)

    service = ArchiveComparisonService(db)
    try:
        return await service.find_similar_archives(
            archive_id,
            limit=limit,
            printer_scope=request_printer_scope(request),
            visible_to_user_id=user.id if (user is not None and not can_read_all) else None,
        )
    except ValueError as e:
        raise HTTPException(404, str(e))


# --- an operator's swap declaration of this source (swap-source-declaration spec r3 §4-5) -------------------------


_SWAP_DECLARATION_READ = require_ownership_permission(Permission.ARCHIVES_READ_ALL, Permission.ARCHIVES_READ_OWN)
_SWAP_DECLARATION_UPDATE = require_ownership_permission(Permission.ARCHIVES_UPDATE_ALL, Permission.ARCHIVES_UPDATE_OWN)


async def _swap_declaration_caller(request: Request, db: AsyncSession, read, update):
    from backend.app.services import swap_source_declarations as declarations

    actor = await declarations.actor_for(request, db, read[0] or update[0])
    return actor, declarations.Rights(read_all=read[1], update_all=update[1])


@router.post("/{archive_id}/swap-declaration/inspect")
async def inspect_swap_declaration(
    archive_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_READ),
    update: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_UPDATE),
):
    """Copy what a reprint would read, check it is printable, discard the copy: its hash, its current effective
    swap fact and the revision a declaration must match. Needs the read AND the update right of this source."""
    from backend.app.services import swap_source_declarations as declarations

    actor, rights = await _swap_declaration_caller(request, db, read, update)
    return await declarations.inspect("archive", archive_id, actor=actor, rights=rights)


@router.put("/{archive_id}/swap-declaration")
async def declare_swap_source(
    archive_id: int,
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
        "archive",
        archive_id,
        value=body.value,
        expected_sha256=body.expected_sha256,
        expected_revision=body.expected_revision,
        operation_id=str(body.operation_id),
        actor=actor,
        rights=rights,
    )


@router.get("/{archive_id}/swap-declaration/history")
async def swap_declaration_history(
    archive_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    read: tuple[User | None, bool] = Depends(_SWAP_DECLARATION_READ),
):
    """The current declaration's chain of operations -- through this source only."""
    from backend.app.services import swap_source_declarations as declarations

    actor = await declarations.actor_for(request, db, read[0])
    rights = declarations.Rights(read_all=read[1], update_all=False)
    return await declarations.history("archive", archive_id, actor=actor, rights=rights)


_SWAP_REFRESH_QUEUE_READ = require_ownership_permission(Permission.QUEUE_READ_ALL, Permission.QUEUE_READ_OWN)
_SWAP_REFRESH_QUEUE_UPDATE = require_ownership_permission(Permission.QUEUE_UPDATE_ALL, Permission.QUEUE_UPDATE_OWN)


@router.get("/{archive_id}/swap-declaration/jobs")
async def swap_declaration_jobs(
    archive_id: int,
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
        "archive",
        archive_id,
        actor=actor,
        rights=rights,
        job_rights=swap_job_refresh.JobRights(read_all=queue_read[1], update_all=queue_update[1]),
        printer_scope=request_printer_scope(request),
    )


@router.post("/{archive_id}/swap-declaration/jobs/refresh")
async def refresh_swap_declaration_jobs(
    archive_id: int,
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
        "archive",
        archive_id,
        declaration_id=str(body.declaration_id),
        source_revision=body.source_revision,
        jobs=[swap_job_refresh.JobRef(job.kind, job.id, job.revision) for job in body.jobs],
        operation_id=str(body.operation_id),
        actor=actor,
        rights=rights,
        job_rights=swap_job_refresh.JobRights(read_all=queue_read[1], update_all=queue_update[1]),
        printer_scope=request_printer_scope(request),
    )


@router.patch("/{archive_id}", response_model=ArchiveResponse)
async def update_archive(
    archive_id: int,
    update_data: ArchiveUpdate,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Serialize archive facts before the editor reads their current values.

    A change that can move the print in or out of an order's coverage locks those orders
    first, then the print (WS-13 E13 V04): the order the batch exits and receiving take
    first, never after the print."""
    locked: set[int] | None = None
    first = None
    if update_data.model_fields_set & _BINDING_FIELDS:
        joins = [update_data.project_id] if "project_id" in update_data.model_fields_set else []

        async def first() -> None:
            nonlocal locked
            locked = await _lock_exit_orders(db, archive_id, joins)

    async with archive_write_scope(db, archive_id, first=first):
        return await _update_archive_locked(archive_id, update_data, db, auth_result, creds, locked)


# The fields that move a print in or out of an order's coverage (WS-13 E13 O09).
_BINDING_FIELDS = frozenset({"project_id", "project_line_id", "status"})


async def _lock_exit_orders(db: AsyncSession, archive_id: int, joins=()) -> set[int]:
    """The orders a print's exit touches — the one it is filed under now and any it joins —
    locked before the print itself (WS-13 E13 V04). Read as the print stands before its own
    lock; the caller reads it again under that lock and refuses a binding that moved meanwhile
    to an order not locked here (``_refuse_a_moved_print``)."""
    from backend.app.services import order_fulfilment

    current = await db.scalar(select(PrintArchive.project_id).where(PrintArchive.id == archive_id))
    orders = {current, *joins} - {None}
    await order_fulfilment.lock_orders(db, orders)
    return orders


def _refuse_a_moved_print(archive: PrintArchive, locked: set[int] | None) -> None:
    """409 «changed, try again» for a print that went to an order this request did not lock."""
    if locked is not None and archive.project_id is not None and archive.project_id not in locked:
        from backend.app.services.order_fulfilment import ORDER_CHANGED

        raise HTTPException(409, ORDER_CHANGED)


async def _cost_follows_typed_grams(
    db: AsyncSession, archive: PrintArchive, previous_grams: float | None, previous_cost: float | None
) -> None:
    """Re-price a hand-typed filament figure at the farm rate — when the cost is ours to re-price.

    It is when there was none, or when it is exactly what the farm rate made of
    the old figure (the archive and attach paths price that way). A cost from
    spool tracking prices each spool at its own rate, and one the operator
    typed is theirs: a farm-rate estimate would overwrite the better number.
    With no rate set the cost stays unknown — never 0.00, which reads as free.
    """
    from backend.app.services.filament_cost import cost_of, default_rate_per_kg

    rate = await default_rate_per_kg(db)
    derived_before = cost_of(previous_grams, rate)
    if previous_cost is not None and (derived_before is None or abs(previous_cost - derived_before) > 0.005):
        return
    archive.cost = cost_of(archive.filament_used_grams, rate)


async def _update_archive_locked(
    archive_id: int,
    update_data: ArchiveUpdate,
    db: AsyncSession,
    auth_result: tuple[User | None, bool],
    creds: RequestCredentials,
    locked: set[int] | None = None,
):
    """Update archive metadata (tags, notes, cost, filament grams, is_favorite, project_id)."""
    from sqlalchemy.orm import selectinload

    user, can_modify_all = auth_result

    archive = await locked_print(
        db,
        archive_id,
        select(PrintArchive)
        .options(selectinload(PrintArchive.project), selectinload(PrintArchive.created_by))
        .where(PrintArchive.id == archive_id)
        .with_for_update()
        .execution_options(populate_existing=True),
    )
    if not archive_listing.is_listed(archive):
        raise HTTPException(404, "Archive not found")
    _refuse_a_moved_print(archive, locked)

    # Ownership check
    if not can_modify_all:
        if archive.created_by_id != user.id:
            raise HTTPException(403, "You can only update your own archives")

    # Only a binding that actually changes asks more (WS-13 E13 O09): the editor sends
    # the order and the line with every save. Beside the archive's own right (the route's
    # gate) ``orders:update`` or ``orders:file_prints`` is ``F(print)``; the order it goes
    # to must exist (404) and be open (409 ``order_closed``) — a line change inside a
    # closed order is a new link too. Taking the print out of an order is C1's, below.
    # Everything here is asked before the first write: a mixed request is atomic.
    fields = update_data.model_fields_set
    # The printer is a fact of the run (one archive = one physical print): a body may repeat
    # it, never change it.
    if "printer_id" in fields and update_data.printer_id != archive.printer_id:
        raise HTTPException(422, "The printer of a print cannot be changed")
    # A status is changed by hand only between the terminal ones. ``printing`` belongs to the
    # live print: set by hand it is closed again as a missed print at the next reconnect, and
    # a running print closed by hand is refused its own real end.
    status_before = archive.status
    if "status" in fields and update_data.status != status_before:
        if status_before == "printing":
            raise HTTPException(409, "This print is still running – its status follows the printer")
        if update_data.status not in HAND_SET_STATUSES:
            raise HTTPException(422, "A print cannot be set to printing by hand")
    if ("project_id" in fields and update_data.project_id != archive.project_id) or (
        "project_line_id" in fields and update_data.project_line_id != archive.project_line_id
    ):
        from backend.app.services import order_filing

        await ensure_may_file_future(creds)
        target_project = update_data.project_id if "project_id" in fields else archive.project_id
        # Out of its order it could be filed nowhere again, its own order included.
        if target_project != archive.project_id and await archive_parts.used_up(db, archive.id):
            raise HTTPException(409, detail=order_filing.PRINT_USED)
        if target_project is not None:
            # The batch door's rule (WS-13 E13 V08): a print in the trash is not filed —
            # read under the print's lock, before anything is written.
            if archive.deleted_at is not None:
                raise HTTPException(409, detail=order_filing.PRINT_IN_TRASH)
            await order_filing.resolve_link(db, target_project, None)

    # Filed under an order for the first time: whatever this print put on the
    # free-stock shelf has to come back off it, because the order's own figures
    # now count those parts (pass 8, Decision 3). Read BEFORE the setattr loop
    # below, which is where ``archive.project_id`` stops being what it was.
    filed_under_order = (
        "project_id" in update_data.model_fields_set
        and archive.project_id is None
        and update_data.project_id is not None
    )
    # And the mirror image: taking a print back OUT of an order puts its parts
    # back on the shelf. Nothing counts them once the order stops — leaving
    # them uncredited would quietly lose a plate every time somebody corrected
    # a filing (Ruling 11).
    unfiled_from_order = (
        "project_id" in update_data.model_fields_set
        and archive.project_id is not None
        and update_data.project_id is None
    )
    # For the order journal below — which order held the print, on which line, before this edit.
    project_before = archive.project_id
    line_before = archive.project_line_id
    if project_before is not None and (
        "project_line_id" in update_data.model_fields_set and update_data.project_line_id != line_before
    ):
        from backend.app.services.order_recount import ensure_history_can_change

        await ensure_history_can_change(db, project_before, [archive])
        if "project_id" not in fields or update_data.project_id == project_before:
            from backend.app.services import order_fulfilment

            # Locked since before the print, as for leaving below; asked again at no cost.
            await order_fulfilment.lock_orders(db, [project_before])
            try:
                await order_fulfilment.let_prints_move(db, project_before, [archive.id], update_data.project_line_id)
            except order_fulfilment.FulfilmentError as e:
                raise HTTPException(status_code=e.status, detail=str(e)) from e
    # A print whose output the order received onto its shelf stays with the order —
    # un-filing it, moving it to another order, or taking it out of ``completed`` (which
    # takes it out of the order's coverage, WS-13 E13 O09) would count those parts twice
    # (spec workshop-order-issue; final review C1). Checked before anything is written.
    moves_away = "project_id" in update_data.model_fields_set and update_data.project_id != project_before
    leaves_completed = (
        "status" in update_data.model_fields_set and archive.status == "completed" and update_data.status != "completed"
    )
    if project_before is not None and (moves_away or leaves_completed):
        from backend.app.services import order_fulfilment

        # Held since before the print (``_lock_exit_orders``, WS-13 E13 V04): the order is
        # locked as receiving locks it, before C1 is read — asked again at no cost.
        await order_fulfilment.lock_orders(db, [project_before])
        try:
            await order_fulfilment.let_prints_leave(db, project_before, [archive.id])
        except order_fulfilment.FulfilmentError as e:
            raise HTTPException(status_code=e.status, detail=str(e)) from e

    # An order line has to belong to the order the archive is filed under, or
    # the order's progress would count a print it never asked for. The target is
    # the project_id being SET in this same request when there is one, so moving
    # an archive and its line together in one PUT is legal.
    if "project_line_id" in update_data.model_fields_set and update_data.project_line_id is not None:
        line = await db.get(ProjectLine, update_data.project_line_id)
        target_project = update_data.project_id if "project_id" in update_data.model_fields_set else archive.project_id
        if line is None or line.project_id != target_project:
            raise HTTPException(400, "Order line does not belong to the archive's project")
    elif "project_id" in update_data.model_fields_set and archive.project_line_id is not None:
        # Moving the archive to another order without naming a new line: the
        # line it carries belongs to the OLD order, and leaving it attached
        # would credit one order's progress to a line of another. Dropped
        # rather than refused — re-filing an archive is a routine correction,
        # and the operator can name the new line in the same PUT if they know it.
        stale = await db.get(ProjectLine, archive.project_line_id)
        if stale is None or stale.project_id != update_data.project_id:
            archive.project_line_id = None

    # Read before the setattr loop: whether the cost follows a typed filament
    # figure depends on where the current cost came from.
    previous_grams = archive.filament_used_grams
    previous_cost = archive.cost

    # ``parts_defective`` and ``defective_count`` are the defects writer's
    # (services/archive_defects), not columns to setattr — the writer clamps,
    # sums the rows and tells the shelf.
    for field, value in update_data.model_dump(
        exclude_unset=True, exclude={"parts_defective", "defective_count", "printer_id"}
    ).items():
        setattr(archive, field, value)

    # The order journal (spec workshop-order-stage, rule 17): re-filing a print
    # is an operator action on BOTH orders it touches.
    if archive.project_id != project_before:
        from backend.app.services import order_journal

        moved = {"count": 1, "archive_ids": [archive.id]}
        if project_before is not None:
            await order_journal.record(db, project_before, "prints_unfiled", moved, actor=user)
        if archive.project_id is not None:
            await order_journal.record(db, archive.project_id, "prints_filed", moved, actor=user)
    elif archive.project_id is not None and archive.project_line_id != line_before:
        # Another line of the same order — journaled as ``add-archives`` journals it (O08).
        from backend.app.api.routes.projects import _relined_payload
        from backend.app.services import order_journal

        await order_journal.record(
            db,
            archive.project_id,
            "prints_relined",
            await _relined_payload(db, [archive.id], archive.project_line_id),
            actor=user,
        )

    if "filament_used_grams" in update_data.model_fields_set and "cost" not in update_data.model_fields_set:
        await _cost_follows_typed_grams(db, archive, previous_grams, previous_cost)
    if "filament_used_grams" in update_data.model_fields_set and archive.filament_used_grams != previous_grams:
        # A corrected weight of a counted print moves its printer's grams by the difference (N47).
        from backend.app.services import printer_counters

        await printer_counters.follow_weight(db, archive.id, archive.filament_used_grams)

    defects_already_used = 0
    if update_data.parts_defective or (
        "defective_count" in update_data.model_fields_set and update_data.defective_count is not None
    ):
        recorded = await record_defects(
            db,
            archive,
            DefectsWrite(
                parts=tuple((item.id, item.defective) for item in update_data.parts_defective or ()),
                flat=update_data.defective_count,
            ),
            actor_id=user.id if user else None,
        )
        defects_already_used = recorded.already_used

    # The shelf follows a status set by hand: an order-less print's free-stock credit belongs
    # to ``completed`` alone. After the defects above, so a print that becomes ``completed``
    # is credited as ``printed − defective``; a refusal (the stock was already spent) never
    # refuses the edit — the archive is the print history — as with late defects.
    stock_not_followed = False
    if archive.status != status_before:
        followed = await part_stock.follow_status_change(
            db, archive, status_before=status_before, created_by=user.id if user else None
        )
        if followed.refused:
            stock_not_followed = True
            logger.warning(
                "archive %s: status %s -> %s, but the shelf could not follow on part(s) %s — already spent; "
                "correct by hand from the product page",
                archive.id,
                status_before,
                archive.status,
                ", ".join(str(p) for p in followed.refused),
            )

    if filed_under_order:
        try:
            # A token, not a sentence naming the order (Ruling 17): the note is
            # written once and read for the life of the ledger, so the product
            # page renders it in the operator's language. WHICH order the print
            # went to is the archive's own ``project_id``, which is right there.
            await part_stock.reverse_unfiled_print(db, archive, note=part_stock.NOTE_FILED_UNDER_ORDER)
        except part_stock.PartStockError as e:
            # The stock has already been reserved or consumed, so there is
            # nothing left to take back. Refusing the FILING over that would be
            # the wrong trade: re-filing a print is a routine correction, and
            # the archive is the print history — it must be allowed to say
            # where the print belongs. The ledger keeps the truth of what is on
            # the shelf, and the operator corrects it by hand from the product
            # page. Logged loudly because it is a real double count until they do.
            logger.warning(
                "Archive %s filed under order %s but its free-stock credit could not be reversed: %s",
                archive.id,
                update_data.project_id,
                e,
            )
    elif unfiled_from_order:
        # Safe unconditionally: ``credit_unfiled_print`` checks the status, the
        # (now NULL) project and the archive's own net, so a print that was
        # never free stock, never finished, or is still holding some, writes
        # nothing.
        await part_stock.credit_unfiled_print(
            db, archive, created_by=user.id if user else None, note=part_stock.NOTE_UNFILED_FROM_ORDER
        )

    await db.commit()

    # Re-fetch with relationships loaded after commit
    result = await db.execute(
        select(PrintArchive)
        .options(selectinload(PrintArchive.project), selectinload(PrintArchive.created_by))
        .where(PrintArchive.id == archive_id)
    )
    archive = result.scalar_one_or_none()

    return archive_to_response(
        archive,
        stock_not_followed=stock_not_followed,
        defects_already_used=defects_already_used,
        cost_is_full_print=bool(await _unmeasured_unfinished(db, [archive])),
    )


_archives_read_all = require_permission(Permission.ARCHIVES_READ_ALL)
_archives_read_own = require_permission(Permission.ARCHIVES_READ_OWN)
_archives_reprint_all = require_permission(Permission.ARCHIVES_REPRINT_ALL)
_archives_reprint_own = require_permission(Permission.ARCHIVES_REPRINT_OWN)
# A reprint with copies puts them all in the printer's queue: the queue's own create right, asked
# before the file is copied (G03 D7.6), never left to the publication after it.
_queue_create = require_permission(Permission.QUEUE_CREATE)


async def ensure_may_print_from_archive(
    creds: RequestCredentials, archive: PrintArchive | None, user: User | None
) -> PrintArchive:
    """New print work made FROM an archive asks what Reprint asks, at every door.

    Queueing an archive and re-slicing one produce work that prints as the
    caller's, so reading the archive is not enough: the caller must see it
    (``archives:read_all``, or their own — otherwise the same 404 as a missing
    or trashed one) AND hold the reprint right for it (``archives:reprint_all``,
    or ``archives:reprint_own`` on their own print — 403). Both are asked of the
    request's own credentials, so an API key answers for its scope and its
    owner; a key has no print of "its own" and needs the ALL right, as the
    ownership gate of ``POST /archives/{id}/reprint`` asks of it.
    """
    reads_all = await creds.allows(_archives_read_all)
    if not reads_all and not await creds.allows(_archives_read_own):
        raise HTTPException(404, "Archive not found")
    archive = _ensure_archive_visible(archive, user, reads_all)
    if await creds.allows(_archives_reprint_all):
        return archive
    owns = user is not None and archive.created_by_id is not None and archive.created_by_id == user.id
    if owns and await creds.allows(_archives_reprint_own):
        return archive
    raise HTTPException(403, "You do not have permission to print from this archive")


@router.post("/{archive_id}/outcome-checked", response_model=ArchiveResponse)
async def mark_archive_outcome_checked(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
):
    """«Checked, no defects»: somebody looked at what this print produced.

    Not a verdict and not a defects write — the defect count stays what it is; this
    only takes the print out of «not checked yet». Asks what recording defects
    through ``PATCH /archives/{id}`` asks (the archive's update right, own or all).
    A print in the trash or a missing one is 404; one that is not ``completed`` has
    no result to check (409). Marking twice is not an error: the first mark stands.
    """
    from sqlalchemy.orm import selectinload

    user, can_modify_all = auth_result
    async with archive_write_scope(db, archive_id):
        archive = await locked_print(
            db,
            archive_id,
            select(PrintArchive)
            .options(selectinload(PrintArchive.project), selectinload(PrintArchive.created_by))
            .where(PrintArchive.id == archive_id)
            .with_for_update()
            .execution_options(populate_existing=True),
        )
        if not archive_listing.is_listed(archive) or archive.deleted_at is not None:
            raise HTTPException(404, "Archive not found")
        if not can_modify_all and (user is None or archive.created_by_id != user.id):
            raise HTTPException(403, "You can only update your own archives")
        try:
            await archive_outcome.mark_checked_explicitly(db, archive, by=user.id if user else None)
        except archive_outcome.NotCheckable:
            raise HTTPException(409, "Only a completed print can be marked as checked") from None
        await db.commit()
        archive = (
            await db.execute(
                select(PrintArchive)
                .options(selectinload(PrintArchive.project), selectinload(PrintArchive.created_by))
                .where(PrintArchive.id == archive_id)
            )
        ).scalar_one()
        return archive_to_response(archive)


@router.post("/{archive_id}/count-into-stock", response_model=list[StockMovedOut])
async def count_archive_into_stock(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.STOCK_ADJUST),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Count an old order-less print into the product's free stock by hand.

    Decision 3 credits new prints automatically and deliberately does NOT
    backfill history: nobody knows which of last year's order-less prints were
    shipped, scrapped or are still in a drawer. This is the operator vouching
    for one of them — the only way a pre-pass-8 print reaches the shelf.

    Refused (409) for a print that is filed under an order (its parts are
    counted there), one whose parts an order used that is deleted since, or one
    whose parts are already standing on the shelf. That last
    question is the archive's NET (``part_stock.unfiled_credit_net``) and
    not "has it ever been credited": a print that was counted, filed under an
    order and later un-filed holds nothing, and counting it again is right.
    Deliberately the same function the writer's own idempotency check reads — a
    private copy of the query here would be a second answer to one question.

    An empty list is a legitimate answer, not a failure: the print may have
    finished nothing good, or its plate may belong to no product.
    """
    # Vouching for a print the caller may see (WS-13 E13 ARC-06): the archive section's own
    # read, as every archive door asks it — someone else's print is the same 404 as a missing one.
    reads_all = await creds.allows(_archives_read_all)
    if not reads_all and not await creds.allows(_archives_read_own):
        raise HTTPException(404, "Archive not found")
    # The archive held before the parts (G03 B, A29): the request's transaction ends, then its write scope and row;
    # the visibility and both 409 conditions are read under that lock.
    from backend.app.services import order_filing
    from backend.app.services.archive_write_scope import archive_write_scope, load_active_archive_for_write

    await db.commit()
    async with archive_write_scope(db, archive_id):
        archive = _ensure_archive_visible(await load_active_archive_for_write(db, archive_id), current_user, reads_all)
        if archive.project_id is not None:
            raise HTTPException(409, "This print is filed under an order – its parts are counted there")
        if await archive_parts.used_up(db, archive.id):
            raise HTTPException(409, order_filing.PRINT_USED["message"])
        if await part_stock.unfiled_credit_net(db, archive.id) > 0:
            raise HTTPException(409, "This print has already been counted into stock")

        try:
            written = await part_stock.credit_unfiled_print(
                db,
                archive,
                created_by=current_user.id if current_user else None,
                note=part_stock.NOTE_COUNTED_BY_OPERATOR,
            )
        except part_stock.PartStockError as e:
            raise HTTPException(409, str(e)) from e
    names = {
        part.id: part.name
        for part in (
            await db.execute(select(ProductPart).where(ProductPart.id.in_([m.product_part_id for m in written])))
        ).scalars()
    }
    # Built before the response is returned, and therefore before ``get_db``
    # commits (finding M6 — this route used to commit for itself as well): a
    # committed ORM object is expired, and reading an expired attribute back on
    # the async session is a lazy load with no greenlet under it.
    return [
        StockMovedOut(part_id=m.product_part_id, name=names.get(m.product_part_id, "?"), delta=m.delta) for m in written
    ]


@router.post("/{archive_id}/favorite", response_model=ArchiveResponse)
async def toggle_favorite(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
):
    """Toggle favorite status for an archive."""
    user, can_modify_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    archive.is_favorite = not archive.is_favorite
    await db.commit()
    # Through the one serializer, like every other archive answer: the raw row
    # would carry the internal swap record and the column's bool unread.
    from sqlalchemy.orm import selectinload

    result = await db.execute(
        select(PrintArchive)
        .options(selectinload(PrintArchive.project), selectinload(PrintArchive.created_by))
        .where(PrintArchive.id == archive_id)
    )
    archive = result.scalar_one()
    return archive_to_response(archive, cost_is_full_print=bool(await _unmeasured_unfinished(db, [archive])))


@router.post("/{archive_id}/retry-download")
async def retry_archive_download(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Manually trigger a 3MF download attempt for a fallback archive.

    Use case: the initial + startup + connect + last-chance retries all
    failed, leaving the archive with ``file_path=""``.  The user can
    click a button in the UI to try one more time — useful if they
    manually copied the file back to SD or the printer's FTP recovered.
    """
    from backend.app.services.archive_download_retry import archive_download_retry

    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = result.scalar_one_or_none()
    if not archive_listing.is_listed(archive):
        raise HTTPException(404, "Archive not found")
    if archive.file_path:
        return {"status": "already_has_file", "recovered": False, "message": "Archive already has a file"}

    status = await archive_download_retry.retry_archive(archive_id)
    # Map service status → user-facing response.
    messages = {
        "recovered": "3MF recovered and attached",
        "already_has_file": "Archive already has a file",
        "in_progress": "Another retry is already running for this archive – please wait",
        "failed": "Download failed – printer FTP unreachable or file no longer on SD",
        "error": "Unexpected error – check server logs",
    }
    return {
        "status": status,
        "recovered": status == "recovered",
        "message": messages.get(status, "Unknown status"),
    }


@router.get("/{archive_id}/duplicates")
async def get_archive_duplicates(
    request: Request,
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Get duplicates for a specific archive."""
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    makerworld_id = archive.extra_data.get("makerworld_model_id") if archive.extra_data else None
    # Pass effective hash (source_content_hash ?? content_hash) so chain
    # siblings (patched variants of the same source) are matched as duplicates.
    duplicates = await service.find_duplicates(
        archive_id=archive.id,
        content_hash=archive.source_content_hash or archive.content_hash,
        print_name=archive.print_name,
        makerworld_model_id=makerworld_id,
        printer_scope=request_printer_scope(request),
        visible_to_user_id=user.id if (user is not None and not can_read_all) else None,
    )
    return {"duplicates": duplicates, "count": len(duplicates)}


@router.post("/backfill-hashes")
async def backfill_content_hashes(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Compute and store content hashes for all archives missing them."""
    result = await db.execute(select(PrintArchive).where(PrintArchive.content_hash.is_(None)))
    archives = list(result.scalars().all())

    updated = 0
    errors = []

    for archive in archives:
        try:
            file_path = settings.base_dir / archive.file_path
            if not file_path.is_file():
                errors.append({"id": archive.id, "error": "File not found"})
                continue

            archive.content_hash = ArchiveService.compute_file_hash(file_path)
            updated += 1
        except Exception as e:
            logger.exception("Failed to compute hash for archive %s: %s", archive.id, e)
            errors.append({"id": archive.id, "error": "Failed to compute hash"})

    await db.commit()
    return {"updated": updated, "errors": errors}


@router.get("/{archive_id}/delete-impact")
async def get_archive_delete_impact(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Pre-flight for the delete-confirm modal (#1734).

    Returns how many related queue items the user is about to lose AND whether
    any are mid-print (which blocks the delete with a 409 — surfaced so the
    modal can disable the confirm button instead of failing on submit). A
    multi-plate "Send All" (#1733) backs one archive with N per-plate queue
    items, so this is what warns the user the whole batch will disappear.
    """
    from backend.app.services.archive_purge import archive_purge_service
    from backend.app.services.queue_source_release import delete_impact

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)
    total, in_flight = await archive_purge_service.count_related_queue_items(db, archive.id)
    impact = await delete_impact(db, archive_ids=[archive.id])
    return {
        "related_queue_items": total,
        "currently_printing": in_flight,
        "pending_queue_items": impact.pending_total,
        "pending_self_contained": impact.self_contained,
        "pending_needs_original": impact.needs_original,
    }


@router.delete("/{archive_id}")
async def delete_archive(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_DELETE_ALL,
            Permission.ARCHIVES_DELETE_OWN,
        )
    ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Trash an archive only after serializing its mutable archive facts — the order it is
    filed under locked first, then the print (WS-13 E13 V04)."""
    locked: set[int] = set()

    async def first() -> None:
        nonlocal locked
        locked = await _lock_exit_orders(db, archive_id)

    # A plan writer for the jobs the trash cancels (G03 B, A19): their lanes with the print's guard, the orders it
    # leaves as early rows.
    from backend.app.services.archive_delete_scope import archive_delete_scope

    async with archive_delete_scope(db, archive_id, purge=False, first=first) as plan:
        result = await _delete_archive_locked(archive_id, db, auth_result, creds, locked, plan=plan)
    # Outside the scope: the trash may have cancelled queued jobs of this source on
    # other printers, whose cached counters are recounted after the commit.
    from backend.app.services.queue_source_release import recount_released_queues

    await recount_released_queues(db)
    return result


async def _delete_archive_locked(
    archive_id: int,
    db: AsyncSession,
    auth_result: tuple[User | None, bool],
    creds: RequestCredentials,
    locked: set[int] | None = None,
    *,
    plan=None,
):
    """Soft-delete an archive (moves to the archive trash bin).

    Stamps ``deleted_at`` and returns ``trashed=True``. Sweeper hard-deletes
    after retention; users / admins can also restore from the trash UI or
    hard-delete-now to bypass the window. Related pending queue items are
    cancelled with a reason (#1348); a 409 guard blocks the delete while any
    related item is mid-print so the dispatcher keeps its metadata trail
    (#1734).
    """
    from backend.app.services.archive_purge import archive_purge_service

    user, can_modify_all = auth_result

    # Only operate on active archives — re-deleting a trashed row is a no-op.
    archive = await locked_print(
        db,
        archive_id,
        PrintArchive.active()
        .where(PrintArchive.id == archive_id)
        .with_for_update()
        .execution_options(populate_existing=True),
    )
    if not archive_listing.is_listed(archive):
        raise HTTPException(404, "Archive not found")
    _refuse_a_moved_print(archive, locked)
    if plan is not None:
        await plan.recheck()  # the jobs and router rows the trash writes, read again under the row lock (A19)

    if not can_modify_all:
        if archive.created_by_id != user.id:
            raise HTTPException(403, "You can only delete your own archives")

    # #1734: block delete while a related queue item is mid-print (printing /
    # paused). The running print needs its backing archive for the metadata
    # trail (filament, plate, ams_mapping). Stop the print first, then retry.
    _total, in_flight = await archive_purge_service.count_related_queue_items(db, archive.id)
    if in_flight > 0:
        raise HTTPException(
            409,
            f"Cannot delete archive – {in_flight} related queue item(s) are currently "
            f"printing. Stop the print first, then retry.",
        )

    # The trash takes a filed print out of its order's coverage (WS-13 E13 ARC-07): it
    # asks ``F(print)`` and C1 — a print whose output the order received stays — and is
    # journaled. Asked under the row lock, before the first write.
    if archive.project_id is not None:
        from backend.app.services import order_fulfilment, order_journal

        await ensure_may_file(creds, [archive])
        # Held since before the print (``_lock_exit_orders``, WS-13 E13 V04) — asked again at no cost.
        await order_fulfilment.lock_orders(db, [archive.project_id])
        try:
            await order_fulfilment.let_prints_leave(db, archive.project_id, [archive.id])
        except order_fulfilment.FulfilmentError as e:
            raise HTTPException(status_code=e.status, detail=str(e)) from e
        await order_journal.record(db, archive.project_id, "print_trashed", _print_snapshot(archive), actor=user)

    await archive_purge_service.move_to_trash(db, archive)
    return {"status": "trashed", "trashed": True, "id": archive.id}


def _print_snapshot(archive: PrintArchive) -> dict:
    """A print in the order journal: its id and its name as it was (the row may go)."""
    return {"archive_id": archive.id, "name": archive.print_name or archive.filename}


@router.get("/{archive_id}/download")
async def download_archive(
    archive_id: int,
    inline: bool = False,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Download the 3MF file."""
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "File not found")

    # Use inline disposition to let browser/OS handle file association
    content_disposition = "inline" if inline else "attachment"

    return FileResponse(
        path=file_path,
        filename=archive.filename,
        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
        content_disposition_type=content_disposition,
    )


@router.get("/{archive_id}/file/{filename}")
async def download_archive_with_filename(
    archive_id: int,
    filename: str,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Download the 3MF file with filename in URL."""
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "File not found")

    return FileResponse(
        path=file_path,
        filename=archive.filename,
        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
    )


@router.post("/{archive_id}/slicer-token")
async def create_archive_slicer_token(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Create a short-lived download token for opening files in slicer applications.

    Slicer protocol handlers (bambustudioopen://, orcaslicer://) cannot send
    auth headers, so they use this token in the URL path instead.
    """
    from backend.app.core.auth import create_slicer_download_token

    user, can_read_all = auth_result
    service = ArchiveService(db)
    _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    token = await create_slicer_download_token("archive", archive_id, authority=await creds.capture())
    return {"token": token}


@router.get("/{archive_id}/dl/{token}/{filename}")
async def download_archive_for_slicer(
    archive_id: int,
    token: str,
    filename: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Download 3MF file using a slicer download token.

    Token-authenticated (no auth headers needed). The token is short-lived and
    archive-bound, created by POST /{archive_id}/slicer-token, and redeemable
    for the rest of its TTL rather than once — the slicer is a separate process
    that may fetch the URL more than once (upstream #3029).
    Filename is at the end of the URL so slicers can detect the file format.
    """
    from backend.app.core.auth import authorize_api_key
    from backend.app.services.domain_authority import slicer_principal

    principal = await slicer_principal(token, "archive", archive_id, request=request)
    if principal.api_key is not None:
        await authorize_api_key(db, principal.api_key, [Permission.ARCHIVES_READ_ALL])
        can_read_all = True
    else:
        can_read_all = principal.user.has_permission(Permission.ARCHIVES_READ_ALL.value)
        if not can_read_all and not principal.user.has_permission(Permission.ARCHIVES_READ_OWN.value):
            raise HTTPException(403, "Archive read permission is required")
    archive = _ensure_archive_visible(
        await db.scalar(PrintArchive.active().where(PrintArchive.id == archive_id)), principal.user, can_read_all
    )

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "File not found")

    return FileResponse(
        path=file_path,
        filename=archive.filename,
        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
    )


@router.get("/{archive_id}/thumbnail")
async def get_thumbnail(
    archive_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _ARCHIVE_MEDIA_READ,
):
    """Get the thumbnail image — media token or headers, owner-scoped (audit D9 a2).

    Trashed archives are intentionally accessible here so the trash UI can
    render previews next to the filename — to whoever may see the row.
    """
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(
        await service.get_archive(archive_id, include_trashed=True), user, can_read_all, include_trashed=True
    )
    # Preserve this route's trash-preview policy in the final live proof. The
    # captured incarnation, current owner and credential checks remain.
    binding = dict(getattr(request.state, "live_media_binding", {}))
    binding["include_trashed"] = True
    request.state.live_media_binding = binding
    if not archive.thumbnail_path:
        raise HTTPException(404, "Thumbnail not found")

    thumb_path = settings.base_dir / archive.thumbnail_path
    if not thumb_path.exists():
        raise HTTPException(404, "Thumbnail file not found")

    # Use file modification time as ETag to bust cache
    mtime = int(thumb_path.stat().st_mtime)

    return FileResponse(
        path=thumb_path,
        media_type="image/png",
        headers={
            "Cache-Control": "no-cache, must-revalidate",
            "ETag": f'"{mtime}"',
        },
    )


@router.get("/{archive_id}/timelapse")
async def get_timelapse(
    archive_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _ARCHIVE_MEDIA_READ,
):
    """Get the timelapse video — media token or headers, owner-scoped (audit D9 a2)."""
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)
    # Capture the observed incarnation before releasing this read transaction.
    # The live coordinator proves it again before the actual response body.
    request.state.live_media_binding = {
        **getattr(request.state, "live_media_binding", {}),
        "resource_kind": "archive",
        "resource_id": archive.id,
        "resource_stamp": (
            getattr(archive, "recovery_identity", None) or getattr(archive, "connector_identity", None),
            archive.created_at,
        ),
    }
    if not archive.timelapse_path:
        raise HTTPException(404, "Timelapse not found")

    timelapse_path = settings.base_dir / archive.timelapse_path
    if not timelapse_path.exists():
        raise HTTPException(404, "Timelapse file not found")

    # Use file modification time as ETag to bust cache after processing
    mtime = int(timelapse_path.stat().st_mtime)

    # Detect media type from file extension (AVI from P1S before background conversion)
    suffix = timelapse_path.suffix.lower()
    media_type = {".mp4": "video/mp4", ".avi": "video/x-msvideo", ".mkv": "video/x-matroska"}.get(suffix, "video/mp4")
    ext = suffix if suffix in (".mp4", ".avi", ".mkv") else ".mp4"

    # A slow Range video must not keep this dependency's pooled read session.
    # get_db's normal exit remains responsible for final session teardown.
    await db.close()
    return FileResponse(
        path=timelapse_path,
        media_type=media_type,
        filename=f"{archive.print_name or 'timelapse'}{ext}",
        headers={
            "Cache-Control": "no-cache, must-revalidate",
            "ETag": f'"{mtime}"',
        },
    )


@router.delete("/{archive_id}/timelapse")
async def delete_timelapse(
    archive_id: int,
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_DELETE_ALL,
            Permission.ARCHIVES_DELETE_OWN,
        )
    ),
):
    """Remove the timelapse video from an archive."""
    user, can_modify_all = auth_result
    authority = await _media_authority(request)
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    if not archive.timelapse_path:
        raise HTTPException(404, "No timelapse attached to this archive")

    # Through the publication seam: the row and the pointer go in one
    # transaction under the archive's write scope, and the file only after that
    # commit — it used to be unlinked first, with no scope at all (G10 C).
    from backend.app.services import archive_media, queue_sources

    identity = archive.recovery_identity
    epoch = queue_sources.current_epoch()
    token = await archive_media.primary_token(db, archive)
    outcome = await archive_media.remove_primary(
        db,
        archive_id,
        base_dir=settings.base_dir,
        expected_identity=identity,
        expected_epoch=epoch,
        expected_token=token,
        # Asked again inside the removal: the right the request was admitted with.
        authority=authority,
        permissions=((Permission.ARCHIVES_DELETE_ALL if can_modify_all else Permission.ARCHIVES_DELETE_OWN).value,),
    )
    if not outcome.ok:
        _refuse_media(outcome.refusal)
    await _announce_media(archive_id)

    return {"status": "deleted"}


def _refuse_media(refusal: str | None) -> None:
    """Answer a video publication the seam refused (``services/archive_media``): a code the client can read."""
    if refusal == "source_claimed":
        raise HTTPException(
            409,
            {
                "error": "source_claimed",
                "message": "This recording is already attached to another print and cannot be attached to this one",
            },
        )
    if refusal == "source_changed":
        raise HTTPException(
            409,
            {
                "error": "source_changed",
                "message": "The archive's video changed while this was being prepared – reload and try again",
            },
        )
    if refusal == "target_gone":
        raise HTTPException(
            409,
            {"error": "target_gone", "message": "The archive changed or was removed while this was being prepared"},
        )
    if refusal == "restoring":
        raise HTTPException(
            503,
            {
                "error": "restoring",
                "message": "A restore is in progress; archive videos cannot be changed until it ends",
            },
        )
    raise HTTPException(500, "Failed to attach timelapse")


_MEDIA_WRITE = (Permission.ARCHIVES_UPDATE_ALL.value,)


async def _media_authority(request: Request | None):
    """The caller's frozen authority, captured before a video door's first long I/O (G10 C).

    The publication seam asks the lifetime guard and the caller's rights again
    with it, on its own session, immediately before it writes: an account
    disabled, a session ended or a key retired while the video was being read
    publishes nothing. ``None`` only for an in-process call that has no request.
    """
    if request is None:
        return None
    from backend.app.core.auth import capture_request_authority

    return await capture_request_authority(request)


async def _announce_media(archive_id: int) -> None:
    """Tell open Archives pages after the commit; a missed refresh never fails the request."""
    try:
        await ws_manager.send_archive_updated({"id": archive_id, "timelapse_attached": True})
    except Exception as exc:  # noqa: BLE001
        logger.debug("archive_updated for archive %s was not sent: %s", archive_id, exc)


_DEFAULT_TIMELAPSE_OFFSETS_HOURS: tuple[int, ...] = (0, 8, -8, 7, -7, 1, -1)


def _match_timelapse_by_timestamp(
    video_files: list[dict],
    archive_start,
    *,
    tolerance=None,
    ambiguity_margin=None,
    offsets_hours: tuple[int, ...] = _DEFAULT_TIMELAPSE_OFFSETS_HOURS,
):
    """Pick the timelapse whose filename timestamp best matches the print START time.

    Bambu timelapse filenames embed the printer-local START time (e.g.
    ``video_2026-05-08_09-41-29.mp4``). The printer clock may be offset from the
    server's — especially in LAN-Only mode where NTP is unreachable — so we try a
    small set of common UTC offsets and keep the (video, offset) pair closest to
    ``archive_start``. We deliberately do NOT compare the filename against the
    archive's end time: the filename is start time, not end time, so end-time
    proximity is not a real signal (Strategy 3 handles end via file mtime).

    Because the offset list densely covers a wide span of the day, an unrelated
    video's filename can coincidentally land near a later print's start at some
    offset. To reject that false positive, the best (video, offset) pair must beat
    the next-best pair *from a different video* by at least ``ambiguity_margin``;
    when the top two candidates from different videos are too close to call we
    return ``(None, None)`` and let the caller fall back to manual selection
    (upstream Bambuddy #1278 / commit 4ee4bdb0).
    """
    import re
    from datetime import datetime, timedelta

    if tolerance is None:
        tolerance = timedelta(hours=4)
    if ambiguity_margin is None:
        ambiguity_margin = timedelta(minutes=15)
    if archive_start is None:
        return None, None

    ts_re = re.compile(r"(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})")
    candidates: list[tuple[timedelta, dict]] = []
    for f in video_files:
        m = ts_re.search(f.get("name", ""))
        if not m:
            continue
        try:
            file_time = datetime.strptime(m.group(1), "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            continue
        for hour_offset in offsets_hours:
            diff = abs((file_time - timedelta(hours=hour_offset)) - archive_start)
            if diff <= tolerance:
                candidates.append((diff, f))

    if not candidates:
        return None, None

    candidates.sort(key=lambda c: c[0])
    best_diff, best_video = candidates[0]
    best_name = best_video.get("name")
    for diff, video in candidates[1:]:
        if video.get("name") != best_name and (diff - best_diff) < ambiguity_margin:
            # Another video matches almost as well — refuse to auto-pick.
            return None, None
    return best_video, best_diff


def _refuse_when_the_printer_did_not_answer(printer) -> None:
    """503 when an empty listing means "the printer never answered", not "nothing there".

    Both answered 404 "no recordings" (upstream 91acac2b), sending the operator
    to look for a video that may well be on the printer.
    """
    from backend.app.services.timelapse_files import last_listing_answered

    if not last_listing_answered(printer.id):
        raise HTTPException(
            503,
            "The printer did not answer, so its recordings could not be listed. Check that it is on the network and "
            "try again.",
        )


@router.post("/{archive_id}/timelapse/scan")
async def scan_timelapse(
    archive_id: int,
    request: Request = None,
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Scan printer for timelapse matching this archive and attach it."""
    from backend.app.core.database import async_session
    from backend.app.models.printer import Printer
    from backend.app.services import archive_media, queue_sources

    # Captured before the listing and the download: who asks, the storage
    # epoch, and — below — the archive's incarnation and the video it shows.
    authority = await _media_authority(request)
    epoch = queue_sources.current_epoch()

    # Read the archive + printer in a short session and release the pooled DB
    # connection BEFORE the FTP scan/download below — a timelapse pull walks
    # several directories and fetches a 100MB+ video, so holding Depends(get_db)
    # across it pinned one connection idle-in-transaction for minutes (#2572).
    # Scalar columns stay readable on the detached rows (expire_on_commit=False);
    # the attach at the end runs in its own fresh short session.
    async with async_session() as db:
        archive = await ArchiveService(db).get_archive(archive_id)
        if not archive_listing.is_listed(archive):
            raise HTTPException(404, "Archive not found")
        archive_identity = archive.recovery_identity
        started_from = await archive_media.primary_token(db, archive)

        if archive.timelapse_path:
            return {"status": "exists", "message": "Timelapse already attached"}

        if not archive.printer_id:
            raise HTTPException(400, "Archive has no associated printer")

        # Get printer
        result = await db.execute(select(Printer).where(Printer.id == archive.printer_id))
        printer = result.scalar_one_or_none()
        if not printer:
            raise HTTPException(404, "Printer not found")

    # Get base name from archive filename. `resolve_display_stem` (#1152) strips
    # the full `.gcode.3mf` double-suffix Bambu Studio uses by default — without
    # it `Path(...).stem` leaves `Plate_1.gcode` which fails the substring
    # match below against `Plate_1.mp4`-shaped timelapse names on the SD card.
    base_name = resolve_display_stem(archive.filename or "")

    # Every recording on the printer, from whichever medium holds them — the
    # card's directories or, on a machine that records internally, the tunnel's
    # catalogue. One helper for all three call sites; see services/timelapse_files.
    from backend.app.services.timelapse_files import (
        archive_subtask_name,
        list_timelapse_videos,
        match_by_model_name,
    )

    video_files, _source = await list_timelapse_videos(printer)
    if not video_files:
        _refuse_when_the_printer_did_not_answer(printer)
        # ⚠️ 404, not 500. "This printer has no recordings" is an ordinary
        # answer; dressing it as a server fault made a cardless machine look
        # like a broken BamDude.
        raise HTTPException(404, "No timelapse recordings found on this printer")

    # Strategy 0: the exact one, where the medium offers it. Over the tunnel a
    # recording carries the printed model's name, identical to the subtask name
    # the print command sent — so this is an identity rather than a guess. FTP
    # listings have no such field and fall through to the heuristics below.
    matching_file = match_by_model_name(video_files, archive_subtask_name(archive), base_name)

    # Strategy 1: Match by print name in filename
    if not matching_file:
        for f in video_files:
            fname = f.get("name", "")
            if base_name.lower() in fname.lower():
                matching_file = f
                break

    # Strategy 2: Match by timestamp proximity against print START time.
    # The Bambu timelapse filename embeds the print start time in the printer's
    # local clock. See _match_timelapse_by_timestamp for the offset-search
    # rationale and why we intentionally don't match the filename against end
    # time here (that produced the #1278 false positive).
    if not matching_file and archive.started_at:
        candidate, diff = _match_timelapse_by_timestamp(video_files, archive.started_at)
        if candidate is not None:
            matching_file = candidate
            logger.info("Matched timelapse by timestamp: %s (diff: %s)", candidate.get("name"), diff)

    # Strategy 3: Use file modification time from FTP listing
    # This handles cases where printer's filename timestamp is wrong but file mtime is correct
    if not matching_file and (archive.started_at or archive.completed_at or archive.created_at):
        from datetime import datetime, timedelta

        _archive_start = archive.started_at
        archive_end = archive.completed_at or archive.created_at
        best_match = None
        best_diff = timedelta(hours=24)

        for f in video_files:
            mtime = f.get("mtime")
            if mtime:
                # Timelapse file should be modified during or shortly after the print
                # The mtime should be close to completion time (video finishes when print ends)
                if archive_end:
                    diff = abs(mtime - archive_end)
                    if diff < best_diff:
                        best_diff = diff
                        best_match = f
                        logger.debug(
                            f"Timelapse mtime match candidate: {f.get('name')}, mtime: {mtime}, diff from end: {diff}"
                        )

        if best_match and best_diff < timedelta(hours=2):
            matching_file = best_match
            logger.info("Matched timelapse by file mtime: %s (diff: %s)", best_match.get("name"), best_diff)

    # Strategy 4: If only one timelapse exists and archive was recently completed, use it
    # This handles cases where printer clock is wrong or timezone issues exist
    if not matching_file and len(video_files) == 1:
        from datetime import datetime, timedelta, timezone

        archive_completed = archive.completed_at or archive.created_at
        if archive_completed:
            if archive_completed.tzinfo is None:
                archive_completed = archive_completed.replace(tzinfo=timezone.utc)
            time_since_completion = datetime.now(timezone.utc) - archive_completed
            # If archive was completed within the last hour, assume the single timelapse is for it
            if time_since_completion < timedelta(hours=1):
                matching_file = video_files[0]
                logger.info("Using single timelapse file as fallback: %s", video_files[0].get("name"))

    # Note: We intentionally don't use a "most recent file" fallback because
    # we can't verify if timelapse was actually enabled for this print.
    # Instead, return the list of available files for manual selection.

    if not matching_file:
        # Return available files for manual selection
        available_files = [
            {
                "name": f.get("name"),
                "path": f.get("path"),
                "size": f.get("size"),
                "mtime": f.get("mtime").isoformat() if f.get("mtime") else None,
            }
            for f in video_files
        ]
        # Sort by mtime descending (most recent first)
        available_files.sort(key=lambda x: x.get("mtime") or "", reverse=True)
        return {
            "status": "not_found",
            "message": "No matching timelapse found - please select manually",
            "available_files": available_files,
        }

    # Download the timelapse - use the full path from the file listing
    remote_path = matching_file.get("path") or f"/timelapse/{matching_file['name']}"

    # ⚠️ The medium is decided by the path the listing gave us, not by the
    # printer's state now — a card inserted in between must not turn an
    # internal path into an FTP one.
    from backend.app.services.timelapse_files import read_timelapse_video, remove_recording_after_attach

    timelapse_data = await read_timelapse_video(printer, remote_path)

    if not timelapse_data:
        raise HTTPException(502, f"Could not read {matching_file['name']} from the printer")

    # Attach in a fresh short session (the read session was released before FTP).
    from backend.app.services.timelapse_files import remote_source

    async with async_session() as db:
        service = ArchiveService(db)
        success = await service.attach_timelapse(
            archive_id,
            timelapse_data,
            matching_file["name"],
            expected_identity=archive_identity,
            expected_epoch=epoch,
            expected_token=started_from,
            origin="printer",
            remote=remote_source(printer, remote_path, matching_file),
            authority=authority,
            permissions=_MEDIA_WRITE,
        )

    if not success:
        _refuse_media(service.media_refusal)

    await remove_recording_after_attach(printer, remote_path)
    await _announce_media(archive_id)

    return {
        "status": "attached",
        "message": f"Timelapse '{matching_file['name']}' attached successfully",
        "filename": matching_file["name"],
    }


@router.post("/{archive_id}/timelapse/select")
async def select_timelapse(
    archive_id: int,
    filename: str = Query(..., description="Timelapse filename to attach"),
    request: Request = None,
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Manually select a timelapse from the printer to attach."""
    from backend.app.core.database import async_session
    from backend.app.models.printer import Printer
    from backend.app.services import archive_media, queue_sources

    # Captured before the listing and the download — see ``scan_timelapse``.
    authority = await _media_authority(request)
    epoch = queue_sources.current_epoch()

    # Read the archive + printer in a short session and release the pooled DB
    # connection BEFORE the FTP scan/download below (#2572); scalars stay
    # readable after close (expire_on_commit=False), the attach reopens one.
    async with async_session() as db:
        archive = await ArchiveService(db).get_archive(archive_id)
        if not archive_listing.is_listed(archive):
            raise HTTPException(404, "Archive not found")
        archive_identity = archive.recovery_identity
        started_from = await archive_media.primary_token(db, archive)

        if not archive.printer_id:
            raise HTTPException(400, "Archive has no associated printer")

        result = await db.execute(select(Printer).where(Printer.id == archive.printer_id))
        printer = result.scalar_one_or_none()
        if not printer:
            raise HTTPException(404, "Printer not found")

    # Find the file on the printer — same listing the scan uses, so a manual
    # pick can reach anything the automatic one could see, on either medium.
    from backend.app.services.timelapse_files import (
        list_timelapse_videos,
        read_timelapse_video,
        remove_recording_after_attach,
    )

    videos, _source = await list_timelapse_videos(printer)
    chosen = next((f for f in videos if f.get("name") == filename), None)
    if chosen is None:
        _refuse_when_the_printer_did_not_answer(printer)
        raise HTTPException(404, f"Timelapse '{filename}' not found on printer")

    remote_path = chosen.get("path") or f"/timelapse/{filename}"

    # Download and attach. ⚠️ The medium comes from the path the listing gave,
    # not from the printer's state now.
    timelapse_data = await read_timelapse_video(printer, remote_path)

    if not timelapse_data:
        raise HTTPException(502, f"Could not read {filename} from the printer")

    # Attach in a fresh short session (the read session was released before FTP).
    from backend.app.services.timelapse_files import remote_source

    async with async_session() as db:
        service = ArchiveService(db)
        success = await service.attach_timelapse(
            archive_id,
            timelapse_data,
            filename,
            expected_identity=archive_identity,
            expected_epoch=epoch,
            expected_token=started_from,
            origin="printer",
            remote=remote_source(printer, remote_path, chosen),
            authority=authority,
            permissions=_MEDIA_WRITE,
        )
    if not success:
        _refuse_media(service.media_refusal)

    await remove_recording_after_attach(printer, remote_path)
    await _announce_media(archive_id)

    return {
        "status": "attached",
        "message": f"Timelapse '{filename}' attached successfully",
        "filename": filename,
    }


@router.post("/{archive_id}/timelapse/upload")
async def upload_timelapse(
    archive_id: int,
    file: UploadFile = File(...),
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.ARCHIVES_UPDATE_ALL),
):
    """Manually upload a timelapse video to an archive."""
    from backend.app.services import archive_media, queue_sources

    # Captured before the body is read: who asks, the storage epoch, the
    # archive's incarnation and the video it shows. An upload that takes a
    # minute to arrive does not win over what happened during that minute.
    authority = await _media_authority(request)
    epoch = queue_sources.current_epoch()
    service = ArchiveService(db)
    archive = await service.get_archive(archive_id)
    if not archive_listing.is_listed(archive):
        raise HTTPException(404, "Archive not found")
    archive_identity = archive.recovery_identity
    started_from = await archive_media.primary_token(db, archive)

    if not file.filename or not file.filename.endswith((".mp4", ".avi", ".mkv")):
        raise HTTPException(400, "File must be a video file (.mp4, .avi, .mkv)")

    content = await file.read()
    safe_name = _safe_filename(file.filename)
    success = await service.attach_timelapse(
        archive_id,
        content,
        safe_name,
        expected_identity=archive_identity,
        expected_epoch=epoch,
        expected_token=started_from,
        origin="upload",
        authority=authority,
        permissions=_MEDIA_WRITE,
    )

    if not success:
        _refuse_media(service.media_refusal)
    await _announce_media(archive_id)

    return {"status": "attached", "filename": safe_name}


async def _editor_video(db, archive_id: int, auth_result):
    """The file of the video the archive shows, for the editor's probes — contained, or the 404."""
    from backend.app.services import archive_media

    user, can_read_all = auth_result
    archive = _ensure_archive_visible(await ArchiveService(db).get_archive(archive_id), user, can_read_all)
    if not (archive.timelapse_path or "").strip():
        raise HTTPException(404, "Timelapse not found")
    path = await asyncio.to_thread(archive_media.contained, settings.base_dir, archive.timelapse_path)
    if path is None or not await asyncio.to_thread(path.is_file):
        raise HTTPException(404, "Timelapse file not found")
    # The probe may take seconds; it must not keep this dependency's pooled read session.
    await db.close()
    return path


def _editor_processor(path):
    from backend.app.services.timelapse_processor import TimelapseProcessor

    try:
        return TimelapseProcessor(path)
    except RuntimeError:
        raise HTTPException(
            503, {"error": "ffmpeg_missing", "message": "FFmpeg is not installed; videos cannot be edited"}
        ) from None


@router.get("/{archive_id}/timelapse/info")
async def get_timelapse_info(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Get timelapse video metadata for editor. One bounded ffprobe, shared by concurrent requests."""
    from backend.app.schemas.timelapse import TimelapseInfoResponse
    from backend.app.services.timelapse_processor import ProbeFailed

    processor = _editor_processor(await _editor_video(db, archive_id, auth_result))
    try:
        info = await processor.get_info()
    except ProbeFailed as exc:
        # The child's own words stay in the log (``media_child``); the answer is a code.
        logger.warning("Timelapse info for archive %s: %s", archive_id, exc.code)
        raise HTTPException(422, {"error": "video_unreadable", "message": "The video could not be read"}) from None
    return TimelapseInfoResponse(**{k: v for k, v in info.items() if k != "has_video"})


@router.get("/{archive_id}/timelapse/thumbnails")
async def get_timelapse_thumbnails(
    archive_id: int,
    count: int = Query(10, ge=1, le=30),
    width: int = Query(160, ge=80, le=320),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Timeline thumbnail frames for visual scrubbing — within one time budget; a slow video gives fewer."""
    import base64

    from backend.app.schemas.timelapse import ThumbnailResponse
    from backend.app.services.timelapse_processor import ProbeFailed

    processor = _editor_processor(await _editor_video(db, archive_id, auth_result))
    try:
        thumbnails = await processor.generate_thumbnails(count, width)
    except ProbeFailed as exc:
        logger.warning("Timelapse thumbnails for archive %s: %s", archive_id, exc.code)
        raise HTTPException(422, {"error": "video_unreadable", "message": "The video could not be read"}) from None
    return ThumbnailResponse(
        thumbnails=[base64.b64encode(data).decode() for _, data in thumbnails],
        timestamps=[ts for ts, _ in thumbnails],
    )


# ============================================
# Photo Endpoints
# ============================================


@router.post("/{archive_id}/photos")
async def upload_photo(
    archive_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
):
    """Upload a photo of the printed result."""
    user, can_modify_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    if not file.filename or not file.filename.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
        raise HTTPException(400, "File must be an image (.jpg, .jpeg, .png, .webp)")

    from backend.app.services.archive_write_scope import archive_write_scope, load_active_archive_for_write

    identity = archive.recovery_identity
    # Written to the archive's CURRENT folder. ``parents``: an archive with no
    # 3MF may have no folder yet, and this can be the first file it gets.
    photos_dir = photos_dir_for(archive)
    await asyncio.to_thread(photos_dir.mkdir, parents=True, exist_ok=True)

    # Generate unique filename
    import uuid

    ext = Path(_safe_filename(file.filename)).suffix.lower()
    photo_filename = f"{uuid.uuid4().hex[:8]}{ext}"
    photo_path = (
        photos_dir / photo_filename
    )  # SEC-PATH-OK: photo_filename is a server uuid4().hex + the suffix of a _safe_filename()'d basename

    # Save file
    content = await file.read()
    await asyncio.to_thread(photo_path.write_bytes, content)

    # The list is read again and changed under the archive's write scope (G10 G): the finish
    # photo of a print that has just ended is appended under the same scope, and two appends
    # of a list read earlier would lose one. The read transaction above ends first — SQLite's
    # writer is taken before the authoritative read.
    attached = False
    try:
        await db.commit()
        async with archive_write_scope(db, archive_id):
            current = await load_active_archive_for_write(db, archive_id)
            if current is not None and current.recovery_identity == identity:
                # A new list, so SQLAlchemy sees the change.
                current.photos = [*(current.photos or []), photo_filename]
                await db.commit()
                photos = list(current.photos)
                attached = True
    finally:
        if not attached:
            # Not attached — refused, or the commit failed: the file is this request's own.
            await asyncio.shield(asyncio.to_thread(photo_path.unlink, missing_ok=True))
    if not attached:
        raise HTTPException(404, "Archive not found")

    return {"status": "uploaded", "filename": photo_filename, "photos": photos}


@router.get("/{archive_id}/photos/{filename}")
async def get_photo(
    archive_id: int,
    filename: str,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _ARCHIVE_MEDIA_READ,
):
    """Get a specific photo — media token or headers, owner-scoped.

    Like every other archive picture (owner, 2026-11-17). It used to be
    anonymous so that a notification's ``{finish_photo_url}`` opened for services
    without credentials; that link now leads to a short-lived copy with an
    unguessable name (``utils/notification_photos``), and the archive's own
    photos are no longer readable by whoever holds or guesses a URL.
    """
    user, can_read_all = auth_result
    archive = _ensure_archive_visible(await ArchiveService(db).get_archive(archive_id), user, can_read_all)

    # ``filename`` is a path component from the URL (served to <img> tags).
    # Without containment it FileResponse-served any
    # file the backend could read (``..%2f..%2fetc%2fpasswd``) — safe_join_under
    # rejects traversal with 400 (path-traversal hardening, GHSA-r2qv).
    #
    # Looked up in every folder a photo of this archive can have been written
    # to: one taken before the 3MF arrived is in the fallback folder, and the
    # archive's folder moved when the 3MF was attached (utils/archive_paths).
    photo_path = find_photo(archive, filename, http=True)

    if photo_path is None:
        raise HTTPException(404, "Photo not found")

    # Determine media type
    ext = Path(filename).suffix.lower()
    media_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    media_type = media_types.get(ext, "image/jpeg")

    return FileResponse(path=photo_path, media_type=media_type)


@router.delete("/{archive_id}/photos/{filename}")
async def delete_photo(
    archive_id: int,
    filename: str,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_DELETE_ALL,
            Permission.ARCHIVES_DELETE_OWN,
        )
    ),
):
    """Delete a photo."""
    user, can_modify_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    if not archive.photos or filename not in archive.photos:
        raise HTTPException(404, "Photo not found")

    from backend.app.services.archive_write_scope import archive_write_scope, load_active_archive_for_write

    identity = archive.recovery_identity
    # The membership check above already limits ``filename`` to a UUID-generated
    # name in ``archive.photos``; safe_join_under is defence-in-depth so a future
    # change that drops the membership gate can't reintroduce a traversal-delete.
    # Found wherever it was written — see get_photo.
    photo_path = find_photo(archive, filename, http=True)

    # The row first, under the archive's write scope, and the file only AFTER the commit
    # (G10 G): it used to be unlinked before, so a commit that failed left a photo the
    # archive still listed and could no longer show.
    await db.commit()
    async with archive_write_scope(db, archive_id):
        current = await load_active_archive_for_write(db, archive_id)
        if current is None or current.recovery_identity != identity or filename not in (current.photos or []):
            raise HTTPException(404, "Photo not found")
        photos = [p for p in current.photos if p != filename]
        current.photos = photos if photos else None
        await db.commit()
        remaining = current.photos
    if photo_path is not None:
        try:
            await asyncio.to_thread(photo_path.unlink, missing_ok=True)
        except OSError as exc:
            # The archive no longer lists it; the prune script removes what is left.
            logger.warning("Photo %s of archive %s could not be removed: %s", filename, archive_id, exc)

    return {"status": "deleted", "photos": remaining}


# ============================================
# QR Code Endpoint
# ============================================


@router.get("/{archive_id}/qrcode")
async def get_qrcode(
    archive_id: int,
    request: Request,
    size: int = 200,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _ARCHIVE_MEDIA_READ,
):
    """Generate a QR code that links to this archive — media token or headers (audit D9 a2)."""
    user, can_read_all = auth_result
    try:
        import qrcode
        from PIL import Image as PILImage
    except ImportError:
        raise HTTPException(500, "QR code generation not available - qrcode package not installed")

    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_read_all)

    # Build URL to archive download
    base_url = str(request.base_url).rstrip("/")
    archive_url = f"{base_url}/api/v1/archives/{archive_id}/download"

    # Generate QR code
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(archive_url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white")

    # Convert to PIL Image for resizing
    pil_img = img.get_image()

    # Resize if needed
    if size != 200:
        pil_img = pil_img.resize((size, size), PILImage.Resampling.LANCZOS)

    # Convert to bytes
    buffer = io.BytesIO()
    pil_img.save(buffer, format="PNG")
    buffer.seek(0)

    qr_filename = f"qr_{archive.print_name or archive_id}.png"
    return Response(
        content=buffer.getvalue(),
        media_type="image/png",
        headers={"Content-Disposition": build_content_disposition(qr_filename, disposition="inline")},
    )


@router.get("/{archive_id}/capabilities")
async def get_archive_capabilities(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Check what viewing capabilities are available for this 3MF file."""
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "File not found")

    source_path: Path | None = None
    if archive.source_3mf_path:
        candidate = settings.base_dir / archive.source_3mf_path
        if candidate.exists():
            source_path = candidate

    try:
        caps = await asyncio.to_thread(extract_3mf_capabilities, primary_path=file_path, source_path=source_path)
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, "Invalid 3MF file") from exc
    # What the slice doors would say of the file they take (``_archive_slice_source``).
    printed_only = await asyncio.to_thread(printed_3mf_without_model, source_path or file_path)

    # 3D-model tab is only meaningful when an unsliced source 3MF is
    # available and contains mesh data. The sliced container's embedded
    # mesh is already rasterised into the G-code preview, so re-rendering
    # it under "3D Model" duplicates information and confuses users —
    # they expect 3D to mean "the original model before slicing".
    has_model = caps.has_mesh_in_source

    return {
        "has_model": has_model,
        "has_gcode": caps.has_gcode,
        "has_source": source_path is not None,
        "sliceable": not printed_only,
        "build_volume": caps.build_volume,
        "filament_colors": caps.filament_colors,
    }


@router.get("/{archive_id}/gcode")
async def get_gcode(
    archive_id: int,
    plate: int | None = None,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Extract and return G-code from the 3MF file.

    Resolution order for which plate's gcode to serve:
    1. ``?plate=N`` query param — explicit caller-supplied plate. Must be
       ≥ 1; resolved by parsing the trailing integer in each
       ``Metadata/plate_<N>.gcode`` filename so zero-padded names
       (``plate_01.gcode``) match the canonical ``plate=1`` request.
    2. ``archive.plate_index`` (set at ``archive_print`` time, m038
       backfill for legacy rows) — what was actually printed.
    3. First ``Metadata/*.gcode`` entry — legacy single-plate fallback.

    A non-matching ``?plate=N`` returns 404 instead of falling through —
    the caller asked for a specific plate; surfacing the mismatch keeps
    the URL ↔ content contract honest. The ``archive.plate_index``
    fallback DOES forgive a missing match (legacy backfill rows had no
    way to know whether the container actually held that plate).
    """
    if plate is not None and plate < 1:
        raise HTTPException(400, "plate must be ≥ 1 (1-indexed)")

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "File not found")

    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            # Bambu 3MF files store G-code in Metadata/plate_X.gcode
            gcode_files = sliced_gcode_members(zf.namelist())
            if not gcode_files:
                # Structured on purpose: the toolpath viewer branches on
                # ``error`` to show its own "not sliced" state, while the
                # generic toast shows ``message`` — which is translated, the
                # code is not (``GcodeToolpathViewer.tsx``).
                raise HTTPException(
                    404,
                    {
                        "error": "not_sliced",
                        "message": (
                            "No G-code found. This file hasn't been sliced yet - "
                            "G-code is only available after slicing in Bambu Studio."
                        ),
                    },
                )

            target_name: str | None = None
            if plate is not None:
                # Parse the trailing integer from each plate_N.gcode name so
                # zero-padded filenames (plate_01.gcode) still match plate=1.
                target_name = next(
                    (n for n in gcode_files if _plate_index_from_gcode_name(n) == plate),
                    None,
                )
                if target_name is None:
                    raise HTTPException(404, f"Plate {plate} not found in this archive")
            elif archive.plate_index is not None:
                expected_suffix = f"plate_{archive.plate_index}.gcode"
                target_name = next(
                    (n for n in gcode_files if n.lower().endswith(expected_suffix)),
                    None,
                )
                # Don't 404 the whole request just because the recorded
                # plate isn't in the container — fall back to the first
                # gcode so the user still sees something. Catches legacy
                # archives whose plate_index was backfilled from the name
                # suffix even though the container only has plate_1.
            if target_name is None:
                target_name = gcode_files[0]

            gcode_content = zf.read(target_name).decode("utf-8")
            return Response(content=gcode_content, media_type="text/plain")
    except zipfile.BadZipFile:
        raise HTTPException(400, "Invalid 3MF file")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Error extracting G-code: {str(e)}")


def _plate_index_from_gcode_name(name: str) -> int | None:
    """Parse the integer plate index out of a ``Metadata/plate_<N>.gcode``
    name. Tolerates zero-padding and any case. Returns None for any name
    that doesn't match the expected shape.
    """
    import re as _re

    m = _re.search(r"plate_(\d+)\.gcode$", name, _re.IGNORECASE)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


@router.get("/{archive_id}/plate-preview")
async def get_plate_preview(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _ARCHIVE_MEDIA_READ,
):
    """Get the plate preview image from the 3MF file.

    Returns the slicer-generated plate thumbnail which shows the model
    with correct colors and positioning. Media token or headers, owner-scoped
    (audit D9 a2).
    """
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "File not found")

    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            names = zf.namelist()

            # Try to find plate preview images in order of preference
            # First look for the specific plate being printed (check slice_info for plate index)
            plate_num = 1
            if "Metadata/slice_info.config" in names:
                try:
                    import defusedxml.ElementTree as ET

                    slice_content = zf.read("Metadata/slice_info.config").decode("utf-8")
                    root = ET.fromstring(slice_content)
                    plate_elem = root.find(".//plate/metadata[@key='index']")
                    if plate_elem is not None:
                        plate_num = int(plate_elem.get("value", "1"))
                except Exception:
                    pass  # Default plate_num=1 if slice_info is missing or malformed

            # Try plate-specific image first, then fall back to plate_1
            preview_paths = [
                f"Metadata/plate_{plate_num}.png",
                "Metadata/plate_1.png",
                "Metadata/thumbnail.png",
            ]

            for preview_path in preview_paths:
                if preview_path in names:
                    image_data = zf.read(preview_path)
                    return Response(content=image_data, media_type="image/png")

            # If no plate image, try any PNG in Metadata
            for name in names:
                if name.startswith("Metadata/plate_") and name.endswith(".png") and "_small" not in name:
                    image_data = zf.read(name)
                    return Response(content=image_data, media_type="image/png")

            raise HTTPException(404, "No plate preview found in 3MF file")

    except zipfile.BadZipFile:
        raise HTTPException(400, "Invalid 3MF file")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Error extracting plate preview: {str(e)}")


#: Save to library refuses an archive whose swap declaration cannot travel with its bytes.
SAVE_SWAP_SOURCE_UNKNOWN = (
    "This archive does not say whether its file carries its own plate-swap sequence, or its file is no longer the "
    "one it describes, so it cannot be saved to the library. The archive itself stays available."
)


@router.post("/{archive_id}/save-to-library")
async def save_archive_to_library(
    archive_id: int,
    request: Request,
    folder_id: int | None = Query(None, description="Target library folder; root when omitted"),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
    _upload: User | None = RequirePermission(Permission.LIBRARY_UPLOAD),
):
    """Copy an archived print's 3MF into the library.

    Reads the bytes off disk and hands them to ``save_3mf_bytes_to_library`` —
    the same helper MakerWorld import and slicer output use — so the metadata
    parse, thumbnail extraction, per-plate cache and content-hash dedupe all
    behave identically to any other way a file arrives.

    ⚠️ **The archive's copy on disk is the UNPATCHED original**, which is
    exactly what belongs in a library: the patched variant is built per dispatch
    and thrown away. See the archive chain-of-custody notes in CLAUDE.md.

    ⚠️ **An archive may legitimately have no file.** When a print starts from the
    printer's own screen and the 3MF cannot be pulled, the row is created with an
    empty ``file_path`` and a retry marker. That is a 409 with an explanation,
    not a 404 — the archive is real, the file is what is missing.

    ⚠️ **A transfer, not a new ingest** (swap-source-lifecycle spec r4 §4). The
    archive's own swap declaration travels, confirmed against the hash of the
    bytes really read — never re-guessed from the file name. An unknown, or a
    record that speaks for other bytes, is a 409 ``swap_source_unknown`` before
    anything is written; the library's row of the same bytes under another
    declaration is the helper's 409 ``swap_source_conflict``.
    """
    from backend.app.api.routes.library import save_3mf_bytes_to_library
    from backend.app.api.routes.library_thumbnail_jobs import request_authority
    from backend.app.models.library import LibraryFolder

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    if not archive.file_path:
        raise HTTPException(
            status_code=409,
            detail="This archive has no 3MF stored – it was printed from the printer's own screen and the file could not be retrieved.",
        )

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "The archive's file is no longer on disk")

    folder = None
    if folder_id is not None:
        # Only into a library folder the caller may add to (N56): the LIBRARY's
        # rule, never the archive's ``read_all`` — 404 unseen, 403 only seen.
        from backend.app.services.library_folder_access import get_writable_folder, request_actor

        await get_writable_folder(db, folder_id, await request_actor(request, db, _upload))
        folder = (await db.execute(select(LibraryFolder).where(LibraryFolder.id == folder_id))).scalar_one_or_none()
        if folder is None:
            raise HTTPException(404, "Folder not found")

    authority = await request_authority(request, user)
    source_identity = archive.recovery_identity
    source_path = archive.file_path
    await db.commit()
    content = await asyncio.to_thread(file_path.read_bytes)
    fact, expected = swap_compatibility.archive_source(archive)
    fact = swap_compatibility.confirm(
        fact, expected, await asyncio.to_thread(lambda: hashlib.sha256(content).hexdigest())
    )
    if fact.value is None:
        raise HTTPException(
            status_code=409,
            detail={"error": swap_compatibility.UNKNOWN_SOURCE_REASON, "message": SAVE_SWAP_SOURCE_UNKNOWN},
        )

    async def check_source(session, principal):
        current = await session.scalar(
            PrintArchive.active().where(PrintArchive.id == archive_id).execution_options(populate_existing=True)
        )
        if current is None or current.recovery_identity != source_identity or current.file_path != source_path:
            raise HTTPException(409, {"code": "source_changed"})
        if principal is not None:
            if principal.api_key is not None:
                from backend.app.core.auth import authorize_api_key

                await authorize_api_key(session, principal.api_key, [Permission.ARCHIVES_READ_ALL])
            elif (
                not principal.user.has_permission(Permission.ARCHIVES_READ_ALL.value)
                and current.created_by_id != principal.user.id
            ):
                raise HTTPException(404, "Archive not found")

    result = await save_3mf_bytes_to_library(
        db,
        content=content,
        filename=archive.filename,
        folder=folder,
        created_by_id=user.id if user else None,
        # A new provenance value. Nothing branches on it beyond the readiness
        # tag, which treats it as sliced — a file that came out of a print
        # necessarily is.
        source_type="archive",
        declared_swap=fact.value,
        authority=authority,
        publication_check=check_source,
    )
    # ⚠️ ``result.file`` may be a row this call did not create — the bytes were
    # already in the library, so that row is what the response points at.
    library_file = result.file
    already_there = result.outcome != "created"

    return {
        "success": True,
        "file_id": library_file.id,
        "filename": library_file.filename,
        "folder_id": folder.id if folder else None,
        # The helper dedupes on content hash, so re-saving the same print
        # returns the row that is already there instead of a second copy.
        "already_in_library": already_there,
    }


@router.get("/{archive_id}/plates")
async def get_archive_plates(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Get available plates from a multi-plate 3MF archive.

    Returns a list of plates with their index, name, thumbnail availability,
    and filament requirements. For single-plate exports, returns a single plate.
    """

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

    # Printer / process preset names the 3MF was prepared with — used by the
    # SliceModal to default its dropdowns (#1325). A single cheap read of
    # Metadata/project_settings.config; failures yield None so the modal falls
    # back to its own defaults. Done outside the fast/slow plate split so both
    # return paths carry it.
    embedded_presets: dict[str, str | None] = {"printer": None, "process": None}
    # Process settings the designer changed away from the stock preset (#2622).
    # ⚡ Upstream added this to the library endpoint only, but the SliceModal
    # re-slices archives through this one as well — leaving it out would make
    # the offer appear and disappear depending on which door the same 3MF was
    # opened from. One ZIP open, two answers.
    design_overrides: list[dict] = []
    design_filament_overrides: dict[str, list[dict]] = {}
    # Which slicer wrote those settings: a value the two read differently is sent only to that one.
    design_slicer: str | None = None
    # The slicers that leave the objects where the file puts them; another one places them itself (#3971).
    places_kept_by: list[str] | None = None
    # The bed the file was prepared for, for the preview grid (upstream #3813).
    build_volume: dict[str, float] | None = None
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            build_volume = extract_build_volume_from_3mf(zf)
            embedded_presets = extract_embedded_presets_from_3mf(zf)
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

    # Fast path: read pre-computed plates from the archive's JSON metadata
    # (populated at archive_print() / attach_3mf_to_archive() + by m023
    # backfill). No ZIP open.
    cached_plates = (archive.extra_data or {}).get("plates") if isinstance(archive.extra_data, dict) else None
    if isinstance(cached_plates, list) and cached_plates:
        plates = [
            {
                **p,
                "thumbnail_url": (
                    f"/api/v1/archives/{archive_id}/plate-thumbnail/{p.get('index')}"
                    if p.get("has_thumbnail")
                    else None
                ),
                "manual_filament_map": p.get("index") in manual_maps,
            }
            for p in cached_plates
        ]
        plates = await asyncio.to_thread(with_plate_mixes, plates, file_path)
        # has_gcode tracks whether the on-disk container actually carries
        # sliced gcode (not just plate PNG/JSON metadata). Source-only 3MFs
        # — pure project files exported from Bambu Studio without a slice —
        # have plates with thumbnails + filament info but no gcode payload,
        # so a viewer can't render anything for them. Frontend keys on this
        # flag to suppress the gcode tab / show a "no gcode" state instead.
        has_gcode = _archive_has_gcode(file_path)
        return {
            "archive_id": archive_id,
            "filename": archive.filename,
            "plates": plates,
            "is_multi_plate": len(plates) > 1,
            "has_gcode": has_gcode,
            "build_volume": build_volume,
            "embedded_printer": embedded_presets["printer"],
            "embedded_process": embedded_presets["process"],
            "design_overrides": design_overrides,
            "design_filament_overrides": design_filament_overrides,
            "design_slicer": design_slicer,
            "places_kept_by": places_kept_by,
        }

    # Slow path: open ZIP + parse. Used for archives created before m023 ran.
    plates: list[dict] = []
    has_gcode = False
    try:
        from backend.app.services.archive import parse_plates_from_3mf

        with zipfile.ZipFile(file_path, "r") as zf:
            raw_plates = parse_plates_from_3mf(zf)
            # Same semantic as the fast path — surface whether sliced gcode
            # is actually inside the container so the frontend can skip the
            # picker for source-only archives. The library's rule, so the two
            # cannot disagree about one file (upstream #2993).
            has_gcode = names_carry_sliced_gcode(zf.namelist())
        for p in raw_plates:
            plates.append(
                {
                    **p,
                    "thumbnail_url": (
                        f"/api/v1/archives/{archive_id}/plate-thumbnail/{p['index']}" if p["has_thumbnail"] else None
                    ),
                    "manual_filament_map": p.get("index") in manual_maps,
                }
            )
    except Exception as e:
        logger.warning("Failed to parse plates from archive %s: %s", archive_id, e)
    plates = await asyncio.to_thread(with_plate_mixes, plates, file_path)

    return {
        "archive_id": archive_id,
        "filename": archive.filename,
        "plates": plates,
        "is_multi_plate": len(plates) > 1,
        "has_gcode": has_gcode,
        "build_volume": build_volume,
        "embedded_printer": embedded_presets["printer"],
        "embedded_process": embedded_presets["process"],
        "design_overrides": design_overrides,
        "design_filament_overrides": design_filament_overrides,
        "design_slicer": design_slicer,
        "places_kept_by": places_kept_by,
    }


def _file_has_plate_gcode(file_path: Path, plate_index: int) -> bool:
    """Whether the 3MF holds sliced G-code for that plate — a reprint defaults to the
    archive's own plate only when its file can print it. Anything unreadable is "no"."""
    try:
        with zipfile.ZipFile(file_path) as zf:
            return any(_plate_index_from_gcode_name(name) == plate_index for name in zf.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def _archive_has_gcode(file_path: Path) -> bool:
    """Quick boolean check — does the 3MF actually contain sliced gcode?

    The /plates fast path reads pre-computed plate JSON from extra_data
    without opening the ZIP, so we need a separate cheap probe to expose
    has_gcode without forcing the slow path to open the file twice.
    """
    return sliced_gcode_in_3mf(file_path) is True


@router.get("/{archive_id}/plate-objects", response_model=PlateObjectsResponse)
async def get_archive_plate_objects(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Objects on the archived print's plate, read-only.

    No ``plate`` parameter, deliberately: an archive is the record of one
    executed print, so its plate is ``archive.plate_index``. Letting the caller
    pick another plate here would put the wrong object ids in front of someone
    about to reprint — the ids are per-plate, so a skip aimed with plate 1's
    numbers cancels a different part on plate 3.
    """
    from backend.app.services.archive import build_plate_objects_payload

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

    return build_plate_objects_payload(file_path.read_bytes(), archive.plate_index or 1)


@router.get("/{archive_id}/plate-thumbnail/{plate_index}")
async def get_plate_thumbnail(
    archive_id: int,
    plate_index: int,
    view: str = "plate",
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _ARCHIVE_MEDIA_READ,
):
    """Get the thumbnail image for a specific plate.

    ``view=top`` serves the top-down render the object-preview markers are
    positioned against. Media token or headers, owner-scoped (audit D9 a2) —
    the printer's file manager renders these too, for a file on the card that
    an archive answers for.
    """
    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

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
        pass  # Fall through to 404 if archive is unreadable or thumbnail missing

    raise HTTPException(404, f"Thumbnail for plate {plate_index} not found")


async def _try_preview_slice_filaments(
    db: AsyncSession,
    *,
    kind: str,
    source_id: int,
    plate_id: int,
    file_path: Path,
    request_id: str | None = None,
) -> list[dict] | None:
    """Run a preview slice via the user's configured sidecar so the filament
    list endpoint can return real per-plate filaments for unsliced project
    files. Returns ``None`` on any failure — the caller falls back to the
    project-config heuristic. ``request_id`` flows through to the sidecar
    for live progress on the SliceModal's inline spinner + toast.

    Always uses the global ``preferred_slicer`` setting -- the per-job
    slicer override on ``SliceRequest.slicer`` is consulted only by the
    real slice routes, not by the modal's filament-discovery preview.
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


@router.get("/{archive_id}/filament-requirements")
async def get_filament_requirements(
    archive_id: int,
    plate_id: int | None = None,
    request_id: str | None = None,
    full_slots: bool = False,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Get filament requirements from the archived 3MF file.

    Returns the filaments used in this print with their slot IDs, types, colors,
    and usage amounts. This can be compared with current AMS state before reprinting.

    Args:
        archive_id: The archive ID
        plate_id: Optional plate index to filter filaments for (for multi-plate files)
        full_slots: Return one entry per *project* slot rather than only the
            slots the plate consumes — the slice modal's positional list needs
            it, print-time AMS matching must not set it (#2712).
        request_id: forwarded to the sidecar's preview-slice fallback for
            unsliced project files; lets the SliceModal poll matching live
            progress.
    """
    from backend.app.services.dialog_filaments import finish_plate_filaments, mark_used, read_plate_filaments

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

    filaments: list[dict] = []
    plate = None
    track_switch_plan = None
    object_slot_settings: list[dict[str, object]] = []
    project_slot_settings: dict[str, object] = {}

    # Read in worker threads, as the library's answer is (``services/dialog_filaments``).
    try:
        plate = await asyncio.to_thread(read_plate_filaments, file_path, plate_id, full_slots)
        filaments = plate.filaments
        object_slot_settings = plate.object_slot_settings
        project_slot_settings = plate.project_slot_settings
        if plate.needs_preview:
            preview = await _try_preview_slice_filaments(
                db,
                kind="archive",
                source_id=archive_id,
                plate_id=plate_id,
                file_path=file_path,
                request_id=request_id,
            )
            if preview is not None:
                mark_used(filaments, {f["slot_id"] for f in preview})
        # The nozzles of the plate asked, else of the plate this archive printed.
        nozzle_plate = plate_id if plate_id is not None else archive.plate_index
        track_switch_plan = await asyncio.to_thread(
            finish_plate_filaments, file_path, filaments, plate_id, nozzle_plate
        )
    except Exception as e:
        logger.warning("Failed to parse filament requirements from archive %s: %s", archive_id, e)

    from backend.app.services.filament_intake import enrich_family_filament_rows

    filaments = await enrich_family_filament_rows(db, filaments)
    return {
        "archive_id": archive_id,
        "filename": archive.filename,
        "plate_id": plate_id,
        "filaments": filaments,
        **mix_fields(plate, full_slots),
        "track_switch_plan": track_switch_plan,
        "object_slot_settings": object_slot_settings,
        "project_slot_settings": project_slot_settings,
    }


@router.post("/{archive_id}/reprint")
async def reprint_archive(
    archive_id: int,
    printer_id: int,
    body: ReprintRequest | None = None,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_REPRINT_ALL,
            Permission.ARCHIVES_REPRINT_OWN,
        )
    ),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Dispatch an archived 3MF file for send/start on a printer."""
    from backend.app.models.printer import Printer
    from backend.app.services.background_dispatch import DispatchEnqueueRejected, background_dispatch
    from backend.app.services.printer_manager import printer_manager

    user, can_modify_all = auth_result

    # Use defaults if no body provided
    if body is None:
        body = ReprintRequest()

    # Get archive
    service = ArchiveService(db)
    archive = await service.get_archive(archive_id)
    if not archive_listing.is_listed(archive):
        raise HTTPException(404, "Archive not found")

    # Ownership check
    if not can_modify_all:
        if archive.created_by_id != user.id:
            raise HTTPException(403, "You can only reprint your own archives")

    # The new print is filed under the source's order and line unless the caller chose
    # otherwise before sending (WS-13 E13 ARC-08): inherited, it is new work under the
    # order — the Workshop's filing right and an open order, both copies and a direct
    # print alike. The dispatcher files the new archive by this link, not the source's.
    project_id: int | None = None
    project_line_id: int | None = None
    if body.keep_order and (archive.project_id is not None or archive.project_line_id is not None):
        from backend.app.services import order_filing

        await ensure_may_file_future(creds)
        project_id, project_line_id = await order_filing.resolve_link(db, archive.project_id, archive.project_line_id)

    # Get printer
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # Check printer is connected
    if not printer_manager.is_connected(printer_id):
        raise HTTPException(400, "Printer is not connected")

    if not archive.file_path:
        raise HTTPException(
            404,
            "No 3MF file available for this archive. "
            "The file could not be downloaded from the printer when the print was recorded.",
        )

    # Validate archive file exists
    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

    # A run from before the content gate may have archived a project under a
    # sliced name: say so here rather than as a failed dispatch a moment later.
    from backend.app.services.library_helpers import archive_source_refusal

    refusal = await archive_source_refusal(archive.filename, file_path)
    if refusal is not None:
        raise HTTPException(400, refusal)

    # No plate named: the plate this archive PRINTED, not the first one of its file. An
    # archive is one print of one plate, and a library "all plates" file holds several.
    if body.plate_id is None and archive.plate_index is not None:
        if await asyncio.to_thread(_file_has_plate_gcode, file_path, archive.plate_index):
            body = body.model_copy(update={"plate_id": archive.plate_index})

    plate_name = body.plate_name
    if not plate_name and body.plate_id is not None:
        plate_name = f"Plate {body.plate_id}"

    dispatch_source_name = archive.filename
    if plate_name:
        dispatch_source_name = f"{archive.filename} • {plate_name}"

    # Swap macros are decided after the copy, from the declaration the captured
    # bytes confirm, by the dispatcher and the queue writer (swap-source-lifecycle
    # spec r4 §8) -- not from this row before the copy, which is only a preview.

    # Reprint quantity handling mirrors library print_library_file:
    # quantity == 1 → direct dispatch; quantity > 1 → all copies in queue.
    qty = max(1, body.quantity or 1)

    if qty > 1:
        from backend.app.services.queue_batch import enqueue_batch_copies

        await creds.check(_queue_create)
        items, batch_id = await enqueue_batch_copies(
            db,
            authority=await creds.capture(),
            printer_id=printer_id,
            count=qty,
            archive_id=archive_id,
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
            created_by_id=user.id if user else None,
            project_id=project_id,
            project_line_id=project_line_id,
        )
        if not items:
            # The printer has no queue row at all — a broken install. "Queued, 0 copies" was a
            # success for nothing (G03 D7.7); the plan's enqueue says the same.
            raise HTTPException(409, "That printer has no queue")
        logger.info(
            "Queued %s reprint copies for archive %s on printer %s (batch %s)",
            len(items),
            archive_id,
            printer_id,
            batch_id,
        )
        return {
            "status": "queued",
            "printer_id": printer_id,
            "archive_id": archive_id,
            "filename": archive.filename,
            "dispatch_job_id": None,
            "dispatch_position": None,
            "batch_id": batch_id,
            "queued_copies": len(items),
        }

    try:
        dispatch_result = await background_dispatch.dispatch_reprint_archive(
            authority=await creds.capture(),
            archive_id=archive_id,
            archive_name=dispatch_source_name,
            printer_id=printer_id,
            printer_name=printer.name,
            options=body.model_dump(exclude_none=True, exclude={"keep_order"}),
            requested_by_user_id=user.id if user else None,
            requested_by_username=user.username if user else None,
            project_id=project_id,
            project_line_id=project_line_id,
        )
    except DispatchEnqueueRejected as e:
        raise HTTPException(status_code=409, detail=e.detail()) from e

    logger.info(
        "Dispatched reprint archive %s for printer %s (dispatch_job_id=%s, dispatch_position=%s)",
        archive_id,
        printer_id,
        dispatch_result["dispatch_job_id"],
        dispatch_result["dispatch_position"],
    )

    batch_id: str | None = None
    extra = 0

    return {
        "status": "dispatched",
        "printer_id": printer_id,
        "archive_id": archive_id,
        "filename": archive.filename,
        "dispatch_job_id": dispatch_result["dispatch_job_id"],
        "dispatch_position": dispatch_result["dispatch_position"],
        "batch_id": batch_id,
        "queued_copies": extra,
    }


# =============================================================================
# Project Page API
# =============================================================================


@router.get("/{archive_id}/project-page")
async def get_project_page(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Get the project page data from the 3MF file."""
    from backend.app.schemas.archive import ProjectPageResponse
    from backend.app.services.threemf_card import ThreeMFCardParser, to_project_page_dict

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

    # Off the event loop: ``parse`` inflates ``3D/3dmodel.model`` and regex-scans
    # it, which for a real model is megabytes of CPU. Same reason the library
    # card routes thread theirs — a long walk holds neither the transaction nor
    # the loop.
    parser = ThreeMFCardParser(file_path)
    data = to_project_page_dict(await asyncio.to_thread(parser.parse), archive_id)

    return ProjectPageResponse(**data)


@router.patch("/{archive_id}/project-page")
async def update_project_page(
    archive_id: int,
    update_data: dict,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
):
    """Update project page metadata in the 3MF file."""
    from backend.app.services.threemf_card import ThreeMFCardParser, to_project_page_dict

    user, can_modify_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_modify_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

    # ``update_metadata`` REWRITES the whole 3MF — every member copied through a
    # temp file and moved back over the original. That is the heaviest thing any
    # of these three handlers does, and it must not run on the loop.
    parser = ThreeMFCardParser(file_path)
    success = await asyncio.to_thread(parser.update_metadata, update_data)

    if not success:
        raise HTTPException(500, "Failed to update project page")

    # Return updated data
    return to_project_page_dict(await asyncio.to_thread(parser.parse), archive_id)


@router.get("/{archive_id}/project-image/{image_path:path}")
async def get_project_image(
    archive_id: int,
    image_path: str,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _ARCHIVE_MEDIA_READ,
):
    """Get an image from the 3MF project page — media token or headers, owner-scoped (audit D9 a2)."""
    from backend.app.services.threemf_card import ThreeMFCardParser

    user, can_read_all = auth_result
    service = ArchiveService(db)
    archive = _ensure_archive_visible(await service.get_archive(archive_id), user, can_read_all)

    file_path = settings.base_dir / archive.file_path
    if not file_path.is_file():
        raise HTTPException(404, "Archive file not found")

    parser = ThreeMFCardParser(file_path)
    result = await asyncio.to_thread(parser.read, image_path)

    if not result:
        raise HTTPException(404, "Image not found in 3MF file")

    image_data, content_type = result
    return Response(
        content=image_data,
        media_type=content_type,
        headers={"Cache-Control": "max-age=3600"},
    )


# =============================================================================
# Source 3MF API (Original Project Files)
# =============================================================================


def _resolve_source_3mf_path(archive: PrintArchive, source_filename: str) -> Path:
    """Resolve where to write a source 3MF for ``archive``.

    Normal archives nest the source under ``<archive_file_dir>/source/``.
    "Fallback" archives (created in main.py when MQTT reports a print start
    but BamDude never saw the source 3MF — cloud / Handy / pre-existing
    SD-card prints) carry ``file_path=""``. Joining that with ``base_dir``
    via the ``/`` operator silently yields ``base_dir`` itself, whose parent
    is ``base_dir.parent`` — which sent the upload to ``/app/source/`` and
    raised a 500 on the final ``relative_to`` (#1531). Fallback archives now
    land under ``<base_dir>/archive/no_source/<archive_id>/`` instead, which
    stays inside the data volume and remains addressable by every read site
    that does ``base_dir / archive.source_3mf_path``.

    The resolved directory is asserted to be inside ``base_dir`` even when
    ``archive.file_path`` is populated, so a row corrupted by an old import
    or manual SQL edit fails with a clear 500 instead of writing outside the
    data volume.
    """
    if archive.file_path:
        archive_file = settings.base_dir / archive.file_path
        source_dir = archive_file.parent / "source"
    else:
        # The same folder every other file of such an archive goes to.
        from backend.app.utils.archive_paths import fallback_dir_for

        source_dir = fallback_dir_for(archive.id)

    # Containment check via resolve() — catches absolute file_path, `..`
    # traversal, and any other shape that escapes the data volume — but we
    # return the *literal* source_dir below. Resolving the returned path would
    # canonicalise away a symlinked DATA_DIR (legitimate on TrueNAS / QNAP /
    # Synology storage pools, and any ``-v /symlink:/app/data`` mount), which
    # would then make the caller's ``source_path.relative_to(settings.base_dir)``
    # raise because the left side is canonical and the right is the symlink path.
    try:
        source_dir.resolve().relative_to(settings.base_dir.resolve())
    except ValueError as exc:
        raise HTTPException(
            500,
            f"Archive {archive.id} resolves to a path outside the data directory; cannot attach source.",
        ) from exc

    source_dir.mkdir(parents=True, exist_ok=True)
    return (
        source_dir / source_filename
    )  # SEC-PATH-OK: source_filename is _safe_filename()'d (basename only) at both call sites; source_dir is containment-checked in this helper


@router.post("/{archive_id}/source")
async def upload_source_3mf(
    archive_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
):
    """Upload the original source 3MF project file for an archive."""
    user, can_modify_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    if not file.filename or not file.filename.endswith(".3mf"):
        raise HTTPException(400, "File must be a .3mf file")

    # Save the source 3MF file - preserve original filename (sanitized).
    # #1531: route through the helper so fallback archives (file_path="")
    # don't 500 by resolving to a path outside the data volume.
    source_filename = _safe_filename(file.filename)
    source_path = _resolve_source_3mf_path(archive, source_filename)

    # Delete old source file if exists
    if archive.source_3mf_path:
        old_source_path = settings.base_dir / archive.source_3mf_path
        if old_source_path.exists():
            old_source_path.unlink()

    content = await file.read()
    # #1401: validate zip header on source 3MF uploads — source files
    # are uploaded for reprint and slicing, so an invalid one breaks
    # the same downstream paths as a bad sliced file.
    from backend.app.api.routes.library import validate_print_file_upload

    validate_print_file_upload(file.filename, content)
    source_path.write_bytes(content)

    # Update archive with source path (relative to base_dir)
    archive.source_3mf_path = str(source_path.relative_to(settings.base_dir))

    await db.commit()
    await db.refresh(archive)

    return {
        "status": "uploaded",
        "source_3mf_path": archive.source_3mf_path,
        "filename": source_filename,
    }


@router.post("/{archive_id}/print-file")
async def attach_print_file(
    archive_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
):
    """Complete an archive that has no print file with the sliced 3MF it printed (upstream #4024).

    For a print whose file was not found on the printer, such as one saved there under another name. The
    archive is filled in as if the file had been found, from the plate the print ran.
    """
    from backend.app.api.routes.library import spool_upload
    from backend.app.services.archive_download_retry import archive_download_retry
    from backend.app.services.model_import import new_staging_file, staging, storage_full

    user, can_modify_all = auth_result
    archive = _ensure_archive_visible(await db.get(PrintArchive, archive_id), user, can_modify_all)
    if archive.file_path:
        raise HTTPException(409, "This archive already has its print file")
    plate = archive.plate_index
    known_hash = archive.source_content_hash or archive.content_hash
    # The upload may be large and the attach works in sessions of its own.
    await db.commit()

    filename = _safe_filename(file.filename or "")
    if not filename.lower().endswith(".3mf"):
        raise HTTPException(400, "File must be a sliced .3mf file")
    try:
        validate_print_filename(filename)
    except InvalidFilenameError as exc:
        raise HTTPException(400, str(exc)) from exc

    async with staging(await asyncio.to_thread(new_staging_file)) as staged:
        try:
            await asyncio.to_thread(spool_upload, file.file, staged)
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise storage_full() from exc
            raise
        plates = await asyncio.to_thread(sliced_plates_in_3mf, staged)
        if plates is None:
            raise HTTPException(400, "File is not a readable 3MF")
        if not plates:
            raise HTTPException(400, "File is not sliced: it has no G-code")
        if known_hash and await asyncio.to_thread(ArchiveService.compute_file_hash, staged) != known_hash:
            raise HTTPException(
                400, "This archive had its print file before, and this is another one. Give the same file"
            )
        if plate is not None and plate not in plates:
            raise HTTPException(400, f"File has no sliced plate {plate}, the plate this print used")
        # The very file of the print is taken even so: its bytes are the proof, and the plate stays unknown.
        if plate is None and len(plates) > 1 and not known_hash:
            raise HTTPException(
                400,
                "File has several sliced plates, and which one this print used is not known. "
                "Give a file with that plate alone",
            )
        status = await archive_download_retry.attach_given_file(archive_id, staged, filename)
    if status == "already_has_file":
        raise HTTPException(409, "This archive already has its print file")
    if status == "in_progress":
        raise HTTPException(409, "This archive's print file is being fetched from the printer right now")
    if status == "error":
        raise HTTPException(404, "Archive not found")
    if status != "recovered":
        raise HTTPException(500, "The print file could not be attached")
    return {"status": "attached", "filename": filename}


@router.get("/{archive_id}/source")
async def download_source_3mf(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Download the source 3MF project file."""
    user, can_read_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_read_all)

    if not archive.source_3mf_path:
        raise HTTPException(404, "No source 3MF attached to this archive")

    source_path = settings.base_dir / archive.source_3mf_path
    if not source_path.exists():
        raise HTTPException(404, "Source 3MF file not found on disk")

    # Use the actual filename from the path
    filename = source_path.name

    return FileResponse(
        path=source_path,
        filename=filename,
        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
    )


@router.get("/{archive_id}/source/{filename}")
async def download_source_3mf_for_slicer(
    archive_id: int,
    filename: str,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Download source 3MF with filename in URL."""
    user, can_read_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_read_all)

    if not archive.source_3mf_path:
        raise HTTPException(404, "No source 3MF attached to this archive")

    source_path = settings.base_dir / archive.source_3mf_path
    if not source_path.exists():
        raise HTTPException(404, "Source 3MF file not found on disk")

    return FileResponse(
        path=source_path,
        filename=filename if filename.endswith(".3mf") else f"{filename}.3mf",
        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
    )


@router.post("/{archive_id}/source-slicer-token")
async def create_source_slicer_token(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Create a short-lived download token for opening source 3MF in slicer."""
    from backend.app.core.auth import create_slicer_download_token

    user, can_read_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_read_all)
    if not archive.source_3mf_path:
        raise HTTPException(404, "No source 3MF attached to this archive")

    token = await create_slicer_download_token("source", archive_id, authority=await creds.capture())
    return {"token": token}


@router.get("/{archive_id}/source-dl/{token}/{filename}")
async def download_source_3mf_for_slicer_with_token(
    archive_id: int,
    token: str,
    filename: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Download source 3MF using a slicer download token.

    Token-authenticated (no auth headers needed). The token is short-lived and
    archive-bound, created by POST /{archive_id}/source-slicer-token, and
    redeemable for the rest of its TTL (upstream #3029). Reachable without a
    session only through its own ``/source-dl/`` pattern in
    ``main.PUBLIC_API_PATTERNS``.
    """
    from backend.app.core.auth import authorize_api_key
    from backend.app.services.domain_authority import slicer_principal

    principal = await slicer_principal(token, "source", archive_id, request=request)
    if principal.api_key is not None:
        await authorize_api_key(db, principal.api_key, [Permission.ARCHIVES_READ_ALL])
        can_read_all = True
    else:
        can_read_all = principal.user.has_permission(Permission.ARCHIVES_READ_ALL.value)
        if not can_read_all and not principal.user.has_permission(Permission.ARCHIVES_READ_OWN.value):
            raise HTTPException(403, "Archive read permission is required")
    archive = _ensure_archive_visible(
        await db.scalar(PrintArchive.active().where(PrintArchive.id == archive_id)), principal.user, can_read_all
    )

    if not archive.source_3mf_path:
        raise HTTPException(404, "No source 3MF attached to this archive")

    source_path = settings.base_dir / archive.source_3mf_path
    if not source_path.exists():
        raise HTTPException(404, "Source 3MF file not found on disk")

    return FileResponse(
        path=source_path,
        filename=filename if filename.endswith(".3mf") else f"{filename}.3mf",
        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
    )


@router.delete("/{archive_id}/source")
async def delete_source_3mf(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_DELETE_ALL,
            Permission.ARCHIVES_DELETE_OWN,
        )
    ),
):
    """Delete the source 3MF project file from an archive."""
    user, can_modify_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    if not archive.source_3mf_path:
        raise HTTPException(404, "No source 3MF attached to this archive")

    # Delete the file
    source_path = settings.base_dir / archive.source_3mf_path
    if source_path.exists():
        source_path.unlink()

    # Clear the path in database
    archive.source_3mf_path = None
    await db.commit()

    return {"status": "deleted"}


# =============================================================================
# F3D API (Fusion 360 Design Files)
# =============================================================================


@router.post("/{archive_id}/f3d")
async def upload_f3d(
    archive_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_UPDATE_ALL,
            Permission.ARCHIVES_UPDATE_OWN,
        )
    ),
):
    """Upload a Fusion 360 design file for an archive."""
    user, can_modify_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    if not file.filename or not file.filename.endswith(".f3d"):
        raise HTTPException(400, "File must be a .f3d file")

    # The archive's folder from the shared helper, never from ``file_path`` by
    # hand: a print with no 3MF has ``file_path == ""``, and ``(base_dir /
    # "").parent`` is outside the data directory (upstream #2843). Such an
    # archive may have no folder yet, hence ``parents``.
    from backend.app.utils.archive_paths import archive_dir_for

    f3d_dir = archive_dir_for(archive) / "f3d"
    f3d_dir.mkdir(parents=True, exist_ok=True)

    # Delete old F3D file if exists
    if archive.f3d_path:
        old_f3d_path = settings.base_dir / archive.f3d_path
        if old_f3d_path.exists():
            old_f3d_path.unlink()

    # Save the F3D file - preserve original filename (sanitized)
    f3d_filename = _safe_filename(file.filename)
    f3d_path = (
        f3d_dir / f3d_filename
    )  # SEC-PATH-OK: f3d_filename = _safe_filename(file.filename) just above (basename only)

    content = await file.read()
    f3d_path.write_bytes(content)

    # Update archive with F3D path (relative to base_dir)
    archive.f3d_path = str(f3d_path.relative_to(settings.base_dir))

    await db.commit()
    await db.refresh(archive)

    return {
        "status": "uploaded",
        "f3d_path": archive.f3d_path,
        "filename": f3d_filename,
    }


@router.get("/{archive_id}/f3d")
async def download_f3d(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_READ_ALL,
            Permission.ARCHIVES_READ_OWN,
        )
    ),
):
    """Download the Fusion 360 design file."""
    user, can_read_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_read_all)

    if not archive.f3d_path:
        raise HTTPException(404, "No F3D file attached to this archive")

    f3d_path = settings.base_dir / archive.f3d_path
    if not f3d_path.exists():
        raise HTTPException(404, "F3D file not found on disk")

    # Use the actual filename from the path
    filename = f3d_path.name

    return FileResponse(
        path=f3d_path,
        filename=filename,
        media_type="application/octet-stream",
    )


@router.delete("/{archive_id}/f3d")
async def delete_f3d(
    archive_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = Depends(
        require_ownership_permission(
            Permission.ARCHIVES_DELETE_ALL,
            Permission.ARCHIVES_DELETE_OWN,
        )
    ),
):
    """Delete the Fusion 360 design file from an archive."""
    user, can_modify_all = auth_result
    result = await db.execute(select(PrintArchive).where(PrintArchive.id == archive_id))
    archive = _ensure_archive_visible(result.scalar_one_or_none(), user, can_modify_all)

    if not archive.f3d_path:
        raise HTTPException(404, "No F3D file attached to this archive")

    # Delete the file
    f3d_path = settings.base_dir / archive.f3d_path
    if f3d_path.exists():
        f3d_path.unlink()

    # Clear the path in database
    archive.f3d_path = None
    await db.commit()

    return {"status": "deleted"}


# =====================================================================
# Server-side slicing — re-slice an archive's source (B.4 / Phase 1.D)
# =====================================================================


@dataclass(frozen=True)
class _ArchiveSliceSource:
    request: Any
    archive: Any
    ingest_authority: Any
    model_bytes: bytes
    model_filename: str
    user_id: int | None


async def _archive_slice_source(
    archive_id: int, request_body: dict, db: AsyncSession, creds: RequestCredentials, current_user: User | None
) -> _ArchiveSliceSource:
    """The archive slice door's checks and its source, for the slice and for its plan's
    preview alike: the body, an archive the caller may reprint, its source file and bytes."""
    from backend.app.api.routes.library import refuse_unsliceable_request
    from backend.app.schemas.slicer import SliceRequest

    try:
        request = SliceRequest.model_validate(request_body)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await refuse_unsliceable_request(db, request)

    ingest_authority = await creds.capture()
    archive = await db.get(PrintArchive, archive_id)
    # Per-row gate (IDOR fix): LIBRARY_UPLOAD alone let a READ_OWN caller slice
    # another user's archive by raw id even though GET on that id returned 404 —
    # the sliced output was then attributed to and printable by the requester.
    # So the caller must see the archive AND hold the reprint right for it, both
    # asked of the request's own credentials: an API key answers for its scope
    # and its owner, never for more.
    archive = await ensure_may_print_from_archive(creds, archive, current_user)

    src_relative = archive.source_3mf_path or archive.file_path
    if not src_relative:
        raise HTTPException(status_code=400, detail="Archive has no source file to slice")

    src_path = (
        Path(settings.base_dir) / src_relative
    )  # SEC-PATH-OK: src_relative is archive.source_3mf_path/file_path — a server-written relative_to(base_dir) value, not request input
    if not src_path.exists():
        raise HTTPException(status_code=404, detail="Archive source file missing on disk")

    raw_filename = archive.filename or src_path.name
    src_lower = raw_filename.lower()
    if not (
        src_lower.endswith(".stl")
        or src_lower.endswith(".3mf")
        or src_lower.endswith(".step")
        or src_lower.endswith(".stp")
    ):
        raise HTTPException(
            status_code=400,
            detail="Archive's source file must be STL, 3MF, or STEP to slice",
        )

    # Match the library route: derive the sliced output's filename from
    # ``print_name`` when set, so the new archive row's display name lines
    # up with the source's display.
    src_ext = Path(raw_filename).suffix.lower() or ".3mf"
    src_filename = (
        f"{archive.print_name.strip()}{src_ext}" if archive.print_name and archive.print_name.strip() else raw_filename
    )

    model_bytes = await asyncio.to_thread(src_path.read_bytes)
    # Without a source project the printed file is all there is, and a print file from
    # Studio or the printer has no model to slice (upstream #4065).
    if await asyncio.to_thread(printed_3mf_without_model, model_bytes):
        raise HTTPException(status_code=400, detail=PRINTED_ARCHIVE_WITHOUT_MODEL_DETAIL)
    user_id = current_user.id if current_user else None
    return _ArchiveSliceSource(request, archive, ingest_authority, model_bytes, src_filename, user_id)


@router.post("/{archive_id}/slice", status_code=202)
async def slice_archive(
    archive_id: int,
    request_body: dict,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    current_user: User | None = RequirePermission(Permission.LIBRARY_UPLOAD),
):
    """Enqueue a slice job for an archive's source. Returns 202 + job_id;
    the slice runs in the background, the caller polls
    ``GET /slice-jobs/{id}``.

    Source preference: ``source_3mf_path`` (the un-sliced project file the
    user originally sent to slice) → ``file_path`` (the sliced 3MF/gcode
    that actually printed).
    """
    from backend.app.api.routes.library import refuse_mix_problems, slice_and_persist_as_archive
    from backend.app.core.database import async_session
    from backend.app.services.slice_dispatch import (
        http_exception_to_job_error,
        slice_dispatch,
    )
    from backend.app.services.slice_per_plate import slice_each_plate

    source = await _archive_slice_source(archive_id, request_body, db, creds, current_user)
    request, archive, ingest_authority = source.request, source.archive, source.ingest_authority
    model_bytes, src_filename, user_id = source.model_bytes, source.model_filename, source.user_id
    await refuse_mix_problems(
        db,
        model_bytes=model_bytes,
        model_filename=src_filename,
        request=request,
        current_user_id=user_id,
        ingest_authority=ingest_authority,
    )
    archive_id_local = archive.id
    source_proof = (archive.id, archive.recovery_identity, archive.file_path, archive.source_3mf_path)

    async def _run(job_id: int):
        async with async_session() as task_db:
            # Re-fetch the source archive on the background-task session.
            src_archive = await task_db.get(PrintArchive, archive_id_local)
            if src_archive is None:
                raise http_exception_to_job_error(
                    HTTPException(status_code=404, detail="Archive disappeared during slice")
                )
            try:
                responses = await slice_each_plate(
                    lambda part: slice_and_persist_as_archive(
                        task_db,
                        model_bytes=model_bytes,
                        model_filename=part.name,
                        request=part.request,
                        source_archive=src_archive,
                        current_user_id=user_id,
                        ingest_authority=ingest_authority,
                        source_proof=source_proof,
                        job_id=job_id,
                        plate_of=part.plate_of,
                        target=part.target,
                    ),
                    model_bytes,
                    src_filename,
                    request,
                    task_db,
                )
            except HTTPException as exc:
                raise http_exception_to_job_error(exc) from exc
        response = responses[0]
        if len(responses) > 1:
            response = response.model_copy(
                update={
                    "archive_ids": [r.archive_id for r in responses],
                    "used_embedded_settings": any(r.used_embedded_settings for r in responses),
                }
            )
        return response.model_dump()

    await db.commit()
    job = await slice_dispatch.enqueue(
        kind="archive",
        source_id=archive.id,
        source_name=archive.print_name or archive.filename or f"archive {archive.id}",
        owner_id=user_id,
        authority=ingest_authority,
        run=_run,
    )
    return {
        "job_id": job.id,
        "status": job.status,
        "status_url": f"/api/v1/slice-jobs/{job.id}",
    }


@router.post("/{archive_id}/geometry-preview")
async def preview_archive_geometry(
    archive_id: int,
    request_body: dict,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    current_user: User | None = RequirePermission(Permission.LIBRARY_UPLOAD),
):
    """What the slicer would make of this archive's source with this body: the slice door's rights, source and
    body (``library.slice_geometry_preview``)."""
    from backend.app.api.routes.library import slice_geometry_preview

    source = await _archive_slice_source(archive_id, request_body, db, creds, current_user)
    target_printer_id = source.archive.printer_id
    await db.commit()
    return await slice_geometry_preview(
        http_request,
        source=("archive", archive_id),
        model_bytes=source.model_bytes,
        model_filename=source.model_filename,
        request=source.request,
        current_user_id=source.user_id,
        ingest_authority=source.ingest_authority,
        target_printer_id=target_printer_id,
    )


@router.post("/{archive_id}/slice-mixes", response_model=SliceMixPreview)
async def slice_mixes_archive(
    archive_id: int,
    request_body: dict,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    current_user: User | None = RequirePermission(Permission.LIBRARY_UPLOAD),
):
    """What a slice of this archive with this body would do with its mixed filaments – the Slice
    dialog's mix preview (G01·Н §11): the slice door's rights, source and body; facts of the file
    and the body, never of printers."""
    from backend.app.api.routes.library import slice_mix_preview

    source = await _archive_slice_source(archive_id, request_body, db, creds, current_user)
    return await slice_mix_preview(
        db,
        model_bytes=source.model_bytes,
        model_filename=source.model_filename,
        request=source.request,
        current_user_id=source.user_id,
        ingest_authority=source.ingest_authority,
    )


@router.post("/{archive_id}/slice-plan", response_model=SlicePlanPreview)
async def slice_plan_archive(
    archive_id: int,
    request_body: dict,
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
    current_user: User | None = RequirePermission(Permission.LIBRARY_UPLOAD, Permission.PRINTERS_READ),
):
    """What a slice of this archive with this body would send about the printers' nozzles –
    the Slice dialog's preview (G01·П1 §11): the slice door's rights, source and body, the same
    plan, the archive's printer read first; the answer is printer facts, so it also needs the
    right to read printers. A refusal of the plan is the answer's ``refusal``."""
    from backend.app.api.routes.library import slice_plan_preview

    source = await _archive_slice_source(archive_id, request_body, db, creds, current_user)
    return await slice_plan_preview(
        db,
        model_bytes=source.model_bytes,
        model_filename=source.model_filename,
        request=source.request,
        current_user_id=source.user_id,
        ingest_authority=source.ingest_authority,
        target_printer_id=source.archive.printer_id,
    )
