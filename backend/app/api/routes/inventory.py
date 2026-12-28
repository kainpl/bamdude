import asyncio
import csv
import io
import json
import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, delete, func, literal, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes._table_export_grant import (
    canonical_query,
    check_bound,
    download_query,
    export_grant_requirements,
    made_or_failed,
    mint_export_link,
)
from backend.app.api.routes.cloud import resolve_api_key_cloud_owner
from backend.app.api.routes.media_downloads import NativeDownloadFailure
from backend.app.core.auth import (
    RequireAnyPermission,
    RequirePermission,
    require_media_download_grant,
    require_permission,
)
from backend.app.core.catalog_defaults import DEFAULT_SPOOL_CATALOG, default_colors
from backend.app.core.config import APP_VERSION
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import request_key_listed
from backend.app.core.websocket import ws_manager
from backend.app.models.ams_label import AmsLabel
from backend.app.models.color_catalog import ColorCatalogEntry
from backend.app.models.location import Location
from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.models.spool import Spool
from backend.app.models.spool_assignment import SpoolAssignment
from backend.app.models.spool_catalog import SpoolCatalogEntry
from backend.app.models.spool_k_profile import SpoolKProfile
from backend.app.models.user import User
from backend.app.schemas.archive import PaginationMeta
from backend.app.schemas.auto_stock_spool import AvailableStockSpoolGroup, StockChoice, StockClaim, StockClaimed
from backend.app.schemas.forecast import (
    ForecastChartResponse,
    ForecastChartSeries,
    ForecastChartSku,
    ForecastListPage,
    ForecastLogisticsRow,
    SkuForecastRowResponse,
    UnmatchedReservedResponse,
)
from backend.app.schemas.location import LocationCreate, LocationResponse, LocationUpdate
from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.schemas.spool import (
    InventoryColorStat,
    InventoryStatsResponse,
    PresetNozzleRangeResponse,
    SpoolAssignmentCreate,
    SpoolAssignmentResponse,
    SpoolBulkCreate,
    SpoolBulkIds,
    SpoolBulkUpdate,
    SpoolCreate,
    SpoolExportRequest,
    SpoolKProfileBase,
    SpoolKProfileResponse,
    SpoolListItem,
    SpoolListPage,
    SpoolPickerMiss,
    SpoolPickerPage,
    SpoolResponse,
    SpoolUpdate,
)
from backend.app.schemas.spool_usage import (
    SpoolUsageFacetPrinter,
    SpoolUsageFacets,
    SpoolUsageHistoryResponse,
    SpoolUsageListItem,
    SpoolUsagePage,
    SpoolUsageSpoolRef,
    SpoolUsageTotals,
)
from backend.app.services import (
    archive_listing,
    forecast_engine,
    inventory_service,
    spool_usage_service,
    table_export,
)
from backend.app.services.ams_slot_presence import firmware_says_empty, spool_present
from backend.app.services.filament_needs import Needs
from backend.app.services.location_service import (
    DUPLICATE_LOCATION_NAME,
    assign_location_name,
    count_internal_spools_at_location,
    get_location_by_id,
    get_location_by_name,
    location_name_key,
    prepare_internal_spool_payload,
    rename_location as rename_location_record,
)
from backend.app.services.spool_csv import (
    MAX_CSV_IMPORT_BYTES,
    ImportPreview,
    ImportResult,
    hold_spool_numbers,
    parse_and_validate,
    persist_import,
    write_spool_export,
)
from backend.app.services.spool_label_identity import (
    LABEL_KEY_PATTERN,
    SpoolLabelChangedError,
    lock_spool_for_label,
    matches_label_key,
)
from backend.app.services.spoolman import SpoolmanClient, get_spoolman_client, init_spoolman_client
from backend.app.services.tag_conflict import tag_already_linked
from backend.app.utils.filament_remaining import grams_used
from backend.app.utils.spreadsheet import csv_literal
from backend.app.utils.tag_normalization import (
    is_bambu_tray_uuid,
    normalize_hex,
    normalize_tag_uid,
    normalize_tray_uuid,
)
from backend.app.utils.tray_ids import external_tray_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/inventory", tags=["inventory"])


async def _validate_family_id(db: AsyncSession, family_id: str | None) -> None:
    """422 on a family id the catalog+mirrors cannot resolve — the picker
    only offers known ones, so garbage means a broken client."""
    if not family_id:
        return
    from backend.app.services.filament_identity import resolve_tray

    if (await resolve_tray(db, family_id)).family is None:
        raise HTTPException(status_code=422, detail="unknown filament family")


async def _derive_family_from_slicer(db: AsyncSession, data: dict) -> None:
    """Fill ``filament_family_id`` from ``slicer_filament`` when the payload
    names a slicer code but no family — through the one resolver that still
    understands every legacy format (``filament_identity.resolve_raw``).

    The spool form used to derive the link itself, client-side, with a
    "strip the S off GFS" rule — which for the support families (``GFS00``
    Support W, ``GFS04`` PVA …) produced an id that exists nowhere, and the
    route then refused its own client's edit with ``unknown filament family``
    (2026-09-04). Resolution is the server's; the client sends what it has.
    Nothing resolvable leaves an honest NULL, and an id sent explicitly is
    still validated by :func:`_validate_family_id` after this."""
    if data.get("filament_family_id") or not data.get("slicer_filament"):
        return
    from backend.app.services.filament_identity import resolve_raw

    resolved = await resolve_raw(db, data["slicer_filament"])
    if resolved.family:
        data["filament_family_id"] = resolved.family.filament_id


async def _safe_autolink(db: AsyncSession, spool: Spool) -> None:
    """Auto-link K-profiles for a spool, fail-silent so a link error never
    fails the spool write (mirrors printer_manager's sync wrapper)."""
    from backend.app.services.kprofile_autolink import autolink_spool

    try:
        await autolink_spool(db=db, spool=spool)
        await db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("Auto-link of K-profiles for spool %s failed: %s", getattr(spool, "id", "?"), e)


# FilamentColors.xyz API
FILAMENT_COLORS_API = "https://filamentcolors.xyz/api"


async def spool_slot_plan(
    db: AsyncSession,
    spool: Spool,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    *,
    preset_owner_identity: str | None = None,
):
    """What the assign path publishes for ``spool`` on this slot, before the
    printer's backup-compatibility projection.

    One computation for the two readers that must agree: the publish in
    :func:`apply_spool_to_slot_via_mqtt`, and ``on_ams_change`` asking whether a
    slot now shows what we wrote (:func:`tray_types_written_for`). Raises
    ``ValueError`` when no family is resolvable — then nothing was published.
    """
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.slot_assignment import build_slot_assignment
    from backend.app.utils.slot_nozzle import slot_nozzle

    state = printer_manager.get_status(printer_id)
    return await build_slot_assignment(
        db,
        spool=spool,
        # ⚠️ The model lives in the manager's model cache, NOT on PrinterInfo
        # (name + serial only) — ``info.model`` was an AttributeError on every
        # call; only mocks (auto-attributes) kept it green.
        printer_model=printer_manager.get_model(printer_id),
        # The nozzle THIS slot feeds picks the preset — not "the printer's" first.
        nozzle_diameter=slot_nozzle(state, ams_id, tray_id).diameter,
        supports_user_preset=bool(getattr(state, "support_user_preset", False)),
        scope_cloud_presets=True,
        preset_owner_identity=preset_owner_identity,
    )


async def tray_types_written_for(
    db: AsyncSession,
    spool: Spool,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    *,
    preset_owner_identity: str | None = None,
    for_routing: bool = False,
) -> set[str]:
    """Every ``tray_type`` the assign path can have put in this slot for ``spool``, upper-cased.

    The slot gets the type the slot plan chose — the family's filament type, or
    the generic family's when the spool has none — which is often NOT the
    material column: ``PLA-AERO`` for a spool saying PLA, ``ASA`` (Generic ASA)
    for an ``ASA-GF`` spool without a family. Comparing the tray with the
    material alone unlinked such a spool on the first AMS push after its
    assignment (upstream #2902). The material stays in the set: it is what the
    publish falls back to when the plan names no type.
    """
    material = spool.material or ""
    written = {material.upper()}
    try:
        plan = await spool_slot_plan(
            db, spool, printer_id, ams_id, tray_id, preset_owner_identity=preset_owner_identity
        )
    except ValueError:
        return written
    from backend.app.utils.filament_types import SUPPORT_SLOT_TYPES, routing_filament_type

    wire_type = (plan.tray_type or material).upper()
    if for_routing:
        routing_type = routing_filament_type(wire_type, plan.tray_info_idx)
        if routing_type != wire_type:
            return {routing_type}
    if wire_type in SUPPORT_SLOT_TYPES:
        return {wire_type}
    written.add(wire_type)
    return written


async def apply_spool_to_slot_via_mqtt(
    *,
    db: AsyncSession,
    current_user: User | None,
    spool: Spool,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    current_tray_info_idx: str = "",
    current_tray_type: str = "",
    preset_owner_identity: str | None = None,
) -> bool:
    """Publish ams_filament_setting + extrusion_cali_sel for a spool on a slot.

    Shared by `assign_spool` (initial assign for a loaded slot) and
    `on_ams_change` (replay when an empty pre-assigned slot transitions to
    loaded). Returns True when MQTT commands were published, False if no
    client was available or the printer refused the publish because it is not
    connected (upstream #3771) -- then nothing after it is sent either.

    `current_tray_info_idx` / `current_tray_type` are live-tray hints used as
    fallback when the spool's slicer_filament can't be resolved. Adapted from
    upstream Bambuddy `b42aaca5` (#1247).
    """
    from backend.app.services.printer_manager import printer_manager

    client = printer_manager.get_client(printer_id)
    if client is None:
        return False
    # A rack AMS slot / a direct rack's external input (H3C, P3C) is configured in
    # Studio's form like any slot, its K-profile included (N01 stages B and C).

    state = printer_manager.get_status(printer_id)

    tray_type = spool.material
    # Join only the parts that exist: the branded branch used to interpolate
    # a missing subtype as the string "None" (upstream #2987).
    tray_sub_brands = " ".join(p for p in (spool.brand, spool.material, spool.subtype) if p) or spool.material

    # The nozzle THIS slot feeds: its diameter picks the preset below and, with
    # the flow type, the calibration — not "the printer's" first nozzle.
    from backend.app.utils.slot_nozzle import slot_nozzle

    nozzle = slot_nozzle(state, ams_id, tray_id)
    nozzle_diameter = nozzle.diameter

    # ONE identity path (spec A §5.2): the family catalog builds the payload —
    # tray_info_idx = the spool's family, versioned setting_id from the
    # catalog, temps from the preset for this printer (spool overrides win
    # inside the builder). current_tray_info_idx / current_tray_type are
    # accepted for signature stability but no longer consulted — the family
    # model does not reuse a foreign tray id.
    from backend.app.services.ams_backup_compatibility import kprofile_allowed, live_tray_for
    from backend.app.services.slot_assignment_publish import publish_projected_slot

    supports_user_preset = bool(getattr(state, "support_user_preset", False))
    printer_model = printer_manager.get_model(printer_id)
    plan = await spool_slot_plan(db, spool, printer_id, ams_id, tray_id, preset_owner_identity=preset_owner_identity)
    for note in plan.warnings:
        logger.info("Spool assign: %s", note)

    # a. Project under the printer's policy, set the filament setting (and
    # register its read-back verification), remember what was masked. One
    # helper for all three assignment paths — the actual plan stays the spool's
    # truth, only what the printer is told changes.
    printer_row = await db.get(Printer, printer_id)
    sent, projection = await publish_projected_slot(
        db,
        client,
        printer=printer_row,
        printer_id=printer_id,
        ams_id=ams_id,
        tray_id=tray_id,
        actual_plan=plan,
        live_tray=live_tray_for(state, ams_id, tray_id),
        spool_tag_uid=spool.tag_uid,
        spool_tray_uuid=spool.tray_uuid,
        material=spool.material,
        extra_colors=spool.extra_colors,
        printer_model=printer_model,
        nozzle_diameter=nozzle_diameter,
        supports_user_preset=supports_user_preset,
        tray_sub_brands=tray_sub_brands,
        tray_type_fallback=tray_type,
        source="internal",
    )
    # A switched-off printer still has a client, which refuses the publish.
    # Reported as configured, the slot read as set and the replay never tried
    # again once the printer was back (upstream #3771).
    if not sent:
        logger.warning(
            "AMS slot ams=%d tray=%d not configured for spool %d: printer %d refused the publish (not connected)",
            ams_id,
            tray_id,
            spool.id,
            printer_id,
        )
        return False

    # b. Push extrusion calibration via the unified helper. The helper
    # re-resolves cali_idx live (stable-identity match) and fires
    # extrusion_cali_sel; stored cali_idx is just a hint.
    from backend.app.services.calibration_service import apply_active_calibration_to_slot

    # Bind the family from the authorized plan before compatibility masking.
    if plan.tray_info_idx and kprofile_allowed(projection):
        await apply_active_calibration_to_slot(
            db=db,
            printer_id=printer_id,
            ams_id=ams_id,
            slot_id=tray_id,
            filament_id=plan.tray_info_idx,
            nozzle_diameter=nozzle.diameter_float,
            nozzle_volume_type=nozzle.flow_or_standard,
            extruder_id=nozzle.extruder_or_default,
            spool_id=spool.id,
        )

    # (slot_preset_mappings retired — slot display names come from the
    # identity resolver now; see /cloud/filament-info.)

    logger.info(
        "Auto-configured AMS slot ams=%d tray=%d for spool %d on printer %d",
        ams_id,
        tray_id,
        spool.id,
        printer_id,
    )
    return bool(sent)


# ── Spool Catalog Schemas ──────────────────────────────────────────────────


class CatalogEntryResponse(BaseModel):
    id: int
    name: str
    weight: int
    is_default: bool

    class Config:
        from_attributes = True


class CatalogEntryCreate(BaseModel):
    name: str
    weight: int


class CatalogEntryUpdate(BaseModel):
    name: str
    weight: int


class BulkDeleteIdsRequest(BaseModel):
    ids: list[int]


# ── Color Catalog Schemas ──────────────────────────────────────────────────


class ColorEntryResponse(BaseModel):
    id: int
    manufacturer: str
    color_name: str
    hex_color: str
    material: str | None
    is_default: bool
    # Optional gradient stops + visual effect — same shape the spool form
    # already carries on ``Spool``. Set on a catalog entry so picking it in
    # the Spool Form's catalog picker applies the full preset look, not
    # just hex + name (upstream Bambuddy #1340 / m076).
    extra_colors: str | None = None
    effect_type: str | None = None

    class Config:
        from_attributes = True


class ColorEntryCreate(BaseModel):
    manufacturer: str
    color_name: str
    hex_color: str
    material: str | None = None
    extra_colors: str | None = Field(default=None, max_length=255)
    effect_type: str | None = Field(default=None, max_length=20)


class ColorEntryUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "color_catalog"

    manufacturer: str
    color_name: str
    hex_color: str
    material: str | None = None
    extra_colors: str | None = Field(default=None, max_length=255)
    effect_type: str | None = Field(default=None, max_length=20)


class ColorLookupResult(BaseModel):
    found: bool
    hex_color: str | None = None
    material: str | None = None


class ColorByMaterialResult(BaseModel):
    color_name: str | None = None


# ── Filament stock for AutoQueue's override (upstream #3590, G02 N16) ─────


@router.get("/filament-stock")
async def get_filament_stock(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.QUEUE_CREATE, Permission.INVENTORY_READ),
):
    """The built-in inventory's stock per type + colour (+ variant where variants differ), for the filament
    override of AutoQueue's dialog (G02 N16).

    It is the inventory's stock, so the caller needs ``inventory:read`` beside ``queue:create``; no printer is
    named, so no printer scope applies. ``enabled`` is the farm's ``filament_override_inventory``: the list
    comes only with it on, and a person who may not read the settings learns it here. In Spoolman mode there is
    no built-in stock: ``inventory_available`` is false and the list empty.
    """
    from backend.app.api.routes.settings import get_setting  # noqa: PLC0415
    from backend.app.services import spoolman_source_changes  # noqa: PLC0415
    from backend.app.services.inventory_stock import SETTING_KEY, inventory_stock  # noqa: PLC0415

    enabled = ((await get_setting(db, SETTING_KEY)) or "").lower() == "true"
    entries = await inventory_stock(db) if enabled else None
    available = entries is not None if enabled else not await spoolman_source_changes.mode_on(db)
    return {
        "enabled": enabled,
        "inventory_available": available,
        "filaments": [
            {
                "type": e.type,
                "color": e.color,
                "tray_info_idx": e.tray_info_idx,
                "subtype": e.subtype,
                "color_name": e.color_name,
                "rgba": e.rgba,
                "extra_colors": e.extra_colors,
                "effect_type": e.effect_type,
                "spool_count": e.spool_count,
                "remaining_grams": e.remaining_grams,
                "unknown_weight_spools": e.unknown_weight_spools,
            }
            for e in entries or []
        ],
    }


# ── Spool Catalog CRUD ─────────────────────────────────────────────────────


