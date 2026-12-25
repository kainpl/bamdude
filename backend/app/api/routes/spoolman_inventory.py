"""Spoolman inventory proxy endpoints.

Translates between Spoolman's data model and BamDude's internal
InventorySpool format so the frontend can use a single unified inventory UI
regardless of whether data comes from the local database or Spoolman.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes._spoolman_helpers import (
    NormalizedFilament,
    NormalizedVendorRef,
    _map_spoolman_spool,
    _safe_int,
    _safe_optional_float,
    assert_safe_spoolman_url,
    cost_per_kg_to_spoolman_price,
    split_filament_product_name,
    spoolman_cost_per_kg,
    spoolman_label_weight,
    spoolman_price_weight,
    spoolman_tare,
)
from backend.app.core.auth import RequirePermission
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.websocket import ws_manager
from backend.app.models.ams_label import AmsLabel
from backend.app.models.printer import Printer
from backend.app.models.settings import Settings
from backend.app.models.spoolman_k_profile import SpoolmanKProfile
from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
from backend.app.models.user import User
from backend.app.schemas.spool import SpoolKProfileBase, naive_utc
from backend.app.schemas.spoolman import (
    SlotAmsId,
    SlotTrayId,
    SpoolmanFilamentPatch,
    SpoolmanSlotAssignmentEnriched,
    slot_tray_in_range,
)
from backend.app.services import (
    spool_drying,
    spoolman_binding_fence,
    spoolman_slot_ledger,
    spoolman_slot_tags,
    spoolman_source_changes,
    spoolman_spool_identity,
)
from backend.app.services.ams_slot_presence import tray_definitely_empty
from backend.app.services.location_service import (
    enrich_spool_dicts_with_location_id,
    maybe_sync_spoolman_locations,
    resolve_spoolman_location_string,
)
from backend.app.services.printer_manager import printer_manager
from backend.app.services.spool_tag_matcher import tagged_external_units
from backend.app.services.spoolman import (
    NativeTagConflict,
    SpoolmanClient,
    SpoolmanClientError,
    SpoolmanNotFoundError,
    SpoolmanUnavailableError,
    ams_chip_uid,
    get_spoolman_client,
    init_spoolman_client,
    native_tag_uids,
)
from backend.app.services.spoolman_kprofile_link import resolve_spoolman_slot_kprofile
from backend.app.services.spoolman_native_tags import copy_extra_tags_to_native
from backend.app.services.spoolman_tracking import get_fallback_spool_tag_for_slot
from backend.app.services.spoolman_weights import spool_net_weight
from backend.app.services.tag_conflict import native_tag_refused, tag_already_linked
from backend.app.services.usage_tracker import print_is_unbooked
from backend.app.utils.color_utils import spoolman_color_hex
from backend.app.utils.filament_remaining import grams_remaining
from backend.app.utils.tag_normalization import is_bambu_tray_uuid

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/spoolman/inventory", tags=["spoolman-inventory"])


# Cache the last successful health-check timestamp to avoid a round-trip on
# every request.  A failed check clears the cache immediately.
_health_check_cache: dict[str, float] = {}
_HEALTH_CHECK_TTL = 30.0  # seconds


def _tag_cleared(val: str | None) -> bool:
    """Return True when a PATCH field explicitly removes a tag (null)."""
    return val is None


async def _clear_stale_tag_links(
    client: SpoolmanClient,
    *,
    tag: str,
    keep_spool_id: int,
    log_context: str,
) -> int:
    """Clear extra.tag on OTHER spools still claiming the given tag (#1457).

    A given AMS slot tag — whether a real RFID (tray_uuid/tag_uid) or the
    deterministic fallback derived from (printer_serial, ams_id, tray_id) for
    non-RFID slots — uniquely identifies one physical slot. When a spool is
    (re)bound to that slot via Assign or Link, any other Spoolman spool whose
    extra.tag still holds the same value is stale and would resurface in the
    hover card / fill-level lookup.

    Best-effort: per-spool patch failures are logged and skipped, never raised.
    Returns the number of spools cleared.
    """
    if not tag:
        return 0
    tag_upper = tag.upper()

    try:
        spools = await client.get_spools()
    except (SpoolmanClientError, SpoolmanUnavailableError) as exc:
        logger.warning("Could not enumerate spools for stale-tag cleanup: %s", exc)
        return 0

    cleared = 0
    for spool in spools:
        spool_id = spool.get("id")
        if not spool_id or spool_id == keep_spool_id:
            continue
        extra = spool.get("extra") or {}
        raw_tag = extra.get("tag", "")
        if not raw_tag:
            continue
        clean_tag = raw_tag.strip('"').upper()
        if clean_tag != tag_upper:
            continue
        try:
            await client.merge_spool_extra(spool_id, {"tag": json.dumps("")})
            cleared += 1
            logger.info(
                "Cleared stale tag '%s' from Spoolman spool %s (%s; reassigned to spool %s)",
                tag_upper[:16],
                spool_id,
                log_context,
                keep_spool_id,
            )
        except (SpoolmanClientError, SpoolmanUnavailableError, SpoolmanNotFoundError) as exc:
            logger.warning(
                "Failed to clear stale tag on Spoolman spool %s: %s",
                spool_id,
                exc,
            )
        except spoolman_binding_fence.SpoolBeingDeleted:
            # A holder the re-link's preparation did not see and that is being deleted
            # (C047 S27): its tag goes with it; best-effort, like the failures above.
            logger.info("Stale tag on Spoolman spool %s left alone: the spool is being deleted", spool_id)
    return cleared


async def _clear_stale_slot_fallback_tag_links(
    client: SpoolmanClient,
    *,
    printer_serial: str,
    ams_id: int,
    tray_id: int,
    keep_spool_id: int,
) -> int:
    """Convenience wrapper: compute the slot's fallback tag and clear it from
    other spools. Used by the assign route, which identifies the slot by
    (printer, ams, tray) rather than by an explicit tag value.
    """
    fallback_tag = get_fallback_spool_tag_for_slot(printer_serial, ams_id, tray_id)
    if not fallback_tag:
        return 0
    return await _clear_stale_tag_links(
        client,
        tag=fallback_tag,
        keep_spool_id=keep_spool_id,
        log_context=f"printer={printer_serial} ams={ams_id} tray={tray_id}",
    )


async def _get_client(db: AsyncSession, *, source=None) -> SpoolmanClient:
    """Return a validated Spoolman client (URL checked, health-checked) or raise an HTTP error.

    ``source`` — a door's settled snapshot (``spoolman_source_changes.settled_snapshot``):
    the client is then built on the snapshot's mode and address, never on a later read
    (C047 acceptance A06).
    """
    if source is not None:
        return await _client_for(source.enabled, source.url)
    result = await db.execute(select(Settings))
    settings: dict[str, str] = {s.key: s.value for s in result.scalars().all()}

    enabled = settings.get("spoolman_enabled", "false").lower() == "true"
    url = settings.get("spoolman_url", "").strip()
    return await _client_for(enabled, url)


async def _client_for(enabled: bool, url: str) -> SpoolmanClient:
    """The validated client for the given mode and address — a door's source snapshot (C047 A06)."""
    if not enabled:
        raise HTTPException(status_code=400, detail="Spoolman integration is not enabled")
    if not url:
        raise HTTPException(status_code=400, detail="Spoolman URL is not configured")

    # SSRF guard: reject dangerous schemes, cloud-metadata IPs (169.254.169.254, 100.100.100.200,
    # fd00:ec2::254), multicast and unspecified addresses — loopback and RFC-1918 ranges are
    # intentionally permitted (Spoolman commonly runs on the same host or home LAN).
    # Raises ValueError with a descriptive message on any violation.
    try:
        assert_safe_spoolman_url(url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Re-use the cached client when URL is unchanged; reinitialise on URL change (cache invalidation).
    client = await get_spoolman_client()
    if not client or client.base_url != url.rstrip("/"):
        try:
            client = await init_spoolman_client(url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Only call health_check() when the cached result has expired.
    # Evict stale entries when URL changes (only one Spoolman URL is active at a time).
    if url not in _health_check_cache and _health_check_cache:
        _health_check_cache.clear()
    now = time.monotonic()
    last_ok = _health_check_cache.get(url, 0.0)
    if now - last_ok > _HEALTH_CHECK_TTL:
        if not await client.health_check():
            _health_check_cache.pop(url, None)
            raise HTTPException(status_code=503, detail="Spoolman server is not reachable")
        _health_check_cache[url] = now

    return client


@asynccontextmanager
async def _translate_spoolman_errors():
    """Translate Spoolman typed exceptions to HTTP errors for all inventory endpoints."""
    try:
        yield
    except SpoolmanNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Spool not found in Spoolman") from exc
    except SpoolmanClientError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "message": "Spoolman rejected the request",
                "upstream_status": exc.status_code,
                "upstream_body": getattr(exc, "response_text", ""),
            },
        ) from exc
    except SpoolmanUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Spoolman server is not reachable") from exc


def _raise_if_partial_failure(spools: list[dict], results: list, operation: str) -> None:
    """Raise HTTP 502 if any gather result is an exception, logging each failure."""
    failures = [(s["id"], r) for s, r in zip(spools, results, strict=True) if isinstance(r, BaseException)]
    if failures:
        logger.error(
            "Partial %s failure: %d/%d spools failed: %s",
            operation,
            len(failures),
            len(spools),
            [(sid, type(exc).__name__) for sid, exc in failures],
        )
        raise HTTPException(
            status_code=502,
            detail=f"{operation} partially applied: {len(spools) - len(failures)}/{len(spools)} spools updated",
        )


async def _apply_price_if_set(client: SpoolmanClient, spool: dict, cost_per_kg: float | None) -> tuple[dict, list[str]]:
    """Patch the spool price; return (updated_spool, warnings).

    Spoolman's spool price is what the whole spool cost, so the per-kg rate is
    converted at the net weight of the spool Spoolman just created (upstream
    #3194).

    Returns the original spool and a non-empty warnings list when the price
    update fails, so the caller can return HTTP 207 instead of silently
    discarding the price.
    """
    if cost_per_kg is None:
        return spool, []
    try:
        async with _translate_spoolman_errors():
            updated = await client.update_spool_full(
                spool["id"], price=cost_per_kg_to_spoolman_price(cost_per_kg, spoolman_price_weight(spool))
            )
        return updated, []
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise  # Propagate network/server errors — don't swallow Spoolman outages
        logger.warning(
            "Price update failed for spool %d; spool created without price (cost_per_kg=%s, status=%d)",
            spool["id"],
            cost_per_kg,
            exc.status_code,
        )
        return spool, [f"price_not_set: Spoolman rejected the price update (HTTP {exc.status_code})"]


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


_HEX_RE = re.compile(r"^[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$")


def _validate_rgba(v: str | None) -> str | None:
    if v is None:
        return v
    clean = v.removeprefix("#")
    if not _HEX_RE.match(clean):
        raise ValueError("rgba must be a 6 or 8 character hex string (RRGGBB or RRGGBBAA)")
    return clean.upper()


def _validate_storage_location(v: str | None) -> str | None:
    if v is not None and any(c in v for c in ("\r", "\n", "\x00")):
        raise ValueError("storage_location must not contain control characters")
    return v


class SpoolmanInventoryCreate(BaseModel):
    # When spoolman_filament_id is provided the caller has already chosen a filament from the
    # Spoolman catalog, so material (and other metadata) are optional — the backend skips
    # find_or_create_filament() and uses the supplied ID directly.
    spoolman_filament_id: int | None = Field(None, gt=0)
    material: str | None = Field(None, min_length=1, max_length=64)
    subtype: str | None = Field(None, max_length=64)
    brand: str | None = Field(None, max_length=128)
    color_name: str | None = Field(None, max_length=64)
    rgba: str | None = Field(None, max_length=8, description="6-digit hex (RRGGBB) or 8-digit (RRGGBBAA)")
    label_weight: int = Field(1000, ge=1, le=100_000)
    # Written to the spool's own ``spool_weight`` only when the caller names it;
    # left off, Spoolman stamps the filament's (or the vendor's) empty weight.
    core_weight: int = Field(250, ge=0, le=10_000)
    weight_used: float = Field(0.0, ge=0.0, le=100_000.0)
    note: str | None = Field(None, max_length=1000)
    cost_per_kg: float | None = Field(None, ge=0.0, le=1_000_000.0)
    storage_location: str | None = Field(None, max_length=255)
    location_id: int | None = Field(None, gt=0)
    # BambuStudio slicer preset for this spool. Spoolman has no native field
    # for this, so we persist it under the bambu_slicer_filament[_name] keys
    # in the spool's extra dict and read it back in _map_spoolman_spool.
    slicer_filament: str | None = Field(None, max_length=128)
    slicer_filament_name: str | None = Field(None, max_length=255)

    @field_validator("rgba")
    @classmethod
    def validate_rgba(cls, v: str | None) -> str | None:
        return _validate_rgba(v)

    @field_validator("storage_location")
    @classmethod
    def validate_storage_location(cls, v: str | None) -> str | None:
        return _validate_storage_location(v)

    @model_validator(mode="after")
    def validate_weight_consistency(self) -> SpoolmanInventoryCreate:
        # material is required only when the caller has not pre-selected a Spoolman filament
        if self.spoolman_filament_id is None and not self.material:
            raise ValueError("material is required when spoolman_filament_id is not provided")
        if self.weight_used > self.label_weight:
            raise ValueError("weight_used must not exceed label_weight")
        return self


class SpoolBulkIds(BaseModel):
    """Target spools for a bulk action carrying no other payload.

    ``min_length=1`` so an empty selection is a 422 rather than a silent 200
    the UI would report as "0 archived, success".
    """

    spool_ids: list[int] = Field(min_length=1)


class SpoolmanInventoryUpdate(BaseModel):
    material: str | None = Field(None, min_length=1, max_length=64)
    subtype: str | None = Field(None, max_length=64)
    brand: str | None = Field(None, max_length=128)
    color_name: str | None = Field(None, max_length=64)
    rgba: str | None = Field(None, max_length=8, description="6-digit hex (RRGGBB) or 8-digit (RRGGBBAA)")
    label_weight: int | None = Field(None, ge=1, le=100_000)
    # The spool's own empty weight (``spool_weight``); omitted = left alone.
    core_weight: int | None = Field(None, ge=0, le=10_000)
    weight_used: float | None = Field(None, ge=0.0, le=100_000.0)
    note: str | None = Field(None, max_length=1000)
    cost_per_kg: float | None = Field(None, ge=0.0, le=1_000_000.0)
    tag_uid: str | None = Field(None, min_length=8, max_length=30, pattern=r"^[0-9A-Fa-f]+$")
    tray_uuid: str | None = Field(None, min_length=32, max_length=32, pattern=r"^[0-9A-Fa-f]+$")
    storage_location: str | None = Field(None, max_length=255)
    location_id: int | None = Field(None, gt=0)
    # BambuStudio slicer preset — persisted to Spoolman extra dict (see Create
    # schema). Pass an empty string to clear; null/omitted leaves unchanged.
    slicer_filament: str | None = Field(None, max_length=128)
    slicer_filament_name: str | None = Field(None, max_length=255)
    # Set by hand for a spool dried outside an AMS; null clears it. Persisted
    # to the spool's extra dict like the slicer preset.
    last_dried_at: datetime | None = None

    @field_validator("rgba")
    @classmethod
    def validate_rgba(cls, v: str | None) -> str | None:
        return _validate_rgba(v)

    @field_validator("storage_location")
    @classmethod
    def validate_storage_location(cls, v: str | None) -> str | None:
        return _validate_storage_location(v)

    @field_validator("last_dried_at")
    @classmethod
    def validate_last_dried_at(cls, v: datetime | None) -> datetime | None:
        return naive_utc(v)

    @model_validator(mode="after")
    def validate_tag_fields(self) -> SpoolmanInventoryUpdate:
        # null = remove tag; non-null values rejected (use /tag endpoint to write tags)
        if self.tag_uid is not None:
            raise ValueError("tag_uid cannot be set via this endpoint; use PATCH /spools/{id}/tag to write tags")
        if self.tray_uuid is not None:
            raise ValueError("tray_uuid cannot be set via this endpoint; use PATCH /spools/{id}/tag to write tags")
        return self

    @model_validator(mode="after")
    def validate_weight_consistency(self) -> SpoolmanInventoryUpdate:
        if self.weight_used is not None and self.label_weight is not None:
            if self.weight_used > self.label_weight:
                raise ValueError("weight_used must not exceed label_weight")
        return self


class SpoolmanInventoryBulkCreate(BaseModel):
    spool: SpoolmanInventoryCreate
    quantity: int = Field(1, ge=1, le=50)


class SpoolWeightUpdate(BaseModel):
    weight_grams: float = Field(..., ge=0.0, le=100_000.0)


class SpoolTagLinkRequest(BaseModel):
    # Minimum 8 hex chars = 4-byte NFC UID (Bambu Lab hardware tags use 4-byte UIDs).
    tag_uid: str | None = Field(None, min_length=8, max_length=30, pattern=r"^[0-9A-Fa-f]+$")
    tray_uuid: str | None = Field(None, min_length=32, max_length=32, pattern=r"^[0-9A-Fa-f]+$")

    @field_validator("tag_uid")
    @classmethod
    def tag_uid_not_all_zeros(cls, v: str | None) -> str | None:
        if v is not None and all(c in "0" for c in v):
            raise ValueError("tag_uid must not be all-zero bytes")
        return v

    @model_validator(mode="after")
    def at_least_one(self) -> SpoolTagLinkRequest:
        if not self.tag_uid and not self.tray_uuid:
            raise ValueError("tag_uid or tray_uuid is required")
        return self


class SpoolSlotAssignmentRequest(BaseModel):
    spoolman_spool_id: int = Field(..., gt=0)
    printer_id: int = Field(..., gt=0)
    # The slot ledger's own range (schemas/spoolman.SlotAmsId): refused here,
    # before the journal or Spoolman is touched.
    ams_id: SlotAmsId
    tray_id: SlotTrayId
    # The human answered the mid-pause prompt with "this is a replacement" —
    # journal a manual runout boundary (see inventory.SpoolAssignmentCreate).
    mid_print_replacement: bool = False

    @model_validator(mode="after")
    def _tray_within_unit(self) -> SpoolSlotAssignmentRequest:
        # The CHECK's per-unit bound (m272): trays 4-8 only on a rack AMS or an external input.
        slot_tray_in_range(self.ams_id, self.tray_id)
        return self


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


class SpoolmanBulkUpdate(BaseModel):
    """Same partial field set applied to many Spoolman spools."""

    spool_ids: list[int] = Field(min_length=1)
    fields: SpoolmanInventoryUpdate


@router.get("/spools")
async def list_spools(
    include_archived: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[dict]:
    """Return all Spoolman spools in the InventorySpool format."""
    client = await _get_client(db)
    # Sync after we have the route-resolved client so tests that patch the
    # route module's get_spoolman_client/init_spoolman_client also catch the
    # sync's client lookup — otherwise the location_service path imports from
    # backend.app.services.spoolman directly and bypasses the patch.
    if await maybe_sync_spoolman_locations(db, client=client):
        await db.commit()

    async with _translate_spoolman_errors():
        spools = await client.get_all_spools(allow_archived=include_archived)

    mapped: list[dict] = []
    spool_ids: list[int] = []
    raw_by_id: dict[int, dict] = {}
    for s in spools:
        try:
            m = _map_spoolman_spool(s)
            mapped.append(m)
            spool_ids.append(m["id"])
            raw_by_id[m["id"]] = s
        except ValueError as exc:
            logger.warning("Skipping malformed Spoolman spool (id=%r): %s", s.get("id"), exc)

    if spool_ids:
        kp_result = await db.execute(select(SpoolmanKProfile).where(SpoolmanKProfile.spoolman_spool_id.in_(spool_ids)))
        kp_by_spool: dict[int, list[dict]] = {}
        for kp in kp_result.scalars().all():
            # A link stamped for an earlier holder of the number is not this spool's (m266).
            if spoolman_spool_identity.verdict(kp.spool_registered, raw_by_id.get(kp.spoolman_spool_id)) in (
                spoolman_spool_identity.OTHER,
                spoolman_spool_identity.GONE,
            ):
                continue
            kp_by_spool.setdefault(kp.spoolman_spool_id, []).append(_k_profile_to_dict(kp))
        for m in mapped:
            m["k_profiles"] = kp_by_spool.get(m["id"], [])

    await enrich_spool_dicts_with_location_id(db, mapped)
    return mapped


def _own_and_filament_size(spool: dict) -> tuple[float | None, float | None]:
    """A spool's own ``initial_weight`` and its filament's ``weight`` — each a
    positive number or None."""

    def positive(value) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if value > 0 else None

    filament = spool.get("filament")
    return positive(spool.get("initial_weight")), positive(
        filament.get("weight") if isinstance(filament, dict) else None
    )


# Declared above ``/spools/{spool_id}``, or the path would be read as an id.
@router.get("/spools/size-mismatches")
async def list_spool_size_mismatches(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[dict]:
    """Active spools whose own size differs from their filament's. Read-only.

    Spoolman stamps a spool's ``initial_weight`` at creation and never moves it
    with the filament. BamDude used to write a changed label weight to the
    filament and read it from there; it now reads the spool's own size, as
    Spoolman's ``remaining_weight`` does — so a spool resized through the old
    form reads its creation size again. Nothing is rewritten for the operator:
    this is the list, and ``use-filament-size`` settles one spool.
    """
    client = await _get_client(db)
    async with _translate_spoolman_errors():
        spools = await client.get_all_spools()
    rows: list[dict] = []
    for spool in spools:
        own, of_filament = _own_and_filament_size(spool)
        if own is None or of_filament is None or abs(own - of_filament) < 0.5 or spool.get("archived"):
            continue
        try:
            mapped = _map_spoolman_spool(spool)
        except ValueError as exc:
            logger.warning("Skipping malformed Spoolman spool (id=%r): %s", spool.get("id"), exc)
            continue
        rows.append(
            {
                "id": mapped["id"],
                "spool": mapped,
                "initial_weight": own,
                "filament_weight": of_filament,
                "remaining_weight": spool.get("remaining_weight"),
            }
        )
    return sorted(rows, key=lambda row: row["id"])


@router.post("/spools/{spool_id}/use-filament-size")
async def use_filament_size_for_spool(
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Set ONE spool's own size to its filament's (the size the old form showed).

    What was consumed is not touched: Spoolman derives the remaining weight
    from the new size. One spool per call, by the operator's own choice.
    """
    client = await _get_client(db)
    async with _translate_spoolman_errors():
        spool = await client.get_spool(spool_id)
    _own, of_filament = _own_and_filament_size(spool)
    if of_filament is None:
        raise HTTPException(status_code=409, detail="This spool's filament states no weight in Spoolman")
    async with _translate_spoolman_errors():
        updated = await client.update_spool_full(spool_id=spool_id, initial_weight=of_filament)
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {
        "id": spool_id,
        "initial_weight": updated.get("initial_weight"),
        "remaining_weight": updated.get("remaining_weight"),
    }


@router.get("/spools/{spool_id}")
async def get_spool(
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> dict:
    """Return a single Spoolman spool in the InventorySpool format."""
    client = await _get_client(db)
    async with _translate_spoolman_errors():
        spool = await client.get_spool(spool_id)
    try:
        mapped = _map_spoolman_spool(spool)
    except ValueError as exc:
        logger.warning("Malformed Spoolman spool (id=%r): %s", spool_id, exc)
        raise HTTPException(status_code=502, detail="Spoolman returned malformed spool data") from exc

    kp_result = await db.execute(select(SpoolmanKProfile).where(SpoolmanKProfile.spoolman_spool_id == spool_id))
    # A link stamped for an earlier holder of the number is not this spool's (m266).
    mapped["k_profiles"] = [
        _k_profile_to_dict(kp)
        for kp in kp_result.scalars().all()
        if spoolman_spool_identity.verdict(kp.spool_registered, spool) != spoolman_spool_identity.OTHER
    ]
    await enrich_spool_dicts_with_location_id(db, [mapped])
    return mapped


async def _resolve_filament_id(data: SpoolmanInventoryCreate, client: SpoolmanClient) -> int:
    """Return the Spoolman filament ID for this spool creation request.

    If spoolman_filament_id is set the caller pre-selected a catalog entry,
    so find_or_create_filament() is skipped and the ID is used directly.
    """
    if data.spoolman_filament_id is not None:
        return data.spoolman_filament_id
    # Validator guarantees material is non-None when spoolman_filament_id is None
    assert data.material is not None  # noqa: S101
    # `or "808080"` on the result: spoolman_color_hex returns None only for a
    # missing value, so this is the same neutral grey the old default gave (#2912).
    color_hex = spoolman_color_hex(data.rgba) or "808080"
    async with _translate_spoolman_errors():
        return await client.find_or_create_filament(
            material=data.material,
            subtype=data.subtype or "",
            brand=data.brand,
            color_hex=color_hex,
            label_weight=data.label_weight,
            color_name=data.color_name,
        )


def _named_tare(data: SpoolmanInventoryCreate) -> float | None:
    """The empty weight a create request named, or None to let Spoolman choose.
    0 g is a real tare; the schema default is not a named one."""
    return float(data.core_weight) if "core_weight" in data.model_fields_set else None


def _preset_create_extra(data: SpoolmanInventoryCreate) -> dict[str, str]:
    """Encode the preset fields that Spoolman stores on a new spool."""
    fields = (
        ("bambu_slicer_filament", data.slicer_filament),
        ("bambu_slicer_filament_name", data.slicer_filament_name),
    )
    return {key: json.dumps(value) for key, value in fields if value is not None}


@router.post("/spools")
async def create_spool(
    data: SpoolmanInventoryCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Create a new spool in Spoolman, auto-creating vendor and filament as needed."""
    client = await _get_client(db)
    filament_id = await _resolve_filament_id(data, client)

    storage_location = data.storage_location
    if "location_id" in data.model_fields_set or "storage_location" in data.model_fields_set:
        try:
            storage_location, _ = await resolve_spoolman_location_string(
                db,
                location_id=data.location_id,
                storage_location=data.storage_location,
                fields_set=set(data.model_fields_set),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    remaining = max(0.0, data.label_weight - data.weight_used)
    try:
        async with _translate_spoolman_errors():
            spool = await client.create_spool(
                filament_id=filament_id,
                remaining_weight=remaining,
                comment=data.note or None,
                location=storage_location or None,
                # Only a label weight the caller gave: left off, Spoolman uses
                # the filament's weight, the right size for a caller that did
                # not say (upstream #3194).
                initial_weight=(float(data.label_weight) if "label_weight" in data.model_fields_set else None),
                spool_weight=_named_tare(data),
                extra=_preset_create_extra(data),
            )
    except HTTPException as exc:
        if exc.status_code == 404 and data.spoolman_filament_id is not None:
            raise HTTPException(
                status_code=404,
                detail=f"Filament {data.spoolman_filament_id} not found in Spoolman",
            ) from exc
        raise

    spool, price_warnings = await _apply_price_if_set(client, spool, data.cost_per_kg)

    # Spoolman has no color_name field on Filament, so keep the name in
    # the spool's extra fields. A rejected color write leaves the created spool.
    if data.color_name is not None:
        await client.ensure_extra_field("bambu_color_name")
        try:
            async with _translate_spoolman_errors():
                spool = await client.merge_spool_extra(spool["id"], {"bambu_color_name": json.dumps(data.color_name)})
        except HTTPException:
            logger.warning("Failed to persist color_name for spool %s", spool.get("id"))

    result = _map_spoolman_spool(spool)
    await ws_manager.broadcast({"type": "inventory_changed"})
    if price_warnings:
        return JSONResponse(status_code=207, content={**result, "warnings": price_warnings})
    return result


@router.post("/spools/bulk")
async def bulk_create_spools(
    payload: SpoolmanInventoryBulkCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> Response:
    """Create multiple identical spools in Spoolman."""
    client = await _get_client(db)
    data = payload.spool

    try:
        filament_id = await _resolve_filament_id(data, client)
    except HTTPException as exc:
        if exc.status_code == 404 and data.spoolman_filament_id is not None:
            raise HTTPException(
                status_code=404,
                detail=f"Filament {data.spoolman_filament_id} not found in Spoolman",
            ) from exc
        raise

    storage_location = data.storage_location
    if "location_id" in data.model_fields_set or "storage_location" in data.model_fields_set:
        try:
            storage_location, _ = await resolve_spoolman_location_string(
                db,
                location_id=data.location_id,
                storage_location=data.storage_location,
                fields_set=set(data.model_fields_set),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    remaining = max(0.0, data.label_weight - data.weight_used)
    preset_extra = _preset_create_extra(data)
    created: list[dict] = []
    failures: list[str] = []
    for _ in range(payload.quantity):
        try:
            spool = await client.create_spool(
                filament_id=filament_id,
                remaining_weight=remaining,
                comment=data.note or None,
                location=storage_location or None,
                initial_weight=(float(data.label_weight) if "label_weight" in data.model_fields_set else None),
                spool_weight=_named_tare(data),
                extra=preset_extra,
            )
        except (SpoolmanUnavailableError, SpoolmanClientError, SpoolmanNotFoundError) as exc:
            logger.warning("Bulk spool creation: one spool failed: %s", exc)
            failures.append("spool creation failed")
            continue
        try:
            spool, price_warnings = await _apply_price_if_set(client, spool, data.cost_per_kg)
        except HTTPException as exc:
            logger.warning(
                "Bulk spool %d: price update failed (HTTP %d); spool not added to created list",
                spool.get("id", 0),
                exc.status_code,
            )
            failures.append("spool created but price update failed")
            continue
        if price_warnings:
            logger.warning("Bulk spool %s created without price: %s", spool.get("id"), price_warnings)
        created.append(_map_spoolman_spool(spool))

    if not created:
        raise HTTPException(status_code=500, detail="Failed to create any spools in Spoolman")

    await ws_manager.broadcast({"type": "inventory_changed"})

    if len(created) < payload.quantity:
        # Some spool creations failed — return 207 Multi-Status so the caller
        # can distinguish a full success from a partial one and show a useful message.
        return JSONResponse(
            status_code=207,
            content={
                "created": created,
                "requested_count": payload.quantity,
                "failed_count": payload.quantity - len(created),
                "failures": failures,
            },
        )

    return JSONResponse(status_code=200, content=created)


# ⚠️ Declared BEFORE ``/spools/{spool_id}`` so the literal path isn't captured
# by the int ``spool_id`` matcher (Starlette matches in declaration order; the
# sibling in inventory.py documents the same rule). It sat below the dynamic
# route and every call 422'd without ever reaching the handler.
@router.patch("/spools/bulk-update")
async def bulk_update_spools(
    *,
    data: SpoolmanBulkUpdate,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Apply the same partial field set to many Spoolman spools."""
    result = await _bulk_fanout(
        data.spool_ids,
        lambda sid: update_spool(spool_id=sid, data=data.fields, db=db, _=user),
    )
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"updated": result["succeeded"], "errors": result["errors"]}


@router.patch("/spools/{spool_id}")
async def update_spool(
    *,
    spool_id: int = Path(..., gt=0),
    data: SpoolmanInventoryUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Update an existing Spoolman spool, re-linking the filament if metadata changed."""
    client = await _get_client(db)

    async with _translate_spoolman_errors():
        current = await client.get_spool(spool_id)

    cur_filament: dict = current.get("filament") or {}
    cur_vendor: dict = cur_filament.get("vendor") or {}
    cur_mat: str = (cur_filament.get("material") or "").strip()
    cur_name: str = cur_filament.get("name") or ""
    cur_subtype = split_filament_product_name(cur_mat, cur_name)[0] or ""

    # Resolve final values: use request value if provided, else keep current
    material = data.material if data.material is not None else cur_mat
    subtype = data.subtype if data.subtype is not None else cur_subtype
    brand = data.brand if data.brand is not None else (cur_vendor.get("name") or None)
    color_name = data.color_name if data.color_name is not None else (cur_filament.get("color_name") or None)
    cur_color = (cur_filament.get("color_hex") or "808080").upper().removeprefix("#")
    # Handed over as stored: the opaque alpha this used to append was folded
    # straight back off by `spoolman_color_hex` below (#2912).
    rgba = data.rgba if data.rgba is not None else cur_color
    # The label weight is the spool's own net weight (``initial_weight``), not
    # the filament's: one filament can have spools of different sizes (upstream
    # #3194). The form shows it in whole grams, so it counts as changed only
    # when it differs from that; the exact stored value is otherwise left
    # alone. A spool with no size at either level takes the one it is given —
    # Spoolman refuses a ``remaining_weight`` until the spool has one.
    cur_net_weight = spool_net_weight(current)
    cur_has_size = cur_net_weight is not None
    cur_label_weight = spoolman_label_weight(current) or 1000
    label_weight = data.label_weight if data.label_weight is not None else cur_label_weight
    label_weight_changed = data.label_weight is not None and (not cur_has_size or data.label_weight != cur_label_weight)
    # Default ``weight_used`` from the synthetic mapping (``label_weight -
    # remaining_weight``) — what the form shows — so an edit that doesn't
    # touch the weight field sends back the remainder Spoolman already holds.
    cur_remaining_raw = current.get("remaining_weight")
    if cur_remaining_raw is not None:
        synthetic_used = max(0.0, float(label_weight) - float(cur_remaining_raw))
    else:
        synthetic_used = float(current.get("used_weight") or 0)
    weight_used = data.weight_used if data.weight_used is not None else synthetic_used
    note = data.note if data.note is not None else current.get("comment")
    # A location_id edit also changes the denormalized storage_location string
    # Spoolman stores (upstream #1505). Resolve the final string here; the
    # ``clear_location`` kwarg below still fires when the resolution is empty.
    storage_location_changed = "storage_location" in data.model_fields_set or "location_id" in data.model_fields_set
    storage_location = data.storage_location if "storage_location" in data.model_fields_set else None
    if storage_location_changed:
        try:
            storage_location, _ = await resolve_spoolman_location_string(
                db,
                location_id=data.location_id,
                storage_location=storage_location,
                fields_set=set(data.model_fields_set),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    color_hex = spoolman_color_hex(rgba) or rgba

    # Resolve which filament this spool should be linked to AFTER the edit.
    #
    # The old behaviour was always ``find_or_create_filament``, which
    # proliferated duplicate Spoolman filaments whenever the user changed
    # any field that made up the match key (material / subtype / brand /
    # color) — every edit minted a fresh row and orphaned the previous one
    # (upstream Bambuddy #1357 follow-up / commit 3b552094). To match
    # internal-mode behaviour (editing a spool does not proliferate new
    # entities), prefer PATCHing the current filament in place when it's
    # a singleton (only this spool links to it, archived spools included).
    cur_filament_id = cur_filament.get("id")
    desired_name = f"{material} {subtype}".strip() if subtype else material
    preserve_name = (
        bool(cur_name.strip())
        and material.strip().casefold() == cur_mat.casefold()
        and (subtype or "").strip() == cur_subtype
    )
    if preserve_name:
        desired_name = cur_name
    # Compare the stored shapes, not raw strings and not bare RGB prefixes: raw
    # strings PATCH the filament on every no-op edit of an opaque spool, bare
    # prefixes make an alpha-only edit invisible (#2912).
    cur_color_norm = spoolman_color_hex(cur_filament.get("color_hex")) or ""
    cur_vendor_name = (cur_vendor.get("name") or "").strip()
    # The label weight is not part of this: it is written to the spool's
    # ``initial_weight`` below. Comparing it with the filament's weight PATCHed
    # the filament for every spool of another size, or on a shared filament
    # relinked the spool to a new duplicate one (upstream #3194).
    metadata_unchanged = (
        cur_filament_id
        and cur_name == desired_name
        and (cur_filament.get("material") or "").upper() == material.upper()
        and cur_color_norm == (color_hex or "").upper()
        and cur_vendor_name.lower() == ((brand or "").strip().lower())
    )

    if metadata_unchanged:
        # No filament-side change at all — re-use the existing link, skip
        # find_or_create entirely so a no-op edit (e.g. just changing
        # weight_used or note) never even touches the filament catalogue.
        filament_id = cur_filament_id
    else:
        async with _translate_spoolman_errors():
            shared = await client.is_filament_shared(cur_filament_id, spool_id) if cur_filament_id else False
        if cur_filament_id and not shared:
            # Singleton filament — PATCH it in place so the user's edit
            # lands on the row their spool already points at instead of
            # orphaning it.
            patch_body: dict = {
                "name": desired_name,
                "material": material,
                "color_hex": color_hex,
            }
            if brand:
                vendor_id = await client.find_or_create_vendor(brand)
                patch_body["vendor_id"] = vendor_id
            async with _translate_spoolman_errors():
                await client.patch_filament(cur_filament_id, patch_body)
            filament_id = cur_filament_id
        else:
            # Filament is shared with other spools — PATCHing it in place
            # would silently rewrite their metadata too. Fall back to
            # find-or-create so only this spool's link moves.
            async with _translate_spoolman_errors():
                filament_id = await client.find_or_create_filament(
                    material=material,
                    subtype=subtype or "",
                    brand=brand,
                    color_hex=color_hex,
                    label_weight=label_weight,
                    color_name=color_name,
                    filament_name=cur_name if preserve_name else None,
                )
    if not filament_id:
        raise HTTPException(status_code=500, detail="Failed to find or create filament in Spoolman")

    remaining = max(0.0, label_weight - weight_used)

    # The spool's size lives on the spool (``initial_weight``), never on the
    # filament. A relink also sends the current size: Spoolman stamps the new
    # filament's weight on a spool without an ``initial_weight`` of its own.
    new_initial_weight: float | None = None
    if label_weight_changed:
        new_initial_weight = float(label_weight)
    elif filament_id != cur_filament_id and cur_has_size:
        new_initial_weight = cur_net_weight

    # Spoolman's price is per spool, the form's per kg. An unchanged rate on an
    # unchanged size is not written, so a no-op edit cannot move the price by
    # rounding. On a resize the rate is kept, as in internal mode.
    cur_cost_per_kg = spoolman_cost_per_kg(current)
    cost_per_kg = data.cost_per_kg if data.cost_per_kg is not None else cur_cost_per_kg
    new_price: float | None = None
    if cost_per_kg is not None and (label_weight_changed or cost_per_kg != cur_cost_per_kg):
        price_weight = float(label_weight) if label_weight_changed else spoolman_price_weight(current)
        new_price = cost_per_kg_to_spoolman_price(cost_per_kg, price_weight)

    # Tag removal: clear only the "tag" key so other custom Spoolman extra fields
    # set outside BamDude are preserved.
    tag_nulled = (
        ("tag_uid" in data.model_fields_set or "tray_uuid" in data.model_fields_set)
        and _tag_cleared(data.tag_uid)
        and _tag_cleared(data.tray_uuid)
    )

    # Serialise tag-clear + PATCH under the per-spool extra lock to prevent a
    # concurrent merge_spool_extra call (e.g. NFC write-back) from overwriting
    # the tag key between our read and our write.
    #
    # Spoolman PATCHes extra dicts by MERGING — popping "tag" from a re-fetched
    # dict and sending the rest doesn't clear the key (Spoolman keeps the old
    # value because the key wasn't in the payload). Explicitly set the tag to
    # a JSON-encoded empty string; read-side filters strip the quotes.
    async with client.extra_lock(spool_id):
        if tag_nulled:
            # Re-fetch inside the lock so we work with fresh extra data.
            async with _translate_spoolman_errors():
                fresh = await client.get_spool(spool_id)
            cur_extra = dict(fresh.get("extra") or {})
            cur_extra["tag"] = json.dumps("")
            extra: dict | None = cur_extra
        else:
            extra = None

        async with _translate_spoolman_errors():
            updated = await client.update_spool_full(
                spool_id=spool_id,
                filament_id=filament_id,
                # Without a size Spoolman rejects the whole PATCH (HTTP 400),
                # so a spool that still has none gets no remaining_weight.
                remaining_weight=(remaining if new_initial_weight is not None or cur_has_size else None),
                comment=note or "",
                price=new_price,
                initial_weight=new_initial_weight,
                spool_weight=(float(data.core_weight) if data.core_weight is not None else None),
                extra=extra,
                location=storage_location or None,
                clear_location=storage_location_changed and not storage_location,
            )

        # The native tags (Spoolman 0.27+) go with it, or the spool would still
        # be found by each of them after "Clear RFID Tag". Only once the update
        # went through; a failure here is reported, and clearing again removes
        # what is left.
        if tag_nulled:
            async with _translate_spoolman_errors():
                await client.unlink_all_native_tags(fresh)
            if isinstance(updated, dict) and "tags" in updated:
                updated = {**updated, "tags": []}

    # Persist BambuStudio slicer preset AND color_name under spool.extra.
    # Spoolman has no native fields for these — color_name was confirmed
    # absent from the FilamentUpdateParameters schema in 0.23.1 (#1357),
    # so writing ``filament.color_name`` was a silent no-op that left
    # every edit looking "not saved". They all round-trip via extra and
    # get unpacked in ``_map_spoolman_spool``. Omitted fields keep their
    # existing values. An explicit null writes an empty string to clear.
    sf_set = "slicer_filament" in data.model_fields_set
    sfn_set = "slicer_filament_name" in data.model_fields_set
    cn_set = "color_name" in data.model_fields_set
    dried_set = "last_dried_at" in data.model_fields_set
    if sf_set or sfn_set or cn_set or dried_set:
        # Ensure extra fields are registered (Spoolman rejects PATCHes
        # with unknown keys with HTTP 400). Idempotent if startup already
        # ran this.
        if sf_set:
            await client.ensure_extra_field("bambu_slicer_filament")
        if sfn_set:
            await client.ensure_extra_field("bambu_slicer_filament_name")
        if cn_set:
            await client.ensure_extra_field("bambu_color_name")
        new_extra: dict = {}
        if sf_set:
            new_extra["bambu_slicer_filament"] = json.dumps(data.slicer_filament or "")
        if sfn_set:
            new_extra["bambu_slicer_filament_name"] = json.dumps(data.slicer_filament_name or "")
        if cn_set:
            new_extra["bambu_color_name"] = json.dumps(data.color_name or "")
        if dried_set:
            # A date set by hand is not the AMS cycle the temperature and hours
            # describe, so they are cleared with it, as in internal mode. The
            # three keys are registered by the write that carries them.
            new_extra.update(spool_drying.spoolman_extra(data.last_dried_at))
        async with _translate_spoolman_errors():
            updated = await client.merge_spool_extra(spool_id, new_extra)

    await ws_manager.broadcast({"type": "inventory_changed"})
    return _map_spoolman_spool(updated)


@router.delete("/spools/{spool_id}")
async def delete_spool(
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Permanently delete a spool from Spoolman — unless BamDude's history says it was printed with.

    The one door is ``services/spoolman_delete`` (C047 part 2): a spool with usage
    history, in a feeding slot or named by a running print is refused (archive it
    instead); a confirmed delete returns its local cleanup's warning, if any.
    """
    from backend.app.services import spoolman_delete  # noqa: PLC0415

    # The service reads in its own short sessions; this request's read transaction ends here.
    await db.rollback()
    try:
        outcome = await spoolman_delete.delete_spool(spool_id)
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and exc.detail.get("error") == "spoolman_outcome_unknown":
            # The remote state is unknown: open lists refresh as for a delete.
            await ws_manager.broadcast({"type": "inventory_changed"})
        raise
    await ws_manager.broadcast({"type": "inventory_changed"})
    return outcome.as_response()


async def _refuse_while_feeding(db: AsyncSession, spool_id: int, refusal) -> None:
    """409 before Spoolman is touched when the spool's slot feeds a running print.

    The single-slot rule's own question; in Spoolman mode no session names the
    trays a print uses, so every slot of a printing printer counts.
    """
    from backend.app.services import spool_single_slot  # noqa: PLC0415

    for slot in await spool_single_slot.other_spoolman_slots(
        db, spoolman_spool_id=spool_id, keep=spool_single_slot.NOWHERE
    ):
        if spool_single_slot.slot_feeds_running_print(*slot):
            raise refusal(spool_single_slot.SpoolFeedsPrint(slot))


async def _leave_slots(db: AsyncSession, spool_id: int) -> None:
    """A spool that left the active inventory leaves its slots (upstream 23d04c864).

    Spoolman has already archived / deleted it, so this never refuses: a row
    whose slot started feeding a print meanwhile stays until that print ends.
    A failure here leaves a stale row, never an error for a change that happened.
    """
    from backend.app.services import spool_single_slot  # noqa: PLC0415

    try:
        released = await spool_single_slot.release_every_spoolman_slot(db, spoolman_spool_id=spool_id, refuse=False)
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        logger.warning("Could not remove the slot assignment of Spoolman spool %s: %s", spool_id, exc)
        return
    await spool_single_slot.announce(released.vacated)


@router.post("/spools/{spool_id}/archive")
async def archive_spool(
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Archive a spool in Spoolman (soft-delete); it leaves the slots it sat in."""
    from backend.app.services import spool_single_slot  # noqa: PLC0415

    client = await _get_client(db)
    await _refuse_while_feeding(db, spool_id, spool_single_slot.archive_refusal)
    async with _translate_spoolman_errors():
        spool = await client.set_spool_archived(spool_id, archived=True)
    await _leave_slots(db, spool_id)
    try:
        mapped = _map_spoolman_spool(spool)
    except ValueError as exc:
        logger.warning("Malformed Spoolman spool (id=%r): %s", spool_id, exc)
        raise HTTPException(status_code=502, detail="Spoolman returned malformed spool data") from exc
    await ws_manager.broadcast({"type": "inventory_changed"})
    return mapped


@router.post("/spools/{spool_id}/restore")
async def restore_spool(
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Restore an archived spool in Spoolman."""
    client = await _get_client(db)
    async with _translate_spoolman_errors():
        spool = await client.set_spool_archived(spool_id, archived=False)
    try:
        mapped = _map_spoolman_spool(spool)
    except ValueError as exc:
        logger.warning("Malformed Spoolman spool (id=%r): %s", spool_id, exc)
        raise HTTPException(status_code=502, detail="Spoolman returned malformed spool data") from exc
    await ws_manager.broadcast({"type": "inventory_changed"})
    return mapped


# ---------------------------------------------------------------------------
# Bulk actions.
#
# Each one fans out over the SINGLE-spool route function above rather than
# reimplementing its logic against the Spoolman client. That is deliberate:
# the per-spool update carries the filament re-linking, extra-dict and
# shared-filament rules, and a parallel implementation here would drift from
# them silently. The bulk route is a loop plus error collection, nothing more.
#
# Per-spool failures are collected instead of aborting: Spoolman is a remote
# service, so a single 404 (someone deleted that spool) or a transient
# ConnectError must not discard the work already done for the other rows and
# skip the refresh broadcast. Every arm therefore catches broad Exception, not
# just HTTPException.
# ---------------------------------------------------------------------------


async def _bulk_fanout(spool_ids: list[int], action) -> dict:
    """Run ``action(spool_id)`` for each id, collecting per-row failures.

    Returns ``{"succeeded": n, "errors": [{"id", "status", "detail"}]}`` so the
    UI can tell all-succeeded from partial from all-failed and keep the
    selection when nothing landed.
    """
    succeeded = 0
    errors: list[dict] = []
    for spool_id in spool_ids:
        try:
            await action(spool_id)
            succeeded += 1
        except HTTPException as exc:
            # A coded refusal carries its sentence under ``message``.
            detail = exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail
            errors.append({"id": spool_id, "status": exc.status_code, "detail": str(detail)})
        except Exception as exc:  # noqa: BLE001 — a remote blip must not void the batch
            logger.warning("Bulk action failed for Spoolman spool %s: %s", spool_id, exc)
            errors.append({"id": spool_id, "status": 500, "detail": str(exc)})
    return {"succeeded": succeeded, "errors": errors}


@router.post("/spools/bulk-delete")
async def bulk_delete_spools(
    *,
    data: SpoolBulkIds,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Permanently delete every listed spool from Spoolman, one at a time through the one door.

    Duplicates are dropped (the first stays); ``deleted`` counts every confirmed
    remote delete, ``warnings`` their cleanup's warnings, and ``errors`` never
    holds a confirmed delete (C047 §C7).
    """
    from backend.app.services import spoolman_delete  # noqa: PLC0415

    await db.rollback()
    result = await spoolman_delete.delete_many(data.spool_ids)
    await ws_manager.broadcast({"type": "inventory_changed"})
    return result


@router.post("/spools/bulk-archive")
async def bulk_archive_spools(
    *,
    data: SpoolBulkIds,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Archive every listed spool in Spoolman (soft-delete)."""
    result = await _bulk_fanout(data.spool_ids, lambda sid: archive_spool(spool_id=sid, db=db, _=user))
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"archived": result["succeeded"], "errors": result["errors"]}


@router.post("/spools/bulk-restore")
async def bulk_restore_spools(
    *,
    data: SpoolBulkIds,
    db: AsyncSession = Depends(get_db),
    user: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Un-archive every listed spool in Spoolman."""
    result = await _bulk_fanout(data.spool_ids, lambda sid: restore_spool(spool_id=sid, db=db, _=user))
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"restored": result["succeeded"], "errors": result["errors"]}


@router.post("/spools/{spool_id}/reset-consumed-counter")
async def reset_spool_consumed_counter(
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Zero the shown consumed counter of a Spoolman spool.

    Spoolman has no baseline field, so the baseline is kept in
    ``spool.extra`` and ``_map_spoolman_spool`` folds it back in: the shown
    ``weight_used - baseline`` reads 0 while every native Spoolman number
    stays as it was. It used to PATCH ``used_weight = 0``, which is not the
    same thing — Spoolman derives ``remaining_weight`` from initial minus
    used, so the spool went back to full (upstream #2906).
    """
    client = await _get_client(db)
    async with _translate_spoolman_errors():
        spool = await client.reset_spool_consumed_counter(spool_id)
    try:
        mapped = _map_spoolman_spool(spool)
    except ValueError as exc:
        logger.warning("Malformed Spoolman spool (id=%r): %s", spool_id, exc)
        raise HTTPException(status_code=502, detail="Spoolman returned malformed spool data") from exc
    await ws_manager.broadcast({"type": "inventory_changed"})
    return mapped


@router.post("/spools/reset-consumed-counter-bulk")
async def bulk_reset_spool_consumed_counter(
    payload: dict = Body(...),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Reset the consumed counter of every listed Spoolman spool.

    Caller passes an explicit list of IDs — no "reset all" shortcut, since
    a typo on a wildcard would wipe the entire inventory's tracking.
    Returns the count of spools reset and, like the other bulk actions, the
    per-spool ``errors``: one failure does not abort the batch, and a batch
    where every reset failed is not reported as a success.
    """
    spool_ids = payload.get("spool_ids")
    if not isinstance(spool_ids, list) or not spool_ids:
        raise HTTPException(status_code=400, detail="spool_ids must be a non-empty list")
    if not all(isinstance(sid, int) for sid in spool_ids):
        raise HTTPException(status_code=400, detail="spool_ids must contain integers")

    client = await _get_client(db)
    reset_count = 0
    errors: list[dict] = []
    for spool_id in spool_ids:
        try:
            async with _translate_spoolman_errors():
                await client.reset_spool_consumed_counter(spool_id)
            reset_count += 1
        except HTTPException as exc:
            logger.warning("Spoolman reset-consumed-counter failed for spool %s: %s", spool_id, exc.detail)
            errors.append({"id": spool_id, "status": exc.status_code, "detail": str(exc.detail)})
    if reset_count:
        await ws_manager.broadcast({"type": "inventory_changed"})
    return {"reset": reset_count, "errors": errors}


@router.patch("/spools/{spool_id}/weight")
async def sync_spool_weight(
    *,
    spool_id: int = Path(..., gt=0),
    data: SpoolWeightUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Update a spool's remaining weight from a measured gross weight.

    Computes remaining = gross_weight - tare, with the tare resolved the way
    Spoolman does it (spool, filament, vendor, then 250 g — ``spoolman_tare``).
    """
    client = await _get_client(db)

    async with _translate_spoolman_errors():
        current = await client.get_spool(spool_id)

    core_weight = spoolman_tare(current)
    remaining = max(0.0, data.weight_grams - core_weight)

    async with _translate_spoolman_errors():
        updated = await client.update_spool_full(spool_id=spool_id, remaining_weight=remaining)

    label_weight = spoolman_label_weight(updated)
    weight_used = max(0.0, label_weight - remaining)
    await ws_manager.broadcast({"type": "inventory_changed"})
    return {"status": "ok", "weight_used": weight_used}


def _extra_tag(spool: dict) -> str:
    """The tag stored in a Spoolman spool's ``extra``, normalised for comparison.

    Anything that is not a string reads as no tag: ``extra`` is free-form and
    edited outside BamDude, and ``.get("tag", "")`` does not default a key that
    is present and null.
    """
    extra = spool.get("extra")
    raw = extra.get("tag") if isinstance(extra, dict) else None
    return raw.strip('"').upper() if isinstance(raw, str) else ""


@router.patch("/spools/{spool_id}/tag")
async def link_tag_to_spoolman_spool(
    *,
    spool_id: int = Path(..., gt=0),
    data: SpoolTagLinkRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Write an NFC tag UID or Bambu tray UUID into Spoolman's extra.tag for a spool.

    tray_uuid takes precedence over tag_uid when both are supplied.
    Uses extra_lock to serialise against concurrent extra-field writes.

    A tag another spool already carries is refused with the shared
    ``tag_already_linked`` 409, identical to the built-in route's (upstream #3110).

    A ``tray_uuid`` no Bambu tag can carry (``is_bambu_tray_uuid``, upstream
    12e543b1b) is not linked: beside a ``tag_uid`` the tag UID is linked instead;
    alone it is refused (422), before Spoolman is asked anything.
    """
    if data.tray_uuid and not is_bambu_tray_uuid(data.tray_uuid):
        if not data.tag_uid:
            raise HTTPException(422, "tray_uuid is not a Bambu tray UUID")
        logger.warning(
            "Link tag: tray_uuid %s for Spoolman spool %s is not a Bambu tray UUID; linking the tag UID only",
            data.tray_uuid.upper(),
            spool_id,
        )
        data = data.model_copy(update={"tray_uuid": None})
    client = await _get_client(db)
    tag = (data.tray_uuid or data.tag_uid).upper()
    tag_json = json.dumps(tag)

    # One tag operation for the whole chain — native link, GET, PATCH, compensation,
    # dropping the previous reel's tags, the last GET (C047 S27).
    issued = spoolman_binding_fence.ticket()
    async with client.extra_lock(spool_id), spoolman_binding_fence.operation([spool_id], issued=issued):
        # Duplicate check: scan all spools for the same tag on a different spool.
        # Sorted, because Spoolman has no unique constraint on extra.tag either:
        # the built-in route names the lowest id, and so does this one. Every row
        # is read now, so one malformed row must not take the request down —
        # _extra_tag refuses a non-string, and a row without an integer id cannot
        # be named and so is not a holder.
        async with _translate_spoolman_errors():
            all_spools = await client.get_all_spools()
        holders = sorted(
            (s for s in all_spools if _extra_tag(s) == tag and isinstance(s.get("id"), int) and s["id"] != spool_id),
            key=lambda s: s["id"],
        )
        if holders:
            raise tag_already_linked("tray_uuid" if data.tray_uuid else "tag_uid", holders[0]["id"])

        # Both identifiers also become native tags (Spoolman 0.27+), linked
        # first: a uid Spoolman holds elsewhere — on an archived spool too —
        # is refused naming the holder, and extra.tag is left as it was.
        try:
            # The chip's uid in the form the sync and the copy store it — the
            # chip's own, without the AMS's padding — which is what a reader sees.
            chip_uid = ams_chip_uid(
                (data.tag_uid or "").upper(), client.is_bambu_lab_spool(data.tray_uuid or "", data.tag_uid or "")
            )
            async with _translate_spoolman_errors():
                added_native = await client.link_native_tags(
                    spool_id, [data.tray_uuid, chip_uid], "bambu" if data.tray_uuid else None
                )
        except NativeTagConflict as conflict:
            held_field = "tag_uid" if chip_uid and conflict.uid == chip_uid else "tray_uuid"
            raise native_tag_refused(held_field, conflict) from conflict

        try:
            # Re-fetch inside the lock so cur_extra reflects any concurrent update.
            async with _translate_spoolman_errors():
                current = await client.get_spool(spool_id)
            cur_extra = dict(current.get("extra") or {})
            cur_extra["tag"] = tag_json
            async with _translate_spoolman_errors():
                updated = await client.update_spool_full(spool_id=spool_id, extra=cur_extra)
        except Exception:
            await client.take_back_native_tags(spool_id, added_native)
            raise

        # The spool is THIS reel now: the reel it was linked to before no longer
        # resolves to it (``current`` still carries the previous extra.tag).
        if native_tag_uids(current) and await client.drop_previous_reel_tags(
            current, [data.tray_uuid, chip_uid], bambu_reel=bool(data.tray_uuid)
        ):
            async with _translate_spoolman_errors():
                updated = await client.get_spool(spool_id)

    logger.info("Linked tag %s to Spoolman spool %s", tag, spool_id)
    await ws_manager.broadcast({"type": "inventory_changed"})
    return _map_spoolman_spool(updated)


@router.post("/tags/migrate")
async def copy_tags_to_native(
    dry_run: bool = Query(True, description="Only report what would be linked; change nothing"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Copy the tags kept in Spoolman's ``extra.tag`` into its native tags.

    ``extra.tag`` is left as it is. Conflicts — two active spools sharing one
    tag, a uid Spoolman already holds on another spool (an archived one
    included) or on a filament — are reported and never settled here. The
    rules live in ``services/spoolman_native_tags``.
    """
    client = await _get_client(db)
    if not await client.has_tag_api():
        raise HTTPException(
            status_code=409,
            detail={
                "error": "spoolman_without_native_tags",
                "message": "This Spoolman server has no native tags",
            },
        )
    serials = (await db.execute(select(Printer.serial_number))).scalars().all()
    async with _translate_spoolman_errors():
        report = await copy_extra_tags_to_native(client, serials, dry_run=dry_run)
    if not dry_run and report["moved"]:
        await ws_manager.broadcast({"type": "inventory_changed"})
    return report


@router.get("/slot-assignments/all", response_model=list[SpoolmanSlotAssignmentEnriched])
async def get_all_spoolman_slot_assignments(
    request: Request,
    printer_id: int | None = Query(None, gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[SpoolmanSlotAssignmentEnriched]:
    """Return all Spoolman slot assignments enriched with printer_name and ams_label.

    ``printer_name`` is null only when the printer relation is missing
    (cascade-deleted edge case). ``ams_label`` is null when no AmsLabel row
    matches the slot's MQTT serial (or the synthetic ``f"p{pid}a{ams_id}"``
    fallback key).
    """
    from backend.app.core.printer_scope import request_printer_scope, where_strict

    query = select(SpoolmanSlotAssignment).options(selectinload(SpoolmanSlotAssignment.printer))
    if printer_id is not None:
        query = query.where(SpoolmanSlotAssignment.printer_id == printer_id)
    # N62: the slots of the printers the caller reaches.
    if (in_scope := where_strict(request_printer_scope(request), SpoolmanSlotAssignment.printer_id)) is not None:
        query = query.where(in_scope)
    result = await db.execute(query)
    slots = list(result.scalars().all())

    # Build (printer_id, ams_id) -> ams_serial map from live printer states.
    # Same pattern as inventory.py:765-806 for the local /assignments endpoint.
    printer_ids = {s.printer_id for s in slots}
    serial_map: dict[tuple[int, int], str] = {}
    all_statuses = printer_manager.get_all_statuses()
    for pid in printer_ids:
        state = all_statuses.get(pid)
        if not (state and state.raw_data):
            continue
        # Some printer firmware variants wrap the AMS list in an outer dict
        # (`{"ams": [...]}`). Mirror the defense used in sync_spoolman_ams_weights
        # (line 842-844) so a wrapped payload still resolves to a list.
        ams_raw = state.raw_data.get("ams", [])
        if isinstance(ams_raw, dict):
            ams_raw = ams_raw.get("ams", [])
        if not isinstance(ams_raw, list):
            continue
        for ams_unit in ams_raw:
            if not isinstance(ams_unit, dict):
                continue
            sn = str(ams_unit.get("sn") or ams_unit.get("serial_number") or "")
            if not sn:
                continue
            try:
                serial_map[(pid, int(ams_unit.get("id", 0)))] = sn
            except (ValueError, TypeError):
                continue

    # Add synthetic fallback key (f"p{pid}a{ams_id}") for slots without a serial.
    all_serials: set[str] = set(serial_map.values())
    # Every unit's position key, known serial or not: a label saved before the
    # serial was read lives there (upstream 5eae04359).
    for s in slots:
        all_serials.add(f"p{s.printer_id}a{s.ams_id}")

    label_by_serial: dict[str, str] = {}
    if all_serials:
        lbl_result = await db.execute(select(AmsLabel).where(AmsLabel.ams_serial_number.in_(all_serials)))
        for lbl in lbl_result.scalars().all():
            label_by_serial[lbl.ams_serial_number] = lbl.label

    def _ams_label_for(pid: int, ams_id: int) -> str | None:
        sn = serial_map.get((pid, ams_id))
        if sn and sn in label_by_serial:
            return label_by_serial[sn]
        return label_by_serial.get(f"p{pid}a{ams_id}")

    enriched: list[SpoolmanSlotAssignmentEnriched] = []
    for s in slots:
        if s.printer is None:
            # FK is ondelete=CASCADE so this should be unreachable in normal
            # operation; surface it loudly if a stale row ever appears.
            logger.warning(
                "Orphaned Spoolman slot assignment: printer_id=%d (ams=%d, tray=%d, spoolman_spool_id=%d) has no Printer row",
                s.printer_id,
                s.ams_id,
                s.tray_id,
                s.spoolman_spool_id,
            )
        enriched.append(
            SpoolmanSlotAssignmentEnriched(
                printer_id=s.printer_id,
                printer_name=s.printer.name if s.printer else None,
                ams_id=s.ams_id,
                tray_id=s.tray_id,
                spoolman_spool_id=s.spoolman_spool_id,
                ams_label=_ams_label_for(s.printer_id, s.ams_id),
            )
        )
    return enriched


@router.post("/sync-ams-weights")
async def sync_spoolman_ams_weights(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
):
    """Sync remaining weight back to Spoolman for all slot-assigned spools.

    Reads live AMS remain% from connected printers, computes
    remaining = label_weight * remain% / 100, and PATCHes Spoolman.
    """
    client = await _get_client(db)

    # Fetch all non-archived Spoolman spools once for label_weight lookup
    async with _translate_spoolman_errors():
        raw_spools = await client.get_all_spools(allow_archived=False)
    spool_lookup: dict[int, dict] = {s["id"]: s for s in raw_spools if s.get("id") is not None}

    from backend.app.core.printer_scope import request_printer_scope, where_strict

    # N62: the slots of the printers the caller reaches.
    in_scope = where_strict(request_printer_scope(request), SpoolmanSlotAssignment.printer_id)
    result = await db.execute(select(SpoolmanSlotAssignment).where(*([in_scope] if in_scope is not None else [])))
    assignments = list(result.scalars().all())

    synced = 0
    skipped = 0
    printing_printers: set[int] = set()
    # A row names its spool by stamp too (m266): what the stamps adopt, and what they refute
    # (number → the current spool's stamp, None: Spoolman's own "no such spool").
    adopted: dict[int, str | None] = {}
    refuted: dict[int, str | None] = {}

    def _find_tray(ams_data: list, ams_id: int, tray_id: int) -> dict | None:
        if not ams_data:
            return None
        for ams_unit in ams_data:
            if _safe_int(ams_unit.get("id"), -1) != ams_id:
                continue
            for tray in ams_unit.get("tray", []):
                if _safe_int(tray.get("id"), -1) == tray_id:
                    return tray
        return None

    for assignment in assignments:
        spool_dict = spool_lookup.get(assignment.spoolman_spool_id)
        if not spool_dict:
            # Not among the active spools — possibly archived, so nothing is refuted.
            logger.debug("Spoolman AMS sync: spool %d not found in Spoolman, skipping", assignment.spoolman_spool_id)
            skipped += 1
            continue
        judged = spoolman_spool_identity.verdict(assignment.spool_registered, spool_dict)
        if judged == spoolman_spool_identity.OTHER:
            logger.warning(
                "Spoolman AMS sync: spool %d is another spool in Spoolman now (slot %d/%d/%d); weight not written",
                assignment.spoolman_spool_id,
                assignment.printer_id,
                assignment.ams_id,
                assignment.tray_id,
            )
            refuted[assignment.spoolman_spool_id] = spoolman_spool_identity.stamp_of(spool_dict)
            skipped += 1
            continue
        if judged == spoolman_spool_identity.UNKNOWN:
            adopted[assignment.spoolman_spool_id] = spoolman_spool_identity.stamp_of(spool_dict)

        label_weight = spoolman_label_weight(spool_dict)
        if label_weight <= 0:
            logger.debug("Spoolman AMS sync: spool %d has no label_weight, skipping", assignment.spoolman_spool_id)
            skipped += 1
            continue

        state = printer_manager.get_status(assignment.printer_id)
        if print_is_unbooked(assignment.printer_id, state):
            # The print's own filament is still to be reported from the 3MF; the AMS reading already
            # contains part of it, and writing it now would count that part twice.
            logger.info(
                "Spoolman AMS sync: printer %d has a print that is not booked yet, skipping spool %d",
                assignment.printer_id,
                assignment.spoolman_spool_id,
            )
            printing_printers.add(assignment.printer_id)
            skipped += 1
            continue
        # A printer that dropped off keeps its last report: that is no reading.
        if not state or not state.raw_data or getattr(state, "connected", True) is False:
            logger.info(
                "Spoolman AMS sync: printer %d not connected, skipping spool %d",
                assignment.printer_id,
                assignment.spoolman_spool_id,
            )
            skipped += 1
            continue

        ams_raw = state.raw_data.get("ams", [])
        if isinstance(ams_raw, dict):
            ams_raw = ams_raw.get("ams", [])
        # A tagged spool on an external input is weighed there too (upstream #3992).
        ams_raw = [*(ams_raw or []), *tagged_external_units(state.raw_data)]
        tray = _find_tray(ams_raw, assignment.ams_id, assignment.tray_id)
        if not tray:
            logger.info(
                "Spoolman AMS sync: no tray data for spool %d (printer %d AMS%d-T%d)",
                assignment.spoolman_spool_id,
                assignment.printer_id,
                assignment.ams_id,
                assignment.tray_id,
            )
            skipped += 1
            continue

        remain_raw = tray.get("remain")
        if remain_raw is None:
            logger.debug(
                "Spoolman AMS sync: no remain value for spool %d (tray %d/%d), skipping",
                assignment.spoolman_spool_id,
                assignment.ams_id,
                assignment.tray_id,
            )
            skipped += 1
            continue

        try:
            remain_val = int(remain_raw)
        except (TypeError, ValueError):
            logger.debug(
                "Spoolman AMS sync: non-numeric remain=%r for spool %d, skipping",
                remain_raw,
                assignment.spoolman_spool_id,
            )
            skipped += 1
            continue

        if remain_val < 0 or remain_val > 100:
            logger.debug("Spoolman AMS sync: invalid remain=%s for spool %d", remain_raw, assignment.spoolman_spool_id)
            skipped += 1
            continue

        # ``grams_remaining``, not ``grams_used`` — Spoolman is told what is
        # LEFT. The firmware's own grams win where offered, which also means
        # this path no longer needs the label weight at all in that case.
        # A tray that takes our weight shows our own figure (G03 §W7).
        from backend.app.services import slot_filament_weight as weights

        if not weights.remain_is_a_reading(
            printer_manager.get_model(assignment.printer_id),
            (assignment.printer_id, assignment.ams_id, assignment.tray_id),
            (weights.SPOOLMAN, assignment.spoolman_spool_id),
            tray,
            spool_tags=weights.spoolman_spool_tags(spool_dict),
            total=label_weight,
            remaining=spool_dict.get("remaining_weight"),
        ):
            logger.info(
                "Spoolman AMS sync: spool %d's tray shows BamDude's own weight, skipping", assignment.spoolman_spool_id
            )
            skipped += 1
            continue
        _remaining = grams_remaining(tray.get("remain_g"), remain_val, label_weight)
        if _remaining is None:
            skipped += 1
            continue
        remaining = round(_remaining, 1)
        try:
            async with _translate_spoolman_errors():
                await client.update_spool_full(assignment.spoolman_spool_id, remaining_weight=remaining)
            logger.info(
                "Spoolman AMS sync: spool %d remaining set to %s g (remain=%d%%)",
                assignment.spoolman_spool_id,
                remaining,
                remain_val,
            )
            synced += 1
        except HTTPException as exc:
            if exc.status_code == 404:
                # Spoolman's own "no such spool" (a proxy's 404 is a 503 here, B06).
                logger.warning(
                    "Spoolman AMS sync: spool %d not found in Spoolman (404), skipping",
                    assignment.spoolman_spool_id,
                )
                refuted[assignment.spoolman_spool_id] = None
            else:
                logger.warning(
                    "Spoolman AMS sync: failed to update spool %d (HTTP %d)",
                    assignment.spoolman_spool_id,
                    exc.status_code,
                )
            skipped += 1

    # The route's read transaction ends before the stamps' own sessions.
    await db.commit()
    for number, stamp in adopted.items():
        if number not in refuted:
            await spoolman_spool_identity.adopt_now(number, stamp)
    removed = 0
    for number, stamp in refuted.items():
        reason = "the spool is gone from Spoolman" if stamp is None else "the number names another spool in Spoolman"
        removed += len(await spoolman_spool_identity.drop_stale(number, stamp, reason))

    if synced:
        # The Inventory page shows the weight this just changed.
        await ws_manager.broadcast({"type": "inventory_changed"})
    answer = {"synced": synced, "skipped": skipped}
    if removed:
        answer["removed"] = removed
    if printing_printers:
        answer["skipped_printers"] = len(printing_printers)
    return answer


def spoolman_slot_unreachable(printer_id: int) -> bool:
    """Whether a slot setting sent now would not reach the printer (upstream #3771).

    No MQTT client, or a printer that is not connected: a switched-off printer still has a
    client, and it refuses every publish. Asked of the client's own state, as the publish
    asks it (``ams_set_filament_setting``).
    """
    client = printer_manager.get_client(printer_id)
    if client is None:
        return True
    return not getattr(getattr(client, "state", None), "connected", False)


async def spoolman_slot_plan(
    db: AsyncSession,
    *,
    mapped: dict,
    spoolman_spool_id: int,
    spool_registered: str | None,
    printer_id: int,
    ams_id: int,
    tray_id: int,
):
    """What :func:`apply_spoolman_spool_to_slot` publishes for a Spoolman spool on this slot.

    Returns ``(plan, matching_fc)``: the slot plan before the printer's backup-compatibility
    projection, and the K link it binds (None without one). One computation for the publish
    and for the check whether the spool's own preset differs from a tag's profile
    (``services/tag_preset``). The family comes from the linked calibration when one exists,
    else the preset stored on the spool, else a stand-in for the material; the precedence
    lives inside the builder.
    """
    from backend.app.services.slot_assignment import build_slot_assignment  # noqa: PLC0415
    from backend.app.utils.slot_nozzle import slot_nozzle  # noqa: PLC0415

    state = printer_manager.get_status(printer_id)
    # The nozzle THIS slot feeds — diameter, hotend and flow type.
    nozzle = slot_nozzle(state, ams_id, tray_id)
    # Pick link by matching nozzle on the joined filament_calibration.
    matching_fc = await resolve_spoolman_slot_kprofile(
        db,
        printer_id=printer_id,
        spoolman_spool_id=spoolman_spool_id,
        spool_registered=spool_registered,
        nozzle_diameter=nozzle.diameter_float,
        slot_extruder=nozzle.extruder,
        nozzle_flow=nozzle.flow,
    )
    tray_color = (mapped.get("rgba") or "808080FF").upper()
    if len(tray_color) == 6:
        tray_color = tray_color + "FF"
    plan = await build_slot_assignment(
        db,
        family_id=matching_fc.filament_id if matching_fc else None,
        stored_preset=mapped.get("slicer_filament"),
        material_override=mapped.get("material") or "",
        color_rgba=tray_color,
        extra_colors=mapped.get("extra_colors"),
        multi_color_direction=mapped.get("multi_color_direction"),
        temp_overrides=(mapped.get("nozzle_temp_min"), None),
        # Model cache, not PrinterInfo — see configure_ams_slot.
        printer_model=printer_manager.get_model(printer_id),
        nozzle_diameter=nozzle.diameter,
        supports_user_preset=bool(getattr(state, "support_user_preset", False)),
    )
    return plan, matching_fc


async def apply_spoolman_spool_to_slot(
    db: AsyncSession,
    *,
    mapped: dict,
    spoolman_spool_id: int,
    spool_registered: str | None,
    printer_id: int,
    ams_id: int,
    tray_id: int,
    source: str,
) -> bool:
    """Configure one slot for a Spoolman spool: its filament setting, then its K-profile.

    The one body of the assign route, ``link_spool`` with a slot and the pending replay
    (``main._replay_spoolman_pending_configs``). ``mapped`` is ``_map_spoolman_spool`` of the
    spool, ``spool_registered`` its stamp (m266). Returns True when the setting went out;
    False when there is no MQTT client or the printer refused the publish (not connected) --
    and then nothing after it is sent, no K-profile either (upstream #3771). Raises as its
    steps raise; the callers keep it best-effort.
    """
    mqtt_client = printer_manager.get_client(printer_id)
    if not mqtt_client:
        return False
    printer = (await db.execute(select(Printer).where(Printer.id == printer_id))).scalar_one_or_none()
    tray_type = mapped.get("material") or ""
    brand = mapped.get("brand") or ""
    subtype = mapped.get("subtype") or ""
    if brand:
        tray_sub_brands = f"{brand} {tray_type} {subtype}".strip()
    elif subtype:
        tray_sub_brands = f"{tray_type} {subtype}".strip()
    else:
        tray_sub_brands = tray_type

    # Pull printer state from printer_manager. The previous
    # `mqtt_client.printer_state` access via hasattr always returned
    # None (the attribute is `state`, not `printer_state`), so the
    # K-profile cascade silently skipped state.kprofiles, defaulted
    # nozzle_diameter to 0.4, and left slot_extruder unset.
    state = printer_manager.get_status(printer_id)
    # The nozzle THIS slot feeds — diameter, hotend and flow type.
    from backend.app.utils.slot_nozzle import slot_nozzle  # noqa: PLC0415

    nozzle = slot_nozzle(state, ams_id, tray_id)
    nozzle_diameter = nozzle.diameter
    nozzle_dia_float = nozzle.diameter_float

    # ONE identity path (spec A §5.2): the family catalog builds the
    # payload (:func:`spoolman_slot_plan`).
    from backend.app.services.ams_backup_compatibility import (  # noqa: PLC0415
        kprofile_allowed,
        live_tray_for,
    )
    from backend.app.services.slot_assignment_publish import publish_projected_slot  # noqa: PLC0415

    supports_user_preset = bool(getattr(state, "support_user_preset", False))
    # Model cache, not PrinterInfo — see configure_ams_slot.
    printer_model = printer_manager.get_model(printer_id)
    plan, matching_fc = await spoolman_slot_plan(
        db,
        mapped=mapped,
        spoolman_spool_id=spoolman_spool_id,
        spool_registered=spool_registered,
        printer_id=printer_id,
        ams_id=ams_id,
        tray_id=tray_id,
    )
    for note in plan.warnings:
        logger.info("Spoolman %s: %s", source, note)
    # The K half below keys off the ACTUAL family, never the advertised one.
    effective_tray_info_idx = plan.tray_info_idx

    # Project under the printer's policy, publish, remember what was
    # masked — the one helper all three assignment paths share. The
    # actual plan stays the spool's truth; only what the printer is told
    # changes.
    # A slot the firmware calls empty will not echo the filament back, so it is
    # published but not verified; and a publish that went out asks for a fresh
    # report, so the verification has current telemetry instead of an idle
    # printer's next push (upstream 53ef17dc5).
    slot_live_tray = live_tray_for(state, ams_id, tray_id)
    sent, projection = await publish_projected_slot(
        db,
        mqtt_client,
        printer=printer,
        printer_id=printer_id,
        ams_id=ams_id,
        tray_id=tray_id,
        actual_plan=plan,
        live_tray=slot_live_tray,
        spool_tag_uid=mapped.get("tag_uid"),
        spool_tray_uuid=mapped.get("tray_uuid"),
        material=tray_type,
        extra_colors=mapped.get("extra_colors"),
        printer_model=printer_model,
        nozzle_diameter=nozzle_diameter,
        supports_user_preset=supports_user_preset,
        tray_sub_brands=tray_sub_brands,
        tray_type_fallback=tray_type,
        source="spoolman",
        verify=not tray_definitely_empty(slot_live_tray),
    )
    if not sent:
        # A switched-off printer still has a client, which refuses the publish: nothing
        # more goes out, and the caller keeps the slot pending (upstream #3771).
        logger.warning(
            "AMS slot ams=%d tray=%d not configured for Spoolman spool %d: printer %d refused the publish "
            "(not connected)",
            ams_id,
            tray_id,
            spoolman_spool_id,
            printer_id,
        )
        return False
    mqtt_client.request_status_update()

    from backend.app.services.calibration_service import (  # noqa: PLC0415
        apply_active_calibration_to_slot,
    )

    fired = False
    if matching_fc and kprofile_allowed(projection):
        fired, _ = await apply_active_calibration_to_slot(
            db=db,
            printer_id=printer_id,
            ams_id=ams_id,
            slot_id=tray_id,
            filament_id=matching_fc.filament_id,
            nozzle_diameter=nozzle_dia_float,
            nozzle_volume_type=matching_fc.nozzle_volume_type,
            extruder_id=nozzle.extruder_or_default,
        )
        if fired:
            logger.info(
                "Spoolman %s: applied K-profile (k=%.3f, fc_id=%d) for spool %d on printer %d AMS%d-T%d",
                source,
                matching_fc.pa_k_value or 0,
                matching_fc.id,
                spoolman_spool_id,
                printer_id,
                ams_id,
                tray_id,
            )
    elif not matching_fc and effective_tray_info_idx and kprofile_allowed(projection):
        # No link made by hand: the spool gets its K by default through
        # its filament, as in the built-in inventory — the ACTIVE
        # calibration of (printer, the slot's filament, this nozzle's
        # diameter, flow type, extruder), through the same helper.
        fired, _ = await apply_active_calibration_to_slot(
            db=db,
            printer_id=printer_id,
            ams_id=ams_id,
            slot_id=tray_id,
            filament_id=effective_tray_info_idx,
            nozzle_diameter=nozzle_dia_float,
            nozzle_volume_type=nozzle.flow_or_standard,
            extruder_id=nozzle.extruder_or_default,
        )
    if not fired:
        # No stored K-profile: preserve the slot's current live cali_idx
        from backend.app.api.routes.inventory import _find_tray_in_ams_data  # noqa: PLC0415

        live_tray = None
        if state and state.raw_data:
            ams_raw = state.raw_data.get("ams", [])
            if isinstance(ams_raw, dict):
                ams_raw = ams_raw.get("ams", [])
            live_tray = _find_tray_in_ams_data(ams_raw, ams_id, tray_id)
        live_cali_idx = (live_tray or {}).get("cali_idx")
        # A family taken from the spool's stored preset is not what the
        # slot's index was chosen under: it goes back only when the
        # printer's own table files that index under this filament.
        from backend.app.utils.kprofile_lookup import slot_profile_filament_ids  # noqa: PLC0415

        if plan.from_stored_preset and slot_profile_filament_ids(state, live_cali_idx, ams_id, tray_id) != {
            effective_tray_info_idx
        }:
            live_cali_idx = None
        if live_cali_idx is not None and live_cali_idx >= 0:
            mqtt_client.extrusion_cali_sel(
                ams_id=ams_id,
                tray_id=tray_id,
                cali_idx=live_cali_idx,
                filament_id=effective_tray_info_idx,
                nozzle_diameter=nozzle_diameter,
            )
            logger.info(
                "No stored K-profile for Spoolman spool %d — preserved live cali_idx=%d",
                spoolman_spool_id,
                live_cali_idx,
            )

    logger.info(
        "Auto-configured AMS slot ams=%d tray=%d for Spoolman spool %d on printer %d (%s)",
        ams_id,
        tray_id,
        spoolman_spool_id,
        printer_id,
        source,
    )
    return True


@router.post("/slot-assignments")
async def assign_spoolman_slot(
    body: SpoolSlotAssignmentRequest,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Assign a Spoolman spool to a printer AMS slot (stored in local DB only).

    Raises 404 if the printer does not exist or the spool is not found in Spoolman.
    Spoolman's own ``spool.location`` field is NOT touched — it is user-managed.

    The remote proof belongs to ONE source (C047 acceptance A06): the mode, the address
    and the generation are read as one committed state before it, the client is built
    on that address, and after the proof — inside the first-evidence admission, before
    the lane — the source must still be that one, or a retryable 409.
    """

    try:
        source = await spoolman_source_changes.settled_snapshot()
    except spoolman_source_changes.SourceUnsettled:
        raise spoolman_source_changes.source_changed() from None
    client = await _get_client(db, source=source)
    result = await db.execute(select(Printer).where(Printer.id == body.printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    # The printer's own slots (utils/tray_ids): a P3C's rack is seven, not the nine the table admits.
    from backend.app.api.routes.inventory import _slot_needs_layout_check
    from backend.app.services.printer_manager import tray_layout_of

    slot_layout = tray_layout_of(body.printer_id, None, printer.model)
    if _slot_needs_layout_check(slot_layout, body.ams_id, body.tray_id) and not slot_layout.accepts_slot(
        body.ams_id, body.tray_id
    ):
        raise HTTPException(422, "This printer has no such slot")

    # Verify the Spoolman spool exists before committing to local DB.
    # This prevents ghost rows pointing at non-existent spool IDs. The binding
    # ticket is taken before this proof of the number (C047 §C3).
    issued = spoolman_binding_fence.ticket()
    async with _translate_spoolman_errors():
        spool = await client.get_spool(body.spoolman_spool_id)
    # As the built-in route refuses: the ledger must not name a spool that is
    # out of use — tag-less usage would be charged to it (upstream c2bc41a5e).
    if spool.get("archived"):
        raise HTTPException(status_code=400, detail="Cannot assign an archived spool")

    from backend.app.main import _get_ams_assignment_lock
    from backend.app.services.print_usage_journal import journal_lock

    # The remote lookup above ran outside every lock; the binding and its journal facts
    # change under the slot's assignment lock — the one the internal assignment, insertion
    # and RFID reconciliation take — and the journal lock, in that order (post-rebuild
    # F-R3). Nothing below waits on the network until both are released. The journal facts are
    # first Spoolman facts: their admission is waited for BEFORE the lane, so a change of the
    # Spoolman database never keeps it taken (C047 acceptance A05).
    await db.commit()  # no read transaction is carried into the locks
    async with (
        # Admitted, then the proof checked against the snapshot — before the lane.
        spoolman_source_changes.admitted_for(source, "spoolman_slot_assignment"),
        _get_ams_assignment_lock(body.printer_id),
        journal_lock(body.printer_id),
        spoolman_binding_fence.entered([body.spoolman_spool_id], issued),
    ):
        # What the remote wait may have changed: the printer itself.
        if await db.scalar(select(Printer.id).where(Printer.id == body.printer_id)) is None:
            raise HTTPException(status_code=404, detail="Printer not found")

        # Deliberate mid-pause replacement: journal the manual runout NOW, while
        # the outgoing spool is still the current assignment, so the assignment
        # below closes it as the spool_loaded boundary (see inventory.assign_spool).
        if body.mid_print_replacement:
            from backend.app.services.print_usage_journal import note_manual_replacement_intent

            if not await note_manual_replacement_intent(
                db, printer_id=body.printer_id, ams_id=body.ams_id, tray_id=body.tray_id
            ):
                raise HTTPException(
                    status_code=409, detail="Mid-print replacement needs a print that is paused or has been paused"
                )

        # A spool sits in one slot (owner decision Р7): the slot it would leave
        # must not be feeding a running print. Asked before anything is written.
        from backend.app.services import spool_single_slot

        _keep = (body.printer_id, body.ams_id, body.tray_id)
        # Whether the publish after the commit can reach the printer, as it looks now: the
        # row is written pending when it cannot, so a reconnect before the publish is
        # already looking at a pending row (upstream #3771).
        expect_offline = spoolman_slot_unreachable(body.printer_id)
        for _other in await spool_single_slot.other_spoolman_slots(
            db, spoolman_spool_id=body.spoolman_spool_id, keep=_keep
        ):
            if spool_single_slot.slot_feeds_running_print(*_other):
                raise spool_single_slot.refusal(spool_single_slot.SpoolFeedsPrint(_other))

        # What the upsert below is about to displace, read BEFORE it (spec
        # 2026-09-13 §3.3) — the ON CONFLICT DO UPDATE overwrites the old spool id
        # in place, so afterwards there is nothing left to report. Reported on the
        # response so the UI can offer Replace in one step; the replace itself is
        # unchanged — an occupied slot is never refused. A column-only select on
        # purpose: the raw SQL changes the row without the ORM knowing, and loading
        # the entity here would leave a stale copy in the identity map.
        spool_on_slot = (
            await db.execute(
                select(SpoolmanSlotAssignment.spoolman_spool_id).where(
                    SpoolmanSlotAssignment.printer_id == body.printer_id,
                    SpoolmanSlotAssignment.ams_id == body.ams_id,
                    SpoolmanSlotAssignment.tray_id == body.tray_id,
                )
            )
        ).scalar_one_or_none()
        replaced_spoolman_spool_id = spool_on_slot if spool_on_slot != body.spoolman_spool_id else None
        if replaced_spoolman_spool_id is not None:
            logger.info(
                "Slot %s/%s/%s: spool %s replaced with %s",
                body.printer_id,
                body.ams_id,
                body.tray_id,
                replaced_spoolman_spool_id,
                body.spoolman_spool_id,
            )

        # A slot whose emptied reel is still feeding its tail: record the tail with the reel
        # going out BEFORE the binding names the new one (post-rebuild F-R3). Best-effort; the
        # savepoint keeps a failure from undoing anything else.
        try:
            from backend.app.services.print_usage_journal import ensure_tail_recorded

            async with db.begin_nested():
                await ensure_tail_recorded(
                    db,
                    printer_id=body.printer_id,
                    ams_id=body.ams_id,
                    tray_id=body.tray_id,
                    new_spoolman_spool_id=body.spoolman_spool_id,
                    spoolman_proved_under=source.base_generation,
                )
        except Exception:
            logger.exception("ensure_tail_recorded failed for printer %s", body.printer_id)

        # Spool confirmed in Spoolman — upsert into local slot-assignment table
        # assigned_at is intentionally not refreshed on re-assign (original timestamp preserved).
        # The row names the spool by its stamp as well as its number (m266).
        proved_stamp = spoolman_spool_identity.stamp_of(spool)
        try:
            # What the proof refutes goes, and the number's unstamped rows adopt it.
            _refuted = await spoolman_spool_identity.writer_proved(
                db, body.spoolman_spool_id, proved_stamp, own_slot=_keep
            )
            await db.execute(
                text(spoolman_slot_ledger.ASSIGN_SLOT),
                {
                    "printer_id": body.printer_id,
                    "ams_id": body.ams_id,
                    "tray_id": body.tray_id,
                    "spool_id": body.spoolman_spool_id,
                    "stamp": proved_stamp,
                    "tray_tag": spoolman_slot_tags.at(body.printer_id, body.ams_id, body.tray_id),
                    "pending": expect_offline,
                },
            )
            # Its other ledger rows go with the same commit. Rows only: nothing
            # is journalled for a vacated slot and nothing is sent to it.
            _released = await spool_single_slot.release_other_spoolman_slots(
                db, spoolman_spool_id=body.spoolman_spool_id, keep=_keep, refuse=True
            )
            await db.commit()
            spoolman_spool_identity.forget_overlay(_refuted)
        except spool_single_slot.SpoolFeedsPrint as feeding:
            await db.rollback()
            raise spool_single_slot.refusal(feeding) from feeding
        except Exception as exc:
            await db.rollback()
            logger.error("Failed to persist slot assignment: %s", exc)
            raise HTTPException(status_code=500, detail="Failed to save slot assignment") from exc

        # Replacement-after-runout boundary for the usage journal (tagless spools
        # have no other signal). Best-effort — never fails the assignment.
        try:
            from backend.app.services.print_usage_journal import note_assignment_change

            await note_assignment_change(
                db,
                printer_id=body.printer_id,
                ams_id=body.ams_id,
                tray_id=body.tray_id,
                spoolman_spool_id=body.spoolman_spool_id,
            )
        except Exception:
            logger.exception("note_assignment_change failed for printer %s", body.printer_id)

    await spool_single_slot.announce(list(dict.fromkeys([*_refuted, *_released.vacated])))

    # #1457: clear stale fallback-tag links on OTHER spools still bound to this
    # slot. Without this, a non-RFID slot's deterministic fallback tag stays
    # attached to the previous spool in Spoolman's extra.tag and re-surfaces in
    # the hover card whenever the local slot assignment is removed.
    if printer.serial_number:
        await _clear_stale_slot_fallback_tag_links(
            client,
            printer_serial=printer.serial_number,
            ams_id=body.ams_id,
            tray_id=body.tray_id,
            keep_spool_id=body.spoolman_spool_id,
        )

    mapped = _map_spoolman_spool(spool)

    # Configure the slot (best-effort: the assignment is saved). Nothing sent -- no client,
    # or a printer not connected -- leaves the row pending, and the first AMS report with
    # the slot loaded configures it (``main._replay_spoolman_pending_configs``, upstream
    # #3771). The pending state was written with the row, as the printer looked then; only
    # an outcome that differs is written again, and only while the row names this spool.
    configured = False
    raised = False
    try:
        configured = await apply_spoolman_spool_to_slot(
            db,
            mapped=mapped,
            spoolman_spool_id=body.spoolman_spool_id,
            spool_registered=proved_stamp,
            printer_id=body.printer_id,
            ams_id=body.ams_id,
            tray_id=body.tray_id,
            source="assign",
        )
    except Exception:
        raised = True
        logger.exception(
            "Failed to auto-configure AMS slot for Spoolman spool %d (printer=%d, ams=%d, tray=%d)",
            body.spoolman_spool_id,
            body.printer_id,
            body.ams_id,
            body.tray_id,
        )
    # An attempt that raised may have sent part of it: not pending, as the built-in assign.
    printer_offline = not configured and not raised
    if printer_offline != expect_offline:
        await spoolman_slot_ledger.set_pending(
            db,
            slot=_keep,
            spoolman_spool_id=body.spoolman_spool_id,
            spool_registered=proved_stamp,
            pending=printer_offline,
        )

    # The slot changed — the event the internal assign and both unassigns send
    # and this route never did, which is why a Spoolman filament card only
    # picked up an assignment on the next poll (spec 2026-09-13 §3.3). Sent at
    # the end, like the internal endpoint: everything a refetch reads — the
    # slot row, the cleared stale fallback-tag links — is settled by here.
    await ws_manager.broadcast(
        {
            "type": "spool_assignment_changed",
            "printer_id": body.printer_id,
            "ams_id": body.ams_id,
            "tray_id": body.tray_id,
        }
    )

    # The spool this assignment displaced is a fact about the ASSIGNMENT, not a
    # property of the spool, so it is layered onto the response here instead of
    # into ``_map_spoolman_spool`` (whose shape every other Spoolman route
    # returns unchanged).
    return {
        **mapped,
        "replaced_spoolman_spool_id": replaced_spoolman_spool_id,
        # Whether the slot was configured; an offline printer's is configured once it is
        # back (upstream #3771), as the built-in assign answers.
        "configured": configured,
        "pending_config": printer_offline,
        "printer_offline": printer_offline,
    }


@router.delete("/slot-assignments/{spoolman_spool_id}")
async def unassign_spoolman_slot(
    spoolman_spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> dict:
    """Remove the local slot assignment for a Spoolman spool.

    Spoolman's own ``spool.location`` field is NOT touched — it is user-managed.
    """
    client = await _get_client(db)

    # This route is addressed by SPOOL, not by slot, so the slot the card has to
    # refresh is knowable only from the row — read it BEFORE the delete, as
    # plain values (after the commit the instances are expired and their rows
    # are gone). Normally exactly one; the loop covers nothing more exotic than
    # a database that somehow holds two.
    removed_slots = [
        (row.printer_id, row.ams_id, row.tray_id)
        for row in (
            await db.execute(
                select(SpoolmanSlotAssignment).where(SpoolmanSlotAssignment.spoolman_spool_id == spoolman_spool_id)
            )
        )
        .scalars()
        .all()
    ]

    try:
        await db.execute(
            delete(SpoolmanSlotAssignment).where(SpoolmanSlotAssignment.spoolman_spool_id == spoolman_spool_id)
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.error("Failed to delete slot assignment: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to remove slot assignment") from exc

    from backend.app.services import ams_advertised_overlay as overlay  # noqa: PLC0415

    # Symmetry with the assign route (spec 2026-09-13 §3.3): a card that
    # refreshes when a spool lands on a slot must refresh when it leaves. Only
    # for rows that actually went — with nothing deleted there is no slot to
    # name and nothing changed.
    for printer_id, ams_id, tray_id in removed_slots:
        # With the assignment gone there is no spool left behind the mask.
        overlay.forget(printer_id, ams_id, tray_id)
        await ws_manager.broadcast(
            {
                "type": "spool_assignment_changed",
                "printer_id": printer_id,
                "ams_id": ams_id,
                "tray_id": tray_id,
            }
        )

    # Fetch the spool from Spoolman to return in InventorySpool format.
    # If the spool no longer exists in Spoolman, the local unassignment still succeeded.
    try:
        async with _translate_spoolman_errors():
            spool = await client.get_spool(spoolman_spool_id)
        return _map_spoolman_spool(spool)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        # Spool no longer exists in Spoolman; unassignment still succeeded.
        return {"id": spoolman_spool_id}


@router.get("/slot-assignments")
async def get_spoolman_slot_assignment(
    printer_id: int = Query(..., gt=0),
    ams_id: SlotAmsId = Query(...),
    tray_id: int = Query(..., ge=0, le=8),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> dict | None:
    """Return the Spoolman spool assigned to a specific printer slot, or null if unassigned."""
    client = await _get_client(db)
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    slot_result = await db.execute(
        select(SpoolmanSlotAssignment).where(
            SpoolmanSlotAssignment.printer_id == printer_id,
            SpoolmanSlotAssignment.ams_id == ams_id,
            SpoolmanSlotAssignment.tray_id == tray_id,
        )
    )
    slot = slot_result.scalar_one_or_none()
    if not slot:
        return None

    try:
        async with _translate_spoolman_errors():
            spool = await client.get_spool(slot.spoolman_spool_id)
        # The row names its spool by stamp as well as number (m266): a spool the number
        # names now is not the bound one when its stamp differs.
        judged = spoolman_spool_identity.verdict(slot.spool_registered, spool)
        if judged in (spoolman_spool_identity.UNKNOWN, spoolman_spool_identity.OTHER):
            await db.commit()  # the route's read transaction ends before the write's own session
        if judged == spoolman_spool_identity.UNKNOWN:
            await spoolman_spool_identity.adopt_now(slot.spoolman_spool_id, spoolman_spool_identity.stamp_of(spool))
        elif judged == spoolman_spool_identity.OTHER:
            # Removed outside a print's accounting; shown as unassigned either way.
            await spoolman_spool_identity.drop_stale(
                slot.spoolman_spool_id,
                spoolman_spool_identity.stamp_of(spool),
                "the number names another spool in Spoolman",
            )
            return None
        return _map_spoolman_spool(spool)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        # Spoolman's own "no such spool" (a proxy's 404 is a 503 here): the binding goes
        # with every K link of the number — through the one removal, which keeps the row of
        # a printer whose print is still accounting (acceptance A02). Conditional on what
        # was read, so a re-assignment made meanwhile stays.
        await db.commit()  # the route's read transaction ends before the removal's own session
        await spoolman_spool_identity.drop_stale(slot.spoolman_spool_id, None, "the spool is gone from Spoolman")
        return None


def _k_profile_to_dict(p: SpoolmanKProfile) -> dict:
    """Manually map SpoolmanKProfile (link row + joined cache) → SpoolKProfileResponse-compatible dict."""
    fc = p.filament_calibration
    return {
        "id": p.id,
        "spool_id": p.spoolman_spool_id,
        "printer_id": p.printer_id,
        "extruder": p.extruder,
        "nozzle_diameter": str(fc.nozzle_diameter) if fc and fc.nozzle_diameter is not None else "0.4",
        "nozzle_type": fc.nozzle_volume_type if fc else None,
        "k_value": (fc.pa_k_value if fc and fc.pa_k_value is not None else (fc.flow_ratio if fc else None)),
        "name": fc.name if fc else None,
        "cali_idx": fc.cali_idx if fc else None,
        "setting_id": fc.filament_setting_id if fc else None,
        "created_at": p.created_at,
    }


def _normalize_filament(raw: dict) -> NormalizedFilament | None:
    """Normalise a raw Spoolman filament dict for the frontend catalog picker.

    Returns None for entries with missing/zero IDs — those are malformed and
    must be filtered out before returning to the client.
    weight=0 is collapsed to None — 0g is not a valid filament weight.
    """
    filament_id = _safe_int(raw.get("id"), 0)
    if filament_id <= 0:
        logger.warning("Skipping Spoolman filament with missing or invalid id: %r", raw.get("name"))
        return None
    vendor = raw.get("vendor") or {}
    vendor_ref: NormalizedVendorRef | None = None
    if vendor:
        vendor_id = _safe_int(vendor.get("id"), 0)
        if vendor_id <= 0:
            logger.warning("Spoolman filament %d has vendor without valid id — vendor omitted", filament_id)
        else:
            vendor_ref = {"id": vendor_id, "name": str(vendor.get("name") or "").strip() or "Unknown"}
    return NormalizedFilament(
        id=filament_id,
        name=str(raw.get("name") or ""),
        material=raw.get("material") or None,
        color_hex=raw.get("color_hex") or None,
        color_name=raw.get("color_name") or None,
        weight=_safe_int(raw.get("weight"), 0) or None,  # 0g is not a valid weight
        spool_weight=_safe_optional_float(raw.get("spool_weight")),
        vendor=vendor_ref,
    )


@router.get("/filaments")
async def list_spoolman_filaments(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[NormalizedFilament]:
    """Return all filaments from Spoolman, normalised for the frontend catalog picker."""
    client = await _get_client(db)
    async with _translate_spoolman_errors():
        raw_filaments = await client.get_filaments()
    if not isinstance(raw_filaments, list):
        logger.warning("Spoolman get_filaments() returned non-list type: %s", type(raw_filaments).__name__)
        return []
    return [f for raw in raw_filaments if (f := _normalize_filament(raw)) is not None]


@router.patch("/filaments/{filament_id}")
async def patch_spoolman_filament(
    *,
    filament_id: int = Path(..., gt=0),
    body: SpoolmanFilamentPatch = Body(...),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> NormalizedFilament:
    """Update a Spoolman filament's name and/or spool_weight.

    When spool_weight changes, Option A (keep_existing_spools=True) stamps the old
    weight (the filament's, or its vendor's empty_spool_weight when the filament had
    none) onto spools currently inheriting it (spool.spool_weight is None) so their
    tare calculations are unaffected by the filament change.
    Option B (keep_existing_spools=False, the default): when spool_weight is a
    concrete value, stamps it onto every affected spool explicitly; when spool_weight
    is null, clears per-spool overrides so spools fall back to the filament value.
    """
    client = await _get_client(db)

    async with _translate_spoolman_errors():
        current = await client.get_filament(filament_id)

    patch_data = {k: v for k, v in body.model_dump(exclude_unset=True).items() if k != "keep_existing_spools"}
    if not patch_data:
        normalized = _normalize_filament(current)
        if normalized is None:
            raise HTTPException(status_code=404, detail="Filament not found")
        return normalized

    async with _translate_spoolman_errors():
        updated = await client.patch_filament(filament_id, patch_data)

    if "spool_weight" in body.model_fields_set:
        async with _translate_spoolman_errors():
            all_spools = await client.get_all_spools()
        affected_spools = [s for s in all_spools if (s.get("filament") or {}).get("id") == filament_id]

        if affected_spools:
            if body.keep_existing_spools:
                # What the inheriting spools weigh against today: the filament's
                # own value or, when it has none, its vendor's (upstream #3195).
                # With neither they sit on the 250 g fallback, which is ours
                # alone, so there is nothing real to keep.
                old_weight = _safe_optional_float(current.get("spool_weight"))
                if old_weight is None:
                    old_weight = _safe_optional_float((current.get("vendor") or {}).get("empty_spool_weight"))
                if old_weight is not None:
                    spools_to_fix = [s for s in affected_spools if s.get("spool_weight") is None]
                    if spools_to_fix:
                        async with _translate_spoolman_errors():
                            results = await asyncio.gather(
                                *(
                                    client.update_spool_full(spool_id=s["id"], spool_weight=old_weight)
                                    for s in spools_to_fix
                                ),
                                return_exceptions=True,
                            )
                        _raise_if_partial_failure(spools_to_fix, results, "spool_weight stamp (option A)")
            else:
                new_weight = body.spool_weight
                if new_weight is not None:
                    # Stamp the new weight onto every spool of this filament type so
                    # each spool carries the value explicitly rather than inheriting.
                    async with _translate_spoolman_errors():
                        results = await asyncio.gather(
                            *(
                                client.update_spool_full(spool_id=s["id"], spool_weight=new_weight)
                                for s in affected_spools
                            ),
                            return_exceptions=True,
                        )
                    _raise_if_partial_failure(affected_spools, results, "spool_weight stamp (option B)")
                else:
                    # Filament weight is being cleared — remove any per-spool override
                    # so spools fall back to whatever the filament now provides.
                    spools_to_clear = [s for s in affected_spools if s.get("spool_weight") is not None]
                    if spools_to_clear:
                        async with _translate_spoolman_errors():
                            results = await asyncio.gather(
                                *(
                                    client.update_spool_full(spool_id=s["id"], clear_spool_weight=True)
                                    for s in spools_to_clear
                                ),
                                return_exceptions=True,
                            )
                        _raise_if_partial_failure(spools_to_clear, results, "spool_weight clear (option B null)")

    normalized = _normalize_filament(updated)
    if normalized is None:
        raise HTTPException(status_code=502, detail="Spoolman returned malformed filament data")
    return normalized


@router.get("/spools/{spool_id}/k-profiles")
async def get_spoolman_k_profiles(
    spool_id: int = Path(..., gt=0),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_READ),
) -> list[dict]:
    """Return all local K-value calibration profiles for a Spoolman spool."""
    await _get_client(db)
    result = await db.execute(select(SpoolmanKProfile).where(SpoolmanKProfile.spoolman_spool_id == spool_id))
    profiles = result.scalars().all()
    return [_k_profile_to_dict(p) for p in profiles]


@router.put("/spools/{spool_id}/k-profiles")
async def save_spoolman_k_profiles(
    spool_id: int = Path(..., gt=0),
    profiles: list[SpoolKProfileBase] = Body(...),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.INVENTORY_UPDATE),
) -> list[dict]:
    """Replace all K-value calibration profiles for a Spoolman spool.

    A binding writer (C047 §C3): the ticket before the GET that proves the number,
    the fence's guard before the DELETE that begins the replacement, kept through
    the commit or the rollback. A spool being deleted is 409 ``spool_being_deleted``.
    """
    client = await _get_client(db)
    issued = spoolman_binding_fence.ticket()
    async with _translate_spoolman_errors():
        proved = await client.get_spool(spool_id)

    with spoolman_binding_fence.enter([spool_id], issued):
        # The links name the spool by its stamp as well as its number (m266).
        saved = await _replace_k_profiles(db, spool_id, profiles, spoolman_spool_identity.stamp_of(proved))

    for obj in saved:
        await db.refresh(obj)

    return [_k_profile_to_dict(p) for p in saved]


async def _replace_k_profiles(
    db: AsyncSession, spool_id: int, profiles: list[SpoolKProfileBase], stamp: str | None
) -> list:
    saved: list[SpoolmanKProfile] = []
    try:
        await db.execute(delete(SpoolmanKProfile).where(SpoolmanKProfile.spoolman_spool_id == spool_id))
        # Reuse the local inventory route's find-or-create helper — same
        # resolution chain (printer's live cali_idx → filament_calibration).
        from backend.app.api.routes.inventory import (
            _find_or_create_filament_calibration_for_link,
        )

        for profile in profiles:
            fc = await _find_or_create_filament_calibration_for_link(db, profile)
            if fc is None:
                continue
            obj = SpoolmanKProfile(
                spoolman_spool_id=spool_id,
                spool_registered=stamp,
                printer_id=profile.printer_id,
                extruder=profile.extruder,
                filament_calibration_id=fc.id,
            )
            db.add(obj)
            saved.append(obj)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(422, "Duplicate or invalid K-profile (check printer_id and nozzle uniqueness)") from exc
    except Exception as exc:
        await db.rollback()
        logger.error("K-profile save for spool %d failed: %s", spool_id, exc)
        raise HTTPException(500, "Failed to save K-profiles") from exc
    return saved