@router.get("/catalog", response_model=list[CatalogEntryResponse])
async def get_spool_catalog(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """Get all spool catalog entries."""
    result = await db.execute(select(SpoolCatalogEntry).order_by(SpoolCatalogEntry.name))
    return list(result.scalars().all())


@router.post("/catalog", response_model=CatalogEntryResponse)
async def add_catalog_entry(
    entry: CatalogEntryCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Add a new spool catalog entry."""
    row = SpoolCatalogEntry(name=entry.name, weight=entry.weight, is_default=False)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@router.put("/catalog/{entry_id}", response_model=CatalogEntryResponse)
async def update_catalog_entry(
    entry_id: int,
    entry: CatalogEntryUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Update a spool catalog entry."""
    result = await db.execute(select(SpoolCatalogEntry).where(SpoolCatalogEntry.id == entry_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Entry not found")
    row.name = entry.name
    row.weight = entry.weight
    await db.commit()
    await db.refresh(row)
    return row


@router.delete("/catalog/{entry_id}")
async def delete_catalog_entry(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Delete a spool catalog entry."""
    result = await db.execute(select(SpoolCatalogEntry).where(SpoolCatalogEntry.id == entry_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Entry not found")
    await db.delete(row)
    await db.commit()
    return {"status": "deleted"}


@router.post("/catalog/bulk-delete")
async def bulk_delete_catalog_entries(
    data: BulkDeleteIdsRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Delete multiple spool catalog entries by ID."""
    if not data.ids:
        return {"deleted": 0}
    result = await db.execute(select(SpoolCatalogEntry).where(SpoolCatalogEntry.id.in_(data.ids)))
    rows = result.scalars().all()
    for row in rows:
        await db.delete(row)
    await db.commit()
    return {"deleted": len(rows)}


@router.post("/catalog/reset")
async def reset_spool_catalog(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Reset spool catalog to defaults."""
    await db.execute(select(SpoolCatalogEntry))  # ensure table loaded
    # Delete all
    result = await db.execute(select(SpoolCatalogEntry))
    for row in result.scalars().all():
        await db.delete(row)
    # Re-seed defaults
    for name, weight in DEFAULT_SPOOL_CATALOG:
        db.add(SpoolCatalogEntry(name=name, weight=weight, is_default=True))
    await db.commit()
    return {"status": "reset"}


# ── Storage Locations (upstream #1505) ──────────────────────────────────────


async def _load_settings_map(db: AsyncSession) -> dict[str, str]:
    result = await db.execute(select(Settings))
    return {s.key: s.value for s in result.scalars().all()}


def _spoolman_is_enabled(settings: dict[str, str]) -> bool:
    return settings.get("spoolman_enabled", "false").lower() == "true"


async def _ensure_spoolman_client(settings: dict[str, str]) -> SpoolmanClient | None:
    if not _spoolman_is_enabled(settings):
        return None
    url = settings.get("spoolman_url", "").strip()
    if not url:
        return None
    from backend.app.api.routes._spoolman_helpers import assert_safe_spoolman_url

    try:
        assert_safe_spoolman_url(url)
    except ValueError:
        return None
    client = await get_spoolman_client()
    # BamDude's SpoolmanClient exposes ``api_url`` (== f"{base_url}/api/v1");
    # compare on it per the fork's client contract, deriving the /api/v1 suffix
    # so a cached client for the same URL is reused rather than re-created.
    if not client or client.api_url != f"{url.rstrip('/')}/api/v1":
        client = await init_spoolman_client(url)
    return client


async def _spool_counts_for_locations(
    db: AsyncSession,
    locations: list[Location],
    settings: dict[str, str],
    *,
    strict: bool = False,
) -> dict[int, int]:
    """Spools per location, from the inventory in use.

    ``strict`` is the delete's: in Spoolman mode only Spoolman knows which
    spools sit at a location, so when it cannot be read the lenient fallback —
    counting built-in spools, of which there are none — said "empty" and the
    location was deleted from under them (upstream c2bc41a5e). Lists keep it.

    Spoolman switched on with NO address is no Spoolman to ask: nothing was
    ever read from one, so the delete is not held behind "not reachable" until
    somebody types a URL — the built-in count answers, as with Spoolman off.
    An address that is set and cannot be used is still a refusal.
    """
    if _spoolman_is_enabled(settings) and settings.get("spoolman_url", "").strip():
        client = await _ensure_spoolman_client(settings)
        if strict and not client:
            raise HTTPException(status_code=503, detail="Spoolman is not reachable")
        if client:
            try:
                spools = await client.get_all_spools(allow_archived=False)
            except Exception as exc:
                logger.warning("Failed to fetch Spoolman spools for location counts", exc_info=True)
                if strict:
                    raise HTTPException(status_code=503, detail="Spoolman is not reachable") from exc
            else:
                # Use the canonical key helper so this matches what the
                # migration backfill, Location.name_key, and every other
                # codepath store as the case-insensitive lookup key. Plain
                # str.lower() drifts for non-ASCII (Turkish ı/İ, German ß)
                # and caused mismatched delete-block counts in Spoolman mode.
                by_key: dict[str, int] = {}
                for spool in spools:
                    raw = spool.get("location")
                    if not raw or not isinstance(raw, str) or not raw.strip():
                        continue
                    try:
                        key = location_name_key(raw)
                    except ValueError:
                        continue
                    by_key[key] = by_key.get(key, 0) + 1
                return {loc.id: by_key.get(loc.name_key, 0) for loc in locations}

    counts: dict[int, int] = {}
    for loc in locations:
        counts[loc.id] = await count_internal_spools_at_location(db, loc.id)
    return counts


def _location_to_response(location: Location, spool_count: int, sensor_count: int = 0) -> LocationResponse:
    return LocationResponse(
        id=location.id,
        name=location.name,
        identifier=location.identifier,
        spool_count=spool_count,
        sensor_count=sensor_count,
        created_at=location.created_at,
        updated_at=location.updated_at,
    )


@router.get("/locations", response_model=list[LocationResponse])
async def list_locations(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """List all storage locations with spool counts."""
    settings = await _load_settings_map(db)
    result = await db.execute(select(Location).order_by(Location.name))
    locations = list(result.scalars().all())
    counts = await _spool_counts_for_locations(db, locations, settings)
    from backend.app.models.location_ha_sensor import LocationHASensor
    from backend.app.models.smart_sensor_binding import SmartSensorBinding

    sensor_counts = dict(
        (
            await db.execute(
                select(SmartSensorBinding.storage_location_id, func.count())
                .where(SmartSensorBinding.storage_location_id.is_not(None))
                .group_by(SmartSensorBinding.storage_location_id)
            )
        ).all()
    )
    for storage_id, count in (
        await db.execute(select(LocationHASensor.location_id, func.count()).group_by(LocationHASensor.location_id))
    ).all():
        sensor_counts[storage_id] = sensor_counts.get(storage_id, 0) + count
    return [_location_to_response(loc, counts.get(loc.id, 0), sensor_counts.get(loc.id, 0)) for loc in locations]


@router.post("/locations", response_model=LocationResponse, status_code=201)
async def create_location(
    data: LocationCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Create a storage location."""
    existing = await get_location_by_name(db, data.name)
    if existing:
        raise HTTPException(status_code=409, detail=DUPLICATE_LOCATION_NAME)
    location = Location(identifier=data.identifier)
    assign_location_name(location, data.name)
    db.add(location)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=DUPLICATE_LOCATION_NAME) from exc
    await db.refresh(location)
    await ws_manager.broadcast({"type": "inventory_changed"})
    return _location_to_response(location, 0)


@router.patch("/locations/{location_id}", response_model=LocationResponse)
async def update_location(
    location_id: int,
    data: LocationUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Update a storage location (rename propagates to assigned spools)."""
    location = await get_location_by_id(db, location_id)
    if not location:
        raise HTTPException(status_code=404, detail="Location not found")

    old_name = location.name
    if data.identifier is not None:
        location.identifier = data.identifier or None

    if data.name is not None and data.name != old_name:
        try:
            await rename_location_record(db, location, data.name)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        # Cascade to Spoolman BEFORE the local commit so a Spoolman failure
        # rolls back the local rename instead of leaving the catalog and
        # Spoolman's per-spool `location` field permanently diverged. Without
        # this ordering, a partial failure makes the next location-sync recreate
        # the old name as a duplicate catalog row (#1505 review blocker).
        settings = await _load_settings_map(db)
        client = await _ensure_spoolman_client(settings)
        if client:
            try:
                await client.rename_location(old_name, location.name)
            except Exception as exc:
                logger.warning(
                    "Spoolman location rename failed for %s -> %s: %s",
                    old_name,
                    location.name,
                    exc,
                )
                await db.rollback()
                raise HTTPException(
                    status_code=502,
                    detail="Spoolman rename failed; local rename rolled back",
                ) from exc

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=DUPLICATE_LOCATION_NAME) from exc
    await db.refresh(location)
    settings = await _load_settings_map(db)
    counts = await _spool_counts_for_locations(db, [location], settings)
    from backend.app.models.smart_sensor_binding import SmartSensorBinding

    sensor_count = (
        await db.execute(
            select(func.count())
            .select_from(SmartSensorBinding)
            .where(SmartSensorBinding.storage_location_id == location_id)
        )
    ).scalar_one()
    from backend.app.models.location_ha_sensor import LocationHASensor

    sensor_count += (
        await db.execute(
            select(func.count()).select_from(LocationHASensor).where(LocationHASensor.location_id == location_id)
        )
    ).scalar_one()
    await ws_manager.broadcast({"type": "inventory_changed"})
    return _location_to_response(location, counts.get(location.id, 0), sensor_count)


@router.delete("/locations/{location_id}")
async def delete_location(
    location_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Delete a storage location when no spools are assigned."""
    location = await get_location_by_id(db, location_id)
    if not location:
        raise HTTPException(status_code=404, detail="Location not found")

    settings = await _load_settings_map(db)
    counts = await _spool_counts_for_locations(db, [location], settings, strict=True)
    if counts.get(location.id, 0) > 0:
        raise HTTPException(status_code=409, detail="Location has spools assigned and cannot be deleted")

    from backend.app.services.sensor_target_lock import lock_sensor_target

    if not await lock_sensor_target(db, "locations", location_id):
        raise HTTPException(status_code=404, detail="Location not found")

    from backend.app.models.smart_sensor_binding import SmartSensorBinding

    sensor_count = (
        await db.execute(
            select(func.count())
            .select_from(SmartSensorBinding)
            .where(SmartSensorBinding.storage_location_id == location_id)
        )
    ).scalar_one()
    from backend.app.models.location_ha_sensor import LocationHASensor

    sensor_count += (
        await db.execute(
            select(func.count()).select_from(LocationHASensor).where(LocationHASensor.location_id == location_id)
        )
    ).scalar_one()
    if sensor_count:
        raise HTTPException(status_code=409, detail="Location has sensors assigned; detach them first")

    await db.delete(location)
    await db.commit()
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"status": "deleted"}


# ── Color Catalog CRUD ─────────────────────────────────────────────────────


@router.get("/colors", response_model=list[ColorEntryResponse])
async def get_color_catalog(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """Get all color catalog entries."""
    result = await db.execute(
        select(ColorCatalogEntry).order_by(
            ColorCatalogEntry.manufacturer, ColorCatalogEntry.material, ColorCatalogEntry.color_name
        )
    )
    return list(result.scalars().all())


@router.get("/colors/map")
async def get_color_name_map(
    db: AsyncSession = Depends(get_db),
):
    """Compact {hex: name} map for frontend color-name resolution.

    Not gated on INVENTORY_READ - every page that renders a spool color needs
    this, including read-only views available to users without inventory access.
    Normalized to lowercase 6-char hex without '#'. When multiple catalog entries
    share the same hex (different materials or manufacturers), Bambu Lab wins,
    then default entries, then the first encountered.

    ``by_material`` carries the names that collapsing loses. A hex is not one
    colour in Bambu's range: #FFFFFF is Jade White in PLA Basic, Ivory White in
    PLA Matte and plain White in six more, and #000000 is Black except in PLA
    Matte where it is Charcoal. A caller that knows the material — an AMS slot
    knows it as ``tray_sub_brands`` — looks up ``"<material>|<hex>"`` there
    first and falls back to ``colors`` (#2875).

    A row with colour stops (a gradient or multi-colour roll) is left out of
    all of them: its hex is only its first stop, and a plain red slot must not
    be named "Solar Breeze" after a gradient that starts there (upstream #3850).

    An entry is included only when it recovers a name the *same manufacturer's*
    own range lost. Two conditions, both load-bearing: a name equal to the
    collapsed one is pure weight, and a name from a different manufacturer is
    not a recovery at all — it would put Prusament's "Pristine White" on every
    generic white PLA slot in place of Bambu's "Jade White", trading one
    arbitrary answer for another. What survives is the handful of cases this
    exists for.

    ``bambu`` lists every Bambu Lab row as ``{hex, name, material}``, for naming
    a colour by its nearest Bambu entry: a colour picked on the printer's screen
    is reported a step or two off the catalogue's hex (5A657B for Blue Grey
    5B6579), which no exact lookup finds. Only Bambu's rows -- that is the
    printer's palette, and another brand's name for a neighbouring hex would be
    a guess. ``preset_materials`` maps a Bambu preset id to its product line
    (``GFA00`` -> ``PLA Basic``): a slot without RFID reports the preset but an
    empty ``tray_sub_brands``, and the line is where the nearest search looks
    first (upstream #3279).
    """
    from backend.app.utils.filament_catalog import bambu_ranges_by_family

    result = await db.execute(
        select(
            ColorCatalogEntry.hex_color,
            ColorCatalogEntry.color_name,
            ColorCatalogEntry.manufacturer,
            ColorCatalogEntry.is_default,
            ColorCatalogEntry.material,
        ).where(ColorCatalogEntry.extra_colors.is_(None) | (ColorCatalogEntry.extra_colors == ""))
    )
    # hex → (name, priority, manufacturer); higher priority wins, first on a tie
    mapping: dict[str, tuple[str, int, str]] = {}
    by_material: dict[str, tuple[str, int, str]] = {}  # "material|hex" → same
    bambu: list[dict[str, str]] = []
    for hex_color, color_name, manufacturer, is_default, material in result.all():
        if not hex_color or not color_name:
            continue
        key = hex_color.lstrip("#").lower()[:6]
        if len(key) != 6:
            continue
        brand = (manufacturer or "").strip().lower()
        if brand == "bambu lab":
            bambu.append({"hex": key, "name": color_name, "material": (material or "").strip()})
        priority = 0
        if brand == "bambu lab":
            priority += 2
        if is_default:
            priority += 1
        existing = mapping.get(key)
        if existing is None or priority > existing[1]:
            mapping[key] = (color_name, priority, brand)
        material_key = (material or "").strip().lower()
        if material_key:
            # Split on the LAST separator when reading these back: a material is
            # free text and may itself contain a '|'.
            qualified = f"{material_key}|{key}"
            existing = by_material.get(qualified)
            if existing is None or priority > existing[1]:
                by_material[qualified] = (color_name, priority, brand)

    colors = {k: v[0] for k, v in mapping.items()}
    qualified_colors = {}
    for qualified, (name, _, brand) in by_material.items():
        flat = mapping.get(qualified.rsplit("|", 1)[1])
        if flat and flat[0] != name and flat[2] == brand:
            qualified_colors[qualified] = name
    return {
        "colors": colors,
        "by_material": qualified_colors,
        "bambu": bambu,
        "preset_materials": bambu_ranges_by_family(),
    }


@router.get("/colors/by-material", response_model=ColorByMaterialResult)
async def get_color_by_material(
    hex: str,
    material: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """Disambiguated hex→name lookup that respects material context.

    ``/colors/map`` collapses every catalog entry sharing a hex to a single
    name with "Bambu Lab > is_default > first" priority — that loses, e.g.,
    "PLA Matte Charcoal" (#000000) behind "PLA Basic Black" (also #000000).
    This endpoint preserves the material context so the queue scheduler's
    Filament Override / Mapping label can show the actually-sliced sub-brand
    colour instead of the generic bucket. Upstream Bambuddy #1718.

    Returns ``color_name=None`` when the hex isn't in the catalog at all.
    When the hex IS in the catalog but no entry matches the requested
    material (or none was supplied), falls back to the same priority order
    as ``/colors/map`` so callers without a material hint don't regress.

    Not gated on INVENTORY_READ for the same reason ``/colors/map`` isn't —
    every queue / archive view that renders a sliced filament colour needs
    this, including read-only roles.
    """
    key = hex.lstrip("#").lower()[:6]
    if len(key) != 6:
        return ColorByMaterialResult(color_name=None)

    material_norm = (material or "").strip().lower()

    # Catalog rows are stored as ``#RRGGBB`` for the defaults, but legacy /
    # imported rows can lack the leading ``#`` (mirrors the ``/colors/map``
    # normalization). Strip ``#`` and lower-case on both sides so mixed-case
    # and hash-optional writes still match.
    result = await db.execute(
        select(
            ColorCatalogEntry.color_name,
            ColorCatalogEntry.manufacturer,
            ColorCatalogEntry.material,
            ColorCatalogEntry.is_default,
        ).where(func.lower(func.replace(ColorCatalogEntry.hex_color, "#", "")) == key)
    )
    candidates = [(name, mfg, mat, is_default) for name, mfg, mat, is_default in result.all() if name]
    if not candidates:
        return ColorByMaterialResult(color_name=None)

    if material_norm:
        for name, _mfg, mat, _is_default in candidates:
            if mat and mat.strip().lower() == material_norm:
                return ColorByMaterialResult(color_name=name)

    # Same priority order as ``/colors/map`` so a caller passing no (or an
    # unrecognised) material gets the existing answer, not a degraded one.
    best_name: str | None = None
    best_priority = -1
    for name, mfg, _mat, is_default in candidates:
        priority = 0
        if mfg and mfg.strip().lower() == "bambu lab":
            priority += 2
        if is_default:
            priority += 1
        if priority > best_priority:
            best_name = name
            best_priority = priority
    return ColorByMaterialResult(color_name=best_name)


@router.post("/colors", response_model=ColorEntryResponse)
async def add_color_entry(
    entry: ColorEntryCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Add a new color catalog entry."""
    row = ColorCatalogEntry(
        manufacturer=entry.manufacturer,
        color_name=entry.color_name,
        hex_color=entry.hex_color,
        material=entry.material,
        extra_colors=entry.extra_colors,
        effect_type=entry.effect_type,
        is_default=False,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@router.put("/colors/{entry_id}", response_model=ColorEntryResponse)
async def update_color_entry(
    entry_id: int,
    entry: ColorEntryUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Update a color catalog entry."""
    result = await db.execute(select(ColorCatalogEntry).where(ColorCatalogEntry.id == entry_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Entry not found")
    row.manufacturer = entry.manufacturer
    row.color_name = entry.color_name
    row.hex_color = entry.hex_color
    row.material = entry.material
    row.extra_colors = entry.extra_colors
    row.effect_type = entry.effect_type
    await db.commit()
    await db.refresh(row)
    return row


@router.delete("/colors/{entry_id}")
async def delete_color_entry(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Delete a color catalog entry."""
    result = await db.execute(select(ColorCatalogEntry).where(ColorCatalogEntry.id == entry_id))
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Entry not found")
    await db.delete(row)
    await db.commit()
    return {"status": "deleted"}


@router.post("/colors/bulk-delete")
async def bulk_delete_color_entries(
    data: BulkDeleteIdsRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Delete multiple color catalog entries by ID."""
    if not data.ids:
        return {"deleted": 0}
    result = await db.execute(select(ColorCatalogEntry).where(ColorCatalogEntry.id.in_(data.ids)))
    rows = result.scalars().all()
    for row in rows:
        await db.delete(row)
    await db.commit()
    return {"deleted": len(rows)}


@router.post("/colors/reset")
async def reset_color_catalog(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Reset color catalog to defaults: the hand-kept list and Bambu Studio's colours (upstream #3850)."""
    result = await db.execute(select(ColorCatalogEntry))
    for row in result.scalars().all():
        await db.delete(row)
    for color in default_colors():
        db.add(ColorCatalogEntry(**color._asdict(), is_default=True))
    await db.commit()
    return {"status": "reset"}


@router.get("/colors/lookup", response_model=ColorLookupResult)
async def lookup_color(
    manufacturer: str,
    color_name: str,
    material: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """Look up a color by manufacturer and color name."""
    query = select(ColorCatalogEntry).where(
        ColorCatalogEntry.manufacturer == manufacturer,
        ColorCatalogEntry.color_name == color_name,
    )
    if material:
        query = query.where(ColorCatalogEntry.material == material)
    query = query.limit(1)
    result = await db.execute(query)
    row = result.scalar_one_or_none()
    if row:
        return ColorLookupResult(found=True, hex_color=row.hex_color, material=row.material)
    return ColorLookupResult(found=False)


@router.get("/colors/family", response_model=list[ColorEntryResponse])
async def family_catalog_colors(
    filament_family_id: str,
    db: AsyncSession = Depends(get_db),
    _=RequirePermission(Permission.INVENTORY_READ),
):
    """Exact manufacturer/series palette, independent of spool ownership.

    Never infer a product series from its base polymer or a substring: PETG
    HF and PETG Translucent are different palettes. Unknown/custom aliases
    without the canonical vendor prefix keep only their own spool colors.
    """
    from backend.app.services.filament_identity import resolve_tray

    family = await resolve_tray(db, filament_family_id)
    vendor = (family.vendor or "").strip().lower()
    if not family.family or not vendor or vendor == "generic":
        return []
    alias = family.display_name.strip().lower()
    prefixes = ("bambu lab", "bambu") if vendor == "bambu lab" else (vendor,)
    material = next((alias[len(prefix) + 1 :].strip() for prefix in prefixes if alias.startswith(prefix + " ")), "")
    if not material and family.origin == "system":
        # System aliases can be complete series names, e.g. PolyTerra PLA.
        material = alias
    if not material:
        return []
    return (
        await db.scalars(
            select(ColorCatalogEntry)
            .where(
                func.lower(func.trim(ColorCatalogEntry.manufacturer)) == vendor,
                func.lower(func.trim(ColorCatalogEntry.material)) == material,
            )
            .order_by(ColorCatalogEntry.color_name, ColorCatalogEntry.id)
        )
    ).all()


@router.get("/colors/search", response_model=list[ColorEntryResponse])
async def search_colors(
    manufacturer: str | None = None,
    material: str | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """Search colors by manufacturer and/or material."""
    query = select(ColorCatalogEntry)
    if manufacturer:
        query = query.where(func.lower(ColorCatalogEntry.manufacturer).contains(manufacturer.lower()))
    if material:
        query = query.where(func.lower(ColorCatalogEntry.material).contains(material.lower()))
    query = query.order_by(ColorCatalogEntry.manufacturer, ColorCatalogEntry.color_name).limit(100)
    result = await db.execute(query)
    return list(result.scalars().all())


@router.post("/colors/sync")
async def sync_from_filamentcolors(
    request: Request,
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Sync colors from FilamentColors.xyz API with progress streaming."""

    from backend.app.core.auth import capture_request_authority
    from backend.app.services import domain_authority

    authority = await capture_request_authority(request)

    async def generate():
        from backend.app.core.database import async_session

        added = 0
        skipped = 0
        total_fetched = 0
        total_available = 0

        try:
            # Identify honestly as BamDude rather than leaking httpx's default
            # "python-httpx/x.y" UA — consistent with every other outbound
            # client (bambu_cloud, makerworld, firmware check).
            async with httpx.AsyncClient(
                timeout=120.0,
                headers={"User-Agent": f"BamDude/{APP_VERSION} (+https://github.com/kainpl/bamdude)"},
            ) as client:
                page = 1
                while True:
                    response = await client.get(
                        f"{FILAMENT_COLORS_API}/swatch/",
                        params={"page": page},
                    )
                    response.raise_for_status()
                    data = response.json()
                    total_available = data.get("count", total_available)
                    results = data.get("results", [])
                    if not results:
                        break

                    page_added = page_skipped = 0
                    async with async_session() as db:
                        await domain_authority.guard(db, authority, permissions=("inventory:update",))
                        for swatch in results:
                            total_fetched += 1
                            manufacturer_data = swatch.get("manufacturer")
                            manufacturer_name = (
                                manufacturer_data.get("name", "") if isinstance(manufacturer_data, dict) else ""
                            )
                            filament_type_data = swatch.get("filament_type")
                            mat = filament_type_data.get("name", "") if isinstance(filament_type_data, dict) else None
                            color_name_val = swatch.get("color_name", "")
                            hex_color_val = swatch.get("hex_color", "")

                            if not manufacturer_name or not color_name_val or not hex_color_val:
                                page_skipped += 1
                                continue

                            if not hex_color_val.startswith("#"):
                                hex_color_val = f"#{hex_color_val}"

                            # Check if entry already exists
                            existing = await db.execute(
                                select(ColorCatalogEntry)
                                .where(
                                    ColorCatalogEntry.manufacturer == manufacturer_name,
                                    ColorCatalogEntry.color_name == color_name_val,
                                    ColorCatalogEntry.material == mat,
                                )
                                .limit(1)
                            )
                            if existing.scalar_one_or_none():
                                page_skipped += 1
                            else:
                                db.add(
                                    ColorCatalogEntry(
                                        manufacturer=manufacturer_name,
                                        color_name=color_name_val,
                                        hex_color=hex_color_val.upper(),
                                        material=mat,
                                        is_default=False,
                                    )
                                )
                                page_added += 1

                        await db.commit()
                    added += page_added
                    skipped += page_skipped

                    progress = {
                        "type": "progress",
                        "added": added,
                        "skipped": skipped,
                        "total_fetched": total_fetched,
                        "total_available": total_available,
                    }
                    yield f"data: {json.dumps(progress)}\n\n"

                    if not data.get("next") or total_fetched >= total_available:
                        break
                    page += 1

            result = {
                "type": "complete",
                "added": added,
                "skipped": skipped,
                "total_fetched": total_fetched,
                "total_available": total_available,
            }
            yield f"data: {json.dumps(result)}\n\n"

        except httpx.HTTPError as e:
            logger.warning("Filament color sync provider failed: %s", type(e).__name__)
            yield f"data: {json.dumps({'type': 'error', 'error': 'Color provider is unavailable'})}\n\n"
        except Exception as e:
            logger.warning("Filament color sync stopped: %s", type(e).__name__)
            yield f"data: {json.dumps({'type': 'error', 'error': 'Unexpected error during sync'})}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


# ── Spool CRUD ───────────────────────────────────────────────────────────────

# Every endpoint taking ``location_id`` MUST declare it with this pattern —
# anything else reaches ``int(location_id)`` in ``build_spool_filters``, where
# a non-numeric value raises ValueError uncaught into a 500 (T1 review finding
# 3). One shared constant so the list/ids endpoints can't drift apart; a
# pattern mismatch becomes a clean 422 like any other bad param.
_LOCATION_ID_PATTERN = r"^(__none__|\d+)$"

# Sanity cap for ``GET /spools/ids`` (spec §3.4): nobody bulk-edits this many
# spools; a bigger answer means a pathological call, refused with a 400 rather
# than materializing an unbounded id list.
_SPOOL_IDS_CAP = 50_000


def _spool_to_list_item(
    s: Spool,
    *,
    include_k_profiles: bool = False,
    archived_printer_ids: set[int] | None = None,
    k_profile_count_override: int | None = None,
) -> SpoolListItem:
    """Slim list-row projection — every ``SpoolListItem`` field, built
    explicitly (never ``model_validate(s)``: ``k_profile_count`` has no
    matching ORM attribute). ``s.k_profiles`` must already be eager-loaded
    (``list_spools`` always ``selectinload``s it) — the async ORM has no
    implicit lazy load, so touching an unloaded relationship here would raise,
    not silently N+1.

    ``include_k_profiles`` (task 4, 2026-08-29) serializes the full profile
    array. The assignment picker passes a scalar count override so its bounded
    page never hydrates profile/calibration ORM rows."""
    # ⚠️ A K-profile on an ARCHIVED printer is history, not an option. Archiving
    # retires a machine and hides it everywhere while keeping its history, so a
    # spool calibrated on it still carries the link — and showing it here reads
    # as a profile you could use. The PA tab already counts only live printers
    # ("doesn't inflate the badge past the printers actually offered for
    # assignment"); the card and this badge were serialised straight off the
    # relationship and counted everything. One farm's spool read 11 on the card
    # against 7 in the dialog, its other 4 printers having been archived.
    #
    # ``None`` means the caller did not ask the question (single-spool reads,
    # where the full set is the point) and everything is kept.
    if k_profile_count_override is not None:
        visible_k_profiles = []
    elif archived_printer_ids is None:
        visible_k_profiles = s.k_profiles
    else:
        visible_k_profiles = [kp for kp in s.k_profiles if kp.printer_id not in archived_printer_ids]
    return SpoolListItem(
        id=s.id,
        material=s.material,
        subtype=s.subtype,
        color_name=s.color_name,
        rgba=s.rgba,
        brand=s.brand,
        label_weight=s.label_weight,
        core_weight=s.core_weight,
        core_weight_catalog_id=s.core_weight_catalog_id,
        weight_used=s.weight_used,
        weight_used_baseline=s.weight_used_baseline,
        slicer_filament=s.slicer_filament,
        slicer_filament_name=s.slicer_filament_name,
        filament_family_id=s.filament_family_id,
        nozzle_temp_min=s.nozzle_temp_min,
        nozzle_temp_max=s.nozzle_temp_max,
        note=s.note,
        added_full=s.added_full,
        tag_uid=s.tag_uid,
        tray_uuid=s.tray_uuid,
        data_origin=s.data_origin,
        tag_type=s.tag_type,
        cost_per_kg=s.cost_per_kg,
        purchase_date=s.purchase_date,
        last_used=s.last_used,
        last_dried_at=s.last_dried_at,
        last_dried_temp=s.last_dried_temp,
        last_dried_hours=s.last_dried_hours,
        encode_time=s.encode_time,
        filament_diameter=s.filament_diameter,
        lot=s.lot,
        weight_locked=s.weight_locked,
        last_scale_weight=s.last_scale_weight,
        last_weighed_at=s.last_weighed_at,
        extra_colors=s.extra_colors,
        effect_type=s.effect_type,
        category=s.category,
        low_stock_threshold_pct=s.low_stock_threshold_pct,
        storage_location=s.storage_location,
        location_id=s.location_id,
        purchase_location=s.purchase_location,
        material_number=s.material_number,
        archived_at=s.archived_at,
        created_at=s.created_at,
        updated_at=s.updated_at,
        k_profile_count=k_profile_count_override if k_profile_count_override is not None else len(visible_k_profiles),
        k_profiles=(
            [SpoolKProfileResponse.model_validate(kp) for kp in visible_k_profiles] if include_k_profiles else None
        ),
    )


class SpoolGroupItem(BaseModel):
    """One row of the grouped list mode (``group_similar=true``, task 3): the
    6-column group key + membership + the min(id) member as representative
    (slim list projection — same ``SpoolListItem`` the flat paged mode
    returns). The text key fields carry the COALESCED key value (``''`` where
    the underlying column is NULL — the client key's ``|| ''`` fold).

    ⚠️ No ``lot``: it stopped being a key on 2026-09-07 (an operator numbering
    each spool's lot individually got one group per spool), so a group may span
    lots and has no single one to report. The representative still carries its
    own.

    ⚠️ Members may be started (2026-09-10 — only a spool loaded in a printer
    stays out of a group), so their remaining weights differ:
    ``remaining_total`` and ``weight_used_total`` are the real sums over the
    members, and a client must use them for the header figure rather than
    multiply the representative's by ``group_count``."""

    material: str
    subtype: str
    brand: str
    color_name: str
    rgba: str
    label_weight: int
    group_count: int
    ids: list[int]
    remaining_total: float
    weight_used_total: float
    core_weight_total: int
    scale_weight_total: int | None
    representative: SpoolListItem


class SpoolGroupPage(BaseModel):
    items: list[SpoolGroupItem]
    meta: PaginationMeta


@router.get("/spools", response_model=None)
async def list_spools(
    request: Request,
    include_archived: bool = False,
    archived: str | None = Query(None, description="'active' or 'archived' – paged mode only"),
    usage: str | None = Query(None, description="'used', 'new', or 'lowstock'"),
    material: str | None = Query(None),
    brand: str | None = Query(None),
    colors: list[str] = Query(
        default_factory=list,
        description="Raw color_name values (resolved-name matching stays client-side – see facets, task 2)",
    ),
    color_rgbas: list[str] = Query(default_factory=list, description="Raw rgba values, paired with a NULL color_name"),
    category: str | None = Query(None, description="Exact match, or '__none__' for uncategorised"),
    material_number: str | None = Query(None, description="Exact match, or '__none__' for spools without one"),
    catalog_id: int | None = Query(None),
    location_id: str | None = Query(
        None,
        # A stale/hand-edited deep-link is exactly the shape this endpoint
        # bakes into a shareable URL, so this must never be a 500 — see
        # _LOCATION_ID_PATTERN's comment (review finding 3).
        pattern=_LOCATION_ID_PATTERN,
        description="Location id, or '__none__' for no location",
    ),
    stock: str | None = Query(None, description="'stock' or 'configured'"),
    assigned: str | None = Query(None, description="'assigned' or 'unassigned'"),
    q: str | None = Query(
        None, description="Tokenised match over brand/material/color_name/subtype/note/slicer_filament_name"
    ),
    sort_by: str | None = Query(
        None,
        description=(
            "<column>_asc|_desc – see inventory_service._spool_sort_columns plus "
            "the special-cased 'display_name', 'location', 'temperature', "
            "'humidity' and 'battery' keys. Condition sorts require "
            "smart_sensors:read. Omitted keeps "
            "the legacy material/brand/color_name ordering."
        ),
    ),
    page: int | None = Query(None, ge=1, description="Omit entirely for the legacy flat-array response"),
    per_page: int = Query(50, ge=1, le=200),
    all: bool = Query(False, description="With page set, skip pagination and return every matching row"),
    group_similar: bool = Query(
        False,
        description=(
            "Paged mode only: rows become GROUPS of similar spools "
            "(material|subtype|brand|color_name|rgba|label_weight) – "
            "see SpoolGroupItem. Requires page; restricts sort_by to the "
            "supported group identity, representative and weight sorts (400 otherwise)."
        ),
    ),
    include_k_profiles: bool = Query(
        False,
        description=(
            "Paged mode only: serialize the full k_profiles array on each "
            "row (and on grouped representatives) instead of null – the "
            "cards-view opt-in (task 4). Serialization-only: the rows are "
            "eager-loaded either way."
        ),
    ),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[SpoolResponse] | SpoolListPage | SpoolGroupPage:
    """List spools.

    Server-driven list (task 1, 2026-08-29 — mirrors ``ArchiveService.
    list_archives`` / the library file list): every filter param feeds
    ``inventory_service.build_spool_filters``, the SAME list driving both the
    page query and ``meta.total``. ``page`` is the compat switch — omit it
    (and every param below except ``include_archived``) and the response
    stays today's flat ``list[SpoolResponse]`` (full shape, ``k_profiles``
    included) — every existing caller (4 other frontend components, the
    Cloud Link remote op) depends on exactly that shape and never sends
    ``page``. Pass ``page`` and the response becomes
    ``{"items": [...], "meta": {total, current_page, per_page, last_page}}``
    of the slimmer ``SpoolListItem`` (see its docstring for what's dropped).

    ⚠️ **``include_archived`` is read ONLY on the legacy (no-``page``) branch —
    the paged branch ignores it entirely and relies on the new ``archived``
    param instead.** The deleted client's Active/Archived tab was strictly
    binary (never both at once); omitting ``archived`` in paged mode is,
    correctly per this endpoint's general "omit a param, get no filter for
    that dimension" contract, "show both" — not "active only" like the old
    default. A caller migrating to the paged mode (Task 4) must always send
    ``archived=active`` or ``archived=archived`` explicitly; sending
    ``page=1&include_archived=false`` and expecting the archived rows to stay
    hidden is a silent no-op (review finding 6).

    **Grouped mode (task 3):** ``group_similar=true`` (paged mode only —
    without ``page`` it's a 400, never a silent flat-shaped answer) makes the
    rows ``SpoolGroupItem`` GROUPS under the SAME filters: filters first,
    then grouping, then pagination over GROUPS — ``meta.total`` counts
    groups. Only assigned spools stay singletons; started shelf spools can
    merge — see ``inventory_service._spool_group_key_exprs``. ``sort_by``
    accepts group identity fields, representative id/lot/purchase date/location,
    and group label/net/remaining totals; unsupported keys return 400 rather
    than the flat mode's permissive fallback.
    """
    if page is None:
        if group_similar:
            raise HTTPException(
                status_code=400,
                detail="group_similar requires the paged mode – send page (grouped rows only exist in the envelope)",
            )
        spools = await inventory_service.list_spools(db, include_archived=include_archived)
        return [SpoolResponse.model_validate(s) for s in spools]

    if group_similar:
        # Fail fast, before any DB work — the service re-checks for direct
        # callers (same defense-in-depth as build_spool_filters' ValueError
        # contract on location_id).
        try:
            inventory_service.assert_group_sort_supported(sort_by)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    filters = await inventory_service.build_spool_filters(
        db,
        archived=archived,
        usage=usage,
        material=material,
        brand=brand,
        colors=colors or None,
        color_rgbas=color_rgbas or None,
        category=category,
        material_number=material_number,
        catalog_id=catalog_id,
        location_id=location_id,
        stock=stock,
        assigned=assigned,
        q=q,
    )

    offset, limit = (0, None) if all else ((page - 1) * per_page, per_page)

    # Which printers are retired — so a K-profile left behind on one is not
    # offered as if it were still a choice (see ``_spool_to_list_item``). One
    # scalar query for the whole page, not one per spool.
    archived_printer_ids = set((await db.execute(select(Printer.id).where(Printer.archived.is_(True)))).scalars().all())

    if group_similar:
        total = await inventory_service.count_spool_groups(db, filters=filters)
        groups = await inventory_service.list_spool_groups(
            db, filters=filters, sort_by=sort_by, limit=limit, offset=offset
        )
        return SpoolGroupPage(
            items=[
                SpoolGroupItem(
                    material=g["material"],
                    subtype=g["subtype"],
                    brand=g["brand"],
                    color_name=g["color_name"],
                    rgba=g["rgba"],
                    label_weight=g["label_weight"],
                    group_count=g["group_count"],
                    ids=g["ids"],
                    remaining_total=g["remaining_total"],
                    weight_used_total=g["weight_used_total"],
                    core_weight_total=g["core_weight_total"],
                    scale_weight_total=g["scale_weight_total"],
                    representative=_spool_to_list_item(
                        g["representative"],
                        include_k_profiles=include_k_profiles,
                        archived_printer_ids=archived_printer_ids,
                    ),
                )
                for g in groups
            ],
            meta=PaginationMeta(
                total=total,
                current_page=1 if all else page,
                per_page=(total or 1) if all else per_page,
                last_page=1 if all else max(1, math.ceil(total / per_page)),
            ),
        )

    condition_values = None
    sort_key, _, sort_direction = (sort_by or "").rpartition("_")
    if sort_key in {"temperature", "humidity", "battery"} and sort_direction in {"asc", "desc"}:
        # Storage readings are a separate permission domain. A printer-scoped
        # key cannot inspect storage at all, even indirectly through ordering.
        if request_key_listed(request):
            raise HTTPException(403, "A printer-scoped API key cannot sort storage conditions")
        authorization = request.headers.get("authorization", "")
        bearer = authorization.split(" ", 1)[1] if authorization.lower().startswith("bearer ") else None
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=bearer) if bearer else None
        await require_permission(Permission.SMART_SENSORS_READ)(
            request, credentials=credentials, x_api_key=request.headers.get("x-api-key")
        )
        from backend.app.services.storage_condition_sort import current_condition_values

        condition_values = await current_condition_values(db, request, sort_key)

    total = await inventory_service.count_spools(db, filters=filters)
    spools = await inventory_service.list_spools(
        db,
        filters=filters,
        sort_by=sort_by,
        condition_values=condition_values,
        limit=limit,
        offset=offset,
        default_order=None if sort_by else await inventory_service.spool_default_order(db),
    )

    last_page = 1 if all else max(1, math.ceil(total / per_page))
    return SpoolListPage(
        items=[
            _spool_to_list_item(s, include_k_profiles=include_k_profiles, archived_printer_ids=archived_printer_ids)
            for s in spools
        ],
        meta=PaginationMeta(
            total=total,
            current_page=1 if all else page,
            per_page=(total or 1) if all else per_page,
            last_page=last_page,
        ),
    )


# ── Ids + facets — server-driven selection feeds (task 2, 2026-08-29) ────────
# Declared (like /spools/export below) before the dynamic `/spools/{spool_id}`
# route so the literal `ids` / `facets` segments match here instead of being
# parsed as an int id.


class SpoolIdsResponse(BaseModel):
    ids: list[int]


class SpoolColorFacet(BaseModel):
    color_name: str | None
    rgba: str | None


class SpoolFacetsResponse(BaseModel):
    materials: list[str]
    brands: list[str]
    categories: list[str]
    material_numbers: list[str]
    catalog_ids: list[int]
    colors: list[SpoolColorFacet]


@router.get("/spools/ids", response_model=SpoolIdsResponse)
async def list_spool_ids(
    archived: str | None = Query(None, description="'active' or 'archived'"),
    usage: str | None = Query(None, description="'used', 'new', or 'lowstock'"),
    material: str | None = Query(None),
    brand: str | None = Query(None),
    colors: list[str] = Query(default_factory=list, description="Raw color_name values"),
    color_rgbas: list[str] = Query(default_factory=list, description="Raw rgba values, paired with a NULL color_name"),
    category: str | None = Query(None, description="Exact match, or '__none__' for uncategorised"),
    material_number: str | None = Query(None, description="Exact match, or '__none__' for spools without one"),
    catalog_id: int | None = Query(None),
    location_id: str | None = Query(
        None,
        pattern=_LOCATION_ID_PATTERN,
        description="Location id, or '__none__' for no location",
    ),
    stock: str | None = Query(None, description="'stock' or 'configured'"),
    assigned: str | None = Query(None, description="'assigned' or 'unassigned'"),
    q: str | None = Query(
        None, description="Tokenised match over brand/material/color_name/subtype/note/slicer_filament_name"
    ),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> SpoolIdsResponse:
    """The ids of every spool matching the given filters — the "Select all N
    matching the filter" feed (spec §3.4).

    Takes the SAME filter + ``q`` params as the paged ``GET /spools`` (both
    feed ``inventory_service.build_spool_filters``, so the id set is exactly
    the rows the list shows), no paging/sort. The client materializes the
    answer into an explicit selection id set — bulk actions stay
    selection-scoped, never filter-scoped (the CLAUDE.md invariant). Refuses
    with 400 when more than ``_SPOOL_IDS_CAP`` rows match.
    """
    filters = await inventory_service.build_spool_filters(
        db,
        archived=archived,
        usage=usage,
        material=material,
        brand=brand,
        colors=colors or None,
        color_rgbas=color_rgbas or None,
        category=category,
        material_number=material_number,
        catalog_id=catalog_id,
        location_id=location_id,
        stock=stock,
        assigned=assigned,
        q=q,
    )
    ids = await inventory_service.list_spool_ids(db, filters=filters, limit=_SPOOL_IDS_CAP + 1)
    if len(ids) > _SPOOL_IDS_CAP:
        raise HTTPException(
            status_code=400,
            detail=f"More than {_SPOOL_IDS_CAP} spools match – narrow the filter before selecting all",
        )
    return SpoolIdsResponse(ids=ids)


@router.get("/spools/facets", response_model=SpoolFacetsResponse)
async def spool_facets(
    archived: str | None = Query(None, description="'active' or 'archived' – scope the facets to one tab"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> SpoolFacetsResponse:
    """Distinct filter-dropdown values under the active archived tab (spec
    §3.6) — the server-driven replacement for deriving dropdown options from
    the full client-side array.

    Carries ONLY the dimensions with no existing source: materials, brands,
    categories, used catalog ids, and RAW ``(color_name, rgba)`` pairs (the
    client resolves and groups those by display name — the colour catalog
    lives client-side in ``ColorCatalogProvider``). Locations deliberately
    absent: the dropdown already reads ``GET /inventory/locations``.
    """
    filters = await inventory_service.build_spool_filters(db, archived=archived)
    facets = await inventory_service.spool_facets(db, filters=filters)
    return SpoolFacetsResponse(**facets)


class SpoolFamilyColor(BaseModel):
    hex_color: str
    color_name: str


@router.get("/preset-nozzle-range", response_model=PresetNozzleRangeResponse)
async def get_preset_nozzle_range(
    slicer_filament: str = Query(..., min_length=1, max_length=200),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.INVENTORY_READ),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
) -> PresetNozzleRangeResponse:
    """The nozzle temperature range of the filament ``slicer_filament`` names (upstream #3769).

    The spool dialog fills its optional range in from this; nothing is stored.
    A filament that is unknown, states no range or whose presets disagree
    answers empty values, never an error. The caller's own cloud mirrors count
    only when they may use the cloud, as when they assign a spool; an API key
    asks for its owner's, only with "Allow Cloud Access".
    """
    from backend.app.services.preset_nozzle_range import resolve_preset_nozzle_range

    owner = current_user or api_key_cloud_owner
    owner_user_id = owner.id if owner is not None and owner.has_permission(Permission.CLOUD_AUTH.value) else None
    found = await resolve_preset_nozzle_range(db, slicer_filament, owner_user_id=owner_user_id)
    if found is None:
        return PresetNozzleRangeResponse()
    return PresetNozzleRangeResponse(nozzle_temp_min=found.min, nozzle_temp_max=found.max, source=found.source)


@router.get("/spools/family-colors", response_model=list[SpoolFamilyColor])
async def spool_family_colors(
    filament_family_id: str,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[SpoolFamilyColor]:
    """Only the active, distinct local spool colours for one exact family ID."""
    # The old UI iterated the default spool ordering, then kept the first
    # colour name for each hex. Preserve that representative, not MIN(name).
    hex_color = func.upper(func.substr(Spool.rgba, 1, 6))
    ranked = (
        select(
            hex_color.label("hex_color"),
            Spool.color_name.label("color_name"),
            Spool.material.label("material"),
            Spool.brand.label("brand"),
            Spool.id.label("spool_id"),
            func.row_number()
            .over(
                partition_by=hex_color,
                order_by=(Spool.material, Spool.brand, Spool.color_name, Spool.id),
            )
            .label("rank"),
        )
        .where(
            Spool.archived_at.is_(None),
            Spool.filament_family_id == filament_family_id,
            Spool.rgba.isnot(None),
            func.length(Spool.rgba) > 0,
        )
        .subquery()
    )
    rows = await db.execute(
        select(ranked.c.hex_color, ranked.c.color_name)
        .where(ranked.c.rank == 1)
        .order_by(ranked.c.material, ranked.c.brand, ranked.c.color_name, ranked.c.spool_id)
    )
    return [SpoolFamilyColor(hex_color=f"#{color}", color_name=name or "") for color, name in rows.all()]


async def _picker_miss(
    db: AsyncSession, spool_id: int, *, printer_id: int, ams_id: int, tray_id: int
) -> SpoolPickerMiss:
    """Why the picker offers nothing for ``#<spool_id>`` — read after the miss."""
    spool = await db.get(Spool, spool_id) if spool_id <= 2**31 - 1 else None
    if spool is None:
        return SpoolPickerMiss(reason="not_found", spool_id=spool_id)
    if spool.archived_at is not None:
        return SpoolPickerMiss(reason="archived", spool_id=spool_id)
    rows = await db.execute(
        select(SpoolAssignment, Printer.name)
        .outerjoin(Printer, Printer.id == SpoolAssignment.printer_id)
        .where(SpoolAssignment.spool_id == spool_id)
        .order_by(SpoolAssignment.id)
    )
    held = rows.all()
    for assignment, printer_name in held:
        if (assignment.printer_id, assignment.ams_id, assignment.tray_id) != (printer_id, ams_id, tray_id):
            return SpoolPickerMiss(
                reason="other_slot",
                spool_id=spool_id,
                printer_id=assignment.printer_id,
                printer_name=printer_name,
                ams_id=assignment.ams_id,
                tray_id=assignment.tray_id,
            )
    return SpoolPickerMiss(reason="this_slot", spool_id=spool_id)


@router.get("/spools/picker", response_model=SpoolPickerPage)
async def spool_picker(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    tray_material: str = "",
    tray_profile: str = "",
    q: str = "",
    show_all: bool = False,
    replacing_spool_id: int | None = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> SpoolPickerPage:
    """Server-filtered local assignment picker; legacy spool list is unchanged."""
    filters = [Spool.archived_at.is_(None)]
    # ``#123`` asks for one spool by its number: the slot's material / profile
    # filter steps aside (the mismatch confirmation still asks on assign), the
    # other-slot and archived rules stay (upstream f652d3e0a).
    asked_id = inventory_service.exact_spool_id(q)
    if replacing_spool_id is not None:
        filters.append(Spool.id != replacing_spool_id)

    if not show_all:
        other_slot = (
            select(SpoolAssignment.id)
            .where(
                SpoolAssignment.spool_id == Spool.id,
                or_(
                    SpoolAssignment.printer_id != printer_id,
                    SpoolAssignment.ams_id != ams_id,
                    SpoolAssignment.tray_id != tray_id,
                ),
            )
            .exists()
        )
        filters.append(~other_slot)
        profile = tray_profile.split("@", 1)[0].strip().upper()
        material = tray_material.strip().upper()
        if (profile or material) and asked_id is None:
            spool_profile = func.upper(
                func.trim(
                    func.coalesce(func.nullif(func.trim(Spool.slicer_filament_name), ""), Spool.slicer_filament, "")
                )
            )
            spool_material = func.upper(func.trim(func.coalesce(Spool.material, "")))
            checks = [and_(spool_profile == "", spool_material == "")]
            if profile:
                # Match the old split('@')[0].trim() exactly, including any
                # number of spaces before the qualifier. The position
                # function is the only dialect-specific part of this read.
                at_pos = (
                    func.strpos(spool_profile, "@")
                    if db.get_bind().dialect.name == "postgresql"
                    else func.instr(spool_profile, "@")
                )
                checks.append(
                    case(
                        (at_pos > 0, func.trim(func.substr(spool_profile, 1, at_pos - 1))),
                        else_=spool_profile,
                    )
                    == profile
                )
            if material:
                checks.append(
                    and_(
                        spool_material != "",
                        or_(
                            spool_material == material,
                            spool_material.contains(material, autoescape=True),
                            literal(material).contains(spool_material),
                        ),
                    )
                )
            filters.append(or_(*checks))

    if q.strip():
        # The fields AND the composed name, as every spool search (audit D3) —
        # the composed name alone made what the picker could find depend on the
        # operator's template.
        filters.extend(inventory_service.spool_search_filters(q, await inventory_service.spool_display_template(db)))

    total = await inventory_service.count_spools(db, filters=filters)
    spools = await inventory_service.list_spools(
        db,
        filters=filters,
        limit=per_page,
        offset=(page - 1) * per_page,
        load_k_profiles=False,
        default_order=await inventory_service.spool_default_order(db),
    )
    profile_counts: dict[int, int] = {}
    if spools:
        rows = await db.execute(
            select(SpoolKProfile.spool_id, func.count(SpoolKProfile.id))
            .join(Printer, Printer.id == SpoolKProfile.printer_id)
            .where(SpoolKProfile.spool_id.in_([spool.id for spool in spools]), Printer.archived.is_(False))
            .group_by(SpoolKProfile.spool_id)
        )
        profile_counts = dict(rows.all())
    miss = None
    if asked_id is not None and total == 0:
        miss = await _picker_miss(db, asked_id, printer_id=printer_id, ams_id=ams_id, tray_id=tray_id)
    return SpoolPickerPage(
        items=[_spool_to_list_item(s, k_profile_count_override=profile_counts.get(s.id, 0)) for s in spools],
        meta=PaginationMeta(
            total=total,
            current_page=page,
            per_page=per_page,
            last_page=max(1, math.ceil(total / per_page)),
        ),
        miss=miss,
    )


@router.get("/stats", response_model=InventoryStatsResponse)
async def inventory_stats(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> InventoryStatsResponse:
    """The Inventory stats bar, aggregated in SQL (task 5, 2026-08-29).

    Retires the page's LAST full-table fetch: the five cards were computed by
    a client memo over an ``all=true`` feed of every spool. ``total_spools``
    rides along for the "Reset all usage" control, the second consumer of that
    same feed.

    Unfiltered on purpose — these are farm-wide figures, unaffected by the
    table's filters (the shipped memo read the whole feed too, never
    ``filteredSpools``).
    """
    return InventoryStatsResponse(**await inventory_service.inventory_stats(db))


@router.get("/stats/by-color", response_model=list[InventoryColorStat])
async def inventory_stock_by_color(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[InventoryColorStat]:
    """What is left of each colour, opened from the *By material* card (upstream #3284). Unfiltered, like the card."""
    return [InventoryColorStat(**row) for row in await inventory_service.stock_by_color(db)]


# ── CSV import / export (#1576) ──────────────────────────────────────────────
# Declared before the dynamic `/spools/{spool_id}` route below so the literal
# `export` / `import` segments match here instead of being parsed as an int id.
# Bounded read size for the CSV import body so a chunked upload with no
# Content-Length can't stream past the cap into memory before we notice.
_CSV_UPLOAD_CHUNK_BYTES = 64 * 1024


@router.get("/spools/export")
async def export_spools(
    req: Annotated[SpoolExportRequest, Query()],
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """Every spool matching the inventory-list filters, as CSV or Excel.

    The CSV is the importer's round-trip format; its locale knobs exist because
    a spreadsheet is usually the next stop (a European locale wants ``;`` cells
    and ``,`` decimals, Windows Excel needs the BOM to read UTF-8). Pagination
    is intentionally absent: an export is the complete matching set. A browser
    saves the file by a one-time link instead (``POST /inventory/spools/export/link``).
    """
    path, filename = await write_spool_export(db, req)
    return table_export.file_response(path, filename, req.format)


@router.post("/spools/export/link")
async def spool_export_link(
    request: Request,
    req: SpoolExportRequest,
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """A one-time URL the browser saves the export by — a browser session only (403 for an API key)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return await mint_export_link(
        request,
        kind="spool",
        door="/inventory/spools/export/dl",
        filename=f"bamdude_inventory_{stamp}.{req.format}",
        params=req.model_dump(),
        required_permissions=(Permission.INVENTORY_READ.value,),
    )


@router.get("/spools/export/dl/{grant}/{filename}")
async def spool_export_download(
    request: Request,
    grant: str,
    filename: str,
    redeemed: str | None = Depends(
        require_media_download_grant(
            export_grant_requirements("spool", (Permission.INVENTORY_READ.value,)), NativeDownloadFailure
        )
    ),
    db: AsyncSession = Depends(get_db),
):
    """The browser's native download of a spool export. One use; the grant names its parameters.

    The grant is the credential: it asks the person it names for
    ``inventory:read`` now, so a right lost since the link was made refuses it.
    """
    req = download_query(SpoolExportRequest, request)
    check_bound(redeemed, "spool", canonical_query(req.model_dump()))
    path, _name = await made_or_failed(lambda: write_spool_export(db, req), "spool")
    return table_export.file_response(path, filename, req.format)


@router.post("/spools/import", response_model=ImportPreview | ImportResult)
async def import_spools_csv(
    file: UploadFile = File(...),
    dry_run: bool = Query(False),
    encoding: Literal["auto", "utf-8", "windows-1251", "windows-1252"] = Query("auto"),
    delimiter: Literal["auto", "comma", "semicolon", "tab"] = Query("auto"),
    decimal: Literal["auto", "dot", "comma"] = Query("auto"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Import spools from a CSV file.

    With ``dry_run=true`` returns an ImportPreview (per-row valid/error/skipped,
    colours resolved) and writes nothing — the UI shows this before the user
    confirms. With ``dry_run=false`` it validates the same way and then persists
    only the valid rows in a single transaction (invalid rows are skipped, the
    user fixes the CSV and re-uploads), returning an ImportResult summary.
    """

    def _too_large() -> HTTPException:
        return HTTPException(
            status_code=413,
            detail={
                "code": "csv_import_too_large",
                "message": f"CSV file exceeds the {MAX_CSV_IMPORT_BYTES // (1024 * 1024)} MB limit.",
            },
        )

    # Reject by declared size first (fast path when Content-Length is set), then
    # read in bounded chunks and bail the moment the accumulated body crosses the
    # cap — file.size is None for chunked uploads, so the loop is what actually
    # keeps an oversized stream from filling memory.
    if file.size is not None and file.size > MAX_CSV_IMPORT_BYTES:
        raise _too_large()
    raw = bytearray()
    while chunk := await file.read(_CSV_UPLOAD_CHUNK_BYTES):
        raw.extend(chunk)
        if len(raw) > MAX_CSV_IMPORT_BYTES:
            raise _too_large()
    preview = await parse_and_validate(bytes(raw), db, encoding=encoding, delimiter=delimiter, decimal=decimal)

    if dry_run:
        return preview

    # The numbers a file keeps (C32) are decided again under the spool table's write
    # lock: the reads above end first, so SQLite's writer comes before the counters are read.
    await db.commit()
    await hold_spool_numbers(db)
    created = await persist_import(db, preview.rows)

    if created:
        await db.commit()
        await ws_manager.broadcast({"type": "inventory_changed"})

    # The rows are judged again under the lock (a tag linked meanwhile fails its row), so the
    # errors are counted from them, not from the preview's count.
    error_rows = [r for r in preview.rows if r.status == "error"]
    return ImportResult(
        created=created,
        skipped=preview.skipped_count,
        errors=len(error_rows),
        error_rows=error_rows,
    )


@router.get("/spools/by-tag", response_model=SpoolResponse)
async def lookup_spool_by_tag(
    tray_uuid: str | None = None,
    tag_uid: str | None = None,
    include_archived: bool = False,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_READ, Permission.INVENTORY_UPDATE),
):
    """Find a single spool by its NFC ``tray_uuid`` and/or ``tag_uid``.

    Lets NFC inventory integrations dedupe a scan without listing the whole
    inventory. ``tray_uuid`` is the primary identifier; ``tag_uid`` is the
    fallback. At least one must be supplied. Returns 404 when nothing matches.

    Accepts ``inventory:read`` OR ``inventory:update`` so a Manage-Inventory API
    key (``inventory:update``) can read a spool back without widening the global
    read scope (upstream Bambuddy #1663). Declared before ``/spools/{spool_id}``
    so the literal path isn't captured by the integer param route.

    A ``tray_uuid`` no Bambu tag can carry (``is_bambu_tray_uuid``, upstream
    12e543b1b) matches nothing: the lookup goes by ``tag_uid`` alone.
    """
    normalized_tray_uuid = normalize_tray_uuid(tray_uuid) or None
    normalized_tag_uid = normalize_tag_uid(tag_uid) or None
    if not normalized_tray_uuid and not normalized_tag_uid:
        raise HTTPException(400, "Provide tray_uuid and/or tag_uid")
    if normalized_tray_uuid and not is_bambu_tray_uuid(normalized_tray_uuid):
        logger.warning("Tag lookup: tray_uuid %s is not a Bambu tray UUID; matching by tag_uid", normalized_tray_uuid)
        normalized_tray_uuid = None
    base_query = select(Spool).options(selectinload(Spool.k_profiles))
    if not include_archived:
        base_query = base_query.where(Spool.archived_at.is_(None))
    for column, value in ((Spool.tray_uuid, normalized_tray_uuid), (Spool.tag_uid, normalized_tag_uid)):
        if not value:
            continue
        result = await db.execute(base_query.where(func.upper(column) == value).order_by(Spool.id))
        spool = result.scalars().first()
        if spool:
            return spool
    raise HTTPException(404, "Spool not found")


@router.get("/spools/auto-stock-groups", response_model=list[AvailableStockSpoolGroup])
async def auto_stock_groups(
    db: AsyncSession = Depends(get_db),
    _=RequirePermission(Permission.INVENTORY_READ),
):
    from backend.app.services.auto_stock_spool import available_groups

    return await available_groups(db)


def _spool_label_changed() -> HTTPException:
    return HTTPException(
        409,
        detail={
            "error": "spool_label_changed",
            "message": "This label no longer matches an active spool.",
        },
    )


async def _guard_spool_label(db: AsyncSession, spool_id: int, label_key: str) -> None:
    try:
        await lock_spool_for_label(db, spool_id, label_key)
    except SpoolLabelChangedError:
        raise _spool_label_changed() from None


@router.get("/spools/{spool_id}", response_model=SpoolResponse)
async def get_spool(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
    label_key: Annotated[str | None, Query(pattern=LABEL_KEY_PATTERN)] = None,
):
    """Get a single spool with k_profiles."""
    if label_key is not None:
        await _refuse_in_spoolman_mode(db)
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    spool = result.scalar_one_or_none()
    if label_key is not None and (
        spool is None or spool.archived_at or not matches_label_key(spool_id, spool.label_identity, label_key)
    ):
        raise _spool_label_changed()
    if not spool:
        raise HTTPException(404, "Spool not found")
    return spool


@router.post("/spools", response_model=SpoolResponse)
async def create_spool(
    spool_data: SpoolCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Create a new spool."""
    try:
        payload = await prepare_internal_spool_payload(db, spool_data.model_dump(), set(spool_data.model_fields_set))
        inventory_service.lock_entered_weight(payload, set(spool_data.model_fields_set))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _derive_family_from_slicer(db, payload)
    await _validate_family_id(db, payload.get("filament_family_id"))
    await inventory_service.inherit_material_number(db, payload)
    spool = Spool(**payload)
    db.add(spool)
    await db.commit()
    await db.refresh(spool)
    await _safe_autolink(db, spool)
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool.id))
    return result.scalar_one()


@router.post("/spools/bulk", response_model=list[SpoolResponse])
async def bulk_create_spools(
    data: SpoolBulkCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Create multiple identical spools.

    With ``auto_increment_lot=True`` the per-row ``lot`` column is
    sequenced from the template's ``lot`` value (the number the user
    entered) instead of copying it unchanged — e.g. a bundle starting at
    lot 5 gets 5, 6, 7. Falls back to starting at 1 when no lot was given,
    so a purchase bundle gets sequential lot numbers in one submit.
    """
    spools = []
    try:
        template = await prepare_internal_spool_payload(db, data.spool.model_dump(), set(data.spool.model_fields_set))
        inventory_service.lock_entered_weight(template, set(data.spool.model_fields_set))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _derive_family_from_slicer(db, template)
    await _validate_family_id(db, template.get("filament_family_id"))
    await inventory_service.inherit_material_number(db, template)
    base_lot = template.get("lot")
    start_lot = base_lot if isinstance(base_lot, int) and base_lot > 0 else 1
    for i in range(data.quantity):
        values = dict(template)
        if data.auto_increment_lot:
            values["lot"] = start_lot + i
        spool = Spool(**values)
        db.add(spool)
        spools.append(spool)
    await db.commit()
    for spool in spools:
        await _safe_autolink(db, spool)
    ids = [s.id for s in spools]
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id.in_(ids)))
    return list(result.scalars().all())


@router.patch("/spools/bulk-update", response_model=list[SpoolResponse])
async def bulk_update_spools(
    data: SpoolBulkUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Apply the same partial field set to many spools at once.

    Only fields the caller explicitly sent are written (others are left as-is
    per spool). Usage and per-physical-spool identity columns are never
    bulk-set: consumed weight stays per-spool, and an RFID UID can't be copied
    across spools. Declared before ``/spools/{spool_id}`` so the literal path
    isn't captured by the int ``spool_id`` matcher.
    """
    update_data = data.fields.model_dump(exclude_unset=True)
    # The one thing a bulk edit may do to the weight lock is release it, for the selected spools: a lock
    # is set by weighing ONE spool, never handed out to a selection.
    unlock_weight = update_data.get("weight_locked") is False
    for protected in ("weight_used", "weight_used_baseline", "weight_locked", "tag_uid", "tray_uuid"):
        update_data.pop(protected, None)
    if unlock_weight:
        update_data["weight_locked"] = False
    if not update_data:
        raise HTTPException(400, "No editable fields provided")
    # Resolve location_id / storage_location into the FK-alongside-free-text
    # pair (upstream #1505). A free-text bulk edit creates/links the catalog
    # row; location_id wins when both are present.
    try:
        update_data = await prepare_internal_spool_payload(db, update_data, set(data.fields.model_fields_set))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Same rule as the per-spool PATCH: a drying date set by hand is not the
    # AMS cycle the temperature and hours describe.
    if "last_dried_at" in update_data:
        update_data["last_dried_temp"] = None
        update_data["last_dried_hours"] = None

    result = await db.execute(select(Spool).where(Spool.id.in_(data.spool_ids)))
    spools = list(result.scalars().all())
    if not spools:
        raise HTTPException(404, "No spools found")

    await _derive_family_from_slicer(db, update_data)
    await _validate_family_id(db, update_data.get("filament_family_id"))
    for spool in spools:
        for field, value in update_data.items():
            setattr(spool, field, value)
    await db.commit()

    if "filament_family_id" in update_data or "slicer_filament" in update_data:
        for spool in spools:
            await _safe_autolink(db, spool)

    ids = [s.id for s in spools]
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id.in_(ids)))
    return list(result.scalars().all())


async def spool_delete_blockers(db: AsyncSession, spool_ids: list[int]) -> dict[int, list[str]]:
    """Why each of these spools may not be hard-deleted: ``{spool_id: [reason, ...]}``.

    A spool that anything names is archived, never deleted (owner decision Р6).
    Deleting one took its usage history along on PostgreSQL (the forecast lost
    that consumption, a print's cost fell back to an estimate) and left orphans
    on SQLite — where the next spool created takes ``max(id) + 1``: delete the
    newest spool mid-print, create another, and the running print, which froze
    that id in its session and journal, is charged to a spool that was never in
    the slot. Reasons:

    * ``usage_history`` — it has booked usage;
    * ``assigned`` — it sits in a slot;
    * ``print_session`` — a running print's session names it (in memory, or the
      saved row a restart restores it from);
    * ``open_print`` — a journal event of a print that is still printing names it.

    A read; the tracker's own tables are not touched.
    """
    from backend.app.models.active_print_session import ActivePrintSession
    from backend.app.models.archive import PrintArchive
    from backend.app.models.print_usage_event import PrintUsageEvent
    from backend.app.models.spool_usage_history import SpoolUsageHistory
    from backend.app.services import usage_tracker

    wanted = set(spool_ids)
    blockers: dict[int, list[str]] = {}
    if not wanted:
        return blockers

    def block(spool_id, reason: str) -> None:
        if spool_id in wanted and reason not in blockers.setdefault(spool_id, []):
            blockers[spool_id].append(reason)

    for spool_id in (
        await db.execute(select(SpoolUsageHistory.spool_id).where(SpoolUsageHistory.spool_id.in_(wanted)).distinct())
    ).scalars():
        block(spool_id, "usage_history")
    for spool_id in (
        await db.execute(select(SpoolAssignment.spool_id).where(SpoolAssignment.spool_id.in_(wanted)).distinct())
    ).scalars():
        block(spool_id, "assigned")
    for session in list(usage_tracker._active_sessions.values()):
        for spool_id in (getattr(session, "spool_assignments", None) or {}).values():
            block(spool_id, "print_session")
    for saved in (await db.execute(select(ActivePrintSession.spool_assignments))).scalars():
        for spool_id in (saved or {}).values() if isinstance(saved, dict) else ():
            block(spool_id, "print_session")
    for spool_id in (
        await db.execute(
            select(PrintUsageEvent.spool_id)
            .join(PrintArchive, PrintArchive.id == PrintUsageEvent.archive_id)
            .where(PrintUsageEvent.spool_id.in_(wanted), PrintArchive.status == "printing")
            .distinct()
        )
    ).scalars():
        block(spool_id, "open_print")
    return blockers


@router.post("/spools/bulk-delete")
async def bulk_delete_spools(
    data: SpoolBulkIds,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Hard-delete every listed spool.

    Ids that no longer exist are reported in ``not_found`` rather than failing
    the batch — another tab may have deleted one between the click and the
    request, and aborting would leave the rest of the user's selection
    untouched with no indication of how far it got. Declared before
    ``/spools/{spool_id}`` so the literal path isn't captured by the int
    matcher.

    A spool that has been used or is in use is not deleted (see
    :func:`spool_delete_blockers`): it is reported in ``refused`` — archive it
    instead — and the rest of the selection goes through.
    """
    result = await db.execute(select(Spool).where(Spool.id.in_(data.spool_ids)))
    spools = list(result.scalars().all())
    found_ids = {s.id for s in spools}
    not_found = [i for i in data.spool_ids if i not in found_ids]

    blockers = await spool_delete_blockers(db, sorted(found_ids))
    deletable = [spool for spool in spools if spool.id not in blockers]
    from backend.app.services import threedfp_links

    await threedfp_links.delete_for_spools(db, [spool.id for spool in deletable])
    for spool in deletable:
        await db.delete(spool)
    await db.commit()

    # One broadcast for the whole batch, not one per row: the table refreshes
    # on a single re-fetch instead of N.
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"deleted": len(deletable), "not_found": not_found, "refused": sorted(blockers)}


@router.post("/spools/bulk-archive")
async def bulk_archive_spools(
    data: SpoolBulkIds,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Soft-archive every listed spool (sets ``archived_at``).

    Already-archived spools are left alone and counted separately so the UI can
    tell "nothing to do" apart from "that row is gone".
    """
    from contextlib import AsyncExitStack
    from datetime import datetime, timezone

    from backend.app.main import _get_ams_assignment_lock
    from backend.app.services import spool_single_slot

    result = await db.execute(select(Spool).where(Spool.id.in_(data.spool_ids)))
    spools = list(result.scalars().all())
    found_ids = {s.id for s in spools}
    not_found = [i for i in data.spool_ids if i not in found_ids]

    # An archived spool leaves its slots (see ``archive_spool``). A spool whose
    # slot feeds a running print is not archived: it is reported in ``refused``
    # and the rest of the selection goes through, as bulk-delete does.
    lock_ids: set[int] = set()
    for spool in spools:
        lock_ids |= await spool_single_slot.printers_holding(db, spool_id=spool.id, keep=spool_single_slot.NOWHERE)

    now = datetime.now(timezone.utc)
    archived: list[int] = []
    already: list[int] = []
    refused: list[int] = []
    vacated: list[spool_single_slot.Slot] = []
    async with AsyncExitStack() as locks:
        for printer_id in sorted(lock_ids):
            await locks.enter_async_context(_get_ams_assignment_lock(printer_id))
        for spool in spools:
            if spool.archived_at is not None:
                already.append(spool.id)
                continue
            try:
                released = await spool_single_slot.release_every_slot(db, spool_id=spool.id, locked=lock_ids)
            except spool_single_slot.SpoolFeedsPrint:
                refused.append(spool.id)
                continue
            vacated += released.vacated
            spool.archived_at = now
            archived.append(spool.id)
        await db.commit()

    await spool_single_slot.announce(vacated)
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {
        "archived": len(archived),
        "already_archived": len(already),
        "not_found": not_found,
        "refused": sorted(refused),
    }


@router.post("/spools/bulk-restore")
async def bulk_restore_spools(
    data: SpoolBulkIds,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Un-archive every listed spool — the symmetric inverse of bulk-archive."""
    result = await db.execute(select(Spool).where(Spool.id.in_(data.spool_ids)))
    spools = list(result.scalars().all())
    found_ids = {s.id for s in spools}
    not_found = [i for i in data.spool_ids if i not in found_ids]

    restored: list[int] = []
    already: list[int] = []
    for spool in spools:
        if spool.archived_at is None:
            already.append(spool.id)
            continue
        spool.archived_at = None
        restored.append(spool.id)
    await db.commit()

    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"restored": len(restored), "already_active": len(already), "not_found": not_found}


@router.patch("/spools/{spool_id}", response_model=SpoolResponse)
async def update_spool(
    spool_id: int,
    spool_data: SpoolUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
    label_key: Annotated[str | None, Query(pattern=LABEL_KEY_PATTERN)] = None,
):
    """Update a spool."""
    try:
        if label_key is not None:
            await _refuse_in_spoolman_mode(db)
            await _guard_spool_label(db, spool_id, label_key)
        return await inventory_service.update_spool(db, spool_id, spool_data)
    except inventory_service.SpoolNotFoundError:
        raise HTTPException(404, "Spool not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/spools/{spool_id}/relink-kprofiles")
async def relink_spool_kprofiles(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Manually re-run K-profile auto-linking for one spool."""
    from backend.app.services.kprofile_autolink import autolink_spool

    result = await db.execute(select(Spool).where(Spool.id == spool_id))
    spool = result.scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")
    count = await autolink_spool(db=db, spool=spool)
    await db.commit()
    return {"status": "ok", "linked": count}


@router.delete("/spools/{spool_id}")
async def delete_spool(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Hard delete a spool that nothing names; a used or in-use one is archived instead (409)."""
    result = await db.execute(select(Spool).where(Spool.id == spool_id))
    spool = result.scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")

    reasons = (await spool_delete_blockers(db, [spool_id])).get(spool_id)
    if reasons:
        raise HTTPException(
            409,
            detail={
                "error": "spool_in_use",
                "message": "This spool has usage history or is in use and cannot be deleted; archive it instead",
                "reasons": reasons,
            },
        )

    from backend.app.services import threedfp_links

    await threedfp_links.delete_for_spools(db, [spool_id])
    await db.delete(spool)
    await db.commit()
    # The single delete announced nothing: other tabs kept the spool in their lists.
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"status": "deleted"}


@router.post("/spools/{spool_id}/archive", response_model=SpoolResponse)
async def archive_spool(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Soft-delete a spool by setting archived_at; it leaves the slots it sat in.

    An archived spool that kept its slot row was charged for the next print from
    that slot and stayed on the printer card, and nothing could remove the row:
    delete answers "archive it instead" for an assigned spool, and the assign
    picker refuses an archived one (upstream 23d04c864). The row goes through the
    single-slot rule's writer, under the printers' assignment locks, and a spool
    whose slot feeds a running print is not archived at all (409) — the same
    rule a move obeys.
    """
    from contextlib import AsyncExitStack
    from datetime import datetime, timezone

    from backend.app.main import _get_ams_assignment_lock
    from backend.app.services import spool_single_slot

    lock_ids = sorted(await spool_single_slot.printers_holding(db, spool_id=spool_id, keep=spool_single_slot.NOWHERE))
    async with AsyncExitStack() as locks:
        for printer_id in lock_ids:
            await locks.enter_async_context(_get_ams_assignment_lock(printer_id))
        result = await db.execute(select(Spool).where(Spool.id == spool_id))
        spool = result.scalar_one_or_none()
        if not spool:
            raise HTTPException(404, "Spool not found")
        try:
            released = await spool_single_slot.release_every_slot(db, spool_id=spool_id, locked=set(lock_ids))
        except spool_single_slot.SpoolFeedsPrint as feeding:
            await db.rollback()
            raise spool_single_slot.archive_refusal(feeding) from feeding
        spool.archived_at = datetime.now(timezone.utc)
        await db.commit()

    await spool_single_slot.announce(released.vacated)
    # The single archive announced nothing: other tabs kept the spool as active.
    await ws_manager.broadcast({"type": "inventory_changed"})
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    return result.scalar_one()


@router.post("/spools/{spool_id}/restore", response_model=SpoolResponse)
async def restore_spool(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Restore an archived spool."""
    result = await db.execute(select(Spool).where(Spool.id == spool_id))
    spool = result.scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")

    spool.archived_at = None
    await db.commit()
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    return result.scalar_one()


@router.post("/spools/{spool_id}/reset-consumed-counter", response_model=SpoolResponse)
async def reset_spool_consumed_counter(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Zero the displayed "Total Consumed" counter without touching remaining.

    Renamed from ``/reset-usage`` (#1644): the old name implied it would drop
    ``weight_used`` to 0, but it only stamps the baseline so the "Total Consumed"
    widget reads 0 going forward — ``weight_used`` (and remaining) are unchanged.

    Stamps ``weight_used_baseline = weight_used`` so the Inventory page's
    ``max(0, weight_used - baseline)`` display reads 0, while
    ``label_weight - weight_used`` (remaining) is unchanged. ``weight_locked``
    is also left alone — the spool keeps receiving AMS auto-sync updates
    from the next print onward. Mirrors Spoolman's split between
    ``used_weight`` and ``remaining_weight`` (upstream Bambuddy #1390).
    """
    result = await db.execute(select(Spool).where(Spool.id == spool_id))
    spool = result.scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")

    spool.weight_used_baseline = spool.weight_used or 0
    await db.commit()
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    await ws_manager.broadcast({"type": "inventory_changed"})
    return result.scalar_one()


@router.post("/spools/reset-consumed-counter-bulk")
async def bulk_reset_spool_consumed_counter(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Bulk-stamp ``baseline = weight_used`` across the given spool IDs.

    Caller passes an explicit list of IDs — no "reset all" shortcut, since
    a typo on a wildcard would wipe the entire inventory's tracking. Same
    semantics as the per-spool endpoint: remaining is preserved,
    ``weight_locked`` is left alone (upstream Bambuddy #1390).
    """
    spool_ids = payload.get("spool_ids")
    if not isinstance(spool_ids, list) or not spool_ids:
        raise HTTPException(400, "spool_ids must be a non-empty list")
    if not all(isinstance(sid, int) for sid in spool_ids):
        raise HTTPException(400, "spool_ids must contain integers")

    result = await db.execute(select(Spool).where(Spool.id.in_(spool_ids)))
    spools = list(result.scalars().all())
    for spool in spools:
        spool.weight_used_baseline = spool.weight_used or 0
    await db.commit()
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"reset": len(spools)}


# ── K-Profiles ───────────────────────────────────────────────────────────────


@router.get("/spools/{spool_id}/k-profiles", response_model=list[SpoolKProfileResponse])
async def list_k_profiles(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """List K-profiles for a spool."""
    result = await db.execute(select(SpoolKProfile).where(SpoolKProfile.spool_id == spool_id))
    return list(result.scalars().all())


def k_profile_links_to_keep(
    *,
    existing: list,
    payload_printer_ids: set[int],
    archived_printer_ids: set[int],
    connected_printer_ids: set[int],
) -> list:
    """Of a spool's existing K-profile links, the ones this save must NOT touch.

    ⚠️ **Silence is only a decision about printers the client could see.** The
    PA tab builds its payload from the printers it can offer — connected and
    not archived — so a full replace destroyed every other link: a profile on a
    printer that has since been archived, or one that merely happened to be
    offline while the dialog was open. Neither was ever presented, neither was
    ever unticked, and both were gone on the first save of that spool. On the
    reporting farm 896 of 2443 links sat in that position.

    A printer NAMED in the payload is spoken for regardless — the client
    clearly had an opinion about it, even if it dropped off the network between
    opening the dialog and the save landing.
    """
    spoken_for = payload_printer_ids | (connected_printer_ids - archived_printer_ids)
    return [link for link in existing if link.printer_id not in spoken_for]


@router.put("/spools/{spool_id}/k-profiles", response_model=list[SpoolKProfileResponse])
async def replace_k_profiles(
    spool_id: int,
    profiles: list[SpoolKProfileBase],
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
    label_key: Annotated[str | None, Query(pattern=LABEL_KEY_PATTERN)] = None,
):
    """Replace all K-profile links for a spool (batch save).

    Wire shape (``SpoolKProfileBase``) is unchanged for the PA tab. For each
    incoming entry the backend resolves the printer's live ``cali_idx`` →
    find-or-create a ``filament_calibration`` cache row → create the link.
    """
    if label_key is not None:
        await _refuse_in_spoolman_mode(db)
        await _guard_spool_label(db, spool_id, label_key)
    if not (await db.execute(select(Spool).where(Spool.id == spool_id))).scalar_one_or_none():
        raise HTTPException(404, "Spool not found")

    from backend.app.services.printer_manager import printer_manager

    existing = (await db.execute(select(SpoolKProfile).where(SpoolKProfile.spool_id == spool_id))).scalars().all()
    archived_printer_ids = set((await db.execute(select(Printer.id).where(Printer.archived.is_(True)))).scalars().all())
    connected_printer_ids = {
        pid
        for (pid,) in (await db.execute(select(Printer.id))).all()
        if (client := printer_manager.get_client(pid)) is not None and client.state.connected
    }
    # ⚠️ Replace only what the client could speak for — see
    # ``k_profile_links_to_keep``. A blanket delete took out every link the PA
    # tab was never able to offer (archived printer, or simply one that was
    # offline just then), so any save of any spool quietly dropped them.
    survivors = k_profile_links_to_keep(
        existing=existing,
        payload_printer_ids={p.printer_id for p in profiles},
        archived_printer_ids=archived_printer_ids,
        connected_printer_ids=connected_printer_ids,
    )
    survivor_ids = {link.id for link in survivors}
    for old in existing:
        if old.id not in survivor_ids:
            await db.delete(old)

    new_links: list[SpoolKProfile] = []
    for p in profiles:
        fc = await _find_or_create_filament_calibration_for_link(db, p)
        if fc is None:
            continue
        link = SpoolKProfile(
            spool_id=spool_id,
            printer_id=p.printer_id,
            extruder=p.extruder,
            filament_calibration_id=fc.id,
        )
        db.add(link)
        new_links.append(link)

    await db.commit()
    for link in new_links:
        await db.refresh(link)
    # The response is what the spool now holds, survivors included — the client
    # replaces its state from it, and omitting them would make the links look
    # deleted until the next full read.
    return survivors + new_links


async def _find_or_create_filament_calibration_for_link(db: AsyncSession, p: SpoolKProfileBase):
    """Resolve a PA-tab entry to a ``filament_calibration`` cache row.

    Strategy: pull full identity from the printer's live K-profile list by
    the user-picked ``cali_idx`` (which is fresh at the moment of click).
    Find existing cache row by stable combo + EXACT K, create if absent
    (matches the m064 backfill pattern — new rows ship ``is_active=False``).
    """
    from backend.app.models.filament_calibration import FilamentCalibration
    from backend.app.services.calibration_service import parse_nozzle_vol_type
    from backend.app.services.printer_manager import printer_manager

    client = printer_manager.get_client(p.printer_id)
    if not client or not client.state.connected or p.cali_idx is None:
        return None

    # The index is looked up inside the table it was picked from: ``cali_idx``
    # is numbered per nozzle (and per hotend on a dual), and the live list holds
    # every nozzle's table at once. Another nozzle's entry under the same index
    # is a different profile, so a miss links nothing rather than that one.
    try:
        picked_nozzle = float(p.nozzle_diameter)
    except (TypeError, ValueError):
        picked_nozzle = None
    target_kp = None
    for kp in client.state.kprofiles or []:
        try:
            slot = int(kp.slot_id)
            kp_nozzle = float(kp.nozzle_diameter)
            kp_extruder = int(kp.extruder_id or 0)
        except (TypeError, ValueError):
            continue
        if slot != int(p.cali_idx) or kp_extruder != p.extruder:
            continue
        if picked_nozzle is not None and abs(kp_nozzle - picked_nozzle) >= 0.005:
            continue
        target_kp = kp
        break
    if target_kp is None:
        return None

    try:
        kp_k = float(target_kp.k_value)
    except (TypeError, ValueError):
        return None
    try:
        nozzle_dia = float(target_kp.nozzle_diameter or p.nozzle_diameter or 0.4)
    except (TypeError, ValueError):
        nozzle_dia = 0.4
    nozzle_vt = parse_nozzle_vol_type(getattr(target_kp, "nozzle_id", None) or p.nozzle_type)
    filament_id = target_kp.filament_id or ""
    display_name = target_kp.name or p.name or f"{filament_id} K={kp_k:.4f}"

    existing = (
        (
            await db.execute(
                select(FilamentCalibration).where(
                    FilamentCalibration.printer_id == p.printer_id,
                    FilamentCalibration.filament_id == filament_id,
                    FilamentCalibration.nozzle_diameter == nozzle_dia,
                    FilamentCalibration.nozzle_volume_type == nozzle_vt,
                    FilamentCalibration.extruder_id == p.extruder,
                    FilamentCalibration.pa_k_value == kp_k,
                )
            )
        )
        .scalars()
        .all()
    )
    active = next((r for r in existing if r.is_active), None)
    if active:
        return active
    if existing:
        return existing[0]

    new_row = FilamentCalibration(
        printer_id=p.printer_id,
        filament_id=filament_id,
        filament_setting_id=target_kp.setting_id or p.setting_id,
        nozzle_diameter=nozzle_dia,
        nozzle_volume_type=nozzle_vt,
        extruder_id=p.extruder,
        pa_k_value=kp_k,
        cali_mode="pa_line",
        source="spool_link",
        is_active=False,
        cali_idx=int(target_kp.slot_id) if target_kp.slot_id is not None else None,
        name=display_name,
    )
    db.add(new_row)
    await db.flush()
    return new_row


# ── Spool Assignments ────────────────────────────────────────────────────────


@router.get("/assignments/replacement-window/{printer_id}")
async def get_replacement_window(
    printer_id: int,
    ams_id: int | None = None,
    tray_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_VIEW_ASSIGNMENTS),
):
    """How the assign dialog should treat a mid-print assignment right now.

    ``prompt`` — paused: ask "replacement or correction?" before assigning.
    ``optin`` — running, but this print has a pause behind it: offer a
    default-off checkbox (the swap, if any, happened at that pause).
    ``none`` — no active print or never paused: a physical replacement is
    impossible, plain assignment (wrong-link correction) with no friction.

    Naming the slot narrows it further: an assignment into a slot that holds
    nothing replaces nothing, so it answers ``none`` however the print is doing.
    ⚠️ "Holds nothing" is read from the assignment, never from the AMS tray — a
    reel that ran out leaves the tray empty and the link in place on purpose.
    """
    from backend.app.services.print_usage_journal import manual_replacement_window

    window = await manual_replacement_window(db, printer_id, ams_id=ams_id, tray_id=tray_id)
    if window is None:
        return {"mode": "none", "pause_layer": None}
    return {"mode": window["mode"], "pause_layer": window["pause_layer"]}


@router.get("/assignments", response_model=list[SpoolAssignmentResponse])
async def list_assignments(
    request: Request,
    printer_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_VIEW_ASSIGNMENTS),
):
    """List spool assignments, optionally filtered by printer — the slots of the printers the
    caller reaches (N62: another team's slot is not shown; its spool stays in the inventory)."""
    from backend.app.core.printer_scope import request_printer_scope, where_strict
    from backend.app.services.printer_manager import printer_manager

    query = select(SpoolAssignment).options(
        selectinload(SpoolAssignment.spool).selectinload(Spool.k_profiles),
        selectinload(SpoolAssignment.printer),
    )
    if (in_scope := where_strict(request_printer_scope(request), SpoolAssignment.printer_id)) is not None:
        query = query.where(in_scope)
    if printer_id is not None:
        query = query.where(SpoolAssignment.printer_id == printer_id)
    result = await db.execute(query)
    assignments = list(result.scalars().all())

    # Build (printer_id, ams_id) -> ams_serial map from live printer states.
    # Fetch all statuses in one call rather than one get_status() call per printer.
    serial_map: dict[tuple[int, int], str] = {}
    seen_printer_ids: set[int] = {a.printer_id for a in assignments}
    all_statuses = printer_manager.get_all_statuses()
    for pid in seen_printer_ids:
        state = all_statuses.get(pid)
        if state and state.raw_data:
            for ams_unit in state.raw_data.get("ams", []):
                sn = str(ams_unit.get("sn") or ams_unit.get("serial_number") or "")
                if sn:
                    try:
                        serial_map[(pid, int(ams_unit.get("id", 0)))] = sn
                    except (ValueError, TypeError):
                        continue

    # Fetch all relevant AMS labels keyed by serial number
    all_serials = set(serial_map.values())
    # Also the position keys: a label saved while the unit reported no serial
    # lives there, and stays the unit's name until one is saved under the serial.
    for a in assignments:
        all_serials.add(f"p{a.printer_id}a{a.ams_id}")

    label_by_serial: dict[str, str] = {}
    if all_serials:
        lbl_result = await db.execute(select(AmsLabel).where(AmsLabel.ams_serial_number.in_(all_serials)))
        for lbl in lbl_result.scalars().all():
            label_by_serial[lbl.ams_serial_number] = lbl.label

    # Build response objects, attaching ams_label where available
    responses: list[SpoolAssignmentResponse] = []
    for a in assignments:
        resp = SpoolAssignmentResponse.model_validate(a)
        sn = serial_map.get((a.printer_id, a.ams_id))
        if sn and sn in label_by_serial:
            resp.ams_label = label_by_serial[sn]
        else:
            resp.ams_label = label_by_serial.get(f"p{a.printer_id}a{a.ams_id}")
        responses.append(resp)

    return responses


async def _refuse_in_spoolman_mode(db: AsyncSession) -> None:
    """The built-in slot ledger takes no write while Spoolman is the inventory.

    The switch to Spoolman empties ``spool_assignments``, and no reader gates on
    the mode because the table is meant to hold only the active one. A row
    written here in Spoolman mode — the card offered the built-in dialog
    whenever Spoolman was enabled but unreachable — was never cleared and
    reached the card, the Inventory page, the print dialog, the journal's
    restart seed and the missing-assignment warning (upstream 62fad59fd, #3430).
    Decided by the setting, not by whether Spoolman answers — read as committed, so the
    second ask under a door's slot-ledger write sees a switch made since its first
    (C047 acceptance A08).
    """
    from backend.app.services import spoolman_source_changes  # noqa: PLC0415

    if await spoolman_source_changes.mode_on(db):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "spoolman_mode",
                "message": "Spoolman is the inventory: assign spools to slots from Spoolman",
            },
        )


@router.get("/assignments/next-full/{printer_id}", response_model=list[StockChoice])
async def preview_next_full(
    printer_id: int,
    response: Response,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(
        Permission.INVENTORY_READ, Permission.INVENTORY_VIEW_ASSIGNMENTS, Permission.INVENTORY_UPDATE
    ),
):
    """Eligible slots and the next interchangeable reel. No reservation or hardware command."""
    from backend.app.services.auto_stock_spool import stock_choices
    from backend.app.services.printer_manager import printer_manager

    response.headers["Cache-Control"] = "no-store"
    await _refuse_in_spoolman_mode(db)
    return await stock_choices(db, printer_id, printer_manager)


@router.post("/assignments/next-full/{printer_id}", response_model=StockClaimed)
async def claim_next_full(
    printer_id: int,
    data: StockClaim,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(
        Permission.INVENTORY_READ, Permission.INVENTORY_VIEW_ASSIGNMENTS, Permission.INVENTORY_UPDATE
    ),
):
    """Accept exactly the previewed replacement. On conflict read the slot again, never retry blind."""
    from backend.app.main import _get_ams_assignment_lock
    from backend.app.services import ams_advertised_overlay, spoolman_activity
    from backend.app.services.auto_stock_spool import stock_choices
    from backend.app.services.print_usage_journal import journal_lock
    from backend.app.services.printer_manager import printer_manager

    async with (
        spoolman_activity.slot_write("next_full"),
        spoolman_activity.first_evidence("next_full"),
        _get_ams_assignment_lock(printer_id),
        journal_lock(printer_id),
    ):
        await _refuse_in_spoolman_mode(db)
        result = await stock_choices(db, printer_id, printer_manager, claim=data)
        if not result:
            await db.rollback()
            raise HTTPException(
                409,
                detail={
                    "error": "stock_choice_changed",
                    "message": "The slot or the stock changed after this choice was shown. Refresh it and confirm again.",
                },
            )
        ams_advertised_overlay.forget(printer_id, data.ams_id, data.tray_id)
        configured = await _set_up_claimed_slot(db, printer_id, data.ams_id, data.tray_id, result[0])
    await ws_manager.broadcast(
        {
            "type": "spool_assignment_changed",
            "printer_id": printer_id,
            "ams_id": data.ams_id,
            "tray_id": data.tray_id,
        }
    )
    return {"spool_id": result[0], "configured": configured}


async def _set_up_claimed_slot(db: AsyncSession, printer_id: int, ams_id: int, tray_id: int, spool_id: int) -> bool:
    """Send the claimed reel's settings to its slot, as the other two doors do; whether they went out.

    Not into a slot a print feeds from now (``services/slot_feeding``). What did not go out stays owed: without a
    fingerprint the AMS pass (``main.on_ams_change``) sends it, for a feeding slot once the print is over.
    """
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.slot_feeding import running_print_feeds

    configured = False
    if not running_print_feeds(printer_manager.get_status(printer_id), ams_id, tray_id, printer_id=printer_id):
        spool = await db.scalar(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
        try:
            configured = await apply_spool_to_slot_via_mqtt(
                db=db, current_user=None, spool=spool, printer_id=printer_id, ams_id=ams_id, tray_id=tray_id
            )
        except Exception:
            logger.exception("Next full spool %s: slot settings not sent to printer %s", spool_id, printer_id)
            await db.rollback()
    if not configured:
        await db.execute(
            update(SpoolAssignment)
            .where(
                SpoolAssignment.printer_id == printer_id,
                SpoolAssignment.ams_id == ams_id,
                SpoolAssignment.tray_id == tray_id,
                SpoolAssignment.spool_id == spool_id,
            )
            .values(fingerprint_color=None, fingerprint_type=None)
        )
        await db.commit()
    return configured


@router.post("/assignments", response_model=SpoolAssignmentResponse)
async def assign_spool(
    data: SpoolAssignmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Assign a spool to an AMS slot and auto-configure via MQTT."""
    from backend.app.main import _get_ams_assignment_lock

    await _refuse_in_spoolman_mode(db)
    # The printer scope passes any number for an unrestricted caller, and SQLite does not
    # enforce the foreign key: without this the row was stored with no printer (upstream #3770).
    if await db.scalar(select(Printer.id).where(Printer.id == data.printer_id)) is None:
        raise HTTPException(404, "Printer not found")

    preset_owner = current_user
    if preset_owner is None and api_key_cloud_owner is not None:
        # Bind to the account authorized for this key, including across ID reuse.
        capture = getattr(api_key_cloud_owner, "_cloud_authority", None)
        if capture is not None and capture.account_identity == api_key_cloud_owner.account_identity:
            preset_owner = api_key_cloud_owner

    from contextlib import AsyncExitStack

    from backend.app.services import spool_single_slot, spoolman_activity

    # A spool sits in one slot: assigning it here takes it out of its other
    # slots, and the rows of ANOTHER printer are deleted under that printer's
    # lock too (its AMS callback deletes rows through the ORM). Every lock this
    # move needs is taken in ascending printer id — the one order — before
    # anything is written.
    keep = (data.printer_id, data.ams_id, data.tray_id)
    lock_ids = sorted(
        {data.printer_id, *await spool_single_slot.printers_holding(db, spool_id=data.spool_id, keep=keep)}
    )

    # A manual answer must not race insertion/RFID reconciliation on this slot. The journal
    # write inside is a first Spoolman fact: its admission is waited for BEFORE the lanes, so a
    # change of the Spoolman database never keeps them taken (C047 acceptance A05). The row is a
    # write of the built-in ledger: the mode is asked again under its record, which a switch to
    # Spoolman waits for before it empties that ledger (A08). The record comes first: a door
    # waiting for a switch then holds no first evidence its new address would take for a
    # print's (A10).
    async with AsyncExitStack() as locks:
        await locks.enter_async_context(spoolman_activity.slot_write("spool_assignment"))
        await locks.enter_async_context(spoolman_activity.first_evidence("spool_assignment"))
        await _refuse_in_spoolman_mode(db)
        for printer_id in lock_ids:
            await locks.enter_async_context(_get_ams_assignment_lock(printer_id))
        response, vacated = await _assign_spool(data, db, preset_owner, locked=set(lock_ids))
    await spool_single_slot.announce(vacated)
    return response


def _slot_needs_layout_check(layout, ams_id: int, tray_id: int) -> bool:
    """Whether a requested slot is checked against the printer's layout: a direct rack's, or a rack-only slot form."""
    from backend.app.utils.tray_ids import EXTERNAL_AMS_ID, is_zmulti

    return layout.direct_rack or is_zmulti(layout.ams_type(ams_id)) or (ams_id == EXTERNAL_AMS_ID and tray_id >= 2)


async def _assign_spool(
    data: SpoolAssignmentCreate, db: AsyncSession, preset_owner: User | None, *, locked: set[int] | None = None
):
    from backend.app.services import spool_single_slot
    from backend.app.services.printer_manager import printer_manager, tray_layout_of

    keep = (data.printer_id, data.ams_id, data.tray_id)
    locked = {data.printer_id} if locked is None else locked
    preset_owner_identity = (
        preset_owner.account_identity
        if preset_owner is not None and preset_owner.has_permission(Permission.CLOUD_AUTH.value)
        else None
    )

    # 0. The slot must be one this printer has (utils/tray_ids): a rack AMS
    # slot within the rack, a rack's external input within its PrintTools.
    # Other printers are as before — no slot of theirs is refused here.
    # With the printer's model, as the Spoolman door asks: an offline H3C keeps its rack.
    printer_model = (await db.execute(select(Printer.model).where(Printer.id == data.printer_id))).scalar_one_or_none()
    layout = tray_layout_of(data.printer_id, printer_manager, printer_model)
    if _slot_needs_layout_check(layout, data.ams_id, data.tray_id) and not layout.accepts_slot(
        data.ams_id, data.tray_id
    ):
        raise HTTPException(422, "This printer has no such slot")

    # 1. Validate spool exists and is not archived
    if data.label_key is not None:
        await _guard_spool_label(db, data.spool_id, data.label_key)
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == data.spool_id))
    spool = result.scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")
    if spool.archived_at:
        raise HTTPException(400, "Cannot assign an archived spool")

    # The slot it would leave must not be feeding a running print. Asked before
    # anything below writes: a refusal leaves the journal and the slot untouched.
    for other in await spool_single_slot.other_slots(db, spool_id=data.spool_id, keep=keep):
        if spool_single_slot.slot_feeds_running_print(*other):
            raise spool_single_slot.refusal(spool_single_slot.SpoolFeedsPrint(other))

    # 2. Get current AMS tray state for fingerprint + existing filament ID.
    #
    # ``tray_state`` (#1322 follow-up): Bambu firmware reports 11 = loaded,
    # 9 = empty, 10 = spool present but filament not in feeder. Captured here
    # so the empty-slot guard below can prefer the firmware's explicit
    # signals over the stale-tray_type heuristic — a manual "Reset Slot"
    # clears ``tray_type`` to "" while leaving the spool physically present,
    # which used to mislead the heuristic into the pending-config branch
    # and skip MQTT forever (upstream Bambuddy f45aaea9 / dca05ce6 /
    # 7d3af983 / e2df0fc6 — final state).
    fingerprint_color = None
    fingerprint_type = None
    current_tray_info_idx = ""
    tray_state: int | None = None
    # Firmware's tray_exist_bits answer for the slot, when the push carries
    # one — it outranks tray_state below (services/ams_slot_presence).
    tray_has_spool: bool | None = None
    state = printer_manager.get_status(data.printer_id)
    if state and state.raw_data:
        if data.ams_id == 255:
            # External slot: look up tray from vt_tray by global ID
            vt_tray = state.raw_data.get("vt_tray") or []
            ext_id = external_tray_id(data.tray_id)  # 0→254, 1→255, 2..8→247..253
            for vt in vt_tray:
                if isinstance(vt, dict) and int(vt.get("id", 254)) == ext_id:
                    fingerprint_color = vt.get("tray_color", "")
                    fingerprint_type = vt.get("tray_type", "")
                    current_tray_info_idx = vt.get("tray_info_idx", "")
                    raw_state = vt.get("state")
                    if isinstance(raw_state, int):
                        tray_state = raw_state
                    break
        else:
            ams_data = state.raw_data.get("ams", {})
            ams_list = (
                ams_data.get("ams", [])
                if isinstance(ams_data, dict)
                else ams_data
                if isinstance(ams_data, list)
                else []
            )
            tray = _find_tray_in_ams_data(
                ams_list,
                data.ams_id,
                data.tray_id,
            )
            if tray:
                fingerprint_color = tray.get("tray_color", "")
                fingerprint_type = tray.get("tray_type", "")
                current_tray_info_idx = tray.get("tray_info_idx", "")
                raw_state = tray.get("state")
                if isinstance(raw_state, int):
                    tray_state = raw_state
                tray_has_spool = spool_present(tray)

    from backend.app.services.print_usage_journal import journal_lock

    # The slot's journal facts and its binding change together, in order with the
    # printer's own tail / runout callbacks (post-rebuild F-R2/F-R3).
    async with journal_lock(data.printer_id):
        # Deliberate mid-pause replacement (the user answered the "replacement or
        # correction?" prompt with "replacement"): journal the manual runout NOW,
        # while the outgoing spool is still the current assignment, so the
        # assignment below closes it as the spool_loaded boundary. Refusal is
        # loud — silently downgrading to a correction would misattribute.
        if data.mid_print_replacement:
            from backend.app.services.print_usage_journal import note_manual_replacement_intent

            if not await note_manual_replacement_intent(
                db, printer_id=data.printer_id, ams_id=data.ams_id, tray_id=data.tray_id
            ):
                raise HTTPException(409, "Mid-print replacement needs a print that is paused or has been paused")

        # A slot whose emptied reel is still feeding its tail: record the tail with the reel
        # going out BEFORE the binding names the new one (post-rebuild F-R3) — it commits with
        # the binding below. Best-effort: an assignment never fails on bookkeeping, and the
        # savepoint keeps a failure from rolling back (and expiring) what the route has read.
        try:
            from backend.app.services.print_usage_journal import ensure_tail_recorded

            async with db.begin_nested():
                await ensure_tail_recorded(
                    db, printer_id=data.printer_id, ams_id=data.ams_id, tray_id=data.tray_id, new_spool_id=data.spool_id
                )
        except Exception:
            logger.exception("ensure_tail_recorded failed for printer %s", data.printer_id)

        # 3. Upsert assignment (replace if same printer+ams+tray)
        existing = await db.execute(
            select(SpoolAssignment).where(
                SpoolAssignment.printer_id == data.printer_id,
                SpoolAssignment.ams_id == data.ams_id,
                SpoolAssignment.tray_id == data.tray_id,
            )
        )
        old = existing.scalar_one_or_none()
        # What this assignment displaces, read before the row goes (spec 2026-09-13
        # §3.3). Reported on the response so the UI can offer Replace in one step;
        # the replace itself is unchanged — an occupied slot is never refused.
        replaced_spool_id = old.spool_id if old and old.spool_id != data.spool_id else None
        if replaced_spool_id is not None:
            logger.info(
                "Slot %s/%s/%s: spool %s replaced with %s",
                data.printer_id,
                data.ams_id,
                data.tray_id,
                replaced_spool_id,
                data.spool_id,
            )
        if old:
            await db.delete(old)
            await db.flush()

        # The spool's other slots go in the same transaction as the new binding
        # (one spool, one slot). Only the rows — a vacated slot is not a loaded
        # one, so nothing is journalled for it and nothing is sent to it.
        try:
            released = await spool_single_slot.release_other_slots(
                db, spool_id=data.spool_id, keep=keep, locked=locked, refuse=True
            )
        except spool_single_slot.SpoolFeedsPrint as feeding:
            await db.rollback()
            raise spool_single_slot.refusal(feeding) from feeding

        assignment = SpoolAssignment(
            spool_id=data.spool_id,
            printer_id=data.printer_id,
            ams_id=data.ams_id,
            tray_id=data.tray_id,
            fingerprint_color=fingerprint_color,
            fingerprint_type=fingerprint_type,
            preset_owner_identity=preset_owner_identity,
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        db.add(assignment)
        await db.commit()
        await db.refresh(assignment)

        # A spool already below its threshold is announced now, while it can
        # still be swapped -- not after the next print has drawn from it.
        from backend.app.services.usage_tracker import warn_if_low_stock_in_slot

        assigned_spool = await db.get(Spool, data.spool_id)
        if assigned_spool is not None:
            await warn_if_low_stock_in_slot(db, assigned_spool)
            await db.commit()

        # If this slot ran out during the active print, this assignment IS the
        # replacement (the runout notification asks for exactly this) — journal
        # the spool_loaded boundary. Best-effort; the assignment must never fail
        # on bookkeeping.
        try:
            from backend.app.services.print_usage_journal import note_assignment_change

            await note_assignment_change(
                db,
                printer_id=data.printer_id,
                ams_id=data.ams_id,
                tray_id=data.tray_id,
                spool_id=data.spool_id,
            )
        except Exception:
            logger.exception("note_assignment_change failed for printer %s", data.printer_id)

    # re-Connect MQTT if stalled
    await printer_manager.ensure_fresh_connection(data.printer_id)

    # 4. Auto-configure AMS slot via MQTT.
    #
    # Suppress the publish ONLY when firmware's *explicit* empty signal is
    # set — ``tray_state ∈ {9, 10}`` ("no spool" / "spool present but no
    # feed"). Every other state, including state=3 (the default idle on
    # A1 Mini BMCU / P1S Standard AMS for both loaded and unconfigured
    # slots) and missing state (older firmwares), is treated as "the user
    # asserts a spool is in this slot" and we attempt the MQTT push.
    #
    # The pre-existing "skip when tray_type is empty" heuristic was wrong
    # for the "Reset Slot on printer screen with the spool still inserted"
    # flow — on A1 Mini BMCU / P1S Standard AMS, that combination is
    # state=3 + tray_type="" with the spool physically present, and there
    # is NO AMS signal that distinguishes it from a truly-empty slot. The
    # heuristic created a deadlock: MQTT never fired, the AMS never
    # reported any change (because nothing physically changed), so the
    # ``on_ams_change`` replay never re-fired the config either. Bambu
    # firmware DOES accept the push for a physically-loaded slot with
    # tray_type="" + state=3, so removing the guard configures the slot
    # correctly (upstream Bambuddy #1322 / dca05ce6).
    #
    # Trade-off for the truly-empty case: firmware drops the push
    # silently, the ``SpoolAssignment`` row still has empty
    # ``fingerprint_type``, and ``on_ams_change`` still fires the deferred
    # config when a spool eventually appears — the weigh-then-assign
    # SpoolBuddy workflow keeps working, just without the optimisation of
    # skipping a no-op MQTT call.
    #
    # ...except that ``state`` cannot carry that meaning on its own: an
    # AMS-HT reports its LOADED tray as 9, and ``apply_tray_exist_bits``
    # stamps 9 on a slot whose presence bit went to 0 and never takes it
    # back when the bit returns — so a slot holding a freshly inserted
    # non-RFID spool read "empty", nothing was published and the printer
    # kept showing "?" (upstream #3084). The presence bit overrules the 9;
    # a bit reading EMPTY deliberately does not start suppressing pushes
    # (a wrong bit position would silently stop a slot configuring).
    slot_is_definitely_empty = firmware_says_empty(tray_has_spool, tray_state)
    configured = False
    printer_offline = False
    # A rack AMS slot / a rack's external input (H3C, P3C) is configured like any
    # slot since N01 stage B (Studio's form, ``direct_rack.filament_setting_ids``).

    if slot_is_definitely_empty:
        logger.info(
            "Pre-configured assignment: spool %d → printer %d AMS%d-T%d (firmware reports empty state=%s, will configure on insert)",
            spool.id,
            data.printer_id,
            data.ams_id,
            data.tray_id,
            tray_state,
        )
    else:
        try:
            configured = await apply_spool_to_slot_via_mqtt(
                db=db,
                current_user=preset_owner,
                spool=spool,
                printer_id=data.printer_id,
                ams_id=data.ams_id,
                tray_id=data.tray_id,
                current_tray_info_idx=current_tray_info_idx,
                current_tray_type=fingerprint_type or "",
                preset_owner_identity=assignment.preset_owner_identity,
            )
        except Exception as e:
            logger.warning("MQTT auto-configure failed for spool %d: %s", spool.id, e)
        else:
            # Not raised and not sent: no client, or a printer not connected (upstream #3771).
            printer_offline = not configured
            # Nudge a fresh pushall so the read-back verification registered in
            # apply_spool_to_slot_via_mqtt (upstream #2582) has current tray
            # telemetry to compare against within its window, instead of waiting
            # for the next idle push. Best-effort — the periodic push is the
            # fallback.
            if configured:
                try:
                    client = printer_manager.get_client(data.printer_id)
                    if client:
                        client.request_status_update()
                except Exception:
                    pass

    # The "config not landed yet" marker: the firmware said empty, or nothing could be
    # published (printer offline, no client, a failure). The on_ams_change replay sends the
    # config once the AMS reports the slot loaded.
    pending_config = slot_is_definitely_empty or not configured
    # Nothing reached an offline printer. The fingerprint was read from its last known
    # state; left in place it reads as "configured" to the replay, which only picks up an
    # assignment without one, so the slot never got its settings once the printer was back.
    if printer_offline:
        logger.info(
            "Pre-configured assignment: spool %d → printer %d AMS%d-T%d (printer offline, will configure when it is back)",
            spool.id,
            data.printer_id,
            data.ams_id,
            data.tray_id,
        )
        if assignment.fingerprint_color is not None or assignment.fingerprint_type is not None:
            assignment.fingerprint_color = None
            assignment.fingerprint_type = None
            await db.commit()

    # Return assignment with spool data
    result = await db.execute(
        select(SpoolAssignment)
        .options(
            selectinload(SpoolAssignment.spool).selectinload(Spool.k_profiles),
            selectinload(SpoolAssignment.printer),
        )
        .where(SpoolAssignment.id == assignment.id)
    )
    resp = result.scalar_one()
    response = SpoolAssignmentResponse.model_validate(resp)
    response.configured = configured
    response.pending_config = pending_config
    response.printer_offline = printer_offline
    if configured:
        # The same computation the publish above read (spool_slot_plan), asked
        # for one thing only: was a generic sent in place of the named filament.
        try:
            response.slot_degraded = (
                await spool_slot_plan(
                    db,
                    spool,
                    data.printer_id,
                    data.ams_id,
                    data.tray_id,
                    preset_owner_identity=assignment.preset_owner_identity,
                )
            ).degraded
        except Exception:  # noqa: BLE001 — a report, never the assignment's outcome
            logger.debug("slot plan re-read failed for spool %s", spool.id, exc_info=True)
    response.replaced_spool_id = replaced_spool_id

    await ws_manager.broadcast(
        {
            "type": "spool_assignment_changed",
            "printer_id": data.printer_id,
            "ams_id": data.ams_id,
            "tray_id": data.tray_id,
        }
    )

    return response, released.vacated


@router.delete("/assignments/{printer_id}/{ams_id}/{tray_id}")
async def unassign_spool(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
    spool_id: Annotated[int | None, Query(gt=0)] = None,
    label_key: Annotated[str | None, Query(pattern=LABEL_KEY_PATTERN)] = None,
):
    """Unassign a spool from an AMS slot."""
    from backend.app.main import _get_ams_assignment_lock

    await _refuse_in_spoolman_mode(db)
    # The AMS callback's unlink pass deletes rows of this printer under the same lock: without it the two
    # DELETEs of one row met, the second matched nothing, and the unassign that had happened answered 500
    # (or the callback lost its pass's other unlinks). Nothing was written yet, so nothing is held while
    # this waits.
    async with _get_ams_assignment_lock(printer_id):
        if label_key is not None:
            if spool_id is None:
                raise _spool_label_changed()
            await _guard_spool_label(db, spool_id, label_key)
        result = await db.execute(
            select(SpoolAssignment)
            .where(
                SpoolAssignment.printer_id == printer_id,
                SpoolAssignment.ams_id == ams_id,
                SpoolAssignment.tray_id == tray_id,
            )
            .execution_options(populate_existing=True)
        )
        assignment = result.scalar_one_or_none()
        if label_key is not None and (assignment is None or assignment.spool_id != spool_id):
            raise _spool_label_changed()
        if not assignment:
            raise HTTPException(404, "Assignment not found")

        await db.delete(assignment)
        await db.commit()

    # With the assignment gone there is no spool left behind the mask, so the
    # printer's own tray values become the truth again.
    from backend.app.services import ams_advertised_overlay as overlay

    overlay.forget(printer_id, ams_id, tray_id)

    await ws_manager.broadcast(
        {
            "type": "spool_assignment_changed",
            "printer_id": printer_id,
            "ams_id": ams_id,
            "tray_id": tray_id,
        }
    )

    return {"status": "deleted"}


# ── Tag Linking ───────────────────────────────────────────────────────────────


class LinkTagRequest(BaseModel):
    tag_uid: str | None = None
    tray_uuid: str | None = None
    tag_type: str | None = None
    data_origin: str | None = "nfc_link"
    # Take the tag from the active spool that carries it instead of refusing
    # with 409 tag_already_linked (upstream #3658). That spool keeps its usage;
    # it only loses the tag.
    move: bool = False
    source_spool_id: int | None = None
    # The AMS slot the tag was read in: the spool is assigned there the way an
    # RFID match is, in the same transaction (upstream #3658).
    printer_id: int | None = None
    ams_id: int | None = None
    tray_id: int | None = None


def _validate_tag_input(
    raw_value: str | None, normalized_value: str | None, field_name: str, exact_len: int | None = None
) -> None:
    if raw_value is None:
        return
    raw = str(raw_value).strip()
    if not raw:
        return
    if normalized_value is None:
        raise HTTPException(422, f"{field_name} must contain hexadecimal characters")
    if len(normalized_value) % 2 != 0:
        raise HTTPException(422, f"{field_name} must have an even number of hex characters")
    if exact_len is not None and len(normalized_value) != exact_len:
        raise HTTPException(422, f"{field_name} must be exactly {exact_len} hex characters")


def _tag_refusal(status_code: int, code: str, message: str, **facts) -> HTTPException:
    """A refusal of the tag doors: ``error`` to branch on, ``message`` for the boundary to translate."""
    return HTTPException(status_code=status_code, detail={"error": code, "message": message, **facts})


def _clear_tag(spool: Spool) -> None:
    """Take a spool's tag away, the way Clear RFID Tag does."""
    spool.tag_uid = None
    spool.tray_uuid = None
    spool.tag_type = None
    spool.data_origin = None


# The manual tag writes -- Link and Move from a slot or on the shelf, Add from a
# slot -- are short and run one at a time in the process: a move on the shelf
# has no printer lock to take (upstream #3658). Created per running loop, as
# ``journal_lock`` is: a lock is bound to the loop it first waited in.
_manual_tag_locks: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


def _manual_tag_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    entry = _manual_tag_locks.get(0)
    if entry is None or entry[0] is not loop:
        entry = _manual_tag_locks[0] = (loop, asyncio.Lock())
    return entry[1]


async def _begin_tag_write(db: AsyncSession, table, row_id: int) -> None:
    """The first statement of a manual tag write's transaction: the tag writes' serialization.

    The one rule, shared with the AMS pass, is ``spool_tag_matcher.begin_tag_write``.
    """
    from backend.app.services.spool_tag_matcher import begin_tag_write

    await begin_tag_write(db, table, row_id)


def _tag_pair(uid: str | None, uuid: str | None) -> tuple[str | None, str | None]:
    """A tag as (UID, tray UUID), each canonical hex or None; an all-zero value is no tag."""

    def usable(value: str | None) -> str | None:
        value = normalize_hex(value)
        return value if value.strip("0") else None

    return usable(uid), usable(uuid)


def _stored_tag(column):
    """A stored tag column in the canonical spelling: older imports kept separators."""
    return func.upper(func.replace(func.replace(func.replace(func.trim(column), ":", ""), "-", ""), " ", ""))


def _same_tag(first: tuple[str | None, str | None], second: tuple[str | None, str | None]) -> bool:
    # The two sides of a Bambu spool carry different UIDs but one tray UUID.
    if first[1] and second[1]:
        return first[1] == second[1]
    return bool(first[0] and first[0] == second[0])


async def _read_tag_slot(
    db: AsyncSession,
    slot: tuple[int, int, int],
    expected: tuple[str | None, str | None] | None,
    expected_spool_id: int | None,
    *,
    any_assignment: bool = False,
) -> tuple[dict, int | None]:
    """The live tray of a slot a manual tag write names, checked; and the spool assigned there.

    Every check comes before anything is written or sent (``auto_assign_spool``
    sends the K-profile before the commit): the printer exists (404) and is
    connected (409 ``printer_offline`` -- the tag is read live); the slot has a
    reader (an external holder has none: 422 ``slot_has_no_reader`` -- unless its
    report carries a tag, or the printer is a direct rack, whose hotend inlets do
    read one, upstream #3992); the slot
    holds the ``expected`` tag (409 ``tag_changed``) and some tag at all (400);
    and the slot's assignment is still what the person saw, ``expected_spool_id``
    (409 ``slot_assignment_changed``) -- unless ``any_assignment``: from-slot
    orders that check itself.

    The tray is found by ``live_tray_for``, which also knows a single-slot unit
    (AMS HT) reporting its one tray under another id.
    """
    from types import SimpleNamespace

    from backend.app.services.ams_backup_compatibility import live_tray_for
    from backend.app.services.printer_manager import printer_manager, tray_layout_of
    from backend.app.services.spool_tag_matcher import external_unit
    from backend.app.utils.tray_ids import EXTERNAL_AMS_ID

    printer_id, ams_id, tray_id = slot
    printer = (await db.execute(select(Printer.id, Printer.model).where(Printer.id == printer_id))).first()
    if printer is None:
        raise HTTPException(404, "Printer not found")
    state = printer_manager.get_status(printer_id)
    if state is None or not getattr(state, "connected", False) or not state.raw_data:
        raise _tag_refusal(
            409, "printer_offline", "The printer is not connected, so the tag in its slot cannot be read"
        )
    units = state.raw_data.get("ams")
    if ams_id == EXTERNAL_AMS_ID:
        inputs = external_unit(state.raw_data)
        reads_tags = tray_layout_of(printer_id, None, printer.model).direct_rack or any(
            any(_tag_pair(tray.get("tag_uid"), tray.get("tray_uuid"))) for tray in inputs["tray"]
        )
        if not reads_tags:
            raise _tag_refusal(422, "slot_has_no_reader", "The external spool holder has no RFID reader")
        state = SimpleNamespace(raw_data={"ams": [inputs]})
    elif isinstance(units, dict) and "ams" not in units and "tray" in units:
        # A printer that reports its one AMS as a bare ``{"tray": [...]}``: unit 0.
        state = SimpleNamespace(raw_data={"ams": [{"id": 0, "tray": units.get("tray") or []}]})
    tray = live_tray_for(state, ams_id, tray_id)
    if not tray or not tray.get("tray_type"):
        if expected:
            raise _tag_refusal(409, "tag_changed", "The tag in this slot has changed")
        raise HTTPException(400, "Slot is empty or has no readable tray data")
    live = _tag_pair(tray.get("tag_uid"), tray.get("tray_uuid"))
    if expected and not _same_tag(expected, live):
        raise _tag_refusal(409, "tag_changed", "The tag in this slot has changed")
    if not any(live):
        raise HTTPException(400, "Slot has no RFID tag")
    assigned = await db.scalar(
        select(SpoolAssignment.spool_id).where(
            SpoolAssignment.printer_id == printer_id,
            SpoolAssignment.ams_id == ams_id,
            SpoolAssignment.tray_id == tray_id,
        )
    )
    if not any_assignment and assigned != expected_spool_id:
        raise _tag_refusal(409, "slot_assignment_changed", "The spool assigned to this slot has changed")
    return tray, assigned


@router.patch("/spools/{spool_id}/link-tag", response_model=SpoolResponse)
async def link_tag_to_spool(
    spool_id: int,
    data: LinkTagRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Link an RFID tag_uid/tray_uuid to an existing spool.

    A tag another active spool already carries is refused with the shared
    ``tag_already_linked`` 409 naming that spool (upstream #3110); with
    ``move`` and ``source_spool_id`` the tag is taken from that spool instead,
    which keeps its usage (upstream #3658).

    With ``printer_id``, ``ams_id`` and ``tray_id`` the spool is also assigned to
    the slot the tag was read in, through ``auto_assign_spool`` as an RFID match
    is (:func:`_link_tag_in_slot`).

    A ``tray_uuid`` no Bambu tag can carry (``is_bambu_tray_uuid``, upstream
    12e543b1b) is not linked: beside a ``tag_uid`` it is dropped and the spool
    keeps the tray UUID it had; alone it is refused (422).
    """
    # The spool first, as the plain link always answered: 404, then 400 for an archived one.
    found = (await db.execute(select(Spool.archived_at).where(Spool.id == spool_id))).first()
    if found is None:
        raise HTTPException(404, "Spool not found")
    if found.archived_at:
        raise HTTPException(400, "Cannot link tag to archived spool")
    slot_fields = (data.printer_id, data.ams_id, data.tray_id)
    if any(value is not None for value in slot_fields) and any(value is None for value in slot_fields):
        raise HTTPException(422, "printer_id, ams_id and tray_id go together")
    if data.move != (data.source_spool_id is not None) or data.source_spool_id == spool_id:
        raise HTTPException(422, "A move needs a different source spool")
    if data.printer_id is not None or data.move:
        return await _link_tag_in_slot(spool_id, data, db)

    async with _manual_tag_lock():
        await db.commit()  # no read transaction is carried into the wait
        try:
            await _begin_tag_write(db, Spool.__table__, spool_id)
            return await _link_tag_plain(spool_id, data, db)
        except Exception:
            # The write lock is the transaction's: released here, under the tag lock.
            await db.rollback()
            raise


async def _link_tag_plain(spool_id: int, data: LinkTagRequest, db: AsyncSession) -> Spool:
    """Link a tag a person typed or an NFC reader sent: no slot, nothing moved."""
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    spool = result.scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")
    if spool.archived_at:
        raise HTTPException(400, "Cannot link tag to archived spool")

    normalized_tag_uid = (normalize_tag_uid(data.tag_uid) or None) if data.tag_uid is not None else None
    normalized_tray_uuid = (normalize_tray_uuid(data.tray_uuid) or None) if data.tray_uuid is not None else None

    _validate_tag_input(data.tag_uid, normalized_tag_uid, "tag_uid")
    _validate_tag_input(data.tray_uuid, normalized_tray_uuid, "tray_uuid", exact_len=32)
    if normalized_tray_uuid and not is_bambu_tray_uuid(normalized_tray_uuid):
        if not normalized_tag_uid:
            raise HTTPException(422, "tray_uuid is not a Bambu tray UUID")
        logger.warning(
            "Link tag: tray_uuid %s for spool %d is not a Bambu tray UUID; linking the tag UID only",
            normalized_tray_uuid,
            spool_id,
        )
        # As if it had not been sent: the spool's own tray UUID stays.
        data = data.model_copy(update={"tray_uuid": None})
        normalized_tray_uuid = None

    # Check for conflicts: tag already linked to another active spool.
    #
    # Ordered, and read with first() rather than scalar_one_or_none(): two active
    # spools really can carry one tag — neither column has a unique index, PATCH
    # /spools/{id} writes them unchecked and bulk create copies one payload into
    # every row. scalar_one_or_none() raised MultipleResultsFound on that, which
    # reached the caller as a 5xx instead of the 409 owed (upstream #3110).
    if normalized_tag_uid:
        conflict = await db.execute(
            select(Spool)
            .where(
                func.upper(Spool.tag_uid) == normalized_tag_uid,
                Spool.id != spool_id,
                Spool.archived_at.is_(None),
            )
            .order_by(Spool.id)
        )
        holder = conflict.scalars().first()
        if holder:
            raise tag_already_linked("tag_uid", holder.id)
        # Auto-clear from archived spools (tag recycling)
        archived_with_tag = await db.execute(
            select(Spool).where(
                func.upper(Spool.tag_uid) == normalized_tag_uid,
                Spool.id != spool_id,
                Spool.archived_at.is_not(None),
            )
        )
        for old_spool in archived_with_tag.scalars().all():
            old_spool.tag_uid = None

    if normalized_tray_uuid:
        conflict = await db.execute(
            select(Spool)
            .where(
                func.upper(Spool.tray_uuid) == normalized_tray_uuid,
                Spool.id != spool_id,
                Spool.archived_at.is_(None),
            )
            .order_by(Spool.id)
        )
        holder = conflict.scalars().first()
        if holder:
            raise tag_already_linked("tray_uuid", holder.id)
        archived_with_uuid = await db.execute(
            select(Spool).where(
                func.upper(Spool.tray_uuid) == normalized_tray_uuid,
                Spool.id != spool_id,
                Spool.archived_at.is_not(None),
            )
        )
        for old_spool in archived_with_uuid.scalars().all():
            old_spool.tray_uuid = None

    if data.tag_uid is not None:
        spool.tag_uid = normalized_tag_uid
    if data.tray_uuid is not None:
        spool.tray_uuid = normalized_tray_uuid
    if data.tag_type is not None:
        spool.tag_type = data.tag_type
    if data.data_origin is not None:
        spool.data_origin = data.data_origin

    await db.commit()
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    return result.scalar_one()


async def _link_tag_in_slot(spool_id: int, data: LinkTagRequest, db: AsyncSession) -> Spool:
    """Link a tag read in a slot, or move a tag between spools (upstream #3658).

    In a slot this is a door of the slot's assignment, and its answer is a
    CORRECTION: the reel in the slot did not change, the tag was on the wrong
    record. The journal gets no boundary (``note_assignment_change`` writes one
    only after a runout or a tail), so a print running from the slot is charged
    by the correction rule -- to the chosen spool when the print's journal has
    no boundary on any tray, else by its start snapshot.

    Locks, in this order: the slot-ledger write and its first evidence (the
    mode is asked again under them); the manual tag lock; the assignment locks
    of the slot's printer and of every printer the spool sits on, ascending;
    the slot's journal lock; then the transaction's first statement,
    :func:`_begin_tag_write`. Without a slot (a move on the shelf): the tag
    lock and the first statement.
    """
    from contextlib import AsyncExitStack

    from backend.app.main import _get_ams_assignment_lock
    from backend.app.services import spool_single_slot, spoolman_activity
    from backend.app.services.print_usage_journal import journal_lock
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.spool_tag_matcher import auto_assign_spool, is_bambu_tag

    slot = (data.printer_id, data.ams_id, data.tray_id) if data.printer_id is not None else None

    requested_uid = normalize_hex(data.tag_uid) or None
    requested_uuid = normalize_tray_uuid(data.tray_uuid) or None
    _validate_tag_input(data.tag_uid, requested_uid, "tag_uid")
    _validate_tag_input(data.tray_uuid, requested_uuid, "tray_uuid", exact_len=32)
    if requested_uuid and not is_bambu_tray_uuid(requested_uuid):
        requested_uuid = None  # not a Bambu tray UUID: the tag UID is the tag (12e543b1b)
    requested = _tag_pair(requested_uid, requested_uuid)
    if not any(requested) or len(requested[0] or "") > 32:
        raise _tag_refusal(422, "tag_required", "A usable RFID tag is required")

    lock_ids: list[int] = []
    if slot is not None:
        lock_ids = sorted({slot[0], *await spool_single_slot.printers_holding(db, spool_id=spool_id, keep=slot)})
    released = spool_single_slot.Released()
    moved_from: list[int] = []

    await db.commit()  # no read transaction is carried into the waits
    async with AsyncExitStack() as locks:
        if slot is not None:
            await locks.enter_async_context(spoolman_activity.slot_write("rfid_link_tag"))
            await locks.enter_async_context(spoolman_activity.first_evidence("rfid_link_tag"))
            await _refuse_in_spoolman_mode(db)
            await db.commit()
        await locks.enter_async_context(_manual_tag_lock())
        for printer_id in lock_ids:
            await locks.enter_async_context(_get_ams_assignment_lock(printer_id))
        if slot is not None:
            await locks.enter_async_context(journal_lock(slot[0]))
        try:
            await _begin_tag_write(db, Spool.__table__, spool_id)

            spool = (
                await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
            ).scalar_one_or_none()
            if not spool:
                raise HTTPException(404, "Spool not found")
            if spool.archived_at:
                raise HTTPException(400, "Cannot link tag to archived spool")

            uid, uuid = requested
            # Every spelling of the UID this write takes away: the two sides of a reel differ.
            uids: set[str] = set()
            source = None
            if data.source_spool_id is not None:
                source = await db.get(Spool, data.source_spool_id)
                if (
                    source is None
                    or source.archived_at
                    or not _same_tag(requested, _tag_pair(source.tag_uid, source.tray_uuid))
                ):
                    raise _tag_refusal(409, "source_spool_lost", "The source spool no longer holds this tag")
                if (
                    slot is None
                    and await db.scalar(
                        select(SpoolAssignment.id).where(SpoolAssignment.spool_id == source.id).limit(1)
                    )
                    is not None
                ):
                    raise _tag_refusal(
                        409, "source_assigned", "The source spool is in a printer slot: move its tag from that slot"
                    )
                source_uid, source_uuid = _tag_pair(source.tag_uid, source.tray_uuid)
                if source_uid:
                    uids.add(source_uid)
                uid, uuid = uid or source_uid, uuid or source_uuid

            tray = None
            if slot is not None:
                tray, _assigned = await _read_tag_slot(db, slot, (uid, uuid), data.source_spool_id)
                live_uid, live_uuid = _tag_pair(tray.get("tag_uid"), tray.get("tray_uuid"))
                if live_uid:
                    uids.add(live_uid)
                uid, uuid = uid or live_uid, uuid or live_uuid

            target_tag = _tag_pair(spool.tag_uid, spool.tray_uuid)
            if any(target_tag):
                if not _same_tag((uid, uuid), target_tag):
                    raise _tag_refusal(409, "target_has_other_tag", "The selected spool already has another tag")
                uid, uuid = uid or target_tag[0], uuid or target_tag[1]

            # Who else carries the tag: refused, or with ``move`` cleared. Read before anything is written.
            holders_by_field: list[tuple[str, list[Spool]]] = []
            for field, column, value in (("tag_uid", Spool.tag_uid, uid), ("tray_uuid", Spool.tray_uuid, uuid)):
                if not value:
                    continue
                values = {value} | (uids if field == "tag_uid" else set())
                holders = [
                    holder
                    for holder in (
                        await db.execute(
                            select(Spool)
                            .where(_stored_tag(column).in_(values), Spool.id != spool_id, Spool.archived_at.is_(None))
                            .order_by(Spool.id)
                        )
                    )
                    .scalars()
                    .all()
                    if source is None or holder.id != source.id
                ]
                if holders and not data.move:
                    raise tag_already_linked(field, holders[0].id)
                holders_by_field.append((field, holders))

            # The spool sits in one slot: its other slots go in this transaction, and a
            # slot that feeds a running print refuses the whole write before anything changes.
            if slot is not None:
                try:
                    released = await spool_single_slot.release_other_slots(
                        db, spool_id=spool_id, keep=slot, locked=set(lock_ids), refuse=True
                    )
                except spool_single_slot.SpoolFeedsPrint as feeding:
                    raise spool_single_slot.refusal(feeding) from feeding

            if source is not None:
                spool.tag_type = source.tag_type
                spool.data_origin = "rfid_linked" if source.data_origin == "rfid_auto" else source.data_origin
                # Older imports may spell the stored UID with separators: the verified
                # source loses its tag whatever the stored text is.
                _clear_tag(source)
                moved_from.append(source.id)
            for field, holders in holders_by_field:
                for holder in holders:
                    _clear_tag(holder)
                    moved_from.append(holder.id)
                column = Spool.tag_uid if field == "tag_uid" else Spool.tray_uuid
                values = {uid if field == "tag_uid" else uuid} | (uids if field == "tag_uid" else set())
                # Auto-clear from archived spools (tag recycling)
                for old_spool in (
                    (
                        await db.execute(
                            select(Spool).where(
                                _stored_tag(column).in_(values), Spool.id != spool_id, Spool.archived_at.is_not(None)
                            )
                        )
                    )
                    .scalars()
                    .all()
                ):
                    setattr(old_spool, field, None)
            if moved_from:
                await db.flush()

            spool.tag_uid = uid
            spool.tray_uuid = uuid
            if not data.move:
                if tray is not None:
                    bambu = is_bambu_tag(
                        tray.get("tag_uid", ""), tray.get("tray_uuid", ""), tray.get("tray_info_idx", "")
                    )
                    spool.tag_type = "bambulab" if bambu else "generic"
                    spool.data_origin = "rfid_linked" if bambu else "nfc_link"
                else:
                    if data.tag_type is not None:
                        spool.tag_type = data.tag_type
                    if data.data_origin is not None:
                        spool.data_origin = data.data_origin

            if slot is not None:
                await db.flush()
                await auto_assign_spool(
                    *slot,
                    spool,
                    printer_manager,
                    db,
                    tray_info_idx=(tray or {}).get("tray_info_idx") or "",
                    live_tray=tray,
                )
                if released.deferred:
                    spool_single_slot.defer_elsewhere(slot[0], spool_id, slot)
            await db.commit()
            if slot is not None and tray is not None:
                # The tag set its own profile; a spool with a preset of its own gets that
                # one, as on an RFID match (C33, upstream #3514). Under the slot's lock;
                # never raises.
                from backend.app.services.tag_preset import apply_internal_spool_preset

                await apply_internal_spool_preset(
                    db,
                    printer_id=slot[0],
                    ams_id=slot[1],
                    tray_id=slot[2],
                    spool=spool,
                    current_tray=tray,
                    new_load=True,
                )
        except Exception:
            # The write lock is the transaction's: released here, under the locks.
            await db.rollback()
            raise

    if moved_from:
        logger.info("Moved RFID tag from spool(s) %s to spool %d", sorted(set(moved_from)), spool_id)
    if slot is not None:
        await spool_single_slot.announce(released.vacated)
        await spool_single_slot.release_elsewhere(slot[0])
        # The tag door's slot gets its spool's weight once committed (G03 §W4, input 2).
        from backend.app.services import slot_filament_weight

        slot_filament_weight.request_pass(slot[0])
        await ws_manager.broadcast(
            {"type": "spool_assignment_changed", "printer_id": slot[0], "ams_id": slot[1], "tray_id": slot[2]}
        )
    await ws_manager.broadcast({"type": "inventory_changed"})
    result = await db.execute(
        select(Spool)
        .options(selectinload(Spool.k_profiles))
        .where(Spool.id == spool_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


# ── Usage History ─────────────────────────────────────────────────────────────


@router.get("/spools/{spool_id}/usage", response_model=list[SpoolUsageHistoryResponse])
async def get_spool_usage_history(
    request: Request,
    spool_id: int,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """Get usage history for a specific spool — its prints on the printers the caller reaches,
    and the corrections of no printer (N62)."""
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    # Verify spool exists
    spool_result = await db.execute(select(Spool).where(Spool.id == spool_id))
    if not spool_result.scalar_one_or_none():
        raise HTTPException(404, "Spool not found")

    result = await db.execute(
        select(SpoolUsageHistory)
        .where(SpoolUsageHistory.spool_id == spool_id, *_usage_scope(request, SpoolUsageHistory.printer_id))
        # id breaks the tie: a runout close-out lands in the same second as
        # the print's own rows, and date alone shows them in random order
        .order_by(SpoolUsageHistory.created_at.desc(), SpoolUsageHistory.id.desc())
        .limit(limit)
    )
    return await _usage_responses(db, result.scalars().all())


async def _usage_responses(db: AsyncSession, rows) -> list[SpoolUsageHistoryResponse]:
    """Usage rows as the API answers them, a calibration print's charge marked (``archive_listing``)."""
    rows = list(rows)
    calibration = await archive_listing.calibration_archive_ids(db, (row.archive_id for row in rows))
    return [
        SpoolUsageHistoryResponse.model_validate(row).model_copy(
            update={"is_calibration": row.archive_id in calibration}
        )
        for row in rows
    ]


_USAGE_PRINTER_ID_PATTERN = r"^(__none__|\d+)$"


def _usage_scope(request: Request, column) -> list:
    """N62: usage rows of the printers the caller reaches, and those of no printer."""
    from backend.app.core.printer_scope import request_printer_scope, where as printer_scope_where

    clause = printer_scope_where(request_printer_scope(request), column)
    return [] if clause is None else [clause]


@router.get("/usage/facets", response_model=SpoolUsageFacets)
async def get_usage_history_facets(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
):
    """The dropdown options for the History view's filters.

    Computed over EVERY usage row, not over the current selection — see
    ``spool_usage_service.usage_facets``. Declared before the plain ``/usage``
    route so the literal path segment matches here.
    """
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    facets = await spool_usage_service.usage_facets(db, filters=_usage_scope(request, SpoolUsageHistory.printer_id))
    return SpoolUsageFacets(
        statuses=facets["statuses"],
        printers=[SpoolUsageFacetPrinter(**row) for row in facets["printers"]],
        materials=facets["materials"],
        brands=facets["brands"],
    )


@router.get("/usage", response_model=None)
async def get_all_usage_history(
    request: Request,
    limit: int = 100,
    printer_id: str | None = Query(
        None,
        # A sentinel rides in this param (``__none__`` = charged to no printer),
        # so it is a validated string rather than an int — the same shape
        # ``location_id`` uses on the spool list. A legacy caller sending a bare
        # id still matches the pattern and still means what it always did.
        pattern=_USAGE_PRINTER_ID_PATTERN,
        description="Printer id, or '__none__' for rows recorded against no printer",
    ),
    spool_id: int | None = Query(None, description="Paged mode only"),
    status: list[str] = Query(default_factory=list, description="Paged mode only; repeatable – any of them matches"),
    material: str | None = Query(None, description="Paged mode only"),
    brand: str | None = Query(None, description="Paged mode only"),
    archived: str | None = Query(
        None,
        pattern="^(active|archived)$",
        description="Paged mode only; the SPOOL's state. Omitted means BOTH – the default here, unlike /spools",
    ),
    assigned: str | None = Query(
        None,
        pattern="^(assigned|unassigned)$",
        description="Paged mode only; whether the SPOOL sits in a printer. Omitted means both",
    ),
    date_from: datetime | None = Query(None, description="Paged mode only; inclusive, an absolute instant (UTC)"),
    date_to: datetime | None = Query(None, description="Paged mode only; EXCLUSIVE, an absolute instant (UTC)"),
    q: str | None = Query(None, description="Paged mode only; tokenised match over print name, spool and printer"),
    sort_by: str | None = Query(
        None,
        description=(
            "<column>_asc|_desc – see spool_usage_service._usage_sort_columns "
            "plus the composite 'spool' key. Omitted keeps newest-first."
        ),
    ),
    page: int | None = Query(None, ge=1, description="Omit entirely for the legacy flat-array response"),
    per_page: int = Query(50, ge=1, le=200),
    all: bool = Query(False, description="With page set, skip pagination and return every matching row"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[SpoolUsageHistoryResponse] | SpoolUsagePage:
    """Global filament-usage history.

    Server-driven list (2026-09-01 — the Inventory page's History view), on the
    same contract as ``GET /spools``: every filter param feeds
    ``spool_usage_service.build_usage_filters``, the SAME condition list driving
    the page query, ``meta.total`` and ``totals``.

    ``page`` is the compat switch. Omit it and the response stays today's flat
    ``list[SpoolUsageHistoryResponse]`` honouring only ``limit`` and
    ``printer_id`` — this endpoint is public API and predates the view. Pass it
    and the response becomes ``{"items": [...], "meta": {...}, "totals": {...}}``
    of ``SpoolUsageListItem``, which carries the spool's identity and the
    printer's NAME resolved in the same query.

    ⚠️ ``totals`` covers the whole filter, not the page — that is the number the
    view exists to show, and one computed over the fifty visible rows would
    answer a question nobody asked.
    """
    if page is None:
        from backend.app.models.spool_usage_history import SpoolUsageHistory

        query = (
            select(SpoolUsageHistory)
            .order_by(SpoolUsageHistory.created_at.desc(), SpoolUsageHistory.id.desc())
            .limit(limit)
        )
        if printer_id == "__none__":
            query = query.where(SpoolUsageHistory.printer_id.is_(None))
        elif printer_id is not None:
            query = query.where(SpoolUsageHistory.printer_id == int(printer_id))
        query = query.where(*_usage_scope(request, SpoolUsageHistory.printer_id))
        result = await db.execute(query)
        return await _usage_responses(db, result.scalars().all())

    filters = spool_usage_service.build_usage_filters(
        display_name_template=await inventory_service.spool_display_template(db),
        statuses=status or None,
        printer_id=printer_id,
        spool_id=spool_id,
        material=material,
        brand=brand,
        archived=archived,
        assigned=assigned,
        date_from=date_from,
        date_to=date_to,
        q=q,
    )
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    filters.extend(_usage_scope(request, SpoolUsageHistory.printer_id))

    offset, page_limit = (0, None) if all else ((page - 1) * per_page, per_page)

    total = await spool_usage_service.count_usage(db, filters=filters)
    rows = await spool_usage_service.list_usage(db, filters=filters, sort_by=sort_by, limit=page_limit, offset=offset)
    totals = await spool_usage_service.usage_totals(db, filters=filters)
    calibration = await archive_listing.calibration_archive_ids(db, (row.archive_id for row, *_ in rows))

    return SpoolUsagePage(
        items=[
            SpoolUsageListItem(
                id=row.id,
                spool_id=row.spool_id,
                created_at=row.created_at,
                weight_used=row.weight_used,
                percent_used=row.percent_used,
                status=row.status,
                cost=row.cost,
                print_name=row.print_name,
                archive_id=row.archive_id,
                is_calibration=row.archive_id in calibration,
                printer_id=row.printer_id,
                printer_name=printer.name if printer else None,
                printer_archived=bool(printer and printer.archived),
                spool=None
                if spool is None
                else SpoolUsageSpoolRef(
                    id=spool.id,
                    material=spool.material,
                    subtype=spool.subtype,
                    brand=spool.brand,
                    color_name=spool.color_name,
                    rgba=spool.rgba,
                    slicer_filament_name=spool.slicer_filament_name,
                    note=spool.note,
                    label_weight=spool.label_weight,
                    weight_used=spool.weight_used,
                    cost_per_kg=spool.cost_per_kg,
                    purchase_date=spool.purchase_date,
                    filament_diameter=spool.filament_diameter,
                    lot=spool.lot,
                    archived=spool.archived_at is not None,
                ),
            )
            for row, spool, printer in rows
        ],
        meta=PaginationMeta(
            total=total,
            current_page=1 if all else page,
            per_page=(total or 1) if all else per_page,
            last_page=1 if all else max(1, math.ceil(total / per_page)),
        ),
        totals=SpoolUsageTotals(weight_used=totals["weight_used"], cost=totals["cost"]),
    )


async def _return_usage_weight(db: AsyncSession, spool: "Spool | None", rows: list) -> None:
    """Hand the weight recorded by ``rows`` back to their spool.

    Both delete paths (per-row and clear-all) funnel through here so they behave
    identically. Deleting usage history means "this consumption no longer counts
    against the spool": ``spool.weight_used`` drops by the rows' total (clamped at
    0; the filament becomes available again, remaining weight goes up) and the
    "total consumed" baseline is pulled down to stay <= the counter.

    The print's archive keeps its weight: it is the print's own, never the
    inventory's (owner 2026-12-12) -- the filament went through the nozzle
    whichever spool the history charged it to.

    Caller is responsible for deleting the rows and committing.
    """
    if not rows:
        return

    total = sum((r.weight_used or 0) for r in rows)
    if spool is not None:
        spool.weight_used = max(0.0, round((spool.weight_used or 0) - total, 1))
        if (spool.weight_used_baseline or 0) > spool.weight_used:
            spool.weight_used_baseline = spool.weight_used
        # Consumption was given back, so the spool may be above its low-stock
        # line again. Re-arm the warning (m117) rather than leave it latched on
        # a figure that is no longer true; the next print re-decides.
        spool.low_stock_notified = False


@router.delete("/spools/{spool_id}/usage", response_model=SpoolResponse)
async def clear_spool_usage_history(
    spool_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Clear all usage history for a spool, returning the weight to the spool.

    Same accounting as the per-row delete (see :func:`_return_usage_weight`):
    every cleared row's weight goes back to the spool; only print contributions
    are removed from the linked archive's grams.
    """
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    spool = (await db.execute(select(Spool).where(Spool.id == spool_id))).scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")

    rows = list(
        (await db.execute(select(SpoolUsageHistory).where(SpoolUsageHistory.spool_id == spool_id))).scalars().all()
    )
    await _return_usage_weight(db, spool, rows)
    for row in rows:
        await db.delete(row)
    await db.commit()

    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    await ws_manager.broadcast({"type": "inventory_changed"})
    return result.scalar_one()


@router.delete("/spools/{spool_id}/usage/{usage_id}", response_model=SpoolResponse)
async def delete_spool_usage_record(
    spool_id: int,
    usage_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Delete a single usage-history row and return its weight to the spool.

    See :func:`_return_usage_weight` for the shared accounting (spool weight +
    linked-archive filament both drop by the row's weight, clamped at 0).
    """
    from backend.app.models.spool_usage_history import SpoolUsageHistory

    spool_result = await db.execute(select(Spool).where(Spool.id == spool_id))
    spool = spool_result.scalar_one_or_none()
    if not spool:
        raise HTTPException(404, "Spool not found")

    row_result = await db.execute(
        select(SpoolUsageHistory).where(
            SpoolUsageHistory.id == usage_id,
            SpoolUsageHistory.spool_id == spool_id,
        )
    )
    row = row_result.scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Usage record not found")

    await _return_usage_weight(db, spool, [row])
    await db.delete(row)
    await db.commit()

    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool_id))
    await ws_manager.broadcast({"type": "inventory_changed"})
    return result.scalar_one()


# ── AMS Weight Sync ──────────────────────────────────────────────────────────


@router.post("/sync-ams-weights")
async def sync_weights_from_ams(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Force-sync spool weight_used from live AMS remain% data.

    Overwrites the database weight_used for every assigned spool using the
    current AMS remain% from connected printers.  This is a manual recovery
    tool - it bypasses the normal "only increase" guard.

    A printer whose print is not booked yet (``usage_tracker.print_is_unbooked``) is left alone and
    counted in ``skipped_printers``: the print's own filament is still to be charged, and the AMS
    reading already contains part of it.
    """
    # Ascending spool id: every write below holds its spool's row until the
    # commit, so two requests walking the rows in different orders could hold
    # them crosswise on PostgreSQL. One order for all of them.
    from backend.app.core.printer_scope import request_printer_scope, where_strict
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.spool_tag_matcher import tagged_external_units
    from backend.app.services.usage_tracker import print_is_unbooked, sync_spool_weight_from_ams

    # N62: the slots of the printers the caller reaches.
    in_scope = where_strict(request_printer_scope(request), SpoolAssignment.printer_id)
    result = await db.execute(
        select(SpoolAssignment)
        .options(selectinload(SpoolAssignment.spool))
        .where(*([in_scope] if in_scope is not None else []))
        .order_by(SpoolAssignment.spool_id, SpoolAssignment.id)
    )
    assignments = list(result.scalars().all())
    logger.info("AMS weight sync: found %d assignments", len(assignments))

    synced = 0
    skipped = 0
    printing_printers: set[int] = set()

    for assignment in assignments:
        spool = assignment.spool
        if not spool:
            logger.debug("AMS weight sync: assignment %d has no spool", assignment.id)
            skipped += 1
            continue

        if spool.weight_locked:
            logger.debug("AMS weight sync: spool %d is weight-locked, skipping", spool.id)
            skipped += 1
            continue

        state = printer_manager.get_status(assignment.printer_id)
        if print_is_unbooked(assignment.printer_id, state):
            logger.info(
                "AMS weight sync: printer %d has a print that is not booked yet, skipping spool %d",
                assignment.printer_id,
                spool.id,
            )
            printing_printers.add(assignment.printer_id)
            skipped += 1
            continue
        # A printer that dropped off keeps its last report: that is no reading.
        if not state or not state.raw_data or getattr(state, "connected", True) is False:
            logger.info(
                "AMS weight sync: printer %d not connected, skipping spool %d",
                assignment.printer_id,
                spool.id,
            )
            skipped += 1
            continue

        ams_raw = state.raw_data.get("ams", [])
        if isinstance(ams_raw, dict):
            ams_raw = ams_raw.get("ams", [])
        # A tagged spool on an external input is weighed there too, as the automatic sync does (#3992).
        ams_raw = [*(ams_raw or []), *tagged_external_units(state.raw_data)]
        tray = _find_tray_in_ams_data(ams_raw, assignment.ams_id, assignment.tray_id)
        if not tray:
            logger.info(
                "AMS weight sync: no tray data for spool %d (printer %d AMS%d-T%d)",
                spool.id,
                assignment.printer_id,
                assignment.ams_id,
                assignment.tray_id,
            )
            skipped += 1
            continue

        remain_raw = tray.get("remain")
        if remain_raw is None:
            logger.debug("AMS weight sync: no remain value for spool %d", spool.id)
            skipped += 1
            continue

        try:
            remain_val = int(remain_raw)
        except (TypeError, ValueError):
            skipped += 1
            continue

        if remain_val < 0 or remain_val > 100:
            logger.debug("AMS weight sync: invalid remain=%s for spool %d", remain_raw, spool.id)
            skipped += 1
            continue

        # A tray that takes our weight shows our own figure (G03 §W7).
        from backend.app.services import slot_filament_weight as weights

        label = spool.label_weight
        if not weights.remain_is_a_reading(
            printer_manager.get_model(assignment.printer_id),
            (assignment.printer_id, assignment.ams_id, assignment.tray_id),
            (weights.INVENTORY, spool.id),
            tray,
            spool_tags=weights.inventory_spool_tags(spool),
            total=label,
            remaining=(label - (spool.weight_used or 0)) if isinstance(label, int | float) else None,
        ):
            logger.info("AMS weight sync: spool %d's tray shows BamDude's own weight, skipping", spool.id)
            skipped += 1
            continue

        # Firmware's own grams when it offers them, the percentage otherwise —
        # BS's precedence, in one place so the three call sites cannot drift.
        new_used = grams_used(tray.get("remain_g"), remain_val, spool.label_weight)
        if new_used is None:
            skipped += 1
            continue
        old_used = spool.weight_used or 0

        if round(old_used, 1) != new_used:
            logger.info(
                "AMS weight sync: spool %d weight_used %s -> %s (remain=%d%%, remain_g=%s)",
                spool.id,
                old_used,
                new_used,
                remain_val,
                tray.get("remain_g"),
            )
            # Shared with the live sync in ``main.on_ams_change``: an increase
            # earns a usage-history row (filament this instance never saw leave
            # the spool), a decrease re-arms the low-stock warning (m117).
            written = await sync_spool_weight_from_ams(
                db,
                spool,
                printer_id=assignment.printer_id,
                ams_id=assignment.ams_id,
                tray_id=assignment.tray_id,
                new_used=new_used,
            )
            # 0.0: the spool was weighed by hand (or written otherwise) after this request read it.
            if written:
                synced += 1
            else:
                skipped += 1
        else:
            skipped += 1

    await db.commit()
    # ``skipped_printers`` only when a printer was left alone because its print is not booked yet.
    answer = {"synced": synced, "skipped": skipped}
    if printing_printers:
        answer["skipped_printers"] = len(printing_printers)
    return answer


# ── Helpers ──────────────────────────────────────────────────────────────────


def tray_holds_filament(tray: dict) -> bool:
    """Is there filament physically in this AMS slot?

    ⚠️ ``exists`` (decoded from the printer's ``tray_exist_bits``) is the slot's
    own presence sensor and answers this directly and identically on every
    model, so it wins whenever it is present. The fallback below is the older
    reading of the same question and stays for pushes that carry no bit:

    * ``state == 11`` is Bambu's "filament fed to extruder";
    * some firmwares never set it — A1 Mini BMCU 01.07.02.00 and P1S Standard
      AMS 00.00.06.75 both always report ``state=3`` — so a non-empty
      ``tray_type`` outside the explicit empty states 9/10 counts too (upstream
      Bambuddy #1322 / f45aaea9);
    * ``state ∈ {9, 10}`` stays authoritative over a stale type.

    ⚠️ The fallback cannot see an UNLABELLED reel: no RFID and never configured
    means no ``tray_type``, and on a ``state=3`` firmware the slot then reads
    as empty while holding filament. The presence bit is exactly what closes
    that gap — which is why it is asked first, not last.

    ⚠️ **The external spool holder has no honest presence flag on any model** —
    an empty holder still reports filament, and BambuStudio shows it loaded as
    well. A ``vt_tray`` entry therefore carries no ``exists`` key here (only AMS
    trays are annotated), so it lands on the fallback, which is all anyone has
    for it. Never annotate the external's flag to "fix" that.
    """
    exists = tray.get("exists")
    if exists is not None:
        return bool(exists)
    state = tray.get("state")
    return state == 11 or (state not in (9, 10) and bool((tray.get("tray_type") or "").strip()))


def _find_tray_in_ams_data(ams_data: list, ams_id: int, tray_id: int) -> dict | None:
    """Find a specific tray in the AMS data structure."""
    if not ams_data:
        return None
    for ams_unit in ams_data:
        if int(ams_unit.get("id", -1)) != ams_id:
            continue
        for tray in ams_unit.get("tray", []):
            if int(tray.get("id", -1)) == tray_id:
                return tray
    return None


# ── Filament SKU Settings (reorder forecasting) ───────────────────────────────
#
# Adapted from upstream Bambuddy 37c9d5f2 (#1184). The SKU tuple
# (material, subtype, brand) keys reorder configuration. Forecasting itself
# runs client-side in ForecastPanel.tsx; these endpoints just persist
# operator preferences. Upstream's `RequireAnyPermissionIfAuthEnabled` is
# replaced with our auth-always-on `RequireAnyPermission` per CLAUDE.md.


class FilamentSkuSettingsResponse(BaseModel):
    id: int
    material: str
    subtype: str | None
    brand: str | None
    color_name: str | None
    lead_time_days: int
    safety_margin_value: int
    safety_margin_unit: str
    alerts_snoozed: bool = False

    class Config:
        from_attributes = True


class FilamentSkuSettingsUpsert(BaseModel):
    material: str
    subtype: str | None = None
    brand: str | None = None
    color_name: str | None = None
    lead_time_days: int = Field(0, ge=0)
    safety_margin_value: int = Field(14, ge=0)
    # The forecast math is client-side; this enum is the only server-side
    # guard against a unit no reader understands.
    safety_margin_unit: Literal["days", "g", "kg"] = "days"
    alerts_snoozed: bool = False


@router.get("/sku-settings", response_model=list[FilamentSkuSettingsResponse])
async def list_sku_settings(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_READ, Permission.INVENTORY_FORECAST_READ),
):
    """List all filament SKU reorder settings."""
    from backend.app.models.filament_sku_settings import FilamentSkuSettings

    result = await db.execute(
        select(FilamentSkuSettings).order_by(FilamentSkuSettings.material, FilamentSkuSettings.brand)
    )
    return list(result.scalars().all())


@router.post("/sku-settings", response_model=FilamentSkuSettingsResponse)
async def upsert_sku_settings(
    data: FilamentSkuSettingsUpsert,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_FORECAST_WRITE, Permission.INVENTORY_UPDATE),
):
    """Create or update reorder settings for a filament SKU (material/subtype/brand)."""
    from backend.app.models.filament_sku_settings import FilamentSkuSettings

    result = await db.execute(
        select(FilamentSkuSettings).where(
            FilamentSkuSettings.material == data.material,
            FilamentSkuSettings.subtype == data.subtype,
            FilamentSkuSettings.brand == data.brand,
            FilamentSkuSettings.color_name == data.color_name,
        )
    )
    row = result.scalar_one_or_none()
    if row:
        row.lead_time_days = data.lead_time_days
        row.safety_margin_value = data.safety_margin_value
        row.safety_margin_unit = data.safety_margin_unit
        row.alerts_snoozed = data.alerts_snoozed
    else:
        row = FilamentSkuSettings(
            material=data.material,
            subtype=data.subtype,
            brand=data.brand,
            color_name=data.color_name,
            lead_time_days=data.lead_time_days,
            safety_margin_value=data.safety_margin_value,
            safety_margin_unit=data.safety_margin_unit,
            alerts_snoozed=data.alerts_snoozed,
        )
        db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# ── Shopping List ─────────────────────────────────────────────────────────────


class ShoppingListItemResponse(BaseModel):
    id: int
    material: str
    subtype: str | None
    brand: str | None
    color_name: str | None
    quantity_spools: int
    note: str | None
    status: str
    purchased_at: str | None
    added_at: str

    class Config:
        from_attributes = True


class ShoppingListItemCreate(BaseModel):
    material: str
    subtype: str | None = None
    brand: str | None = None
    color_name: str | None = None
    quantity_spools: int = 1
    note: str | None = None


class ShoppingListItemStatusUpdate(BaseModel):
    status: str  # pending | purchased | received


def _shopping_list_item_to_response(item) -> "ShoppingListItemResponse":
    return ShoppingListItemResponse(
        id=item.id,
        material=item.material,
        subtype=item.subtype,
        brand=item.brand,
        color_name=item.color_name,
        quantity_spools=item.quantity_spools,
        note=item.note,
        status=item.status or "pending",
        purchased_at=item.purchased_at.isoformat() if item.purchased_at else None,
        added_at=item.added_at.isoformat() if item.added_at else "",
    )


@router.get("/shopping-list", response_model=list[ShoppingListItemResponse])
async def get_shopping_list(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_READ, Permission.INVENTORY_FORECAST_READ),
):
    """Get the filament shopping list."""
    from backend.app.models.shopping_list import ShoppingListItem

    result = await db.execute(select(ShoppingListItem).order_by(ShoppingListItem.added_at.desc()))
    return [_shopping_list_item_to_response(i) for i in result.scalars().all()]


@router.post("/shopping-list", response_model=ShoppingListItemResponse)
async def add_to_shopping_list(
    data: ShoppingListItemCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_FORECAST_WRITE, Permission.INVENTORY_UPDATE),
):
    """Add a filament SKU to the shopping list."""
    from backend.app.models.shopping_list import ShoppingListItem

    item = ShoppingListItem(
        material=data.material,
        subtype=data.subtype,
        brand=data.brand,
        color_name=data.color_name,
        quantity_spools=data.quantity_spools,
        note=data.note,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _shopping_list_item_to_response(item)


@router.patch("/shopping-list/{item_id}/status", response_model=ShoppingListItemResponse)
async def update_shopping_list_status(
    item_id: int,
    data: ShoppingListItemStatusUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_FORECAST_WRITE, Permission.INVENTORY_UPDATE),
):
    """Update the purchase status of a shopping list item."""
    from datetime import datetime, timezone

    from backend.app.models.shopping_list import ShoppingListItem

    if data.status not in ("pending", "purchased", "received"):
        raise HTTPException(400, "Invalid status")

    result = await db.execute(select(ShoppingListItem).where(ShoppingListItem.id == item_id))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "Item not found")

    item.status = data.status
    if data.status in ("purchased", "received") and item.purchased_at is None:
        item.purchased_at = datetime.now(timezone.utc)
    elif data.status == "pending":
        item.purchased_at = None

    await db.commit()
    await db.refresh(item)
    return _shopping_list_item_to_response(item)


@router.delete("/shopping-list/{item_id}")
async def remove_from_shopping_list(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_FORECAST_WRITE, Permission.INVENTORY_UPDATE),
):
    """Remove a single item from the shopping list."""
    from backend.app.models.shopping_list import ShoppingListItem

    result = await db.execute(select(ShoppingListItem).where(ShoppingListItem.id == item_id))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(404, "Item not found")
    await db.delete(item)
    await db.commit()
    return {"status": "deleted"}


@router.delete("/shopping-list")
async def clear_shopping_list(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_FORECAST_WRITE, Permission.INVENTORY_UPDATE),
):
    """Clear all items from the shopping list."""
    from backend.app.models.shopping_list import ShoppingListItem

    result = await db.execute(delete(ShoppingListItem).returning(ShoppingListItem.id))
    deleted = len(result.fetchall())
    await db.commit()
    return {"deleted": deleted}


# ── Server-computed forecast (task 3, 2026-08-29 forecast-server-side) ────────
#
# The four endpoints the Forecast tab renders from. Every number comes from
# `forecast_engine.compute_forecast` (the ONE math owner); sorting, filtering,
# paging and the CSV happen HERE over the finished rows — tens of them — so
# exactly one page's worth leaves the server. The sort semantics port the
# client comparator (ForecastPanel.tsx:361-399) verbatim, including its
# direction-blind 999999 days_left sentinel, plus a stable 4-part-SKU-key
# tiebreak the client never needed (it re-sorted a whole in-memory array; a
# paged walk cannot afford ties resolved by chance).

_FORECAST_SORT_KEYS = frozenset(
    {"material", "spools", "used", "days_left", "stock", "empty_by", "reorder_by", "reserved", "free"}
)
_FORECAST_DEFAULT_SORT = "material_asc"  # the client's loadSort fallback: key 'material', dir 'asc'
_FORECAST_CHART_DAY_CHOICES = (7, 30, 180)  # the client's CHART_TIMEFRAMES

# Today's client downloadCsv header strings, en locale (CSV files are data,
# not UI — the same ruling the client CSV lived by; spec §3).
_SHOPPING_LIST_CSV_HEADERS = [
    "Qty",
    "Material",
    "Brand",
    "Subtype",
    "Color",
    "Weight (g)",
    "Lead Time (d)",
    "Expected Restock",
    "Status",
    "Note",
]


def _js_round(value: float) -> int:
    """JS Math.round — halves go UP (toward +∞) where Python's round() banks
    to even. The chart/logistics gram values are ported client pixels; the tie
    behavior stays identical."""
    return math.floor(value + 0.5)


def _forecast_has_alert(row: forecast_engine.SkuForecastRow) -> bool:
    """The client's badge predicate: an un-snoozed stock-break, reorder, or over-commitment.

    Over-commitment counts even with no rate (spec §6) — it is a fact about
    promises, not about pace, and a rate-less row would otherwise hide the one
    alarm it can raise.
    """
    return (row.stock_break_alert or row.reorder_alert or row.over_committed) and not row.alerts_snoozed


def _forecast_sort_rows(
    rows: list[forecast_engine.SkuForecastRow], sort_by: str | None
) -> list[forecast_engine.SkuForecastRow]:
    """The client comparator, server-side, over finished rows.

    Dateless rows sink to the end whatever the direction (the client flips the
    Infinity sentinel WITH the direction); ``days_left`` instead keeps the
    client's direction-blind 999999 — so rate-less rows LEAD a descending
    days_left sort, a quirk ported deliberately rather than "fixed".
    """
    sort_by = sort_by or _FORECAST_DEFAULT_SORT
    key_name, sep, direction = sort_by.rpartition("_")
    if not sep or direction not in ("asc", "desc") or key_name not in _FORECAST_SORT_KEYS:
        raise HTTPException(
            status_code=400,
            detail=(
                "Unsupported sort_by – expected <key>_asc|_desc with key one of: "
                + ", ".join(sorted(_FORECAST_SORT_KEYS))
            ),
        )
    descending = direction == "desc"
    dateless = -math.inf if descending else math.inf

    def primary(row: forecast_engine.SkuForecastRow) -> float | str:
        if key_name == "material":
            # The client's composite: [material, subtype ?? '', brand ?? ''].join(' ').toLowerCase()
            return " ".join((row.material or "", row.subtype or "", row.brand or "")).lower()
        if key_name == "spools":
            return row.total_spools
        if key_name == "used":
            return row.total_used_g
        if key_name == "days_left":
            return row.days_remaining if row.days_remaining is not None else 999999
        if key_name == "stock":
            return row.total_remaining_g
        if key_name == "reserved":
            return row.reserved_g
        if key_name == "free":
            return row.free_g
        anchor = row.projected_empty_date if key_name == "empty_by" else row.reorder_trigger_date
        return anchor.toordinal() if anchor is not None else dateless

    # Two stable passes: collapsed SKU key first, the primary second. Python's
    # sort keeps equal elements in place even with reverse=True, so equal
    # primaries stay in ascending-SKU order in BOTH directions — which is what
    # makes a page walk over ties repeat-free and skip-free.
    ordered = sorted(rows, key=lambda r: forecast_engine.sku_key(r.material, r.subtype, r.brand, r.color_name))
    ordered.sort(key=primary, reverse=descending)
    return ordered


@router.get("/forecast", response_model=ForecastListPage)
async def get_inventory_forecast(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    all: bool = Query(False, description="Skip pagination and return every matching row"),
    sort_by: str | None = Query(
        None, description="<key>_asc|_desc over the client sort-key set; omitted means material_asc"
    ),
    material: str | None = Query(None, description="Exact match"),
    brand: str | None = Query(None, description="Exact match"),
    alerts_only: bool = Query(False, description="Only rows with an un-snoozed stock-break or reorder alert"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_READ, Permission.INVENTORY_FORECAST_READ),
) -> ForecastListPage:
    """One server-sorted, server-filtered page of finished forecast rows.

    ``alert_count`` counts un-snoozed alert rows across the WHOLE farm — the
    client's badge read the unfiltered set, so the filters must not move it;
    ``meta.total`` counts the filtered set.
    """
    result = await forecast_engine.compute_forecast_full(db)
    rows = result.rows
    alert_count = sum(1 for r in rows if _forecast_has_alert(r))

    if material is not None:
        rows = [r for r in rows if r.material == material]
    if brand is not None:
        rows = [r for r in rows if r.brand == brand]
    if alerts_only:
        rows = [r for r in rows if _forecast_has_alert(r)]

    ordered = _forecast_sort_rows(rows, sort_by)
    total = len(ordered)
    page_rows = ordered if all else ordered[(page - 1) * per_page : (page - 1) * per_page + per_page]

    return ForecastListPage(
        items=[SkuForecastRowResponse.model_validate(r) for r in page_rows],
        meta=PaginationMeta(
            total=total,
            current_page=1 if all else page,
            per_page=(total or 1) if all else per_page,
            last_page=1 if all else max(1, math.ceil(total / per_page)),
        ),
        alert_count=alert_count,
        global_lead_time_days=await forecast_engine._global_lead_time_days(db),
        unmatched_reserved=[
            UnmatchedReservedResponse(material=u.material, colour=u.colour, grams=u.grams)
            for u in result.unmatched_reserved
        ],
        reserved_incomplete=result.reserved_incomplete,
    )


@router.get("/forecast/chart", response_model=ForecastChartResponse)
async def get_inventory_forecast_chart(
    days: int = Query(30, description="7, 30 or 180 – the client's chart timeframes"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_READ, Permission.INVENTORY_FORECAST_READ),
) -> ForecastChartResponse:
    """The top-5 SKUs by burned grams: day-bucketed usage + depletion projection.

    The usage series is a NEW capability (spec §2.2 as corrected after the T2
    review — the shipped client chart drew the projection only): the record of
    what was burned, reset spools included. The projection ports
    ``buildProjectionSeries`` — Math.round for display, clamp at zero, stop
    after pushing the first zero.
    """
    if days not in _FORECAST_CHART_DAY_CHOICES:
        raise HTTPException(status_code=400, detail="days must be one of 7, 30, 180")

    # ⚠️ The engine's clock, not a second wall-clock read of our own. All three
    # forecast routes did the latter and passed the result in, which bypassed
    # any pin a test had set - see forecast_engine.now_utc().
    now = forecast_engine.now_utc()
    today = now.date()
    # No orders are read here: the chart, the logistics bumps and the shopping
    # list all draw from the PHYSICAL remaining and never touch a reorder date
    # (vault 60-specs/forecast-reserved-by-orders-spec 3), so loading the farm
    # need would be a plan-engine walk per request for nothing.
    rows = await forecast_engine.compute_forecast(db, now=now, reserved=Needs())

    # The client drops rate-less rows BEFORE ranking (`dailyRateG !== null`),
    # then takes the 5 biggest consumers. The stable sort keeps the collapsed-
    # SKU order compute_forecast returns as the deterministic tie order.
    candidates = [r for r in rows if r.rate_g_day is not None]
    candidates.sort(key=lambda r: r.total_used_g, reverse=True)
    top = candidates[:5]

    sku_keys = [(r.material, r.subtype, r.brand, r.color_name) for r in top]
    usage = await forecast_engine.usage_day_series(db, sku_keys=sku_keys, days=days, now=now) if sku_keys else {}

    series: list[ForecastChartSeries] = []
    for row in top:
        rate = row.rate_g_day
        projection: list[tuple[date, int]] = []
        for offset in range(days + 1):
            raw = max(0.0, row.total_remaining_g - rate * offset)
            projection.append((today + timedelta(days=offset), _js_round(raw)))
            # Not ``raw == 0``: a mean one ulp under its value leaves 1e-14 g on the
            # empty day, and the series would run a day of zeros past it.
            if forecast_engine._depleted(raw, rate):
                break
        series.append(
            ForecastChartSeries(
                sku=ForecastChartSku(
                    material=row.material, subtype=row.subtype, brand=row.brand, color_name=row.color_name
                ),
                rgba=row.rgba,
                rop_g=row.reorder_point_g,
                usage=usage.get((row.material, row.subtype, row.brand, row.color_name), []),
                projection=projection,
            )
        )
    return ForecastChartResponse(series=series)


@router.get("/forecast/logistics", response_model=list[ForecastLogisticsRow])
async def get_inventory_forecast_logistics(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_READ, Permission.INVENTORY_FORECAST_READ),
) -> list[ForecastLogisticsRow]:
    """``CartLogisticsRow``'s computation for every shopping-list item, in the
    shopping-list GET's order (added_at desc — the set the panel renders).

    The series keeps the client's vertical-step trick: the arrival date appears
    twice (just-before, just-after the parcel lands). An item whose SKU has no
    forecast row or no positive rate gets ``series: null`` — the client's
    "no usage data" placeholder case, never an error.
    """
    from backend.app.models.shopping_list import ShoppingListItem

    # ⚠️ The engine's clock, not a second wall-clock read of our own. All three
    # forecast routes did the latter and passed the result in, which bypassed
    # any pin a test had set - see forecast_engine.now_utc().
    now = forecast_engine.now_utc()
    today = now.date()
    # No orders are read here: the chart, the logistics bumps and the shopping
    # list all draw from the PHYSICAL remaining and never touch a reorder date
    # (vault 60-specs/forecast-reserved-by-orders-spec 3), so loading the farm
    # need would be a plan-engine walk per request for nothing.
    rows = await forecast_engine.compute_forecast(db, now=now, reserved=Needs())
    by_key = {forecast_engine.sku_key(r.material, r.subtype, r.brand, r.color_name): r for r in rows}

    items = (await db.execute(select(ShoppingListItem).order_by(ShoppingListItem.added_at.desc()))).scalars().all()

    out: list[ForecastLogisticsRow] = []
    for item in items:
        row = by_key.get(forecast_engine.sku_key(item.material, item.subtype, item.brand, item.color_name))
        if row is None or row.rate_g_day is None or row.rate_g_day <= 0:
            out.append(
                ForecastLogisticsRow(
                    item_id=item.id,
                    series=None,
                    arrival_day=None,
                    rop_g=None,
                    safety_stock_g=None,
                    stock_break_day=None,
                    stock_break_before_arrival=False,
                )
            )
            continue

        rate = row.rate_g_day
        lead = row.eff_lead_time_days
        # The row's own archived-INCLUSIVE spool size — one rule for every
        # consumer of "how big is a spool of this SKU" (the client's cart
        # dialog, its bridge-gap count, the CSV below). The live totals cannot
        # answer it: a SKU held only by the archived window serves
        # total_spools 0, and the arrival bump would then be sized at the
        # fabricated 1000 g while the dialog that ordered it used the real
        # mean. None (no spool of the SKU carries a label weight at all) is
        # the ONLY case the guess survives.
        avg_spool_g = row.avg_spool_label_g if row.avg_spool_label_g is not None else 1000.0
        arrival_g = item.quantity_spools * avg_spool_g
        stock_at_arrival = max(0.0, row.total_remaining_g - rate * lead)
        peak_g = stock_at_arrival + arrival_g
        clamped_max = min(lead + forecast_engine._whole_days_up(peak_g / rate) + 5, 365)

        series: list[tuple[date, int]] = []
        for offset in range(clamped_max + 1):
            day = today + timedelta(days=offset)
            if offset == lead:
                series.append((day, _js_round(stock_at_arrival)))
                series.append((day, _js_round(peak_g)))
            elif offset < lead:
                series.append((day, _js_round(max(0.0, row.total_remaining_g - rate * offset))))
            else:
                series.append((day, _js_round(max(0.0, peak_g - rate * (offset - lead)))))

        # The client's stockBreaksAt memo verbatim (ForecastPanel.tsx:1701-1706):
        # floor(remaining/rate) when it lands before the lead time, else null —
        # this is the banner's user-facing number, and the flag is exactly its
        # non-nullness (hasBreak = stockBreaksAt !== null). NOT the series'
        # first zero: rounding puts that a day later in general.
        # SQL aggregates can put an exact decimal quantity one ULP below its
        # mathematical value (400 becomes 399.99999999999994), which made the
        # headline show day 7 for a precise 400 g / 50 g-per-day boundary.
        # The tolerance is in days and only compensates representational noise;
        # it cannot promote a meaningful fractional day.
        zero_day = forecast_engine._whole_days(row.total_remaining_g / rate)
        stock_break_day = zero_day if zero_day < lead else None

        out.append(
            ForecastLogisticsRow(
                item_id=item.id,
                series=series,
                arrival_day=lead,
                rop_g=row.reorder_point_g,
                safety_stock_g=row.safety_stock_g,
                stock_break_day=stock_break_day,
                stock_break_before_arrival=stock_break_day is not None,
            )
        )
    return out


@router.get("/shopping-list/export.csv")
async def export_shopping_list_csv(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequireAnyPermission(Permission.INVENTORY_READ, Permission.INVENTORY_FORECAST_READ),
) -> Response:
    """The shopping list as CSV — today's client ``downloadCsv``, server-made.

    Columns and the everything-quoted style are the client's; the restock date
    is ISO instead of the viewer-locale format (the server has no viewer
    locale — a named deviation, the columns otherwise identical).
    """
    from backend.app.models.shopping_list import ShoppingListItem

    # ⚠️ The engine's clock, not a second wall-clock read of our own. All three
    # forecast routes did the latter and passed the result in, which bypassed
    # any pin a test had set - see forecast_engine.now_utc().
    now = forecast_engine.now_utc()
    today = now.date()
    # No orders are read here: the chart, the logistics bumps and the shopping
    # list all draw from the PHYSICAL remaining and never touch a reorder date
    # (vault 60-specs/forecast-reserved-by-orders-spec 3), so loading the farm
    # need would be a plan-engine walk per request for nothing.
    rows = await forecast_engine.compute_forecast(db, now=now, reserved=Needs())
    by_key = {forecast_engine.sku_key(r.material, r.subtype, r.brand, r.color_name): r for r in rows}
    global_lead = await forecast_engine._global_lead_time_days(db)

    items = (await db.execute(select(ShoppingListItem).order_by(ShoppingListItem.added_at.desc()))).scalars().all()

    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow(_SHOPPING_LIST_CSV_HEADERS)
    for item in items:
        row = by_key.get(forecast_engine.sku_key(item.material, item.subtype, item.brand, item.color_name))
        # Same served mean as the logistics bump above (and the client's cart
        # dialog) — the Weight column must not price an archived-only SKU's
        # order at a fabricated 1000 g/spool.
        avg_spool_g = row.avg_spool_label_g if row is not None and row.avg_spool_label_g is not None else 1000.0
        lead = row.eff_lead_time_days if row is not None else global_lead
        restock = (today + timedelta(days=lead)).isoformat() if lead > 0 else ""
        values = [
            item.quantity_spools,
            item.material,
            item.brand or "",
            item.subtype or "",
            item.color_name or "",
            _js_round(item.quantity_spools * avg_spool_g),
            lead or "",
            restock,
            item.status or "pending",
            item.note or "",
        ]
        writer.writerow(csv_literal(value) for value in values)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="shopping-list.csv"'},
    )


class CreateSpoolFromSlotRequest(BaseModel):
    printer_id: int
    ams_id: int
    tray_id: int
    # The tag the person was shown (upstream #3658): a different tag in the slot
    # now is refused (409 tag_changed), never made into a spool.
    tag_uid: str | None = None
    tray_uuid: str | None = None


@router.post("/spools/from-slot", response_model=SpoolResponse)
async def create_spool_from_slot(
    req: CreateSpoolFromSlotRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Explicit user action: create an inventory spool from an AMS slot's current tray data.

    Used by the "+ Add to inventory" affordance when auto_add_unknown_rfid is disabled —
    the user looked at the slot and chose to register it. Also assigns the new spool
    to the slot in the same call.

    A door of the slot's assignment, under the locks of ``_link_tag_in_slot``. In
    order (upstream #3658, our idempotence kept): the slot is checked by
    ``_read_tag_slot`` (the tag the person was shown, when sent; a slot with no
    tag is refused -- it has no identity, and a spool made from it would be a
    ghost); a slot already assigned to the spool that carries its tag (a double
    click, a second tab, the AMS pass) answers that spool and writes nothing;
    another active spool carrying the tag answers 409 ``tag_already_linked``
    naming it; a slot assigned to another spool, 409 ``slot_assignment_changed``.
    """
    from backend.app.main import _get_ams_assignment_lock
    from backend.app.services import spool_single_slot, spoolman_activity
    from backend.app.services.print_usage_journal import journal_lock
    from backend.app.services.printer_manager import printer_manager
    from backend.app.services.spool_tag_matcher import auto_assign_spool, create_spool_from_tray

    # A built-in spool and its slot row: the third writer of the built-in ledger.
    await _refuse_in_spoolman_mode(db)

    slot = (req.printer_id, req.ams_id, req.tray_id)
    expected = None
    if req.tag_uid is not None or req.tray_uuid is not None:
        expected = _tag_pair(req.tag_uid, req.tray_uuid)
        if not any(expected):
            expected = None

    # The assignment may journal the slot's reel — a first Spoolman fact when a Spoolman binding
    # is still on file — so its admission comes before the lane, and the mode read above is asked
    # again under it (C047 acceptance A07) and under the slot-ledger write a switch of the mode
    # waits for before it empties this ledger (A08), taken first (A10).
    await db.commit()  # no read transaction is carried into the waits
    async with spoolman_activity.slot_write("rfid_from_slot"), spoolman_activity.first_evidence("rfid_from_slot"):
        await _refuse_in_spoolman_mode(db)
        await db.commit()
        async with _manual_tag_lock(), _get_ams_assignment_lock(req.printer_id), journal_lock(req.printer_id):
            try:
                await _begin_tag_write(db, Printer.__table__, req.printer_id)
                tray, assigned = await _read_tag_slot(db, slot, expected, None, any_assignment=True)
                live = _tag_pair(tray.get("tag_uid"), tray.get("tray_uuid"))
                if assigned is not None:
                    holder = await db.get(Spool, assigned)
                    if (
                        holder is not None
                        and holder.archived_at is None
                        and _same_tag(live, _tag_pair(holder.tag_uid, holder.tray_uuid))
                    ):
                        # A double click or a second browser: the slot holds this tag's spool already.
                        await db.commit()
                        result = await db.execute(
                            select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == assigned)
                        )
                        return result.scalar_one()
                for field, column, value in (
                    ("tag_uid", Spool.tag_uid, live[0]),
                    ("tray_uuid", Spool.tray_uuid, live[1]),
                ):
                    if not value:
                        continue
                    holder_id = await db.scalar(
                        select(Spool.id)
                        .where(_stored_tag(column) == value, Spool.archived_at.is_(None))
                        .order_by(Spool.id)
                        .limit(1)
                    )
                    if holder_id is not None:
                        raise tag_already_linked(field, holder_id)
                if assigned is not None:
                    raise _tag_refusal(409, "slot_assignment_changed", "The spool assigned to this slot has changed")
                spool = await create_spool_from_tray(db, tray)
                await auto_assign_spool(
                    req.printer_id,
                    req.ams_id,
                    req.tray_id,
                    spool,
                    printer_manager,
                    db,
                    tray_info_idx=tray.get("tray_info_idx", ""),
                    live_tray=tray,
                )
                await db.commit()
            except Exception:
                # The write lock is the transaction's: released here, under the process locks.
                await db.rollback()
                raise
    await spool_single_slot.release_elsewhere(req.printer_id)
    # The tag door's slot gets its spool's weight once committed (G03 §W4, input 2).
    from backend.app.services import slot_filament_weight

    slot_filament_weight.request_pass(req.printer_id)
    await ws_manager.broadcast({"type": "inventory_changed"})
    await ws_manager.broadcast(
        {
            "type": "spool_auto_assigned",
            "printer_id": req.printer_id,
            "ams_id": req.ams_id,
            "tray_id": req.tray_id,
            "spool_id": spool.id,
        }
    )
    result = await db.execute(select(Spool).options(selectinload(Spool.k_profiles)).where(Spool.id == spool.id))
    return result.scalar_one()
