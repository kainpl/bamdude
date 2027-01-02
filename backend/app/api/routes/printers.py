import asyncio
import base64
import io
import logging
import re
import time
import zipfile
import zlib
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.routes._printer_identity import printer_identity_matches
from backend.app.api.routes._workshop_rights import may_file_future
from backend.app.core import database
from backend.app.core.auth import (
    RequestCredentials,
    RequireOverlayToken,
    RequirePermission,
    request_credentials,
    require_media_permission,
    require_ownership_permission,
    require_permission,
)
from backend.app.core.config import settings
from backend.app.core.credential_config import lock_credential_config
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import in_request_scope
from backend.app.core.remote_arrival import arrived_remote
from backend.app.core.remote_gate import refused_from_afar
from backend.app.core.tasks import spawn_background_task
from backend.app.models.ams_label import AmsLabel
from backend.app.models.archive import PrintArchive
from backend.app.models.printer import Printer
from backend.app.models.printer_location import PrinterLocation
from backend.app.models.printer_tag import PrinterTag
from backend.app.models.settings import Settings
from backend.app.models.user import User
from backend.app.schemas.archive import ArchivePartRow
from backend.app.schemas.printer import (
    EXTERNAL_INPUT_INDEXES,
    AmsLabelBody,
    BackupCompatibilityApplyRequest,
    DiagnosticRequest,
    DryingPlanResponse,
    DryingPlanTray,
    ExternalInputBody,
    ExternalInputSetting,
    FilaSwitchResponse,
    HmsActionBody,
    HmsMuteBody,
    ModelCompatibilityResponse,
    MQTTRecordingRequest,
    NozzleInfoResponse,
    NozzleRackSlot,
    PandaBreathCommand,
    PandaBreathState,
    PlateAnswerIn,
    PrinterCreate,
    PrinterDiagnosticResult,
    PrinterPlacementRequest,
    PrinterResponse,
    PrinterResponseWithSecret,
    PrinterStatus,
    PrinterUpdate,
    PrintOptionsResponse,
    QueuePreheat,
    WaitingPrintOut,
    WLEDConnectionInfo,
    WLEDPreset,
    WLEDPresetListRequest,
    WLEDPresetTestRequest,
    hms_error_responses,
)
from backend.app.schemas.timelapse import TimelapseStorage
from backend.app.services import (
    ams_advertised_overlay,
    archive_listing,
    archive_outcome,
    archive_parts,
    drying_preflight,
    print_mapping_projection,
    scheduled_drying,
)
from backend.app.services.ams_backup_compatibility import NAMESPACE as AMS_BACKUP_COMPAT_NAMESPACE
from backend.app.services.ams_backup_compatibility_apply import bulk_apply, forget_printer_rebuild
from backend.app.services.archive import (
    archive_has_something_on_disk,
    find_archive_for_sd_file,
    parse_plates_from_3mf,
    sd_stem,
)
from backend.app.services.archive_defects import DefectsResult, DefectsWrite
from backend.app.services.auto_stock_spool import NAMESPACE as AUTO_STOCK_NAMESPACE, policy_for
from backend.app.services.bambu_ftp import (
    clear_sdcard_async,
    get_storage_info_async,
)
from backend.app.services.bambu_mqtt import (
    AIRDUCT_COOLING_FILT,
    EXTRUDER_MIN_TEMP_C,
    FAN_CTRL,
    FAN_OFF,
    HMS_UI_ONLY_ACTIONS,
    airduct_fan_control,
    airduct_mode_effective,
    airduct_parts_effective,
)
from backend.app.services.camera_credentials import (
    CAMERA_SECRET_FIELDS,
    resolve_camera_credentials,
    same_camera_address,
)
from backend.app.services.cloud_link.service import cloud_link_service
from backend.app.services.mqtt_recorder import mqtt_recorder
from backend.app.services.panda_breath import panda_breath_service
from backend.app.services.plate_answers import FilingRefused, InvalidPlateAssessment, answer_plate_run
from backend.app.services.plate_hold import (
    PlateOwnerRequeued,
    RepeatNotPossible,
    StalePlateAnswer,
    has_waiting_row as _has_waiting_row,
    waiting_archive,
)
from backend.app.services.printer_diagnostic import run_connection_diagnostic
from backend.app.services.printer_files.factory import transport_for
from backend.app.services.printer_location_service import load_tree, subtree_ids
from backend.app.services.printer_manager import (
    FILA_CTYPE_GRADIENT,  # noqa: F401 — re-exported: the tray colour rule moved beside the shared serialiser
    FILA_CTYPE_MULTI,  # noqa: F401
    FILA_CTYPE_SINGLE,  # noqa: F401
    _airduct_fans,
    _direct_rack_status_fields,
    _tray_colours,  # noqa: F401
    _tray_remain_g,  # noqa: F401
    ams_units_for,
    display_temperatures,
    drying_screen_only,
    find_ams_unit,
    first_drying_blocking_reason,
    get_derived_status_name,
    get_stage_name,
    is_printer_busy,
    nozzle_rack_entries,
    nozzle_wiring,
    printer_manager,
    resolve_expected_tray,
    resolve_plate_id,
    supports_chamber_heater,
    supports_chamber_temp,
    supports_drying,
    supports_drying_while_printing,
    tray_layout_of,
    vt_trays_for,
)
from backend.app.services.printer_status_context import current_archive_ids, printers_with_waiting_rows
from backend.app.services.printer_tag_service import (
    add_links,
    delete_links_for_printer,
    remove_links,
    replace_links,
)
from backend.app.services.wled import WLEDResponseError, wled_manager
from backend.app.utils.fila_switch import extruder_slots_payload, inlet_bindings, switch_ready
from backend.app.utils.filename import unescape_markup
from backend.app.utils.mixed_filaments import with_plate_mixes
from backend.app.utils.model_compatibility import compatibility_matrix, effective_model_for_state, model_compatibility
from backend.app.utils.printer_configs import is_bed_slinger
from backend.app.utils.printer_models import normalize_model_name
from backend.app.utils.printer_storage import storage_capability_for
from backend.app.utils.slot_nozzle import slot_nozzle
from backend.app.utils.temperature_limits import is_within, limits_for
from backend.app.utils.threemf_tools import extract_build_volume_from_3mf
from backend.app.utils.timelapse import capability_for as timelapse_capability_for
from backend.app.utils.tray_ids import TrayLayout

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/printers", tags=["printers"], dependencies=[Depends(printer_identity_matches)])
_may_change_stock_policy = require_permission(Permission.INVENTORY_UPDATE)


def _caller_can_view_printer_secrets(user: User | None) -> bool:
    """Fail-closed. Always-on auth: only a JWT user holding PRINTERS_UPDATE (Admin /
    Operator) may see access_code. API keys resolve to None and can never hold
    PRINTERS_UPDATE (admin-only), so they never see it. Nobody sees it from afar."""
    if user is None or arrived_remote():
        return False
    return user.has_permission(Permission.PRINTERS_UPDATE.value)


def _addresses_called(config: dict) -> tuple[str | None, ...]:
    """Where BamDude itself calls for a printer, its camera and its lights: changed at home alone."""
    lights = config.get("wled_config") or {}
    return (
        config.get("ip_address") or None,  # it is given the access code there
        *(config.get(key) or None for key in sorted(CAMERA_SECRET_FIELDS)),
        lights.get("base_url") or None,
    )


def _serialize_printer(printer: Printer, *, include_secret: bool):
    """Serialize a printer, including the access_code MQTT credential only when the
    caller holds PRINTERS_UPDATE (see ``_caller_can_view_printer_secrets``)."""
    if include_secret:
        return PrinterResponseWithSecret.model_validate(printer)
    return PrinterResponse.model_validate(printer)


@router.get("/")
async def list_printers(
    request: Request,
    include_archived: bool = False,
    user: User | None = RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """List all configured printers.

    Archived printers are excluded unless ``include_archived=true`` (used by the
    Settings → Printers restore section and the Archives-page history filter).

    ``access_code`` is redacted for callers without PRINTERS_UPDATE (Viewers and
    read-scoped API keys) so a read-only caller can't harvest the MQTT credential
    and bypass RBAC (upstream 8283b175 / 9a432f00).
    """
    stmt = select(Printer).order_by(Printer.name)
    if not include_archived:
        stmt = stmt.where(Printer.archived.is_(False))
    result = await db.execute(stmt)
    printers = [p for p in result.scalars().all() if in_request_scope(request, p.id)]
    include_secret = _caller_can_view_printer_secrets(user)
    return [_serialize_printer(p, include_secret=include_secret) for p in printers]


async def _require_known_location(db, location_id: int | None) -> None:
    """A location id that names nothing must not be stored.

    SQLite does not enforce foreign keys by default, so without this the row
    would take a dangling id and the printer would show no place with no error
    anywhere — which is the silent-nothing this stage exists to remove.
    """
    if location_id is None:
        return
    if await db.get(PrinterLocation, location_id) is None:
        raise HTTPException(422, "No such location.")


async def _require_known_tags(db, tag_ids: list[int]) -> None:
    """Every id must name a tag, or the printer silently shows fewer labels than it was given."""
    wanted = set(tag_ids)
    if not wanted:
        return
    known = set((await db.execute(select(PrinterTag.id).where(PrinterTag.id.in_(wanted)))).scalars().all())
    missing = sorted(wanted - known)
    if missing:
        raise HTTPException(422, f"No such tag: {', '.join(map(str, missing))}.")


@router.post("/", response_model=PrinterResponse)
async def create_printer(
    printer_data: PrinterCreate,
    current_user=RequirePermission(Permission.PRINTERS_CREATE),
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Add a new printer."""
    # N62 §12.4: a caller limited to printers would create one they cannot see — or need an
    # administrator anyway to place it where their group reaches.
    from backend.app.core.printer_scope import ensure_reach_unchanged, request_printer_scope

    if request_printer_scope(creds.request) is not None:
        raise HTTPException(
            403,
            {
                "error": "printer_create_restricted",
                "message": "Only an administrator can add a printer to a limited group",
            },
        )
    await ensure_reach_unchanged(db, current_user, [printer_data.location_id])
    # Bootstrap/restore must publish the anchor before any configuration probe.
    # Release this transaction before MQTT and reacquire before INSERT.
    await lock_credential_config(db)
    # Check if serial number already exists. An archived printer keeps its
    # serial, so re-adding the same physical machine collides — point the
    # operator at unarchive instead of a dead-end duplicate error.
    existing = (
        await db.execute(select(Printer).where(Printer.serial_number == printer_data.serial_number))
    ).scalar_one_or_none()
    if existing is not None:
        if existing.archived:
            raise HTTPException(409, "This serial belongs to an archived printer – unarchive it instead of re-adding")
        raise HTTPException(400, "Printer with this serial number already exists")

    await _require_known_location(db, printer_data.location_id)

    data = printer_data.model_dump()
    camera_actions = data.pop("secret_actions", None)
    camera_draft = {
        key: value
        for key, value in printer_data.model_dump(exclude_unset=True).items()
        if key.startswith("external_camera_")
    }
    resolved_camera = resolve_camera_credentials({}, camera_draft, camera_actions, creating=True)
    data.update({key: value for key, value in resolved_camera.items() if key in CAMERA_SECRET_FIELDS})
    tag_ids = data.pop("tag_ids", [])
    takes_auto_queue = data.pop("auto_distribute_eligible")
    await _require_known_tags(db, tag_ids)
    # One namespaced JSON object, written whole — the validated policy, not the
    # raw dump (which would carry a ``backup_compatibility: None`` for a create
    # that sent nothing and shadow the column default).
    patch = printer_data.ams_policies
    data.pop("ams_policies", None)
    if patch is not None:
        data["ams_policies"] = {k: v.model_dump() for k, v in patch if v is not None}
        if patch.auto_stock_spool and patch.auto_stock_spool.enabled:
            await creds.check(_may_change_stock_policy)
    printer = Printer(**data)
    if same_camera_address(printer.external_camera_snapshot_url, printer.external_camera_url):
        printer.external_camera_snapshot_url = None  # the stream's own address is no still (camera_credentials)

    # Probe MQTT connectivity BEFORE persisting so a mistyped access code or
    # wrong IP doesn't leave a permanently-empty card on the dashboard
    # (upstream Bambuddy "empty-card" fix / b51598ea). The printer must be
    # powered on and reachable at add time — which it is in the normal flow,
    # since you read the access code off its screen.
    await db.rollback()  # No configuration transaction across the MQTT probe.
    try:
        probe = await printer_manager.test_connection(
            ip_address=printer_data.ip_address,
            serial_number=printer_data.serial_number,
            access_code=printer_data.access_code,
        )
    except Exception:
        probe = {"success": False}
    if not probe.get("success"):
        raise HTTPException(
            400,
            "Could not connect to the printer – check the IP address, serial number, and access "
            "code, and confirm the printer is powered on with LAN-Only Mode enabled.",
        )

    await lock_credential_config(db)
    db.add(printer)
    await db.flush()
    await replace_links(db, printer.id, tag_ids)

    # Every printer has a queue, under its own id — the same guard the Telegram
    # add path and startup use, so no path can forget it again. In the printer's
    # own transaction: a printer kept out of AutoQueue is never seen without that.
    from backend.app.services.printer_queues import ensure_printer_queue

    queue = await ensure_printer_queue(db, printer.id)
    queue.auto_distribute_eligible = takes_auto_queue
    # Read back before the commit: a read after it would hold a transaction open across the connect below.
    await db.flush()
    await db.refresh(printer)
    await db.commit()

    # WLED (N02): the new printer's mapping and its own plate flag (A1), before its first status push.
    wled_manager.configure_printer(printer.id, printer.wled_config)
    wled_manager.set_require_plate_clear(printer.id, printer.require_plate_clear)

    # Connect to the printer
    if printer.is_active:
        await printer_manager.connect_printer(printer)

    return printer


# ---- WLED (N02, upstream #3124): read presets, test the connection or one preset — never saves anything ----


@router.post("/{printer_id}/wled/presets", response_model=list[WLEDPreset])
async def list_wled_presets(
    printer_id: int,
    request: WLEDPresetListRequest,
    _=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Read existing presets from WLED without changing its configuration."""
    if not await db.scalar(select(Printer.id).where(Printer.id == printer_id)):
        raise HTTPException(404, "Printer not found")
    try:
        return await wled_manager.list_presets(request.base_url)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"WLED returned HTTP {exc.response.status_code}") from exc
    except (httpx.HTTPError, WLEDResponseError) as exc:
        raise HTTPException(502, "Could not load WLED presets") from exc


@router.post("/{printer_id}/wled/test-connection", response_model=WLEDConnectionInfo)
async def test_wled_connection(
    printer_id: int,
    request: WLEDPresetListRequest,
    _=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Check WLED connectivity and return its optional identity."""
    if not await db.scalar(select(Printer.id).where(Printer.id == printer_id)):
        raise HTTPException(404, "Printer not found")
    try:
        return await wled_manager.get_info(request.base_url)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"WLED returned HTTP {exc.response.status_code}") from exc
    except (httpx.HTTPError, WLEDResponseError) as exc:
        raise HTTPException(502, "Could not connect to WLED") from exc


@router.post("/{printer_id}/wled/test-preset")
async def test_wled_preset(
    printer_id: int,
    request: WLEDPresetTestRequest,
    _=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Activate one validated preset without changing stored configuration."""
    if not await db.scalar(select(Printer.id).where(Printer.id == printer_id)):
        raise HTTPException(404, "Printer not found")
    if not await wled_manager.test_preset(printer_id, request.base_url, request.preset_id):
        raise HTTPException(502, "Could not activate WLED preset")
    return {"success": True}


@router.get("/{printer_id}/usage-projection")
async def get_usage_projection(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    _=RequirePermission(Permission.PRINTERS_READ),
):
    """Live filament-usage projection for the print running on this printer.

    Display-only: consumed-so-far per slot from the per-layer G-code cumulative
    (linear fallback), split by the usage journal's frozen spool boundaries.
    Writes nothing — the books are written once, at completion.
    """
    from backend.app.services.usage_projection import compute_usage_projection

    return await compute_usage_projection(db, printer_id)


@router.get("/usb-cameras")
async def list_usb_cameras(
    request: Request,
    include_configured: bool = False,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """List available USB cameras connected to the system.

    Returns a list of detected V4L2 video devices with their info.
    Only works on Linux systems with V4L2 support.

    Returns:
        List of dicts with {device: str, name: str, capabilities: list, formats?: list}
    """
    from backend.app.services import external_camera

    cameras = await asyncio.to_thread(external_camera.list_usb_cameras)
    response = {"cameras": cameras}
    if include_configured:
        devices = set(await asyncio.to_thread(external_camera.usb_device_nodes))
        result = await db.execute(
            select(Printer.id, Printer.external_camera_url).where(
                Printer.archived.is_(False),
                Printer.external_camera_enabled.is_(True),
                Printer.external_camera_type == "usb",
                Printer.external_camera_url.is_not(None),
            )
        )
        configured = {}
        for printer_id, url in result.all():
            if url and in_request_scope(request, printer_id):
                device = external_camera._safe_usb_device_path(url)
                configured[printer_id] = device in devices
        response["configured_devices_found"] = configured
    return response


@router.get("/available-filaments")
async def get_available_filaments(
    request: Request,
    model: str = Query(..., description="Target printer model"),
    location_id: int | None = Query(None, description="Optional location filter"),
    _=RequirePermission(Permission.QUEUE_CREATE),
    db: AsyncSession = Depends(get_db),
):
    """Get deduplicated list of filaments loaded across all active printers of a given model.

    Used by the frontend to offer filament override options for model-based queue assignment.
    """
    from backend.app.utils.printer_models import is_dual_nozzle_model, normalize_model_name

    # One helper, because the or-chain this replaces had a dead second branch:
    # ``normalize_printer_model`` returns an unknown code unchanged, so the code
    # map was never reached and an internal code found no printers at all.
    normalized_model = normalize_model_name(model) or model

    setting = await db.scalar(select(Settings.value).where(Settings.key == "auto_queue_compatible_models"))
    allow_compatible = isinstance(setting, str) and setting.lower() == "true"
    query = (
        select(Printer)
        .where(Printer.is_active == True)  # noqa: E712
        .where(Printer.archived.is_(False))
    )
    # N62 D2: a model-based job routes over its author's printers, so it is offered what THEY hold.
    from backend.app.core.printer_scope import request_printer_scope, where_strict

    if (in_scope := where_strict(request_printer_scope(request), Printer.id)) is not None:
        query = query.where(in_scope)
    if location_id:
        # The subtree, so "the workshop" means the same thing here as it does
        # in the auto-queue and on screen.
        tree = await load_tree(db)
        query = query.where(Printer.location_id.in_(subtree_ids(tree, location_id)))

    result = await db.execute(query)
    printers_list = []
    for printer in result.scalars().all():
        verdict = model_compatibility(normalized_model, printer.model)
        if verdict != "exact":
            verdict = model_compatibility(
                normalized_model, effective_model_for_state(printer.model, printer_manager.get_status(printer.id))
            )
        if verdict == "exact" or (allow_compatible and verdict == "compatible"):
            printers_list.append(printer)

    if not printers_list:
        return []

    # Collect filaments from all matching printers
    # Dedup key includes extruder_id and tray_sub_brands so "PLA Basic" and "PLA Matte" appear separately
    seen: set[tuple[str, str, str, int | None]] = set()  # (type_upper, color_normalized, sub_brands_upper, extruder_id)
    filaments = []

    for printer in printers_list:
        status = printer_manager.get_status(printer.id)
        if not status:
            continue

        # Get ams_extruder_map for dual-nozzle printers
        ams_extruder_map = status.raw_data.get("ams_extruder_map", {})
        # Two hotends by MODEL, as the feed snapshot decides it: without an AMS
        # the map above is empty, and it must not decide whether the two
        # external holders are told apart (upstream 113f08a1a).
        two_hotends = bool(ams_extruder_map) or is_dual_nozzle_model(normalize_model_name(printer.model))

        # AMS trays
        for ams_unit in status.raw_data.get("ams", []):
            ams_id = str(ams_unit.get("id", 0))
            extruder_id = ams_extruder_map.get(ams_id)
            for tray in ams_unit.get("tray", []):
                tray_type = tray.get("tray_type")
                if not tray_type:
                    continue
                tray_color = tray.get("tray_color", "") or "808080"
                # Preserve the full RRGGBBAA so transparent filament (alpha=00)
                # reaches the frontend instead of collapsing to #000000 → black
                # (#1545). Opaque colours still round-trip as #RRGGBB. The dedup
                # key uses the 6-char RGB so two slots that share an RGB but
                # differ only in alpha still merge.
                stripped = tray_color.replace("#", "")
                rgb = stripped[:6].lower() or "808080"
                color = f"#{stripped}"
                tray_info_idx = tray.get("tray_info_idx", "")
                tray_sub_brands = tray.get("tray_sub_brands", "") or ""

                key = (tray_type.upper(), rgb, tray_sub_brands.upper(), extruder_id)
                if key not in seen:
                    seen.add(key)
                    filaments.append(
                        {
                            "type": tray_type,
                            "color": color,
                            "tray_info_idx": tray_info_idx,
                            "tray_sub_brands": tray_sub_brands,
                            "extruder_id": extruder_id,
                        }
                    )

        # External spools (vt_tray)
        for vt in status.raw_data.get("vt_tray") or []:
            vt_type = vt.get("tray_type")
            if not vt_type:
                continue
            vt_color = vt.get("tray_color", "") or "808080"
            # Same alpha-preserving handling as the AMS branch — see #1545.
            stripped = vt_color.replace("#", "")
            rgb = stripped[:6].lower() or "808080"
            color = f"#{stripped}"
            tray_info_idx = vt.get("tray_info_idx", "")
            tray_sub_brands = vt.get("tray_sub_brands", "") or ""
            vt_id = int(vt.get("id", 254))
            extruder_id = (255 - vt_id) if two_hotends else None

            key = (vt_type.upper(), rgb, tray_sub_brands.upper(), extruder_id)
            if key not in seen:
                seen.add(key)
                filaments.append(
                    {
                        "type": vt_type,
                        "color": color,
                        "tray_info_idx": tray_info_idx,
                        "tray_sub_brands": tray_sub_brands,
                        "extruder_id": extruder_id,
                    }
                )

    return filaments


@router.get("/developer-mode-warnings")
async def get_developer_mode_warnings(
    request: Request,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Check if any connected printer the caller reaches (N62) lacks developer LAN mode."""
    from backend.app.core.printer_scope import request_printer_scope, where_strict

    query = select(Printer).where(Printer.is_active == True).where(Printer.archived.is_(False))  # noqa: E712
    if (in_scope := where_strict(request_printer_scope(request), Printer.id)) is not None:
        query = query.where(in_scope)
    result = await db.execute(query)
    printers = result.scalars().all()
    statuses = printer_manager.get_all_statuses()

    warnings = []
    for printer in printers:
        state = statuses.get(printer.id)
        if state and state.connected and state.developer_mode is False:
            warnings.append(
                {
                    "printer_id": printer.id,
                    "name": printer.name,
                }
            )
    return warnings


@router.get("/model-compatibility", response_model=ModelCompatibilityResponse)
async def get_model_compatibility(_=RequirePermission(Permission.PRINTERS_READ)) -> ModelCompatibilityResponse:
    """Directed file-model lists from the mirrored Bambu Studio configs."""
    return ModelCompatibilityResponse(models=compatibility_matrix())


@router.get("/{printer_id}/access")
async def get_printer_access(
    printer_id: int,
    _: User | None = RequirePermission(Permission.GROUPS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Who reaches this printer among the groups limited to printers (N62 §6): picked for it, or
    given a location that holds it. A group without a limit reaches every printer and is not
    listed — the printer card's "Who has access" reads exactly this."""
    from backend.app.core.printer_scope import printer_grantees

    printer = await db.get(Printer, printer_id)
    if printer is None:
        raise HTTPException(404, "Printer not found")
    return {"printer_id": printer_id, "groups": await printer_grantees(db, printer_id, printer.location_id)}


@router.get("/{printer_id}")
async def get_printer(
    printer_id: int,
    user: User | None = RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Get a specific printer.

    ``access_code`` is redacted for callers without PRINTERS_UPDATE (Viewers and
    read-scoped API keys) so a read-only caller can't harvest the MQTT credential
    and bypass RBAC (upstream 8283b175 / 9a432f00).
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    return _serialize_printer(printer, include_secret=_caller_can_view_printer_secrets(user))


async def _retire_camera_stream(printer_id: int) -> None:
    """End the printer's running camera upstream after a committed change; a failure is logged, never raised."""
    from backend.app.api.routes.camera import retire_printer_stream

    try:
        await retire_printer_stream(printer_id)
    except Exception as e:
        logger.warning("Could not retire the camera stream of printer %s: %s", printer_id, type(e).__name__)


@router.patch("/{printer_id}", response_model=PrinterResponse)
async def update_printer(
    printer_id: int,
    printer_data: PrinterUpdate,
    current_user=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Update a printer."""
    await lock_credential_config(db)
    result = await db.execute(select(Printer).where(Printer.id == printer_id).with_for_update())
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    update_data = printer_data.model_dump(exclude_unset=True)
    camera_actions = update_data.pop("secret_actions", None)
    resolved_camera = resolve_camera_credentials(
        {
            key: getattr(printer, key)
            for key in (*CAMERA_SECRET_FIELDS, "external_camera_enabled", "external_camera_type")
        },
        {key: value for key, value in update_data.items() if key.startswith("external_camera_")},
        camera_actions,
    )
    for key in CAMERA_SECRET_FIELDS & (update_data.keys() | (camera_actions or {}).keys()):
        update_data[key] = resolved_camera.get(key)
    if arrived_remote():
        stored = {key: getattr(printer, key) for key in (*CAMERA_SECRET_FIELDS, "ip_address", "wled_config")}
        if _addresses_called({**stored, **update_data}) != _addresses_called(stored):
            raise refused_from_afar()
    if "tag_ids" in update_data:
        # ``or []`` because the field is optional and an explicit null is a
        # thing a GET → edit → PATCH client sends. It reads as "no tags", the
        # same as ``location_id: null`` reads as "no place" — and without it
        # ``set(None)`` would answer 500 instead.
        tag_ids = update_data.pop("tag_ids") or []
        await _require_known_tags(db, tag_ids)
        await replace_links(db, printer_id, tag_ids)
    if "location_id" in update_data:
        await _require_known_location(db, update_data["location_id"])
        if update_data["location_id"] != printer.location_id:
            # N62 §5.6: into or out of a location a limited group is given — administrators only.
            from backend.app.core.printer_scope import ensure_reach_unchanged

            await ensure_reach_unchanged(db, current_user, [printer.location_id, update_data["location_id"]])

    # Handle nested ROI object - flatten to individual columns
    if "plate_detection_roi" in update_data:
        roi = update_data.pop("plate_detection_roi")
        if roi:
            update_data["plate_detection_roi_x"] = roi.get("x")
            update_data["plate_detection_roi_y"] = roi.get("y")
            update_data["plate_detection_roi_w"] = roi.get("w")
            update_data["plate_detection_roi_h"] = roi.get("h")
        else:
            # Clear ROI if set to null
            update_data["plate_detection_roi_x"] = None
            update_data["plate_detection_roi_y"] = None
            update_data["plate_detection_roi_w"] = None
            update_data["plate_detection_roi_h"] = None

    # One namespaced JSON object. Every OTHER key survives (a future policy must
    # not be wiped by a form that never heard of it), and the assignment is a NEW
    # dict — SQLAlchemy JSON does not see in-place mutation.
    #
    # ⚠️ The namespace that IS sent is replaced WHOLESALE, defaults included:
    # this is not a field-level merge, so a caller that sends
    # ``{"normalize_color": true}`` alone also writes
    # ``canonical_color_rgba: "000000FF"`` and ``generic_base_material: false``
    # over whatever was there. A UI must send the full namespace it wants to end
    # up with — ``printersEditPayload.backupCompatibilityPatch`` is what does
    # that on our side.
    if "ams_policies" in update_data:
        merged = dict(printer.ams_policies or {})
        patch = printer_data.ams_policies
        if patch is not None and patch.backup_compatibility is not None:
            merged[AMS_BACKUP_COMPAT_NAMESPACE] = patch.backup_compatibility.model_dump()
        if patch is not None and patch.auto_stock_spool is not None:
            if patch.auto_stock_spool != policy_for(printer):
                await creds.check(_may_change_stock_policy)
            merged[AUTO_STOCK_NAMESPACE] = patch.auto_stock_spool.model_dump()
        update_data["ams_policies"] = merged

    if update_data.get("is_active") is False and printer.is_active and is_printer_busy(printer_id):
        raise HTTPException(409, "Printer is busy – cannot enter maintenance mode during a print")
    entering_maintenance = update_data.get("is_active") is False and printer.is_active
    leaving_maintenance = update_data.get("is_active") is True and not printer.is_active

    connection_changed = any(
        key in update_data and update_data[key] != getattr(printer, key)
        for key in ("ip_address", "access_code", "is_active")
    )
    from backend.app.api.routes.camera import camera_source_of

    ip_changed = "ip_address" in update_data and update_data["ip_address"] != printer.ip_address
    camera_before = camera_source_of(printer)
    # The hours offset has one writer, which lets the spare parts on the printer keep their hours.
    hours_offset = update_data.pop("print_hours_offset", None)
    # The plate changer's capacity and count (upstream #3575): written by their one writer, not the loop below.
    from backend.app.services import plate_changer

    # Swap mode too: switching it decides whether the changer counts, so the queue page's empty mark moves with it.
    plates_before = (printer.plate_capacity, printer.plates_remaining, printer.swap_mode_enabled)
    try:
        plates_reset, plates_clamp = plate_changer.apply_edit(printer, update_data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    for field, value in update_data.items():
        setattr(printer, field, value)
    if plates_clamp is not None:
        await plate_changer.clamp(db, printer_id, plates_clamp)
    if hours_offset is not None:
        from backend.app.services import printer_hours

        await printer_hours.set_offset(db, printer, hours_offset)
    if same_camera_address(printer.external_camera_snapshot_url, printer.external_camera_url):
        printer.external_camera_snapshot_url = None  # the stream's own address is no still (camera_credentials)

    # «Extended maintenance»: the maintenance mode opens (or joins) a downtime record, leaving it closes
    # the record — in this transaction, so the switch and the record land together. In a savepoint: a
    # journal that fails loses its record, never the switch.
    if entering_maintenance or leaving_maintenance:
        from backend.app.services import downtime_records

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            async with db.begin_nested():
                if entering_maintenance:
                    await downtime_records.open_or_attach(
                        db, printer_id, downtime_records.Trigger(kind="maintenance_mode", at=now)
                    )
                else:
                    await downtime_records.close_open(db, printer_id, at=now)
        except Exception:  # noqa: BLE001 — the maintenance switch is saved without its downtime record
            logger.warning("Downtime record for printer %s maintenance mode failed", printer_id, exc_info=True)

    await db.commit()
    await db.refresh(printer)
    if plates_reset:
        plate_changer.after_reset(printer_id)
    if (printer.plate_capacity, printer.plates_remaining, printer.swap_mode_enabled) != plates_before:
        await plate_changer.broadcast(printer_id, printer.plates_remaining, printer.plate_capacity)

    # A live view keeps the upstream it was opened on; a camera that changed must not go on being served
    # (and lent to captures) as the new one. After the commit, so a viewer that reconnects reads the saved
    # row — and never able to fail a change that is already saved.
    if camera_source_of(printer) != camera_before:
        # The refresh above put the session back in a transaction. Retiring waits for the worker to let
        # the camera go — seconds — and no pooled connection is held across a camera wait (#2572): end
        # the transaction first. ``expire_on_commit=False`` keeps the refreshed row readable below.
        await db.commit()
        await _retire_camera_stream(printer_id)

    # A name-only edit does not reconnect MQTT, but callbacks, notifications,
    # and relays read the connected printer's lightweight in-memory info.
    if "name" in update_data:
        printer_manager.update_printer_name(printer_id, printer.name)

    # WLED (N02, upstream #3124): a saved mapping reloads and shows the current state at once.
    # A1: the printer's own plate flag; like upstream's settings hook, nothing is re-applied. Handed over with a
    # saved mapping too (acceptance A1-01): a printer added outside the create route (the Telegram bot) has no flag
    # in the manager until then, and the WLED tab saves only wled_config.
    if "require_plate_clear" in update_data or "wled_config" in update_data:
        wled_manager.set_require_plate_clear(printer_id, printer.require_plate_clear)
    if "wled_config" in update_data:
        wled_manager.configure_printer(printer_id, printer.wled_config)
        state = printer_manager.get_status(printer_id)
        if state and printer.is_active:
            wled_manager.handle_status(
                printer_id,
                state,
                awaiting_plate_clear=printer_manager.is_awaiting_plate_clear(printer_id),
            )

    # Reconnect if connection settings changed
    if connection_changed:
        printer_manager.disconnect_printer(printer_id)
        if printer.is_active:
            await printer_manager.connect_printer(printer)
        elif "is_active" in update_data:
            # Parked: the session ends with no status callback, so WLED is told (upstream #3124).
            wled_manager.handle_offline(printer_id)

    # A proxy Virtual Printer forwards to the address it was started with. The sync notices a new
    # one and restarts that proxy, but nothing ran it on this edit: the proxy went on forwarding to
    # the old address until some unrelated Virtual Printer change. Never fails the saved edit.
    if ip_changed:
        from backend.app.services.virtual_printer import virtual_printer_manager

        try:
            await virtual_printer_manager.sync_from_db()
        except Exception:
            logger.exception("Failed to sync virtual printers after the address of printer %s changed", printer_id)

    # Parking a printer (Maintenance Mode) takes it out of "available" exactly
    # as archiving does, and leaves a running Cloud Link publishing it for the
    # same reason — see ``archive_printer``, including why this cannot be
    # allowed to fail the request that has already been committed. Back from it,
    # the printer is published again only by a snapshot.
    if entering_maintenance or leaving_maintenance:
        try:
            await cloud_link_service.request_snapshot()
        except Exception as e:
            logger.warning("Cloud Link: could not refresh the publish set after printer %s: %s", printer_id, e)

    return printer


@router.post("/placement")
async def place_printers(
    body: PrinterPlacementRequest,
    current_user=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Give several printers a location and / or tags in one transaction.

    All or none: a printer that is missing or archived, or a location or tag
    that names nothing, refuses the whole request -- a loop of per-printer
    edits left a farm half placed when one of them failed. A printer's other
    tags stay; the place is touched only with ``set_location``.
    """
    printer_ids = sorted(set(body.printer_ids))
    add_ids = sorted(set(body.add_tag_ids))
    remove_ids = sorted(set(body.remove_tag_ids))
    if not body.set_location and not add_ids and not remove_ids:
        raise HTTPException(422, "Nothing to change: choose a location or a tag.")
    if set(add_ids) & set(remove_ids):
        raise HTTPException(422, "A tag cannot be both added and removed.")
    if body.set_location:
        await _require_known_location(db, body.location_id)
    await _require_known_tags(db, [*add_ids, *remove_ids])

    printers = (
        (await db.execute(select(Printer).where(Printer.id.in_(printer_ids)).order_by(Printer.id).with_for_update()))
        .scalars()
        .all()
    )
    if len(printers) != len(printer_ids):
        raise HTTPException(404, "Printer not found")
    archived = [printer.name for printer in printers if printer.archived]
    if archived:
        raise HTTPException(409, f"Archived printers cannot be placed: {', '.join(archived)}.")

    if body.set_location:
        moved = [p.location_id for p in printers if p.location_id != body.location_id]
        if moved:
            # N62 §5.6: into or out of a location a limited group is given — administrators only.
            from backend.app.core.printer_scope import ensure_reach_unchanged

            await ensure_reach_unchanged(db, current_user, [*moved, body.location_id])
        for printer in printers:
            printer.location_id = body.location_id
    await remove_links(db, printer_ids, remove_ids)
    await add_links(db, printer_ids, add_ids)
    await db.commit()
    return {"updated": len(printers)}


@router.post("/{printer_id}/mqtt-recording")
async def set_mqtt_recording(
    printer_id: int,
    body: MQTTRecordingRequest,
    _=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Start or stop recording this printer's MQTT traffic to a file.

    Replaces running a sniffer in a terminal and not closing the window: this
    keeps recording with nothing open, and the intent is persisted so it
    survives a restart of BamDude itself — that is the feature, not a side
    effect.

    Nothing caps the file. The printer card carries the size beside the badge,
    which is what makes a recording nobody remembers starting visible rather
    than something discovered when the disk fills.
    """
    from datetime import datetime, timezone

    from backend.app.services.mqtt_recorder import mqtt_recorder

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    if body.enabled:
        try:
            mqtt_recorder.start(printer_id)
        except RuntimeError as e:
            # No live client to tee. Refused out loud: a silent no-op would look
            # exactly like a recording that is running.
            raise HTTPException(409, str(e)) from e
        printer.mqtt_recording = True
        printer.mqtt_recording_started_at = datetime.now(timezone.utc)
    else:
        mqtt_recorder.stop(printer_id)
        printer.mqtt_recording = False

    await db.commit()
    # Recording is BamDude-owned state: no new MQTT frame is needed to
    # update the badge, and MQTT's effects dedup must not swallow the change.
    await printer_manager._broadcast_status_change(printer_id)
    return {"enabled": printer.mqtt_recording, "file": str(mqtt_recorder.file_for(printer_id) or "")}


@router.get("/{printer_id}/accessory-marks")
async def get_accessory_marks(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """The printer's marks from its current module report (spec equipment-wear §2): serials another
    printer's report names too («conflict»), and serials the stock does not hold («unaccounted»).
    Empty when the printer has no current report or extended maintenance is off."""
    from backend.app.services import accessory_reports

    if await db.get(Printer, printer_id) is None:
        raise HTTPException(status_code=404, detail="Printer not found")
    marks = accessory_reports.marks(printer_id)
    return {"conflicts": marks.conflicts, "unaccounted": marks.unaccounted}


@router.get("/{printer_id}/mqtt-recording")
async def get_mqtt_recording(
    printer_id: int,
    limit: int = 500,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """The tail of this printer's recording, for the debug dialog.

    ⚠️ Reads the FILE, not an in-memory buffer. The buffer this replaced held a
    hundred messages, so the beginning of anything interesting had already
    scrolled out of it by the time somebody looked — and it saw only the
    commands that went through ``send_command``, which is not the path the
    commands worth reading take.

    Works on a stopped recording too: the file is the artefact, and reading one
    back is most of why it is written.
    """
    from backend.app.services.mqtt_recorder import mqtt_recorder

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(404, "Printer not found")

    return {
        "recording": mqtt_recorder.is_recording(printer_id),
        "size_bytes": mqtt_recorder.size_on_disk(printer_id),
        "entries": mqtt_recorder.tail(printer_id, limit=max(1, min(limit, 5000))),
    }


@router.get("/{printer_id}/mqtt-recording/download")
async def download_mqtt_recording(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """The recording itself, for keeping or sending on.

    Raw, exactly as the support bundle carries it: it is the operator's own copy
    of their own farm, and redacting the serial would make two machines
    impossible to tell apart.
    """
    from fastapi.responses import FileResponse

    from backend.app.services.mqtt_recorder import mqtt_recorder

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(404, "Printer not found")

    paths = mqtt_recorder.paths_for(printer_id)
    if not paths:
        raise HTTPException(404, "No recording for this printer")
    path = paths[-1]
    return FileResponse(path, media_type="text/plain", filename=path.name)


@router.delete("/{printer_id}/mqtt-recording")
async def clear_mqtt_recording(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Throw the transcript away and start over.

    ⚠️ Does not stop a running recording — the badge stays on and the writer
    starts a fresh file on its next message. Stopping here would leave the badge
    saying something is being recorded when it is not.
    """
    from backend.app.services.mqtt_recorder import mqtt_recorder

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(404, "Printer not found")

    return {"removed": mqtt_recorder.delete(printer_id)}


@router.post("/{printer_id}/archive")
async def archive_printer(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_DELETE),
    db: AsyncSession = Depends(get_db),
):
    """Soft-retire a printer: hide it from the whole app + drop MQTT while
    keeping its print history. Blocked while the printer is actively printing;
    the printer's pending queue items are cancelled. Reversible via
    ``POST /printers/{id}/unarchive``."""
    from datetime import datetime, timezone

    from sqlalchemy import update as sql_update

    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer_queue import PrinterQueue

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    if printer_manager.is_print_active(printer_id):
        raise HTTPException(409, "Stop the active print before archiving this printer")

    # Cancel pending items on this printer's queue(s). Resolve the queue(s) via
    # PrinterQueue.printer_id rather than assuming queue_id == printer_id — read before the
    # guards, read again under them (G03 B, A7): the cancel and the recount run under the
    # lanes of exactly these queues, in a fresh session.
    from backend.app.services.queue_ops import lane_session

    queue_ids = sorted(
        (await db.execute(select(PrinterQueue.id).where(PrinterQueue.printer_id == printer_id))).scalars().all()
    )
    archived_at = datetime.now(timezone.utc)
    cancelled = 0
    await db.rollback()  # the read ends before the lanes
    async with lane_session(queue_ids) as wdb:
        current = sorted(
            (await wdb.execute(select(PrinterQueue.id).where(PrinterQueue.printer_id == printer_id))).scalars().all()
        )
        if current != queue_ids:
            raise HTTPException(
                409, "The printer's queues changed while it was being archived. Nothing was changed; try again."
            )
        held = await wdb.get(Printer, printer_id, populate_existing=True)
        if held is None:
            raise HTTPException(404, "Printer not found")
        held.archived = True
        held.archived_at = archived_at
        if queue_ids:
            # Dated (G03 E3a): the "previous print succeeded" gate orders finished rows by their end, and on
            # PostgreSQL an undated cancel sorted first and hid every later failure of an unarchived printer.
            cancel_result = await wdb.execute(
                sql_update(PrintQueueItem)
                .where(PrintQueueItem.queue_id.in_(queue_ids), PrintQueueItem.status == "pending")
                .values(
                    status="cancelled",
                    completed_at=archived_at,
                    waiting_reason=None,
                    waiting_reason_code=None,
                    waiting_reason_checked_at=None,
                    deferred_claim_token=None,
                )
                .execution_options(synchronize_session=False)
            )
            cancelled = cancel_result.rowcount or 0
            if cancelled:
                from backend.app.services.queue_counters import update_queue_counters

                for queue_id in queue_ids:
                    await update_queue_counters(wdb, queue_id)
        await wdb.commit()
    # Its scheduled dryings go the way of its queue: what waits is cancelled, its
    # rules are paused — reversible, like the archive itself.
    await scheduled_drying.forget_printer(db, printer_id, archived=True)
    await db.refresh(printer)
    printer_manager.disconnect_printer(printer_id)
    # A12: archiving ends the session with no status callback — WLED shows offline until unarchive reconnects.
    wled_manager.handle_offline(printer_id)
    # The advertised-profile overlay and the once-per-process rebuild mark are
    # deliberately LEFT in place: archiving is reversible and the slots still
    # hold what we published, so an unarchive finds the masks it left. The
    # DELETE route forgets both (``ams_advertised_overlay.forget_printer`` +
    # ``forget_printer_rebuild``) — there the id itself becomes free again.
    # A ``CloudLinkPrinter`` row survives archiving on purpose, so the allowlist
    # still names this machine — availability is filtered on the READ side, in
    # ``Uplink.build_snapshot_chunks``. A running link is holding the set that snapshot
    # produced, and nothing about archiving reaches it: the printer is gone from
    # the whole app while the portal is still being told about it. This is what
    # makes it re-ask. Safe with no link running — the service returns at once.
    #
    # ⚠️ Best-effort, and the try is the point. The archive is COMMITTED by the
    # line above; with a live link this opens a fresh session to re-read the
    # publish set, so a database that is busy right now would raise here and
    # turn a completed archive into a 500 the user reads as "it did not work" —
    # they retry, and the second attempt 404s or no-ops on a printer that is
    # already archived. The portal being told late is a pump cycle; a false
    # failure is a user acting on a lie.
    try:
        await cloud_link_service.request_snapshot()
    except Exception as e:
        logger.warning("Cloud Link: could not refresh the publish set after archiving printer %s: %s", printer_id, e)

    payload = _serialize_printer(printer, include_secret=False).model_dump()
    payload["cancelled_items"] = cancelled
    return payload


@router.post("/{printer_id}/unarchive")
async def unarchive_printer(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_DELETE),
    db: AsyncSession = Depends(get_db),
):
    """Restore an archived printer. Reconnects MQTT only when the printer is
    active — a printer that was also in Maintenance Mode (``is_active=False``)
    stays parked, since archived and is_active are independent axes."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    printer.archived = False
    printer.archived_at = None
    await db.commit()
    await db.refresh(printer)
    if printer.is_active:
        await printer_manager.connect_printer(printer)
    return _serialize_printer(printer, include_secret=False)


@router.delete("/{printer_id}")
async def delete_printer(
    printer_id: int,
    delete_archives: bool = True,
    user=RequirePermission(Permission.PRINTERS_DELETE),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    from backend.app.core.auth import acting_user
    from backend.app.services.maintenance_reset import Performer
    from backend.app.services.obico_history import HistoryUnavailable, obico_history

    # Who the deletion is recorded against — the return act of the printer's installed parts.
    performer = Performer.of_user(await acting_user(request, db, user) if request is not None else user)
    try:
        async with obico_history.printer_deletion(printer_id):
            try:
                return await _delete_printer(printer_id, delete_archives, user, db, performer=performer)
            except BaseException:
                # Release SQLite's writer before printer_deletion reacquires
                # its store guard; the evidence writer may own that guard.
                await db.rollback()
                raise
    except HistoryUnavailable as exc:
        raise HTTPException(503, "Obico history is temporarily unavailable") from exc


async def _delete_printer(
    printer_id: int,
    delete_archives: bool = True,
    _=RequirePermission(Permission.PRINTERS_DELETE),
    db: AsyncSession = Depends(get_db),
    *,
    performer,
):
    """Delete a printer.

    Args:
        printer_id: ID of the printer to delete
        delete_archives: If True (default), delete all print archives for this printer.
                        If False, keep archives but remove their printer association.
    """
    from backend.app.services import printer_deletion

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # Read now: after the commit the row is gone and the instance expired.
    serial_number = printer.serial_number
    # Before the first await: the record's life, its client session and its
    # effects are retired here, so nothing of it connects, binds or publishes
    # for the printer the reused id will name next (spec gh109-o1 r2).
    deletion = printer_deletion.begin(printer_id)
    try:
        await _delete_printer_rows(printer_id, printer, delete_archives, db, performer=performer)
    except BaseException:
        # No confirmed commit: the record's runtime is NOT removed (a raised
        # commit proves nothing, and a SELECT by id cannot, the id may already
        # be reused); the deletion still ends.
        printer_deletion.finish(deletion, committed=False)
        raise
    # No await between the commit returning and this: a printer created with
    # the reused id meanwhile keeps its newer runtime (``finish``).
    printer_deletion.finish(deletion, committed=True)

    from backend.app.services.obico_detection import obico_detection_service
    from backend.app.services.octoeverywhere_detection import octoeverywhere_detection_service

    obico_detection_service.forget_printer_history(printer_id)
    octoeverywhere_detection_service.forget_printer(printer_id)
    from backend.app.services.notify_live_activities import notify_live_activities

    notify_live_activities.forget_printer(printer_id)

    from backend.app.services.camera_metrics import forget_printer

    forget_printer(printer_id)
    # The camera's two id-keyed leftovers. A pending switch-off would reach the light of the printer that
    # takes this id; and a still-running upstream would be joined by that printer's first viewer, and its
    # frames lent to its captures, until every old viewer had been gone for the grace window.
    from backend.app.services import camera_light

    camera_light.forget_printer(printer_id)
    # Both halves of the advertised-profile memory: the entries themselves and
    # the "this process already rebuilt it" mark. An id is reused by the next
    # printer created, which would otherwise inherit a stranger's masked slots
    # and never get a rebuild of its own.
    ams_advertised_overlay.forget_printer(printer_id)
    forget_printer_rebuild(printer_id)
    from backend.app.services import plate_changer, slot_person_write

    slot_person_write.forget_printer(printer_id)
    plate_changer.forget_printer(printer_id)
    # Home Assistant: forgotten now, so no reconnect announces the printer and its AMS units again; their
    # configs are cleared last (upstream #3724).
    from backend.app.services.mqtt_relay import mqtt_relay

    try:
        discovery_topics = mqtt_relay.forget_printer(serial_number)
    except Exception:
        discovery_topics = []
        logger.warning("Could not forget printer %s for Home Assistant discovery", printer_id, exc_info=True)
    # The first await after the commit, so AFTER every synchronous forget above: a printer created with
    # the reused id during this wait keeps what it registers. The stopped broadcaster stays in the
    # registry meanwhile, so that printer's first viewer is chained behind it and never joins it.
    await _retire_camera_stream(printer_id)
    from backend.app.services.virtual_printer import virtual_printer_manager

    virtual_printer_manager.mark_target_config_pending(printer_id)
    try:
        await virtual_printer_manager.sync_from_db()
    except Exception:
        logger.exception("Failed to sync virtual printers after deleting printer %s", printer_id)
    # Home Assistant drops the printer and its AMS units; after the commit, so a deletion that failed
    # leaves the device in place, and last: it waits for the broker. A request cancelled before this
    # leaves the retained configs to the next connection, which clears them as configs of no printer.
    try:
        await mqtt_relay.clear_forgotten(discovery_topics)
    except Exception:
        logger.warning("Could not remove printer %s from Home Assistant discovery", printer_id, exc_info=True)
    return {"status": "deleted", "archives_deleted": delete_archives}


async def _delete_printer_rows(
    printer_id: int, printer: Printer, delete_archives: bool, db: AsyncSession, *, performer
) -> None:
    """Stop the printer's owners and delete its rows, up to and including the commit."""

    from backend.app.services.archive import ArchiveService
    from backend.app.services.macro_trigger import stop_event_macro_tasks
    from backend.app.services.print_completion_tasks import stop_print_completion_tasks

    await stop_print_completion_tasks(printer_id)
    await stop_event_macro_tasks(printer_id)
    from backend.app.services.smart_plug_manager import smart_plug_manager

    await smart_plug_manager.stop_auto_off_tasks(printer_id)
    from backend.app.main import stop_bed_cooldown_tasks

    await stop_bed_cooldown_tasks(printer_id)
    printer_manager.disconnect_printer(printer_id)
    from backend.app.services.print_file_analysis import discard_printer_print_file_analysis

    discard_printer_print_file_analysis(printer_manager, printer_id)

    if delete_archives:
        # ⚠️ One at a time through ``ArchiveService``, not a bulk DELETE. The
        # bulk statement dropped the rows and left every 3MF, thumbnail,
        # timelapse, source model and photo on disk, permanently — the archive
        # folder kept growing with each printer somebody removed, and only
        # ``scripts/prune_orphan_archive_files.py`` could find it afterwards.
        # ``delete_archive`` is the safety-checked path the trash sweeper uses:
        # it refuses to rmtree outside the archive directory and detaches
        # spool-usage history first. Looping it is the shape ``empty_trash``
        # already has.
        #
        # ⚠️ It commits per archive, so a printer with a long history makes this
        # a slow request, and a failure part-way leaves the archives it already
        # removed removed. That is the end state the caller asked for anyway,
        # and retrying finishes the job.
        # ⚠️ **Trashed archives included, and there is no bulk fallback behind
        # this loop.** A "defensive" statement mopping up whatever the service
        # left is exactly what hid the archive-trash bug for four months: the
        # rows vanished, so the feature looked like it worked while every file
        # stayed on disk. If ``delete_archive`` ever stops removing a row, the
        # test asserting none are left has to be the thing that says so.
        # A refused archive stays: the printer has no hidden ORM cascade that
        # could bypass the archive's child/stock/file-reference owner.
        archive_service = ArchiveService(db)
        archive_ids = (
            (await db.execute(select(PrintArchive.id).where(PrintArchive.printer_id == printer_id))).scalars().all()
        )
        await db.commit()  # each archive's plan is entered in a clean session (A21 step 1)
        # Only this already-retired printer's own physical work is exempt.
        # Ordinary trash/user deletion can never obtain this shutdown context.
        db.info["retired_printer_cleanup"] = printer_id
        try:
            for archive_id in archive_ids:
                deleted = await archive_service.delete_archive(archive_id)
                if not deleted and await db.get(PrintArchive, archive_id, populate_existing=True) is not None:
                    raise HTTPException(
                        409, "An archive could not be deleted; retry printer deletion after resolving it."
                    )
        finally:
            db.info.pop("retired_printer_cleanup", None)
        remaining = await db.scalar(select(PrintArchive.id).where(PrintArchive.printer_id == printer_id).limit(1))
        if remaining is not None:
            raise HTTPException(409, "Printer archives changed during deletion; retry the operation.")
    # Step 2 is one transaction in a clean session (G03 B, A21, r5 R20 / F3): the request's own transaction ends
    # first, so no writer of ours waits for itself.
    await db.commit()
    await _delete_printer_queue_rows(printer_id, delete_archives, db.bind, performer=performer)


async def _delete_printer_queue_rows(printer_id: int, delete_archives: bool, bind, *, performer) -> None:
    """The printer's queues, archive links, job rows and the printer itself -- one transaction, one commit.

    Under ``claim_lanes(<the printer's queues, read here before the guards>)``, the printer row taken first
    (``lock_sensor_target``: SQLite's writer, PostgreSQL's row). Rows in this order: the headers ``FOR UPDATE`` --
    the delete lock, before any job row, so an archive writer whose foreign-key check names a header waits for this
    transaction, never the reverse -- and the queues read again (one not in the plan is a refusal); the archive
    rows of the printer and of its queues, ascending, then their links nulled explicitly (the header's cascade
    would otherwise null ``queue_id`` by an FK action after the job rows); maintenance; the AutoQueue companions;
    every job row of the queues; the printer-owned rows, the VP detach, the API keys; the printer. A rollback
    anywhere leaves every one of them as it was. A queue add, an insert, a clone, a claim or a placement that
    reaches the lane after the commit finds the header gone (A25); one that published before it has its rows
    deleted with the queue.
    """
    from sqlalchemy import delete as sql_delete, update
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from backend.app.models.auto_queue import AutoQueueItem
    from backend.app.models.maintenance import PrinterMaintenance
    from backend.app.models.print_queue import PrintQueueItem
    from backend.app.models.printer_queue import PrinterQueue
    from backend.app.services.queue_counters import companion_auto_ids, detach_print_queue_refs, lock_auto_rows
    from backend.app.services.queue_ops import claim_lanes
    from backend.app.services.sensor_target_lock import lock_sensor_target

    factory = async_sessionmaker(bind, expire_on_commit=False)
    async with factory() as preflight:
        planned = sorted(
            (await preflight.execute(select(PrinterQueue.id).where(PrinterQueue.printer_id == printer_id)))
            .scalars()
            .all()
        )

    found = True

    async def printer_first(session):
        nonlocal found
        found = await lock_sensor_target(session, "printers", printer_id)

    async with factory() as db, claim_lanes(db, planned, before_db=printer_first):
        if not found:
            raise HTTPException(404, "Printer not found")
        printer = await db.get(Printer, printer_id, populate_existing=True)
        if printer is None:
            raise HTTPException(404, "Printer not found")
        # The headers it deletes, FOR UPDATE right after the guards (L6(c)), and the queues read again.
        queue_ids = sorted(
            (
                await db.execute(
                    select(PrinterQueue.id)
                    .where(PrinterQueue.printer_id == printer_id)
                    .order_by(PrinterQueue.id)
                    .with_for_update()
                )
            )
            .scalars()
            .all()
        )
        if queue_ids != planned:
            raise HTTPException(409, "Printer queues changed during deletion; retry the operation.")

        # The archives of the printer and of its queues, ascending, their links nulled explicitly.
        link = PrintArchive.printer_id == printer_id
        if queue_ids:
            link = link | PrintArchive.queue_id.in_(queue_ids)
        archive_ids = list(
            (
                await db.execute(
                    select(PrintArchive.id).where(link).order_by(PrintArchive.id).with_for_update(key_share=True)
                )
            )
            .scalars()
            .all()
        )
        if delete_archives and await db.scalar(
            select(PrintArchive.id).where(PrintArchive.printer_id == printer_id).limit(1)
        ):
            raise HTTPException(409, "Printer archives changed during deletion; retry the operation.")
        if archive_ids:
            await db.execute(
                update(PrintArchive)
                .where(PrintArchive.id.in_(archive_ids), PrintArchive.printer_id == printer_id)
                .values(printer_id=None)
                .execution_options(synchronize_session=False)
            )
            if queue_ids:
                await db.execute(
                    update(PrintArchive)
                    .where(PrintArchive.id.in_(archive_ids), PrintArchive.queue_id.in_(queue_ids))
                    .values(queue_id=None)
                    .execution_options(synchronize_session=False)
                )

        # The maintenance items go with the printer; their history stays, under the names it
        # kept at each reset (N09). SQLite doesn't enforce FK actions, so both are explicit.
        from backend.app.services.content_delete_rows import (
            detach_maintenance_history,
            forget_printer_in_maintenance_history,
        )

        maintenance_ids = (
            (await db.execute(select(PrinterMaintenance.id).where(PrinterMaintenance.printer_id == printer_id)))
            .scalars()
            .all()
        )
        await detach_maintenance_history(db, maintenance_ids)
        await forget_printer_in_maintenance_history(db, printer_id)
        # Its downtime journal stays the same way: an open record closes now, every record keeps the name.
        from backend.app.services.downtime_records import forget_printer as forget_printer_downtime

        await forget_printer_downtime(db, printer_id, at=datetime.now(timezone.utc))
        # And its waits: an open one closes now, every wait keeps the name.
        from backend.app.services.downtime_waits import forget_printer as forget_printer_waits

        await forget_printer_waits(db, printer_id, at=datetime.now(timezone.utc))
        # Its installed spare parts come back to stock as used; every act keeps the printer's name.
        from backend.app.services.spare_parts_stock import forget_printer as forget_printer_parts

        await forget_printer_parts(db, printer_id, at=datetime.now(timezone.utc), performer=performer)
        # Its valuations go with it: its depreciation is its own (SQLite keeps foreign keys off).
        from backend.app.services.asset_valuations import forget_printer as forget_printer_valuations

        await forget_printer_valuations(db, printer_id)
        # Its file records: the files on the printer are no longer ours to settle (reprint spec §10).
        from backend.app.services import printer_file_reuse

        await printer_file_reuse.forget_printer(db, printer_id)
        if maintenance_ids:
            await db.execute(sql_delete(PrinterMaintenance).where(PrinterMaintenance.printer_id == printer_id))

        # N62: the printer leaves every group that picked it (SQLite keeps foreign keys off).
        from backend.app.core.printer_scope import forget_printer_access

        await forget_printer_access(db, [printer_id])

        # ⚠️ The queue's ITEMS, before the queue itself. ``Printer.queue`` cascades
        # to the ``printer_queues`` row, but ``PrinterQueue.items`` does not cascade
        # — so on commit the ORM tries to de-associate them by nulling
        # ``print_queue.queue_id``, which is NOT NULL, and the whole delete answers
        # 500. That made a printer undeletable for as long as it had ANY queue row,
        # completed ones included (reported 2026-08-17: printer 6 failed while 3 and
        # 7 succeeded, minutes apart on one install).
        #
        # A bulk statement rather than an ORM cascade on the relationship: the
        # relationship is ``lazy="dynamic"``, so cascading would load every item a
        # long-lived queue ever held just to delete it row by row. A printer-side
        # item may be the dispatched half of an auto-queue row: its companion goes
        # first, prelocked with the back-references as one set (A20).
        if queue_ids:
            item_ids = list(
                (
                    await db.execute(
                        select(PrintQueueItem.id)
                        .where(PrintQueueItem.queue_id.in_(queue_ids))
                        .order_by(PrintQueueItem.id)
                        .with_for_update(key_share=True)
                    )
                )
                .scalars()
                .all()
            )
            backrefs = await db.scalars(select(AutoQueueItem.id).where(AutoQueueItem.assigned_to_item_id.in_(item_ids)))
            await lock_auto_rows(db, [*await companion_auto_ids(db, item_ids), *backrefs])
            await detach_print_queue_refs(db, item_ids)
            await db.execute(sql_delete(PrintQueueItem).where(PrintQueueItem.queue_id.in_(queue_ids)))

        # Everything whose FK already says it dies with the printer.
        #
        # ⚠️ **On SQLite it says nothing.** Foreign keys are not enforced there — we
        # never issue ``PRAGMA foreign_keys=ON`` — so every ``ondelete="CASCADE"``
        # aimed at ``printers.id`` is decorative on the default database, and these
        # rows were simply left behind pointing at a printer that no longer exists.
        # Postgres does enforce it and would have cleaned them up; doing it here
        # makes both behave the same, which is the point.
        #
        # Nullable FKs are deliberately absent: a smart plug, a notification
        # provider or a usage-history row survives its printer with ``printer_id``
        # nulled, which is what ``ondelete="SET NULL"`` asks for and what the ORM
        # already does where it owns a relationship. VP targets have no such
        # relationship and are explicitly detached below.
        from backend.app.models.ha_sensor_history import HASensorHistory
        from backend.app.models.printer_ha_sensor import PrinterHASensor

        await db.execute(
            sql_delete(HASensorHistory).where(
                HASensorHistory.printer_sensor_id.in_(
                    select(PrinterHASensor.id).where(PrinterHASensor.printer_id == printer_id)
                )
            )
        )
        for model in PRINTER_CASCADE_MODELS:
            await db.execute(sql_delete(model).where(model.printer_id == printer_id))

        # A Zigbee device can measure more than this printer. Only this target's
        # binding and rule state go; the physical sensor and other targets survive.
        from backend.app.models.smart_sensor_binding import SmartSensorBinding, SmartSensorBindingThreshold

        binding_ids = select(SmartSensorBinding.id).where(SmartSensorBinding.printer_id == printer_id)
        await db.execute(
            sql_delete(SmartSensorBindingThreshold).where(SmartSensorBindingThreshold.binding_id.in_(binding_ids))
        )
        await db.execute(sql_delete(SmartSensorBinding).where(SmartSensorBinding.printer_id == printer_id))

        # SQLite ignores ON DELETE CASCADE; the link rows go explicitly, like every
        # other child row above.
        await delete_links_for_printer(db, printer_id)

        # SQLite runs no FK actions: its drying rules and runs go in code.
        await scheduled_drying.forget_printer(db, printer_id, archived=False, commit=False)
        # SQLite does not run SET NULL and Printer has no VP relationship. Clear
        # explicitly before the id can be reused by a different physical machine.
        from backend.app.models.virtual_printer import VirtualPrinter

        await db.execute(
            update(VirtualPrinter).where(VirtualPrinter.target_printer_id == printer_id).values(target_printer_id=None)
        )
        # The Spoolman usage history the same way, through its one writer: the rows
        # stay as the spools' record, without a printer.
        from backend.app.services import spoolman_usage_history

        await spoolman_usage_history.detach_printer(db, printer_id)
        # The list of printers failure detection watches names ids too, with no FK at all.
        from backend.app.services.obico_detection import drop_printer_from_watch_list

        await drop_printer_from_watch_list(db, printer_id)
        # JSON printer scopes have no FK action on either dialect. Remove this
        # lifetime before its integer id can name another printer. An emptied
        # list stays [] (no printers), never None (all printers).
        from backend.app.models.api_key import APIKey

        keys = (
            await db.execute(select(APIKey).where(APIKey.printer_ids.isnot(None)).order_by(APIKey.id).with_for_update())
        ).scalars()
        for key in keys:
            if key.printer_ids is not None and printer_id in key.printer_ids:
                key.printer_ids = [pid for pid in key.printer_ids if pid != printer_id]
        await db.delete(printer)
        await db.commit()


def _printer_cascade_models() -> tuple[type, ...]:
    """Models whose rows die with the printer, imported lazily.

    Their tables all declare ``ondelete="CASCADE"`` on ``printer_id`` and carry
    it NOT NULL, so a surviving row is not merely untidy — it is a row that
    cannot be read back into anything. None of them has a relationship on
    ``Printer`` to clean them up, which is exactly why they need naming here.

    A drift guard in ``test_delete_printer_dependents`` fails when a new table
    joins that description without being listed, because the alternative is
    finding out from a 500 or from orphan rows nobody counted.
    """
    from backend.app.models.active_print_session import ActivePrintSession
    from backend.app.models.active_print_spoolman import ActivePrintSpoolman
    from backend.app.models.ams_setting_audit import AmsSettingAudit
    from backend.app.models.calibration_audit import CalibrationAudit
    from backend.app.models.calibration_session import CalibrationSession
    from backend.app.models.cloud_link import CloudLinkPrinter
    from backend.app.models.external_input_setting import ExternalInputSetting
    from backend.app.models.filament_calibration import FilamentCalibration
    from backend.app.models.firmware import FirmwareBatchItem
    from backend.app.models.hms_mute import HMSMutedEntry
    from backend.app.models.obico_event import ObicoEvent
    from backend.app.models.print_usage_event import PrintUsageEvent
    from backend.app.models.printer_ha_sensor import PrinterHASensor
    from backend.app.models.printer_setting_audit import PrinterSettingAudit
    from backend.app.models.spool_assignment import SpoolAssignment
    from backend.app.models.spool_k_profile import SpoolKProfile
    from backend.app.models.spoolman_k_profile import SpoolmanKProfile
    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment

    return (
        ActivePrintSession,
        ActivePrintSpoolman,
        AmsSettingAudit,
        CalibrationAudit,
        CalibrationSession,
        CloudLinkPrinter,
        ExternalInputSetting,
        FilamentCalibration,
        FirmwareBatchItem,
        HMSMutedEntry,
        ObicoEvent,
        PrintUsageEvent,
        PrinterSettingAudit,
        PrinterHASensor,
        SpoolAssignment,
        SpoolKProfile,
        SpoolmanKProfile,
        SpoolmanSlotAssignment,
    )


PRINTER_CASCADE_MODELS = _printer_cascade_models()


async def resolve_current_archive_id(
    db: AsyncSession,
    printer_id: int,
    subtask_id: str | None,
) -> int | None:
    """The archive of the print running on this printer right now.

    Only meaningful while the printer is actually printing — the caller gates
    on that; the two lookups here would otherwise name the last print instead.

    ⚠️ **``subtask_id`` answers for cloud prints and nobody else.** A job sent
    from the printer's screen or straight from the slicer carries none — on the
    A1 mini this was measured on, every archive had ``subtask_id IS NULL`` while
    genuinely printing — so keying only on it left this NULL for exactly the
    prints that have no other record of themselves. Those are also the prints
    with no queue row, which is how "copy this queue" ended up with no button on
    a machine that was visibly busy.

    The fallback is the archive still open on this printer: ``on_print_start``
    creates it and ``on_print_complete`` closes it, so an open one is by
    definition the print in progress.

    Newest-first is the tie-break in both branches, and it is what makes a stale
    ``printing`` row harmless — a print that crashed without its completion
    handler leaves one behind, and the archive of the print running NOW was
    created later.
    """
    if subtask_id:
        by_subtask = await db.execute(
            select(PrintArchive.id)
            .where(PrintArchive.subtask_id == subtask_id)
            .where(PrintArchive.printer_id == printer_id)
            .order_by(PrintArchive.created_at.desc())
            .limit(1)
        )
        found = by_subtask.scalar_one_or_none()
        if found is not None:
            return found

    still_open = await db.execute(
        select(PrintArchive.id)
        .where(PrintArchive.printer_id == printer_id)
        .where(PrintArchive.status == "printing")
        .order_by(PrintArchive.created_at.desc())
        .limit(1)
    )
    return still_open.scalar_one_or_none()


@router.get("/{printer_id}/status", response_model=PrinterStatus)
async def get_printer_status(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Get real-time status of a printer."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    return await _build_printer_status(printer, db, job_names=_JobNames(creds))


@router.get("/ams-labels/batch")
async def get_ams_labels_batch(
    ids: list[int] = Query(min_length=1, max_length=100),
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
) -> dict[int, dict[int, str]]:
    """The AMS labels of several printers in one answer, for a page of printer cards.

    Each value is exactly what the single-printer route answers. A printer outside an API
    key's list is left out.
    """
    return {pid: await _ams_labels_for(pid, db) for pid in sorted({p for p in ids if in_request_scope(request, p)})}


@router.get("/external-inputs/batch")
async def get_external_inputs_batch(
    ids: list[int] = Query(min_length=1, max_length=100),
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
) -> dict[int, dict[int, ExternalInputSetting]]:
    """The external input names and links of several printers in one answer, for a page of cards.

    Each value is exactly what the single-printer route answers. A printer outside the caller's
    printer scope is left out.
    """
    return {
        pid: await _external_inputs_for(pid, db) for pid in sorted({p for p in ids if in_request_scope(request, p)})
    }


@router.get("/status/batch", response_model=dict[int, PrinterStatus])
async def get_printer_status_batch(
    ids: list[int] = Query(min_length=1, max_length=100),
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
    creds: RequestCredentials = Depends(request_credentials),
):
    """One bounded REST snapshot for a fleet view, including WS-unavailable clients.

    Missing IDs are omitted; each client caller can handle its own 404 without
    failing the other cards. Uses the single-printer response builder verbatim.
    A printer outside an API key's list is omitted the same way.
    """
    started = time.monotonic()
    wanted = {pid for pid in ids if in_request_scope(request, pid)}
    printers = list((await db.scalars(select(Printer).where(Printer.id.in_(wanted)))).all())
    subtasks = {}
    held = []
    unmapped = []
    for printer in printers:
        state = printer_manager.get_status(printer.id)
        if state and state.state in ("RUNNING", "PAUSE"):
            subtasks[printer.id] = state.subtask_id or None
            if print_mapping_projection.from_session(printer.id) is None:
                unmapped.append(printer.id)
        if printer_manager.is_awaiting_plate_clear(printer.id):
            held.append(printer.id)
    archives, unlisted = await current_archive_ids(db, subtasks)
    waiting = await printers_with_waiting_rows(db, held)
    mappings = await print_mapping_projection.from_rows(db, unmapped)
    names = _JobNames(creds)
    statuses = {
        p.id: await _build_printer_status(
            p,
            db,
            archive_ids=archives,
            unlisted_archive_ids=unlisted,
            waiting_ids=waiting,
            print_mappings=mappings,
            job_names=names,
        )
        for p in printers
    }
    logger.debug(
        "Printer status batch: requested=%s returned=%s elapsed=%.3fs",
        len(ids),
        len(statuses),
        time.monotonic() - started,
    )
    return statuses


# The archive read right, asked as a mask: a status names the job a printer runs only for a
# caller who may read the run's archive. Built once (``RequestCredentials.check`` contract).
_ARCHIVE_READ = require_ownership_permission(Permission.ARCHIVES_READ_ALL, Permission.ARCHIVES_READ_OWN)


class _JobNames:
    """What one request's status answers call the job a printer runs.

    The names the live push gives the same caller (``live_projection.job_names``): the bound
    run's archive for a caller who may read it, nothing otherwise, never the printer's own
    names. The page merges the push over this answer under one cache key, and two names for
    one print took turns on the screen. The caller's archive right is asked once per request,
    and only when a printer has a bound run to name; ``creds`` ``None`` (a caller inside the
    server) is told no name.
    """

    def __init__(self, creds: RequestCredentials | None):
        self._creds = creds
        self._asked = False
        self._reader = None

    async def _access(self):
        if not self._asked:
            self._asked = True
            if self._creds is not None:
                from backend.app.services.live_authority import Entitlements

                try:
                    user, read_all = await self._creds.check(_ARCHIVE_READ)
                except HTTPException as refused:
                    if refused.status_code != 403:
                        raise
                else:
                    # A key answers (None, True) or is refused: it has no rows of its own.
                    right = Permission.ARCHIVES_READ_ALL if read_all else Permission.ARCHIVES_READ_OWN
                    access = Entitlements(frozenset({right.value}), None, user.id if user is not None else 0, "")
                    self._reader = access, "session" if user is not None else "key"
        return self._reader

    async def of(self, db: AsyncSession, printer_id: int) -> dict:
        from backend.app.services.live_projection import job_names, run_archive_visible
        from backend.app.services.print_run_binding import current_print_run

        run = current_print_run(printer_manager, printer_id)
        if run is None:
            return job_names(None)
        row = (
            (
                await db.execute(
                    select(
                        PrintArchive.id,
                        PrintArchive.recovery_identity,
                        PrintArchive.created_by_id,
                        PrintArchive.printer_id,
                        PrintArchive.deleted_at,
                        PrintArchive.print_name,
                        PrintArchive.filename,
                    ).where(PrintArchive.id == run.archive_id)
                )
            )
            .mappings()
            .first()
        )
        if row is None or row["recovery_identity"] != run.archive_identity:
            return job_names(None)
        reader = await self._access()
        if reader is None:
            return job_names(None)
        access, credential_kind = reader
        row = dict(row)
        return job_names(row if run_archive_visible(row, run.archive_identity, access, credential_kind) else None)


def _queue_preheat_status(printer_id: int) -> QueuePreheat | None:
    """The queue job heating the printer before its start, if any (upstream #3839)."""
    info = printer_manager.get_queue_preheat(printer_id)
    return QueuePreheat(**info) if isinstance(info, dict) else None


def _panda_breath_state(printer: Printer) -> PandaBreathState | None:
    """The Panda Breath bound to this printer, for the status response (upstream #1466).

    By the stored serial number, so a printer that is off or not connected
    still shows the heater, which keeps running without it.
    """
    if not panda_breath_service.enabled:
        return None
    state = panda_breath_service.state_for_serial(printer.serial_number)
    return PandaBreathState(**state) if state else None


async def _build_printer_status(
    printer: Printer,
    db: AsyncSession,
    *,
    archive_ids: dict[int, int | None] | None = None,
    unlisted_archive_ids: set[int] | None = None,
    waiting_ids: set[int] | None = None,
    print_mappings: dict[int, list[int]] | None = None,
    job_names: _JobNames | None = None,
) -> PrinterStatus:
    printer_id = printer.id

    state = printer_manager.get_status(printer_id)
    if not state:
        return PrinterStatus(
            id=printer_id,
            name=printer.name,
            connector_identity=printer.connector_identity,
            connected=False,
            effective_model=effective_model_for_state(printer.model or printer_manager.get_model(printer_id), None),
            # What the model is known to have, even with nobody home. The helper
            # answers from the mirrored config here and opens on the card,
            # because "no card reported" and "no card" are different things.
            storage_capability=storage_capability_for(printer.model, None),
            # The plate gate is BamDude's own persisted flag, true with nobody
            # home (upstream #2864): the schema default said "clean plate" and
            # hid the one control that releases it on a switched-off printer.
            awaiting_plate_clear=printer_manager.is_awaiting_plate_clear(printer_id),
            queue_preheat=_queue_preheat_status(printer_id),
            # The heater keeps running with the printer off (upstream #1466).
            panda_breath=_panda_breath_state(printer),
        )

    # Determine cover URL if there's an active print (including paused)
    cover_url = None
    if state.state in ("RUNNING", "PAUSE") and state.gcode_file:
        cover_url = f"/api/v1/printers/{printer_id}/camera-cover"

    hms_errors = hms_error_responses(state.hms_errors)
    # Stack entries the operator hid on this printer (services/hms_mute).
    hms_muted = hms_error_responses(getattr(state, "hms_muted", None))

    raw_data = state.raw_data or {}
    ams_exists = isinstance(raw_data.get("ams"), list)
    # One serialiser for this answer and the WebSocket push — see
    # ``printer_manager.ams_units_for``. The cached active-cycle drying params
    # (filament + target temp) ride along: Bambu does not echo them per tick.
    ams_units = ams_units_for(state, printer_id, printer_manager.get_drying_targets(printer_id) or {})
    vt_tray = vt_trays_for(state)

    # Convert nozzle info to response format
    nozzles = [
        NozzleInfoResponse(
            nozzle_type=n.nozzle_type,
            nozzle_flow=getattr(n, "nozzle_flow", ""),
            nozzle_diameter=n.nozzle_diameter,
        )
        for n in (state.nozzles or [])
    ]

    # Nozzle rack: the H2C's docks or a direct rack's PrintTools — one shaper
    # for this answer and the WebSocket push.
    nozzle_rack = [NozzleRackSlot(**entry) for entry in nozzle_rack_entries(state)]
    layout = TrayLayout.from_state(state, printer.model)

    # Convert print options to response format
    print_options = PrintOptionsResponse(
        spaghetti_detector=state.print_options.spaghetti_detector,
        print_halt=state.print_options.print_halt,
        halt_print_sensitivity=state.print_options.halt_print_sensitivity,
        first_layer_inspector=state.print_options.first_layer_inspector,
        printing_monitor=state.print_options.printing_monitor,
        buildplate_marker_detector=state.print_options.buildplate_marker_detector,
        allow_skip_parts=state.print_options.allow_skip_parts,
        nozzle_clumping_detector=state.print_options.nozzle_clumping_detector,
        nozzle_clumping_sensitivity=state.print_options.nozzle_clumping_sensitivity,
        pileup_detector=state.print_options.pileup_detector,
        pileup_sensitivity=state.print_options.pileup_sensitivity,
        airprint_detector=state.print_options.airprint_detector,
        airprint_sensitivity=state.print_options.airprint_sensitivity,
        auto_recovery_step_loss=state.print_options.auto_recovery_step_loss,
        filament_tangle_detect=state.print_options.filament_tangle_detect,
    )

    # The trays the running print was dispatched to (the card's "P1 / P2" slot
    # marks): a read-only view of the print session's mapping, from memory or,
    # for a process that holds no session, from its durable row.
    ams_mapping: list[int] = []
    if state.state in print_mapping_projection.ACTIVE_STATES:
        session_mapping = print_mapping_projection.from_session(printer_id)
        if session_mapping is None:
            if print_mappings is None:
                print_mappings = await print_mapping_projection.from_rows(db, [printer_id])
            session_mapping = print_mappings.get(printer_id, [])
        ams_mapping = session_mapping
    # Get per-AMS extruder map from state attribute (not raw_data, to avoid race condition
    # where raw_data gets replaced during MQTT updates and ams_extruder_map is temporarily missing)
    ams_extruder_map = state.ams_extruder_map or {}
    logger.debug("API returning ams_mapping: %s, ams_extruder_map: %s", ams_mapping, ams_extruder_map)

    # tray_now from MQTT is already a global tray ID (utils/tray_ids; the MQTT
    # layer globalises a bare slot). 255 = no filament.
    tray_now = state.tray_now
    logger.debug("Using tray_now directly as global ID: %s", tray_now)

    # Filter out chamber temp for models that don't have a real sensor
    # P1P, P1S, A1, A1Mini report meaningless chamber_temper values
    temperatures = state.temperatures
    if not supports_chamber_temp(printer.model):
        temperatures = {
            k: v for k, v in temperatures.items() if k not in ("chamber", "chamber_target", "chamber_heating")
        }

    # Resolve the active print's archive + plate (upstream #881 follow-up): lets
    # the printer card show the plate name for multi-plate 3MFs instead of just
    # the 3MF filename, and is what "copy this queue" reads when the running
    # print has no queue row of its own.
    #
    # ⚠️ **``subtask_id`` answers for cloud prints and nobody else.** A job sent
    # from the printer's screen or straight from the slicer carries none — every
    # archive on the A1 mini this was measured on had ``subtask_id IS NULL``
    # while genuinely printing — so keying only on it left this NULL for exactly
    # the prints that have no other record. The fallback is the archive that is
    # still open on this printer, which ``on_print_start`` creates and
    # ``on_print_complete`` closes.
    #
    # Newest-first is the same tie-break the subtask branch uses, and it is what
    # makes a stale ``printing`` row (a crashed print whose completion never
    # ran) harmless: the archive of the print running NOW was created later.
    current_archive_id: int | None = None
    current_plate_id: int | None = None
    if state.state in ("RUNNING", "PAUSE"):
        current_plate_id = resolve_plate_id(state)
        current_archive_id = (
            await resolve_current_archive_id(db, printer_id, state.subtask_id)
            if archive_ids is None
            else archive_ids.get(printer_id)
        )
    # In pair with the id: a calibration print's run is no archive entry (``archive_listing``). The batch
    # read answers it for all printers in one query (``unlisted_archive_ids``).
    current_run_listed: bool | None = None
    if current_archive_id is not None:
        if unlisted_archive_ids is not None:
            current_run_listed = current_archive_id not in unlisted_archive_ids
        else:
            unlisted = await db.scalar(
                select(archive_listing.unlisted_column()).where(PrintArchive.id == current_archive_id)
            )
            current_run_listed = unlisted is not True

    from backend.app.services.layer_projection import resolve_layer_pair
    from backend.app.services.pause_forecast import next_pause

    layers = resolve_layer_pair(printer_manager, printer_id, state)
    # The push's names for this caller, never the printer's own (``_JobNames``).
    names = await (job_names or _JobNames(None)).of(db, printer_id)
    return PrinterStatus(
        id=printer_id,
        name=printer.name,
        connector_identity=printer.connector_identity,
        connected=state.connected,
        # From the state this answer already read — one read, the same one every
        # other field of the status comes from.
        effective_model=effective_model_for_state(printer.model or printer_manager.get_model(printer_id), state),
        state=state.state,
        **names,
        progress=state.progress,
        remaining_time=state.remaining_time,
        layer_num=layers.layer_num,
        total_layers=layers.total_layers,
        total_layers_source=layers.source,
        next_pause=next_pause(printer_manager, printer_id),
        temperatures=temperatures,
        cover_url=cover_url,
        hms_errors=hms_errors,
        hms_muted=hms_muted,
        ams=ams_units,
        ams_exists=ams_exists,
        vt_tray=vt_tray,
        sdcard=state.sdcard,
        sdcard_state=state.sdcard_state,
        store_to_sdcard=state.store_to_sdcard,
        timelapse=state.timelapse,
        ipcam=state.ipcam,
        wifi_signal=state.wifi_signal,
        wired_network=state.wired_network,
        door_open=state.door_open,
        nozzles=nozzles,
        nozzle_rack=nozzle_rack,
        print_options=print_options,
        stg_cur=state.stg_cur,
        stg_cur_name=get_derived_status_name(state, printer.model),
        stg=state.stg,
        stg_names=[get_stage_name(s) for s in state.stg],
        firmware_consistency_request=state.firmware_consistency_request,
        firmware_force_upgrade=state.firmware_force_upgrade,
        airduct_mode=airduct_mode_effective(state),
        airduct_modes=sorted(state.airduct_modes or {}),
        airduct_sub_mode=state.airduct_sub_mode,
        supports_cooling_filter=bool((state.print_option_support or {}).get("cooling_filter")),
        speed_level=state.speed_level,
        chamber_light=state.chamber_light,
        has_chamber_light=state.has_chamber_light,
        active_extruder=state.active_extruder,
        ams_mapping=ams_mapping,
        ams_extruder_map=ams_extruder_map,
        tray_now=tray_now,
        # Runout guidance (upstream #2587): resolve the firmware's target/previous
        # slot to a global tray ID, but only while PAUSED — the moment the operator
        # needs it.
        expected_tray=(
            resolve_expected_tray(
                state.tray_tar,
                [(u.id, u.is_ams_ht) for u in ams_units],
                raw_data.get("mapping"),
                state.active_extruder,
                nozzle_wiring(state),
                layout,
            )
            if state.state == "PAUSE"
            else None
        ),
        previous_tray=(
            resolve_expected_tray(
                state.tray_pre,
                [(u.id, u.is_ams_ht) for u in ams_units],
                raw_data.get("mapping"),
                state.active_extruder,
                nozzle_wiring(state),
                layout,
            )
            if state.state == "PAUSE"
            else None
        ),
        direct_rack=layout.direct_rack,
        rack_size=layout.rack_size,
        direct_rack_input_loaded=layout.main_input_loaded,
        **_direct_rack_status_fields(printer.id, layout),
        ams_status_main=state.ams_status_main,
        ams_status_sub=state.ams_status_sub,
        mc_print_sub_stage=state.mc_print_sub_stage,
        last_ams_update=state.last_ams_update,
        printable_objects_count=len(state.printable_objects),
        skip_objects_supported=state.skip_objects_supported,
        mqtt_recording=mqtt_recorder.is_recording(printer.id),
        mqtt_recording_bytes=mqtt_recorder.size_bytes(printer.id),
        cooling_fan_speed=state.cooling_fan_speed,
        big_fan1_speed=state.big_fan1_speed,
        big_fan2_speed=state.big_fan2_speed,
        heatbreak_fan_speed=state.heatbreak_fan_speed,
        airduct_fans=_airduct_fans(printer.model, state),
        temperature_limits={k: list(v) for k, v in limits_for(printer.model, state).items()},
        ext_has_nozzle=dict(state.ext_has_nozzle),
        supports_chamber_heater=supports_chamber_heater(printer.model),
        panda_breath=_panda_breath_state(printer),
        queue_preheat=_queue_preheat_status(printer_id),
        axis_at_home=dict(state.axis_at_home),
        is_bed_slinger=is_bed_slinger(printer.model),
        ext_has_filament=dict(state.ext_has_filament),
        timelapse_capability=timelapse_capability_for(printer.model, state),
        storage_capability=storage_capability_for(printer.model, state),
        firmware_version=state.firmware_version,
        developer_mode=state.developer_mode if state else None,
        ams_auto_switch_filament=state.ams_auto_switch_filament if state else None,
        ams_backup_groups=state.ams_backup_groups if state else None,
        macro_executing=state.macro_executing if state else None,
        awaiting_plate_clear=printer_manager.is_awaiting_plate_clear(printer_id),
        repeat_available=(
            printer_manager.is_awaiting_plate_clear(printer_id)
            and (await _has_waiting_row(db, printer_id) if waiting_ids is None else printer_id in waiting_ids)
        ),
        supports_drying=supports_drying(printer.model, state.firmware_version),
        supports_drying_while_printing=supports_drying_while_printing(printer.model, state.firmware_version),
        drying_screen_only=drying_screen_only(printer.model),
        current_archive_id=current_archive_id,
        current_run_listed=current_run_listed,
        current_plate_id=current_plate_id,
        fila_switch=(
            FilaSwitchResponse(
                installed=state.fila_switch.installed,
                in_slots=list(state.fila_switch.in_slots),
                out_extruders=list(state.fila_switch.out_extruders),
                stat=state.fila_switch.stat,
                info=state.fila_switch.info,
                # Computed here as well as in printer_state_to_dict: this is what
                # the page has before any push, and a default False would tell a
                # correctly set-up machine its switch is not set up.
                ready=switch_ready(state),
            )
            if state.fila_switch and state.fila_switch.installed
            else None
        ),
        fila_switch_pending_confirmation=state.fts_pending_confirmation is True,
        ams_switch_inlet=inlet_bindings(state),
        # The page's first load reads this before any push: an empty default
        # would let the Load dialog offer a hotend that already holds the slot.
        extruder_slots=extruder_slots_payload(state),
        ams_preload_version=state.ams_preload_version,
    )


@router.get("/{printer_id}/overlay-status")
async def get_overlay_status(
    printer_id: int,
    viewer: str | None = None,
    _: None = RequireOverlayToken,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Everything the streaming overlay draws for one printer (upstream #2613).

    A token-authenticated sibling of ``get_printer_status`` for embeds with no
    login session — OBS loads ``/overlay/{id}?token=...`` and this feeds it.
    Deliberately flat and minimal (name, model, camera rotation, live print
    state, and the one setting the overlay reads) rather than the full
    ``PrinterStatus``: a token holder gets exactly the fields the overlay
    renders, nothing more — no serial number, no IP address.

    The model is the short display name (``show=model`` draws it beside the
    name, upstream #3099), never the raw column: that one may hold an internal
    code or the long marketing name, and the page OBS loads should need no map.

    It *does* include the print filename, because the overlay names the part on
    screen. That is why it sits behind its own ``overlay`` scope instead of the
    ``camera_stream`` scope already handed out for video alone.
    """
    from backend.app.api.routes.settings import get_setting

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    time_format = await get_setting(db, "time_format") or "system"
    state = printer_manager.get_status(printer_id)
    # Is the stream this token watches alive? A stream the server ends cleanly
    # fires nothing on the browser's <img>, and the token cannot read the
    # session's /camera/status — so the same two flags ride this feed. Within
    # the grant: the token already opens this printer's stream. Flags only —
    # no source type, telemetry or viewer count. Given the overlay's own
    # correlation id (``viewer``), a third flag: whether THAT stream is still
    # attached — two overlays of one printer share the upstream, and the one
    # the server ended would otherwise read "alive" and keep its last frame.
    from backend.app.api.routes.camera import stream_liveness

    camera = stream_liveness(printer_id, viewer)
    # Whether the installation has a logo for `logo=1`, and which: the overlay then asks for that revision
    # under this same token instead of probing a route that answers 404 (routes/overlay_branding).
    from backend.app.services import overlay_logo

    # Branding never takes the feed down: an overlay that asked for no logo reads this answer too, and it
    # carries the broadcast's progress, temperatures and camera liveness.
    try:
        saved_logo = await overlay_logo.current()
    except Exception as exc:
        logger.warning("Stream overlay feed answers without a logo (%s)", type(exc).__name__)
        saved_logo = None
    logo = {"revision": saved_logo.revision} if saved_logo else None

    if not state:
        # Never connected this run — mirror get_printer_status()'s disconnected
        # shape so the overlay renders its offline state rather than erroring.
        return {
            "id": printer_id,
            "name": printer.name,
            "model": normalize_model_name(printer.model),
            "camera_rotation": printer.camera_rotation or 0,
            "connected": False,
            "state": None,
            "current_print": None,
            "gcode_file": None,
            "progress": None,
            "remaining_time": None,
            "layer_num": None,
            "total_layers": None,
            "total_layers_source": "unknown",
            "stg_cur_name": None,
            "temperatures": {},
            "time_format": time_format,
            "camera": camera,
            "logo": logo,
        }

    from backend.app.services.layer_projection import resolve_layer_pair

    layers = resolve_layer_pair(printer_manager, printer_id, state)
    return {
        "id": printer_id,
        "name": printer.name,
        "model": normalize_model_name(printer.model),
        "camera_rotation": printer.camera_rotation or 0,
        "connected": state.connected,
        "state": state.state,
        "current_print": state.current_print,
        "gcode_file": state.gcode_file,
        "progress": state.progress,
        "remaining_time": state.remaining_time,
        "layer_num": layers.layer_num,
        "total_layers": layers.total_layers,
        "total_layers_source": layers.source,
        "stg_cur_name": get_derived_status_name(state, printer.model),
        # Nozzle / bed / chamber readings for the overlay's temperature fields.
        # Filtered rather than passed through — see display_temperatures.
        "temperatures": display_temperatures(state.temperatures, printer.model),
        "time_format": time_format,
        "camera": camera,
        "logo": logo,
    }


@router.get("/{printer_id}/current-print-user")
async def get_current_print_user(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Get the user who started the current print (for reprint tracking).

    Returns user info if available, empty object otherwise.
    This tracks users for reprints (which bypass the queue).
    For queue-based prints, use the queue item's created_by field instead.

    ⚠️ The CURRENT run's user (G03 E-8): the record is kept per printer and addressed to the execution
    archive it was set for, and a run closed outside the live completion (reconciliation, an operator's
    close) leaves it behind -- the card then named the previous print's user for a later print. So the
    record answers only for the archive of the run bound now, and ``{}`` when none is.
    """
    from backend.app.services.print_run_binding import current_print_run

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    run = current_print_run(printer_manager, printer_id)
    if run is None:
        return {}
    user_info = printer_manager.get_current_print_user(printer_id, archive_id=run.archive_id)
    return user_info or {}


@router.post("/{printer_id}/refresh-status")
async def refresh_printer_status(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Request a full status refresh from the printer (sends pushall command)."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    success = printer_manager.request_status_update(printer_id)
    if not success:
        raise HTTPException(400, "Printer not connected")

    return {"status": "refresh_requested"}


@router.post("/{printer_id}/connect")
async def connect_printer(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Manually connect to a printer."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    logger.info("Manual connect requested for printer %d (%s)", printer.id, printer.name)
    success = await printer_manager.connect_printer(printer)
    logger.info("Manual connect for printer %d (%s): %s", printer.id, printer.name, "ok" if success else "FAILED")
    return {"connected": success}


@router.post("/{printer_id}/disconnect")
async def disconnect_printer(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Manually disconnect from a printer."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    logger.info("Manual disconnect requested for printer %d (%s)", printer.id, printer.name)
    printer_manager.disconnect_printer(printer_id)
    # No status callback follows a manual disconnect: WLED is told (upstream #3124).
    wled_manager.handle_offline(printer_id)
    return {"connected": False}


@router.post("/diagnostic", response_model=PrinterDiagnosticResult)
async def diagnose_connection(
    req: DiagnosticRequest,
    _=RequirePermission(Permission.PRINTERS_CREATE),
):
    """Run connection diagnostics for the Add-Printer flow (printer not yet saved).

    When serial_number + access_code are supplied the MQTT credential check
    also runs; otherwise only the network-level checks are performed.
    """
    return await run_connection_diagnostic(
        req.ip_address,
        model=req.model or None,
        serial_number=req.serial_number or None,
        access_code=req.access_code or None,
    )


@router.get("/{printer_id}/diagnostic", response_model=PrinterDiagnosticResult)
async def diagnose_printer(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Run connection diagnostics for an existing saved printer.

    On-demand run from the UI: wait up to PUBLISH_WAIT_DEFAULT seconds for the
    printer to publish a status report so a fresh reconnect (counter reset to
    0) isn't reported as ``printer_publishing: fail`` prematurely. The support
    package code path calls run_connection_diagnostic without the wait so
    bundling stays fast.
    """
    from backend.app.services.printer_diagnostic import PUBLISH_WAIT_DEFAULT

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    return await run_connection_diagnostic(
        printer.ip_address,
        printer=printer,
        wait_for_publish_seconds=PUBLISH_WAIT_DEFAULT,
    )


# Cache for cover images (printer_id -> {(subtask_name, plate_num, view) -> image_bytes})
#
# Stores **PNG bytes in RAM**, never on-disk paths. This is structurally immune
# to the upstream bug class in Bambuddy #1212 — where caching live archive /
# library 3MF *paths* meant the on-print-complete cache cleanup `unlink()`-ed
# user data. Our cache holds image bytes in a dict; clearing it pops dict
# entries and never touches the filesystem. If a future change ever switches
# this cache to store file paths (e.g. memory-pressure refactor → "keep cover
# on disk under archive_dir/temp/"), audit `clear_cover_cache` and any future
# cleanup branches at the same time so they only `unlink()` paths under
# `archive_dir/temp` — never under `archive/<printer_id>/...`,
# `archive/unassigned/...`, or `library_files/...`.
_cover_cache: dict[int, dict[tuple[str, str], bytes]] = {}


def clear_cover_cache(printer_id: int) -> None:
    """Clear cached cover images for a printer. Call on print start to avoid stale thumbnails."""
    _cover_cache.pop(printer_id, None)


# Plates + PNGs of a printer file that has NO archive: one FTP read per
# (printer, storage, path) for five minutes, at most 32 entries. A file that
# was printed never lands here — it is answered from the archive on disk.
#
# Like ``_cover_cache`` above this holds bytes (base64 inside the answer dict),
# never on-disk paths, so clearing it can never reach the filesystem. The TTL is
# short on purpose: a file on the card can be overwritten in place under the
# same name, and nothing tells us when.
_PLATES_CACHE_TTL = 300.0
_PLATES_CACHE_MAX = 32
_plates_cache: dict[tuple[int, str, str], tuple[float, dict]] = {}


def _plates_cache_get(key: tuple[int, str, str]) -> dict | None:
    hit = _plates_cache.get(key)
    if hit is None:
        return None
    stamp, answer = hit
    if time.monotonic() - stamp > _PLATES_CACHE_TTL:
        _plates_cache.pop(key, None)
        return None
    return answer


def _plates_cache_put(key: tuple[int, str, str], answer: dict) -> None:
    if len(_plates_cache) >= _PLATES_CACHE_MAX:
        oldest = min(_plates_cache, key=lambda k: _plates_cache[k][0])
        _plates_cache.pop(oldest, None)
    _plates_cache[key] = (time.monotonic(), answer)


@router.get("/{printer_id}/camera-cover")
async def get_printer_cover(
    printer_id: int,
    view: str | None = None,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_media_permission(Permission.PRINTERS_READ)),
):
    """Get the cover image for the current print job.

    Gated by a media token in ``?token=`` (or the ordinary headers — an API
    key's printer list holds) under ``printers:read``, since ``<img src>``
    cannot send Authorization headers (audit D9 a2). It used to take the camera
    stream token: this is the job's picture, not the camera, and a user who may
    see the printer card but not the live feed saw a broken image.

    Serves the thumbnail of the running print's own archive, found by id —
    the ``current_archive_id`` the status reports — and falls back to the
    archive that matches the name on the card only while that archive has
    nothing on disk yet.  Does NOT initiate an FTP download from the printer
    — that would:
    (a) race with the on_print_start download flow,
    (b) race with the archive download-retry service,
    (c) waste bandwidth re-pulling a 20-30 MB 3MF every time the UI
        asks for a PNG thumbnail.

    The 3MF file arrives via the print-start flow (archive_print copies
    it to ``archive_dir`` and extracts ``thumbnail_path``).  While the
    archive is still a fallback (``file_path=""``, no thumbnail) this
    endpoint returns 404 and the UI shows a placeholder; once the
    retry-download / reconnect / manual-retry flow fills the archive,
    the next cover request succeeds.

    A 404 therefore means **nothing on disk at all** for this print: an
    archive whose 3MF retention deleted still answers, from the PNG that
    retention deliberately kept.  The exception is ``?view=top``, which
    needs the 3MF — a ¾ render must never answer a top-down request — and
    refuses for a cleaned row.

    Args:
        view: Optional view type. Use "top" for top-down build plate view (useful for skip objects).
              Default returns angled 3D perspective view.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    state = printer_manager.get_status(printer_id)
    if not state:
        raise HTTPException(404, "Printer not connected")

    subtask_name = state.subtask_name
    if not subtask_name:
        raise HTTPException(404, f"No subtask_name in printer state (state={state.state})")

    # Resolve the active plate. Tri-tier scheme (#1166):
    #   1. resolve_plate_id(state) — prefers the plate BamDude dispatched
    #      (when subtask matches) over the gcode_file regex.
    #   2. If still None: scan the downloaded 3MF for a unique
    #      Metadata/plate_N.gcode below — covers per-plate archives sliced
    #      separately in Bambu Studio (operator did "Send selected plate"
    #      on a multi-plate project), where the printer's gcode_file echo
    #      is just the .3mf filename and we never dispatched.
    #   3. Default to plate 1 if nothing else resolved.
    # The 3MF-scan step runs LATER, after the file is on disk — this is
    # why plate_num can be None here and we leave it that way.
    plate_num = resolve_plate_id(state)
    if plate_num is not None:
        logger.info("Cover: resolved plate %s before download (subtask=%s)", plate_num, subtask_name)

    view_key = view or "default"

    # In-memory cache for PNG bytes — key is (subtask_name, view_key) only.
    # clear_cover_cache() runs on every print start (main.py:_on_print_start),
    # so a re-dispatch with a different plate gets a fresh image regardless.
    # Pre-#1166 the key included plate_num, but with late plate resolution
    # the cache check would always miss when plate_num is None at lookup
    # time but resolved later from the scan fallback.
    if printer_id in _cover_cache:
        cache_key = (subtask_name, view_key)
        if cache_key in _cover_cache[printer_id]:
            return Response(content=_cover_cache[printer_id][cache_key], media_type="image/png")

    # The print running now has its own archive, and BamDude knows it by id:
    # the dispatcher creates it for a job it sends, ``on_print_start`` for a
    # print started on the printer — the same ``current_archive_id`` the status
    # reports. Its picture IS the cover. The card name is only the fallback for
    # the window when that archive has nothing on disk yet (an external print's
    # 3MF is still downloading): a library job carries the library's file name
    # into its archive while the printer echoes the name it was uploaded under,
    # and when the two did not fold into each other the card showed nothing
    # with the print's own picture sitting in its archive.
    subtask_base = sd_stem(subtask_name)
    archive = None
    if state.state in ("RUNNING", "PAUSE"):
        current_id = await resolve_current_archive_id(db, printer_id, state.subtask_id)
        current = await db.get(PrintArchive, current_id) if current_id is not None else None
        if (
            current is not None
            and current.deleted_at is None
            and archive_has_something_on_disk(current.file_path, current.thumbnail_path)
        ):
            archive = current
    # Only the print's own picture is cached: a fallback answer is some earlier
    # print's, and cached under this print's name it would outlive the moment
    # the print's own 3MF arrives.
    own = archive is not None

    def _remember(image_data: bytes) -> None:
        if own:
            _cover_cache.setdefault(printer_id, {})[(subtask_name, view_key)] = image_data

    if archive is None:
        archive = await find_archive_for_sd_file(db, printer_id, subtask_name, as_subtask=True)
    if archive is None:
        raise HTTPException(404, f"No archive with a local 3MF yet for '{subtask_base}' on printer {printer_id}")

    # 1. If the archive already has an extracted thumbnail PNG — serve it
    #    directly. This path is plate-agnostic (the extracted PNG is for the
    #    plate the archive was created for, which is exactly what the user
    #    wants to see), so we can short-circuit before the scan-fallback.
    if archive.thumbnail_path and view != "top":
        thumb_path = settings.base_dir / archive.thumbnail_path
        if thumb_path.is_file():
            image_data = thumb_path.read_bytes()
            _remember(image_data)
            return Response(content=image_data, media_type="image/png")

    # 2. Otherwise open the 3MF from archive_dir and extract the thumbnail
    #    for the requested plate + view.
    local_3mf = settings.base_dir / archive.file_path
    if not archive.file_path or not local_3mf.is_file():
        # Two ways here, both a refusal rather than a failure:
        #   * a retention-cleaned winner (3MF deleted, ``file_path=""``, only the
        #     PNG left) asked with ?view=top — step 1 rightly refuses to answer a
        #     top-down request with the ¾ render, and there is no 3MF to open;
        #   * the file went between the resolver's check and this open (TOCTOU).
        # ⚠️ ``is_file()``, matching the resolver, and the empty-path check
        # first: ``base_dir / ""`` IS ``base_dir``, a directory that ``exists()``
        # — the old check let ``zipfile`` open it and answered 500 to the Skip
        # Objects modal, which requests ?view=top on every open.
        # The stem, not ``archive.file_path``: a cleaned row's path is empty and
        # the sentence rendered with nothing after the colon.
        raise HTTPException(404, f"Archive file missing on disk: {subtask_base}")

    try:
        with zipfile.ZipFile(local_3mf, "r") as zf:
            # 3MF-scan plate-detection fallback (#1166 tier 3). Per-plate
            # archives sliced separately in Bambu Studio contain a single
            # ``Metadata/plate_N.gcode`` for the active plate, even though
            # the thumbnails for all plates are bundled. When we get here
            # without a resolved plate (firmware echo didn't include the
            # path AND BamDude didn't dispatch the print — Studio-direct
            # "Send selected plate" on a quirky-firmware printer), reading
            # that gcode's plate number prevents falling back to plate-1's
            # thumbnail. ``len == 1`` guard keeps full multi-plate bundles
            # falling through cleanly — those carry plate_1.gcode through
            # plate_N.gcode and we genuinely don't know which is active.
            if plate_num is None:
                plate_gcodes = [name for name in zf.namelist() if re.match(r"^Metadata/plate_\d+\.gcode$", name)]
                if len(plate_gcodes) == 1:
                    match = re.search(r"plate_(\d+)\.gcode", plate_gcodes[0])
                    if match:
                        plate_num = int(match.group(1))
                        logger.info("Cover: detected plate %s from 3MF contents (scan fallback)", plate_num)
            # Tier 4: still nothing → default to plate 1 and let the layered
            # thumbnail_paths array walk its plate-1 / generic-thumbnail
            # fallbacks.
            if plate_num is None:
                plate_num = 1

            if view == "top":
                thumbnail_paths = [
                    f"Metadata/top_{plate_num}.png",
                    "Metadata/top_1.png",
                    f"Metadata/plate_{plate_num}.png",
                    "Metadata/plate_1.png",
                    "Metadata/thumbnail.png",
                ]
            else:
                thumbnail_paths = [
                    f"Metadata/plate_{plate_num}.png",
                    "Metadata/plate_1.png",
                    "Metadata/thumbnail.png",
                    f"Metadata/plate_{plate_num}_small.png",
                    "Metadata/plate_1_small.png",
                    "Thumbnails/thumbnail.png",
                    "thumbnail.png",
                ]

            for thumb_path in thumbnail_paths:
                try:
                    image_data = zf.read(thumb_path)
                    _remember(image_data)
                    return Response(content=image_data, media_type="image/png")
                except KeyError:
                    continue

            # Last-resort: any PNG under Metadata/
            for name in zf.namelist():
                if name.startswith("Metadata/") and name.endswith(".png"):
                    image_data = zf.read(name)
                    _remember(image_data)
                    return Response(content=image_data, media_type="image/png")

    except zipfile.BadZipFile:
        raise HTTPException(500, "Archive 3MF file is not a valid ZIP")
    except OSError as e:
        logger.error("Failed to open archive 3MF %s: %s", local_3mf, e)
        raise HTTPException(500, "Failed to read archive 3MF")

    raise HTTPException(404, f"No thumbnail found in archive 3MF for plate {plate_num}")


# ============================================
# File Manager Endpoints
# ============================================


async def _load_printer_or_404(printer_id: int) -> Printer:
    """Load a printer in a short-lived session, releasing the pooled DB
    connection before the caller starts any FTP/network I/O (#2572).

    The file-manager and storage routes talk FTP to the printer, which can block
    for the full socket timeout — longer when a saturated FTP pool backs up.
    Holding the request's Depends(get_db) session across that FTP pinned one
    pooled connection idle-in-transaction per in-flight request, a top cause of
    pool exhaustion on large farms. The returned row's scalar columns stay
    readable after the session closes (expire_on_commit=False). Raises 404 when
    the printer doesn't exist. Reference async_session via the module so the
    maker is resolved at call time (stays in sync with reinitialize_database()
    + test patches).
    """
    async with database.async_session() as db:
        result = await db.execute(select(Printer).where(Printer.id == printer_id))
        printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    return printer


def _resolve_storage(requested: str | None, model: str | None, state) -> str:
    """Which medium this request is about.

    An explicit value is honoured when the printer actually has it; ``None``
    takes the capability default, which opens internal storage when there is no
    card so the operator is not shown an empty screen where files exist.

    ⚠️ Only our vocabulary is accepted. A wire spelling (``emmc``, ``udisk``)
    arriving here means one escaped ``TunnelTransport``, and answering it would
    hide the leak.
    """
    from backend.app.utils.printer_storage import EXTERNAL, INTERNAL

    capability = storage_capability_for(model, state)
    if requested is None:
        return capability["default_storage"]
    if requested not in (EXTERNAL, INTERNAL):
        raise HTTPException(400, f"Unknown storage: {requested}")
    if requested == INTERNAL and not capability["can_browse_internal"]:
        raise HTTPException(400, "This printer has no internal storage")
    return requested


def _resolve_file_type(requested: str | None) -> str:
    """Which catalogue this listing is about.

    ⚠️ Only meaningful on internal storage, where models and timelapses are two
    catalogues asked for by name. On the card they are two directories and the
    path already says which — the transport accepts this argument there and
    ignores it.
    """
    from backend.app.services.printer_files.base import FILE_TYPE_MODEL, FILE_TYPES

    if requested is None:
        return FILE_TYPE_MODEL
    if requested not in FILE_TYPES:
        raise HTTPException(400, f"Unknown file type: {requested}")
    return requested


@router.get("/{printer_id}/files")
async def list_printer_files(
    printer_id: int,
    path: str = "/",
    storage: str | None = None,
    type: str | None = None,
    _=RequirePermission(Permission.PRINTERS_FILES),
):
    """List files on the printer at the specified path.

    ``status`` says what the listing proves (G10 A, M03): ``complete``,
    ``missing`` (proven absent), ``unreadable`` (the printer refused — missing
    or forbidden alike), ``unavailable`` or ``slow`` (still running; a refresh
    joins it). ``stale`` marks ``files`` as the last complete listing shown in
    the meantime. ``files`` stays the list every older client reads.
    """
    from backend.app.services.printer_files.listing import listing_coalescer

    printer = await _load_printer_or_404(printer_id)
    resolved = _resolve_storage(storage, printer.model, printer_manager.get_status(printer_id))
    file_type = _resolve_file_type(type)

    answer = await listing_coalescer.list(
        printer, resolved, path, file_type, transport_for(printer, resolved), wait=_LISTING_WAIT_SECONDS
    )

    return {
        "path": path,
        "storage": resolved,
        "type": file_type,
        "status": answer.status,
        "stale": answer.stale,
        "reason": answer.reason,
        "files": [entry.as_dict() for entry in answer.files],
    }


#: How long one request waits for a listing before it answers "slow" (the listing goes on).
_LISTING_WAIT_SECONDS = 20.0


@router.get("/{printer_id}/files/download")
async def download_printer_file(
    printer_id: int,
    path: str,
    request: Request,
    storage: str | None = None,
    _=RequirePermission(Permission.PRINTERS_FILES),
):
    """Download a file from the printer in one request.

    Kept for clients that expect the file in the answer (G10 D): the file is
    streamed to the server's disk and from there to the client, never held in
    memory. The file manager itself uses the download jobs.
    """
    from pydantic import ValidationError

    from backend.app.api.routes.media_downloads import (
        NothingDownloaded,
        PrinterDownloadRequest,
        compat_download,
        create_printer_job,
    )

    try:
        body = PrinterDownloadRequest(paths=[path], storage=storage)
    except ValidationError:
        raise HTTPException(404, f"File not found: {path}") from None

    # Determine content type based on extension
    filename = path.split("/")[-1]
    ext = filename.lower().split(".")[-1] if "." in filename else ""

    content_types = {
        "3mf": "application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
        "gcode": "text/plain",
        "mp4": "video/mp4",
        "avi": "video/x-msvideo",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "json": "application/json",
        "txt": "text/plain",
    }
    content_type = content_types.get(ext, "application/octet-stream")

    job = await create_printer_job(request, printer_id, body, hidden=True)
    try:
        return await compat_download(job, media_type=content_type)
    except NothingDownloaded:
        raise HTTPException(404, f"File not found: {path}") from None


@router.get("/{printer_id}/files/gcode")
async def get_printer_file_gcode(
    printer_id: int,
    path: str,
    storage: str | None = None,
    _=RequirePermission(Permission.PRINTERS_FILES),
):
    """Get gcode for a file stored on a printer (for preview)."""
    import io

    printer = await _load_printer_or_404(printer_id)
    resolved = _resolve_storage(storage, printer.model, printer_manager.get_status(printer_id))

    data = await transport_for(printer, resolved).read_bytes(path)
    if data is None:
        raise HTTPException(404, f"File not found: {path}")

    filename = path.split("/")[-1]
    lower = filename.lower()

    if lower.endswith(".gcode"):
        return Response(content=data, media_type="text/plain")
    if lower.endswith(".3mf"):
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                gcode_files = [n for n in zf.namelist() if n.endswith(".gcode")]
                if not gcode_files:
                    raise HTTPException(status_code=404, detail="No gcode found in 3MF file")
                gcode_content = zf.read(gcode_files[0])
                return Response(content=gcode_content, media_type="text/plain")
        except zipfile.BadZipFile:
            raise HTTPException(status_code=400, detail="Invalid 3MF file")

    raise HTTPException(status_code=400, detail="Unsupported file type")


@router.get("/{printer_id}/files/plates")
async def get_printer_file_plates(
    printer_id: int,
    path: str = Query(..., description="Full path to the 3MF file on the printer"),
    storage: str | None = None,
    _=RequirePermission(Permission.PRINTERS_FILES),
):
    """Plates of a 3MF on the printer's card — from the ARCHIVE when the file has
    been printed, from ONE read of the printer otherwise.

    Every print that ran on this printer left a ``print_archives`` row with the
    3MF on disk and the printed plate's PNG beside it (``thumbnail_path``), so
    for those files there is nothing to fetch: plates come from the archive's
    cached ``extra_data["plates"]`` or its local file, and every
    ``thumbnail_url`` points at the anonymous archive routes a plain ``<img>``
    can load. A file that never printed is read once; its PNGs ride in this
    answer as data URLs (the modal fetches it with its bearer token) and the
    answer is cached briefly. There is deliberately no per-plate image route:
    the old one re-downloaded the whole 3MF per plate and ``<img>`` could not
    authenticate against it anyway.
    """
    printer = await _load_printer_or_404(printer_id)
    filename = path.split("/")[-1]
    empty = {
        "printer_id": printer_id,
        "path": path,
        "filename": filename,
        "plates": [],
        "is_multi_plate": False,
        "archive_id": None,
        # The bed the file was prepared for, for the preview grid (upstream #3813).
        "build_volume": None,
    }
    if not filename.lower().endswith(".3mf"):
        return empty

    # A short-lived session, not ``Depends(get_db)``: the fallback below talks
    # FTP, and holding the request's session across that is exactly the pool
    # exhaustion #2572 / ``_load_printer_or_404`` exist to prevent. ⚠️ The zip
    # parse inside ``_plates_from_archive`` is file I/O for the same reason, so it
    # runs AFTER the block, in a thread: the session maker is ``expire_on_commit=False``
    # and nothing commits here, so the row's loaded columns still read once it is
    # detached — and the pooled connection is back before the parse starts.
    async with database.async_session() as db:
        archive = await find_archive_for_sd_file(db, printer_id, filename)
    answer = (
        None if archive is None else await asyncio.to_thread(_plates_from_archive, printer_id, path, filename, archive)
    )
    if answer is not None:
        return answer

    resolved = _resolve_storage(storage, printer.model, printer_manager.get_status(printer_id))
    key = (printer_id, resolved, path)
    cached = _plates_cache_get(key)
    if cached is not None:
        return cached

    data = await transport_for(printer, resolved).read_bytes(path)
    if data is None:
        raise HTTPException(404, f"File not found: {path}")
    plates: list[dict] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            build_volume = extract_build_volume_from_3mf(zf)
            names = set(zf.namelist())
            for plate in parse_plates_from_3mf(zf):
                png = f"Metadata/plate_{plate['index']}.png"
                url = None
                if png in names:
                    url = "data:image/png;base64," + base64.b64encode(zf.read(png)).decode("ascii")
                plates.append({**plate, "has_thumbnail": url is not None, "thumbnail_url": url})
    except (zipfile.BadZipFile, EOFError, zlib.error) as e:
        # A file half-written to the card is the usual cause; an empty picker is
        # a better answer for it than a 500. ⚠️ ``zlib.error`` belongs here:
        # a mangled deflate stream raises BadZipFile ("Bad CRC-32") most of the
        # time and "invalid block type" the rest of it — measured 240/60 over 300
        # random corruptions — so a guard without it fails one torn file in five.
        logger.warning("Failed to parse plates from printer file %s: %s", path, e)
        return empty
    plates = await asyncio.to_thread(with_plate_mixes, plates, data)
    answer = {**empty, "plates": plates, "is_multi_plate": len(plates) > 1, "build_volume": build_volume}
    _plates_cache_put(key, answer)
    return answer


def _plates_from_archive(printer_id: int, path: str, filename: str, archive: PrintArchive) -> dict | None:
    """The answer for a file whose archive is on disk — no transport call, ever.

    ``None`` means the archive has nothing to offer and the caller must read the
    printer as if there were none: a retention-*cleaned* row (3MF deleted,
    ``file_path`` blanked, only its extracted PNG kept) with no cached plates
    cannot describe the plates at all, and ``base_dir / ""`` is a directory, not
    a 3MF. When cached plates DO describe a row whose 3MF is not on disk, only
    the printed plate has a picture — the per-plate route would open that missing
    file, so its siblings answer ``None``. The gate is the file, not the column:
    retention blanks ``file_path``, but a prune or a move leaves it naming a 3MF
    that is gone, and a URL that 404s is worse than an honest ``null``.

    ``has_thumbnail`` therefore means "a picture you can load", not "the 3MF had
    one": it is recomputed from the URL, the same as on the read-the-printer
    path, so a caller can key its placeholder off either field and never render
    an ``<img>`` with a null source.
    """
    extra = archive.extra_data if isinstance(archive.extra_data, dict) else {}
    cached = extra.get("plates")
    local_3mf = settings.base_dir / archive.file_path if archive.file_path else None
    local_3mf_on_disk = local_3mf is not None and local_3mf.is_file()  # one stat; the loop asks the same question
    # The bed the file was prepared for (upstream #3813): only the 3MF states it, so
    # cached plates with no file on disk leave it to the viewer's default.
    build_volume = None
    if isinstance(cached, list) and cached:
        raw = cached
        if local_3mf_on_disk:
            try:
                with zipfile.ZipFile(local_3mf, "r") as zf:
                    build_volume = extract_build_volume_from_3mf(zf)
            except (zipfile.BadZipFile, EOFError, OSError, zlib.error):
                build_volume = None
    elif local_3mf_on_disk:
        try:
            with zipfile.ZipFile(local_3mf, "r") as zf:
                raw = parse_plates_from_3mf(zf)
                build_volume = extract_build_volume_from_3mf(zf)
        except (zipfile.BadZipFile, EOFError, OSError, zlib.error) as e:
            # The archive on disk is unreadable — the printer may still hold the
            # file, so fall through to the one read instead of failing the modal.
            # ``zlib.error`` for the same reason as on the read path above.
            logger.warning("Archive 3MF %s unreadable, reading the printer instead: %s", local_3mf, e)
            return None
    else:
        return None

    plates = []
    for plate in raw:
        idx = plate.get("index")
        # The printed plate is asked FIRST, before the metadata gate:
        # ``thumbnail_path`` is a fact about the archive directory, while
        # ``has_thumbnail`` is one about the 3MF's ``Metadata/plate_N.png``. A
        # thumbnail extracted or generated some other way makes the second False
        # over a picture that exists, and answering ``null`` for it would be wrong.
        if archive.thumbnail_path and archive.plate_index == idx:
            url = f"/api/v1/archives/{archive.id}/thumbnail"  # the printed plate's PNG, already extracted
        elif not plate.get("has_thumbnail"):
            url = None
        elif local_3mf_on_disk:
            url = f"/api/v1/archives/{archive.id}/plate-thumbnail/{idx}"
        else:
            # The 3MF that URL would open is not there: ``file_path`` blanked is
            # retention, set-but-gone is a prune or a move. Either way ``null``
            # draws the modal's placeholder instead of an <img> that 404s.
            url = None
        plates.append({**plate, "has_thumbnail": url is not None, "thumbnail_url": url})
    # The plate's mixes come from the archive's own 3MF; cached plates with no file on disk show none.
    plates = with_plate_mixes(plates, local_3mf if local_3mf_on_disk else None)
    return {
        "printer_id": printer_id,
        "path": path,
        "filename": filename,
        "plates": plates,
        "is_multi_plate": len(plates) > 1,
        "archive_id": archive.id,
        "build_volume": build_volume,
    }


@router.post("/{printer_id}/files/download-zip")
async def download_printer_files_as_zip(
    printer_id: int,
    payload: dict,
    request: Request,
    _=RequirePermission(Permission.PRINTERS_FILES),
):
    """Download multiple files from the printer as a ZIP archive, in one request.

    Kept for clients that expect the archive in the answer (G10 D): it is built
    on the server's disk, one file at a time, and streamed from there. A file
    the printer would not give is left out, as before; ``X-Download-Failed``
    says how many were. Every path comes from one storage — the one the
    browser was showing.
    """
    from pydantic import ValidationError

    from backend.app.api.routes.media_downloads import (
        NothingDownloaded,
        PrinterDownloadRequest,
        compat_download,
        create_printer_job,
    )

    paths = payload.get("paths", [])
    if not paths:
        raise HTTPException(400, "No files specified")
    try:
        body = PrinterDownloadRequest(
            paths=paths, storage=payload.get("storage"), as_zip=True, filename="printer-files.zip"
        )
    except ValidationError:
        raise HTTPException(400, "Invalid file selection") from None
    job = await create_printer_job(request, printer_id, body, hidden=True)
    try:
        return await compat_download(job, media_type="application/zip")
    except NothingDownloaded:
        raise HTTPException(404, "No files could be downloaded") from None


@router.post("/{printer_id}/files/import-to-library")
async def import_printer_files_to_library(
    printer_id: int,
    request: dict,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission(Permission.PRINTERS_FILES, Permission.LIBRARY_UPLOAD)),
):
    """Import one or more files from the printer's SD card into the library.

    Body: ``{"paths": ["/cache/foo.3mf", ...], "folder_id": 12 | null}``.
    For each path the file is FTP-pulled from the printer in-process and
    persisted via :func:`save_3mf_bytes_to_library` — same code path as
    MakerWorld import / sliced output, so dedupe + thumbnail extraction +
    plate-cache population behave identically. Returns per-path outcome so
    the caller can show "imported / already in library / skipped" in one
    summary toast instead of N requests.

    Only ``.3mf`` and ``.gcode`` (case-insensitive) are eligible — other
    file types on the printer's SD (timelapse mp4s, calibration pngs,
    etc.) are not library content and are reported as ``unsupported_format``.
    """
    import io

    from backend.app.api.routes.library import save_3mf_bytes_to_library
    from backend.app.models.library import LibraryFolder

    paths = request.get("paths", [])
    folder_id = request.get("folder_id")
    if not isinstance(paths, list) or not paths:
        raise HTTPException(400, "No files specified")

    def _normalise_3mf_filename(name: str, content: bytes) -> tuple[str, str | None]:
        """Promote bare ``.3mf`` to ``.gcode.3mf`` when the bytes are sliced.

        Bambu Studio's "Send to printer" drops the file on the printer's SD
        as e.g. ``MyPrint.3mf`` regardless of whether the container is a raw
        project or a sliced gcode-3mf — the file extension does not carry
        the slice state on the printer side. Our library uses the filename
        suffix to drive ``detect_file_type`` + ``compute_file_tags``, so a
        sliced container imported under its bare ``.3mf`` name would land
        in the library tagged as ``project`` and miss the ``sliced`` tag.
        Detect the sliced shape (``Metadata/plate_*.gcode`` entries inside
        the zip) and rename to ``{stem}.gcode.3mf`` before handing off to
        ``save_3mf_bytes_to_library``. Returns ``(new_name, source_type)``
        — ``source_type='sliced'`` only when we're sure, otherwise None
        so legacy / project-only ``.3mf`` files keep their existing
        tag-derivation path.
        """
        lower = name.lower()
        if not lower.endswith(".3mf") or lower.endswith(".gcode.3mf"):
            return name, None
        try:
            with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
                has_plate_gcode = any(n.startswith("Metadata/plate_") and n.endswith(".gcode") for n in zf.namelist())
        except (zipfile.BadZipFile, KeyError):
            return name, None
        if not has_plate_gcode:
            return name, None
        stem = name[:-4]  # drop ".3mf" — case preserved by slicing on length, not lower
        return f"{stem}.gcode.3mf", "sliced"

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    folder: LibraryFolder | None = None
    if folder_id is not None:
        # Only into a library folder the caller may add to (N56): 404 unseen, 403 only seen.
        from backend.app.services.library_folder_access import get_writable_folder, request_actor

        await get_writable_folder(db, folder_id, await request_actor(http_request, db, current_user))
        # Eager-load .products so save_3mf_bytes_to_library's
        # inherit_folder_products() doesn't trip async lazy-load.
        folder = (
            await db.execute(
                select(LibraryFolder).where(LibraryFolder.id == folder_id).options(selectinload(LibraryFolder.products))
            )
        ).scalar_one_or_none()
        if not folder:
            raise HTTPException(404, "Folder not found")
        # Read-only externals (mounted SMB shares the operator can browse but
        # not write to) would silently fail at write time — refuse upfront.
        if folder.is_external and folder.external_readonly:
            raise HTTPException(400, "Folder is read-only")

    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    ingest_authority = await request_authority(http_request, current_user)
    source_printer_identity = printer.connector_identity

    async def check_source(session, principal):
        current_identity = await session.scalar(select(Printer.connector_identity).where(Printer.id == printer_id))
        if current_identity != source_printer_identity:
            raise HTTPException(409, {"code": "source_changed"})
        from backend.app.services.domain_authority import fresh

        await fresh(session, ingest_authority, permissions=(Permission.PRINTERS_FILES.value,), printer_id=printer_id)

    imported: list[dict] = []
    skipped: list[dict] = []

    # Resolved once: every path in one import comes from the storage the browser
    # was showing, and re-resolving per path would let one request mix two media.
    resolved = _resolve_storage(request.get("storage"), printer.model, printer_manager.get_status(printer_id))
    transport = transport_for(printer, resolved)

    from backend.app.services.library_file_runtime import ensure_library_file_service_ready

    ensure_library_file_service_ready()  # once, before the first file is read from the printer
    await db.commit()
    for path in paths:
        if not isinstance(path, str) or not path:
            skipped.append({"path": path, "reason": "invalid_path"})
            continue

        filename = path.split("/")[-1]
        ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
        if ext not in ("3mf", "gcode"):
            skipped.append({"path": path, "reason": "unsupported_format"})
            continue

        try:
            data = await transport.read_bytes(path)
        except Exception as e:
            logger.warning("Printer file read failed for %s (%s): %s", path, resolved, e)
            skipped.append({"path": path, "reason": "download_failed", "detail": str(e)})
            continue

        if not data:
            skipped.append({"path": path, "reason": "download_failed"})
            continue

        # Promote bare ``.3mf`` to ``.gcode.3mf`` when the zip is actually
        # sliced — see ``_normalise_3mf_filename`` for context.
        normalised_filename, detected_source_type = _normalise_3mf_filename(filename, data)

        try:
            result = await save_3mf_bytes_to_library(
                db,
                content=data,
                filename=normalised_filename,
                folder=folder,
                created_by_id=current_user.id if current_user else None,
                source_type=detected_source_type,
                authority=ingest_authority,
                publication_check=check_source,
            )
            # ⚠️ ``result.file`` may be a row this import did not create — the
            # SD card can hold a file the library already has.
            library_file = result.file
            was_existing = result.outcome != "created"
            imported.append(
                {
                    "path": path,
                    "library_file_id": library_file.id,
                    "filename": library_file.filename,
                    "was_existing": was_existing,
                }
            )
        except Exception as e:
            logger.warning("Library import failed for %s: %s", path, e, exc_info=True)
            skipped.append({"path": path, "reason": "import_error", "detail": str(e)})

    return {"imported": imported, "skipped": skipped}


@router.delete("/{printer_id}/files")
async def delete_printer_file(
    printer_id: int,
    path: str,
    storage: str | None = None,
    _=RequirePermission(Permission.PRINTERS_FILES),
    db: AsyncSession = Depends(get_db),
):
    """Delete a file from the printer."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    from backend.app.services import printer_file_guard
    from backend.app.services.bambu_ftp import DeleteResult

    # The file the printer is printing from, or is about to, stays (G10 B). Asked
    # here for the answer, and again by ``may_run`` after the wait for the
    # printer's file channel — a print can start while this request waits.
    _refuse_file_delete(printer_file_guard.file_refusal(printer_id, path))

    resolved = _resolve_storage(storage, printer.model, printer_manager.get_status(printer_id))
    result = await transport_for(printer, resolved).delete(
        path, may_run=printer_file_guard.may_delete(printer_id, path)
    )
    if result == DeleteResult.NOT_FOUND:
        raise HTTPException(404, f"File not found on printer: {path}")
    if result == DeleteResult.FAILED:
        # A refusal that appeared during the wait reads as a failed delete; say which it was.
        _refuse_file_delete(printer_file_guard.file_refusal(printer_id, path))
        raise HTTPException(500, f"Failed to delete file: {path}")

    return {"status": "deleted", "path": path}


def _refuse_file_delete(refusal: str | None) -> None:
    """Answer a single-file deletion the guard refused: 409 with a code the file browser reads."""
    if refusal is None:
        return
    if refusal == "active_print":
        raise HTTPException(
            409,
            {
                "error": "active_print",
                "message": "This file belongs to the print in progress and cannot be deleted until the print ends",
            },
        )
    if refusal == "expected_print":
        raise HTTPException(
            409,
            {
                "error": "expected_print",
                "message": "This file belongs to a print that is about to start and cannot be deleted",
            },
        )
    raise HTTPException(
        409,
        {
            "error": "printer_state_unknown",
            "message": "The printer's current state is not known, so nothing is deleted from it. "
            "Wait for it to reconnect and try again",
        },
    )


def _refuse_wide_delete(refusal: str | None) -> None:
    """Answer a bulk deletion the guard refused — a card clear, or a file the printer picks itself."""
    if refusal is None:
        return
    if refusal == "active_print":
        raise HTTPException(
            409,
            {
                "error": "active_print",
                "message": "Files cannot be removed while the printer is printing or preparing a print",
            },
        )
    if refusal == "expected_print":
        raise HTTPException(
            409,
            {
                "error": "expected_print",
                "message": "Files cannot be removed while a print is about to start on this printer",
            },
        )
    raise HTTPException(
        409,
        {
            "error": "printer_state_unknown",
            "message": "The printer's current state is not known, so nothing is deleted from it. "
            "Wait for it to reconnect and try again",
        },
    )


@router.post("/{printer_id}/files/clear-sdcard")
async def clear_printer_sdcard(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_FILES),
    db: AsyncSession = Depends(get_db),
):
    """Recursively delete every file on the SD card (root + all nested folders).

    Folder structure is left intact; only files are removed. Allowed only on a
    printer freshly observed idle with no print about to start (G10 B): Bambu
    streams the active job from the card, so wiping it mid-print, or while a
    job is being prepared, would abort the print. A print that starts or
    becomes expected during the walk stops it; what was deleted stays deleted.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    from backend.app.services import printer_file_guard

    _refuse_wide_delete(printer_file_guard.wide_refusal(printer_id))

    summary = await clear_sdcard_async(
        printer.ip_address,
        printer.access_code,
        printer_model=printer.model,
        may_run=printer_file_guard.may_delete_wide(printer_id),
    )
    if not summary.get("connected"):
        raise HTTPException(502, "Could not connect to the printer over FTP")
    stopped = bool(summary.get("stopped"))
    if stopped and not (summary["deleted"] or summary["failed"] or summary.get("folders_removed", 0)):
        # Stopped before the first deletion: nothing happened, so it is a plain refusal.
        _refuse_wide_delete(printer_file_guard.wide_refusal(printer_id) or "active_print")

    return {
        "status": "stopped" if stopped else "cleared",
        "deleted": summary["deleted"],
        "failed": summary["failed"],
        "folders_removed": summary.get("folders_removed", 0),
        "stopped": stopped,
    }


@router.get("/{printer_id}/storage")
async def get_printer_storage(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
):
    """Get storage information from the printer."""
    printer = await _load_printer_or_404(printer_id)

    storage_info = await get_storage_info_async(printer.ip_address, printer.access_code, printer_model=printer.model)

    return storage_info or {"used_bytes": None, "free_bytes": None}


# ============================================
# AMS Drying Endpoints
# ============================================

# The P1 firmware acks ``ams_filament_drying`` with result: success and then ignores
# it — Bambu's own P1 manual says drying "may only be controlled from the P1S screen"
# (#2533). Refuse the command rather than let the caller believe it landed. The
# refusal texts and the per-unit temperature ceiling live in
# ``services/drying_preflight.py``, shared with scheduled drying.


@router.post("/{printer_id}/drying/start")
async def start_drying(
    printer_id: int,
    ams_id: int,
    temp: int = 45,
    duration: int = 4,
    filament: str = "",
    rotate_tray: bool = False,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Send AMS drying start command. temp=45-85, duration=hours."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    _refuse_slot_outside_layout(printer_id, ams_id, 0)

    # Server-side guard: reject if this model/firmware doesn't support drying
    live_state = printer_manager.get_status(printer_id)
    firmware = live_state.firmware_version if live_state else None
    # Literal sentences, not ``drying_preflight.*_DETAIL``: the API-error catalog
    # scanner reads a raise site's own text; a test pins both constants to the
    # catalog so the two cannot drift.
    refusal = drying_preflight.refusal_code(printer.model, firmware)
    if refusal == "screen_only":
        raise HTTPException(400, "This printer only supports AMS drying from its own screen")
    if refusal == "unsupported":
        raise HTTPException(400, "Drying not supported for this printer model or firmware version")

    # Per-unit ceiling, not one flat range. BS ``AMSDryControl.cpp`` keeps a
    # table keyed by AMS type:
    #     N3F (AMS 2 Pro) 45-65 · N3S (AMS HT) 45-85
    # and warns when the entered value exceeds the unit's own maximum. Our flat
    # 45-85 let an AMS 2 Pro be asked for 85 °C — twenty degrees above what that
    # unit is rated to do, which is not a harmless over-permission when the
    # thing being heated is a spool of plastic.
    #
    # The unit's ``module_type`` comes from the module name the printer reports
    # (see ``_AMS_MODULE_PREFIXES``): "n3f" / "n3s" / "ams".
    target_ams = find_ams_unit(live_state.raw_data if live_state else None, ams_id)
    # A rack AMS dries only through its dryer: an AMS 3H's two-slot zone, an AMS 3P's
    # P3C "ht" module (``drying_preflight.has_dryer``; 45-85 / 45-75 °C, BS ``DevDryer``).
    if not drying_preflight.has_dryer(target_ams):
        raise HTTPException(409, "This AMS has no dryer")

    max_temp = drying_preflight.max_temp_for_unit(target_ams)
    if temp < drying_preflight.AMS_DRY_MIN_TEMP or temp > max_temp:
        raise HTTPException(400, f"Temperature must be 45-{max_temp}°C for this AMS unit")
    # Bambu Studio's 1-72 hours on every AMS type (``AMS_DRY_MIN_HOUR`` / ``AMS_DRY_MAX_HOUR``).
    if not drying_preflight.duration_in_range(duration):
        raise HTTPException(400, "Duration must be 1-72 hours")

    # Inspect the live AMS unit: surface blocking dry_sf_reasons (otherwise the
    # firmware silently ignores the command — #971) and backfill an empty
    # filament field from the first loaded tray so the printer doesn't reject
    # the payload.
    if target_ams is not None:
        blocker = first_drying_blocking_reason(target_ams)
        if blocker is not None:
            raise HTTPException(409, blocker[1])

    filament = drying_preflight.resolve_filament(target_ams, filament)

    success = printer_manager.send_drying_command(
        printer_id, ams_id, temp, duration, mode=1, filament=filament, rotate_tray=rotate_tray
    )
    if not success:
        raise HTTPException(400, "Printer not connected")
    # The cycle on this unit is now the operator's, whoever armed the timer it replaces.
    from backend.app.services.print_scheduler import scheduler as print_scheduler

    print_scheduler.release_auto_dry_claim(printer_id, ams_id)
    return {"status": "drying_started", "ams_id": ams_id, "temp": temp, "duration": duration}


@router.post("/{printer_id}/drying/stop")
async def stop_drying(
    printer_id: int,
    ams_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Send AMS drying stop command."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    _refuse_slot_outside_layout(printer_id, ams_id, 0)

    # Screen-only models ignore stop just as they ignore start — a cycle running on a
    # P1S was started at the printer and has to be ended there too (#2533).
    if drying_screen_only(printer.model):
        raise HTTPException(400, "This printer only supports AMS drying from its own screen")

    success = printer_manager.send_drying_command(printer_id, ams_id, temp=0, duration=0, mode=0)
    if not success:
        raise HTTPException(400, "Printer not connected")
    # ⚠️ A cycle somebody stopped by hand says nothing about whether DRYING is
    # able to move this unit's humidity, so it must not count towards the
    # unproductive-cycle cap — it was cut short before it had a chance. Without
    # this, two prints (or two impatient operators) interrupting a dry would
    # suspend auto-drying on the unit. The cooldown before re-arming still
    # applies.
    from backend.app.services.print_scheduler import scheduler as print_scheduler

    print_scheduler.forget_auto_dry_cycle(printer_id, ams_id)
    return {"status": "drying_stopped", "ams_id": ams_id}


@router.get("/{printer_id}/ams/{ams_id}/drying-plan", response_model=DryingPlanResponse)
async def get_drying_plan(
    printer_id: int,
    ams_id: int,
    printing: bool | None = None,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """What this AMS dryer should dry at, with each tray's setting and the spool that limits it (upstream #3892).

    The plan auto-drying starts cycles from (``services/drying_plan``), so the
    drying popover and the scheduler cannot disagree. ``printing`` picks the
    values for drying while printing; left out, it follows whether the printer
    is printing now.
    """
    from backend.app.services.drying_plan import blank_slot_trays, load_material_table, plan_drying

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(404, "Printer not found")
    state = printer_manager.get_status(printer_id)
    unit = find_ams_unit(state.raw_data if state is not None else None, ams_id)
    # No status at all (never connected) has no unit either.
    if state is None or unit is None:
        raise HTTPException(404, "AMS unit not found")
    # The start's own rule: an AMS 3P without its P3C module, or an AMS 3H
    # reporting no drying zone, has no dryer to plan for.
    if not drying_preflight.has_dryer(unit):
        raise HTTPException(409, "This AMS has no dryer")
    if printing is None:
        printing = printer_manager.is_print_active(printer_id)
    plan = plan_drying(
        unit,
        await load_material_table(db),
        printing=printing,
        # A rack AMS slot's spool may be fed through its hotend's bypass inlet.
        assigned=await blank_slot_trays(db, printer_id, unit, state.raw_data.get("vt_tray")),
    )
    if plan is None:
        raise HTTPException(409, "This AMS has no dryer")
    return DryingPlanResponse(
        printer_id=printer_id,
        ams_id=plan.ams_id,
        dryer=plan.dryer,
        printing=plan.printing,
        dryer_slots=list(plan.dryer_slots) if plan.dryer_slots is not None else None,
        temp=plan.temp,
        hours=plan.hours,
        filament=plan.filament,
        inlet_safe_temp=plan.inlet_safe_temp,
        pull_out_slots=list(plan.pull_out_slots),
        limiting_slots=list(plan.limiting_slots),
        longest_slots=list(plan.longest_slots),
        trays=[DryingPlanTray(**asdict(tray)) for tray in plan.trays],
    )


# ============================================
# Print Options (AI Detection) Endpoints
# ============================================


# ============================================
# Calibration
# ============================================


@router.post("/{printer_id}/calibration")
async def start_calibration(
    printer_id: int,
    bed_leveling: bool = False,
    vibration: bool = False,
    motor_noise: bool = False,
    nozzle_offset: bool = False,
    high_temp_heatbed: bool = False,
    lidar: bool = False,
    clump_pos: bool = False,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Start printer calibration with selected options.

    At least one option must be selected. Which options are *available* for a
    given model is served by ``GET /{printer_id}/calibration/options``; the
    firmware ignores bits it doesn't support.

    Options:
    - bed_leveling: Run bed leveling calibration
    - vibration: Run vibration compensation calibration
    - motor_noise: Run motor noise cancellation calibration
    - nozzle_offset: Run nozzle offset calibration (dual nozzle printers)
    - high_temp_heatbed: Run high-temperature heatbed calibration
    - lidar: Run micro-lidar (xcam) calibration (X1 series)
    - clump_pos: Run nozzle-clumping-detection calibration (P2S / H2S)
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    if is_printer_busy(printer_id):
        # BS marks a printing machine BUSY in its calibration picker and will
        # not let you select it (CalibrationPanel.cpp). Every one of these
        # routines moves the toolhead across the plate.
        raise HTTPException(409, "Printer is busy – cannot calibrate while a job is on it")

    if not client.status_received_at or client.is_stale() or client.state.state not in ("IDLE", "FINISH", "FAILED"):
        raise HTTPException(409, "Fresh idle printer status is required for calibration")

    # Check that at least one option is selected
    if not any([bed_leveling, vibration, motor_noise, nozzle_offset, high_temp_heatbed, lidar, clump_pos]):
        raise HTTPException(400, "At least one calibration option must be selected")

    from backend.app.utils.printer_configs import resolve_device_calibrations

    available = resolve_device_calibrations(
        printer.model, client.state.device_cali_support, client.state.firmware_version
    )
    requested = {
        "bed_leveling": bed_leveling,
        "vibration": vibration,
        "motor_noise": motor_noise,
        "nozzle_offset": nozzle_offset,
        "high_temp_heatbed": high_temp_heatbed,
        "lidar": lidar,
        "clump_pos": clump_pos,
    }
    if any(value and not available[key] for key, value in requested.items()):
        raise HTTPException(409, "A selected calibration is not supported by this printer")

    success = client.start_calibration(
        bed_leveling=bed_leveling,
        vibration=vibration,
        motor_noise=motor_noise,
        nozzle_offset=nozzle_offset,
        high_temp_heatbed=high_temp_heatbed,
        lidar=lidar,
        clump_pos=clump_pos,
    )

    if not success:
        raise HTTPException(500, "Failed to send calibration command to printer")

    return {
        "success": True,
        "bed_leveling": bed_leveling,
        "vibration": vibration,
        "motor_noise": motor_noise,
        "nozzle_offset": nozzle_offset,
        "high_temp_heatbed": high_temp_heatbed,
        "lidar": lidar,
        "clump_pos": clump_pos,
    }


@router.get("/{printer_id}/calibration/options")
async def get_calibration_options(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Available device calibrations for this printer's model.

    Hybrid gating (mirrors BambuStudio): the mirrored per-model config
    (``backend/app/data/printers``) is the base, overridden by the printer's
    live ``support_*`` MQTT flags where reported. Returns a bool per calibration
    key (lidar / bed_leveling / vibration / motor_noise / nozzle_offset /
    high_temp_heatbed / clump_pos) so the UI only offers what the model supports.
    """
    from backend.app.utils.printer_configs import resolve_device_calibrations

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    client = printer_manager.get_client(printer_id)
    live = client.state.device_cali_support if client else None
    # The printer's own OTA version selects which config blocks apply. Without
    # it the answer is the 2023 base block, where X1C carries
    # ``support_ai_monitoring: false`` — and lidar calibration is gated on that
    # AND the lidar flag, so the whole row was hidden on every X1C and X1.
    firmware = client.state.firmware_version if client else None
    return resolve_device_calibrations(printer.model, live, firmware)


# ============================================================================
# Slot Preset Mapping Endpoints
# ============================================================================


def _kprofile_filament_id(value: str) -> str:
    """The filament id a K-profile is filed under, for an id a client named it by."""
    from backend.app.utils import filament_catalog as catalog

    given = (value or "").strip()
    if not given or catalog.get_family(given):
        return given
    base = given.split("_")[0] if given.startswith("GF") and "_" in given else given
    preset = catalog.preset_for_setting_id(given) or catalog.preset_for_setting_id(base)
    return preset.filament_id if preset else given


@router.post("/{printer_id}/slots/{ams_id}/{tray_id}/configure")
async def configure_ams_slot(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    tray_info_idx: str = Query(...),
    tray_type: str = Query(...),
    tray_sub_brands: str = Query(...),
    tray_color: str = Query(...),
    nozzle_temp_min: int = Query(...),
    nozzle_temp_max: int = Query(...),
    cali_idx: int = Query(-1),
    nozzle_diameter: str = Query("0.4"),
    setting_id: str = Query(""),
    kprofile_filament_id: str = Query(""),
    kprofile_setting_id: str = Query(""),
    k_value: float = Query(0.0),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Configure an AMS slot with a specific filament setting and K profile.

    This sends two commands to the printer:
    1. ams_filament_setting - sets filament type, color, temperature
    2. extrusion_cali_sel - sets the K profile (pressure advance value)

    Args:
        printer_id: Database ID of the printer
        ams_id: AMS unit ID (0-3 for regular AMS, 128-135 for HT AMS)
        tray_id: Tray ID within the AMS (0-3)
        tray_info_idx: Filament ID short format (e.g., "GFL05") or user preset ID
        tray_type: Filament type (e.g., "PLA", "PETG")
        tray_sub_brands: Sub-brand/profile name (e.g., "PLA Basic", "PETG HF")
        tray_color: Color in RRGGBBAA hex format (e.g., "FFFF00FF")
        nozzle_temp_min: Minimum nozzle temperature
        nozzle_temp_max: Maximum nozzle temperature
        cali_idx: K profile calibration index (-1 for default 0.020)
        nozzle_diameter: Nozzle diameter string (e.g., "0.4")
        setting_id: Full setting ID with version (e.g., "GFSL05_07") - optional
        kprofile_filament_id: K profile's filament_id for proper K profile linking
        k_value: Direct K value to set (0.0 to skip direct K value setting)
    """
    logger = logging.getLogger(__name__)
    logger.info("[configure_ams_slot] printer_id=%s, ams_id=%s, tray_id=%s", printer_id, ams_id, tray_id)
    logger.info(
        f"[configure_ams_slot] tray_info_idx={tray_info_idx!r}, tray_type={tray_type!r}, tray_sub_brands={tray_sub_brands!r}"
    )
    logger.info(
        f"[configure_ams_slot] setting_id={setting_id!r}, kprofile_filament_id={kprofile_filament_id!r}, kprofile_setting_id={kprofile_setting_id!r}"
    )

    client = await _slot_client(printer_id, ams_id, tray_id)
    effective_tray_info_idx, warnings = await _write_slot_filament(
        db,
        printer_id,
        client,
        ams_id,
        tray_id,
        tray_info_idx=tray_info_idx,
        tray_type=tray_type,
        tray_sub_brands=tray_sub_brands,
        tray_color=tray_color,
        nozzle_temp_min=nozzle_temp_min,
        nozzle_temp_max=nozzle_temp_max,
        nozzle_diameter=nozzle_diameter,
        setting_id=setting_id,
    )

    # K-profile linkage keeps its own explicit id when the client sent one — as
    # a FILAMENT id: the printer's K table is keyed by it, and a Bambu setting
    # id sent here by an API client ("GFSL99") addressed nothing (upstream
    # d6de7aa69). The catalog decides, full id before the bare one; anything it
    # does not know as a setting id goes out as given.
    filament_id_for_kprofile = _kprofile_filament_id(kprofile_filament_id) or effective_tray_info_idx

    # Method 1: Select existing calibration profile by cali_idx
    if not _select_slot_k(
        client,
        ams_id,
        tray_id,
        cali_idx=cali_idx,
        filament_id=filament_id_for_kprofile,
        nozzle_diameter=nozzle_diameter,
    ):
        warnings.append("k_profile_not_sent")

    # Method 2: Only send extrusion_cali_set when NO existing profile was selected
    # (cali_idx == -1). When cali_idx >= 0, extrusion_cali_sel already selected the
    # correct profile. Sending extrusion_cali_set with the same cali_idx would MODIFY
    # the existing profile's metadata (extruder_id, nozzle_id, name, setting_id),
    # corrupting it - e.g., overwriting a High Flow extruder 1 profile with
    # hardcoded extruder_id=0 and nozzle_id=HS00.
    if k_value > 0 and cali_idx < 0:
        # The slot's global tray as the printer numbers it (``utils/tray_ids``) — the hand
        # formula here sent an AMS-HT's tray as 0, AMS A slot 1. The nozzle the slot feeds
        # names the row (its flow and extruder; a direct rack's hotend by ``nozzle_pos``).
        from backend.app.services.calibration_constants import NozzleVolumeType, generate_nozzle_id
        from backend.app.utils.slot_nozzle import slot_nozzle as _slot_nozzle

        layout = tray_layout_of(printer_id, printer_manager)
        global_tray_id = layout.global_tray_id(ams_id, tray_id)
        fed = _slot_nozzle(client.state, ams_id, tray_id)
        try:
            direct_nozzle_id = generate_nozzle_id(NozzleVolumeType(fed.flow_or_standard), float(nozzle_diameter))
        except ValueError:
            direct_nozzle_id = None
        if not client.extrusion_cali_set(
            tray_id=global_tray_id,
            k_value=k_value,
            nozzle_diameter=nozzle_diameter,
            nozzle_temp=nozzle_temp_max,
            filament_id=filament_id_for_kprofile,
            setting_id=kprofile_setting_id or "",
            name=tray_sub_brands or "",
            cali_idx=cali_idx,
            nozzle_id=direct_nozzle_id,
            extruder_id=fed.extruder_or_default,
            nozzle_pos=fed.nozzle_pos,
            nozzle_sn=fed.serial,
        ):
            warnings = [w for w in warnings if w != "k_profile_not_sent"] + ["k_value_not_sent"]

    # Register a read-back verification (upstream #2582) so the tray telemetry
    # that the status push below returns can confirm the printer accepted this
    # manual slot configuration. Mirrors the inventory/assignment path.
    client.register_assignment_verification(
        ams_id=ams_id,
        tray_id=tray_id,
        tray_info_idx=effective_tray_info_idx,
        tray_color=tray_color,
        cali_idx=cali_idx,
    )

    # Request fresh status push from printer so frontend gets updated data via WebSocket
    logger.info("[configure_ams_slot] Requesting status update from printer")
    update_result = client.request_status_update()
    logger.info("[configure_ams_slot] Status update request result: %s", update_result)

    return {
        "success": True,
        "message": f"Configured AMS {ams_id} tray {tray_id} with {tray_sub_brands}",
        "warnings": warnings,
    }


@router.post("/{printer_id}/slots/{ams_id}/{tray_id}/filament")
async def set_ams_slot_filament(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    tray_info_idx: str = Query(...),
    tray_type: str = Query(...),
    tray_color: str = Query(...),
    nozzle_temp_min: int = Query(...),
    nozzle_temp_max: int = Query(...),
    tray_sub_brands: str = Query(""),
    nozzle_diameter: str = Query("0.4"),
    setting_id: str = Query(""),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """A slot's filament alone (``ams_filament_setting``); its K-profile stays as it is.

    A slicer's Device tab sends the filament and the K-profile as two messages, as Bambu Studio's
    ``AMSMaterialsSetting`` does; ``configure`` would select the default K along with the filament.
    The same writer as ``configure``, so the slot shows what we wrote.
    """
    client = await _slot_client(printer_id, ams_id, tray_id)
    effective_tray_info_idx, warnings = await _write_slot_filament(
        db,
        printer_id,
        client,
        ams_id,
        tray_id,
        tray_info_idx=tray_info_idx,
        tray_type=tray_type,
        tray_sub_brands=tray_sub_brands,
        tray_color=tray_color,
        nozzle_temp_min=nozzle_temp_min,
        nozzle_temp_max=nozzle_temp_max,
        nozzle_diameter=nozzle_diameter,
        setting_id=setting_id,
    )
    # No K went out with it: the K door attaches its index to this verification when it follows.
    client.register_assignment_verification(
        ams_id=ams_id,
        tray_id=tray_id,
        tray_info_idx=effective_tray_info_idx,
        tray_color=tray_color,
        cali_idx=None,
    )
    client.request_status_update()
    return {
        "success": True,
        "message": f"Set the filament of AMS {ams_id} tray {tray_id}",
        "warnings": warnings,
    }


@router.post("/{printer_id}/slots/{ams_id}/{tray_id}/k-profile")
async def select_ams_slot_k_profile(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    cali_idx: int = Query(-1),
    filament_id: str = Query(""),
    nozzle_diameter: str = Query("0.4"),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
):
    """Select a K-profile on a slot (``extrusion_cali_sel``); its filament stays as it is.

    ``cali_idx`` -1 is the printer's default K. ``filament_id`` is the filament the K is filed under, as
    ``configure``'s ``kprofile_filament_id``: a setting id is read as its filament.
    """
    client = await _slot_client(printer_id, ams_id, tray_id)
    if not _select_slot_k(
        client,
        ams_id,
        tray_id,
        cali_idx=cali_idx,
        filament_id=_kprofile_filament_id(filament_id),
        nozzle_diameter=nozzle_diameter,
    ):
        raise HTTPException(status_code=500, detail="Failed to send K-profile command")
    # A filament written a moment ago is now checked for this K too.
    client.note_assignment_cali_idx(ams_id, tray_id, cali_idx)
    client.request_status_update()
    return {"success": True, "message": f"Selected K-profile {cali_idx} on AMS {ams_id} tray {tray_id}"}


async def _slot_client(printer_id: int, ams_id: int, tray_id: int):
    """The printer's MQTT client for a slot door, or the door's refusal."""
    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection(printer_id):
        raise HTTPException(status_code=500, detail="Can`t re-connect printer MQTT")

    # Get MQTT client for this printer
    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(status_code=400, detail="Printer not connected")
    # A rack AMS slot / a direct rack's input (H3C, P3C) takes its filament setting
    # and its K-profile in Studio's form (N01 stages B and C; the client builds both).
    _refuse_slot_outside_layout(printer_id, ams_id, tray_id)
    return client


def _select_slot_k(client, ams_id: int, tray_id: int, *, cali_idx: int, filament_id: str, nozzle_diameter: str) -> bool:
    """A slot's K-profile selection, for every slot door. False: it did not go out."""
    # Do NOT include setting_id - BambuStudio never sends it in extrusion_cali_sel,
    # and including it causes the firmware to mislink the profile on X1C/P1S.
    return client.extrusion_cali_sel(
        ams_id=ams_id,
        tray_id=tray_id,
        cali_idx=cali_idx,
        filament_id=filament_id,
        nozzle_diameter=nozzle_diameter,
    )


async def _write_slot_filament(
    db: AsyncSession,
    printer_id: int,
    client,
    ams_id: int,
    tray_id: int,
    *,
    tray_info_idx: str,
    tray_type: str,
    tray_sub_brands: str,
    tray_color: str,
    nozzle_temp_min: int,
    nozzle_temp_max: int,
    nozzle_diameter: str,
    setting_id: str,
) -> tuple[str, list[str]]:
    """A slot's filament setting, for every slot door: the filament id it went out as, and the warnings.

    The warnings are codes the dialog words: what went out as something else than was named.
    """
    # ONE identity path (spec A §5.2): the family catalog builds the payload.
    # ``tray_info_idx`` (when given) is a family id straight from the picker;
    # otherwise the material name routes to its generic family inside the
    # builder. The old slot-reuse and generic-table heuristics are gone.
    from backend.app.services.filament_identity import resolve_raw, resolve_tray
    from backend.app.services.slot_assignment import build_slot_assignment

    # ``tray_info_idx`` is a family id from our own dialog. An API client may
    # send a Bambu SETTING id there instead (upstream d6de7aa69): it never
    # reached the printer, but the slot went out as the material's Generic
    # rather than the filament the client named. The one decoder of the old id
    # forms answers; its guess from a bare material name is not an id and is not
    # taken. The given value stays the preset when it is one and none was sent.
    family_id = tray_info_idx or None
    if family_id and not (await resolve_tray(db, family_id)).family:
        decoded = await resolve_raw(db, family_id)
        if decoded.family and decoded.origin != "legacy":
            if not setting_id and decoded.setting_id:
                setting_id = decoded.setting_id
            family_id = decoded.family.filament_id

    state = printer_manager.get_status(printer_id)
    try:
        plan = await build_slot_assignment(
            db,
            family_id=family_id,
            preset_setting_id=setting_id or None,
            # ⚠️ The model lives in the manager's model cache, NOT on
            # PrinterInfo (name + serial only) — ``info.model`` 500'd every
            # configure-slot call and no test caught it (untested endpoint,
            # mocks auto-supply any attribute).
            printer_model=printer_manager.get_model(printer_id),
            nozzle_diameter=nozzle_diameter,
            supports_user_preset=bool(getattr(state, "support_user_preset", False)),
            material_override=tray_type,
            color_rgba=tray_color,
            temp_overrides=(nozzle_temp_min or None, nozzle_temp_max or None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    for note in plan.warnings:
        logger.info("[slot filament] %s", note)
    effective_tray_info_idx = plan.tray_info_idx
    effective_setting_id = plan.setting_id

    # Always send ams_set_filament_setting - the user explicitly clicked
    # "Configure Slot", so honor that.  Previous versions skipped this for
    # RFID-tagged slots to preserve the slicer eye icon, but printers cache
    # stale tag_uid/tray_uuid after a BL spool is removed, causing the check
    # to false-positive on non-RFID slots and silently drop the command.
    success = client.ams_set_filament_setting(
        ams_id=ams_id,
        tray_id=tray_id,
        tray_info_idx=effective_tray_info_idx,
        tray_type=plan.tray_type or tray_type,
        tray_sub_brands=tray_sub_brands,
        tray_color=tray_color,
        nozzle_temp_min=plan.nozzle_temp_min,
        nozzle_temp_max=plan.nozzle_temp_max,
        setting_id=effective_setting_id,
        cols=plan.cols,
        ctype=plan.ctype,
        # The assigned spool's weight follows the accepted setting (G03 §W4, services/slot_filament_weight).
        weight_follows=True,
    )

    if not success:
        raise HTTPException(status_code=500, detail="Failed to send filament configuration command")

    # A person's description of the reel in the slot: once the printer shows it, the
    # auto-unlink pass keeps the slot's assignment instead of reading it as a swap.
    from backend.app.services import slot_person_write

    slot_person_write.remember(
        printer_id,
        ams_id,
        tray_id,
        tray_info_idx=effective_tray_info_idx,
        tray_type=plan.tray_type or tray_type,
        tray_color=tray_color,
    )

    # What went out as something else than was named (upstream 02e39b18b): a generic
    # profile in place of the filament the operator picked. A door adds what of its K did
    # not reach the printer (upstream ab5ccc108).
    warnings: list[str] = [plan.degraded] if plan.degraded else []
    return effective_tray_info_idx, warnings


@router.post("/{printer_id}/ams-policies/backup-compatibility/apply")
async def apply_backup_compatibility(
    printer_id: int,
    body: BackupCompatibilityApplyRequest,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Re-advertise every assigned, loaded, non-RFID slot under the printer's backup-compatibility policy.

    ``dry_run`` (default) answers the preview without touching MQTT. A real apply
    is refused while a print runs — the firmware ignores slot changes mid-print
    unpredictably — and needs a connected client.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    client = printer_manager.get_client(printer_id)
    if not body.dry_run:
        if printer_manager.is_print_active(printer_id):
            raise HTTPException(status_code=409, detail="Printer is printing")
        if client is None or not client.state.connected:
            raise HTTPException(status_code=400, detail="Printer not connected")
    # A preview needs the live trays too: without them every slot reads empty
    # and the answer is fiction rather than an empty AMS.
    if printer_manager.get_status(printer_id) is None:
        raise HTTPException(status_code=400, detail="Printer not connected")
    outcome = await bulk_apply(db, printer, client, dry_run=body.dry_run)
    if not body.dry_run and client is not None:
        client.request_status_update()  # nudge a pushall so read-back verification and the overlay see the echo soon
    return outcome


@router.post("/{printer_id}/ams/{ams_id}/tray/{tray_id}/reset")
async def reset_ams_slot(
    printer_id: int,
    ams_id: int,
    tray_id: int,
    db: AsyncSession = Depends(get_db),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
):
    """Reset an AMS slot to empty/unconfigured state.

    This clears the filament configuration from the slot.
    """
    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection(printer_id):
        raise HTTPException(status_code=500, detail="Can`t re-connect printer MQTT")

    # Get MQTT client for this printer
    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(status_code=400, detail="Printer not connected")

    _refuse_slot_outside_layout(printer_id, ams_id, tray_id)
    if is_printer_busy(printer_id):
        # The slot's filament setting is what the job on the printer feeds from.
        # The dialog disables the button, but this route is reachable by an API
        # key and by a tab left open since before the print started.
        raise HTTPException(409, "Printer is busy – cannot reset a slot while a job is on it")

    # Reset the slot
    success = client.reset_ams_slot(ams_id=ams_id, tray_id=tray_id)

    if not success:
        raise HTTPException(status_code=500, detail="Failed to send reset command")

    # Request fresh status push from printer so frontend gets updated data via WebSocket
    client.request_status_update()

    return {
        "success": True,
        "message": f"Reset AMS {ams_id} tray {tray_id}",
    }


@router.get("/{printer_id}/ams-labels")
async def get_ams_labels(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Get all user-defined AMS labels for a printer, keyed by AMS unit ID.

    Labels are stored by AMS serial number.  This endpoint resolves the current
    serial-to-ams_id mapping from the live printer state so the response is still
    keyed by ams_id for UI compatibility.
    """
    return await _ams_labels_for(printer_id, db)


async def _ams_labels_for(printer_id: int, db: AsyncSession) -> dict[int, str]:
    # Build serial -> ams_id map from live printer state
    serial_to_ams_id: dict[str, int] = {}
    state = printer_manager.get_status(printer_id)
    if state and state.raw_data:
        for ams_unit in state.raw_data.get("ams", []):
            sn = str(ams_unit.get("sn") or ams_unit.get("serial_number") or "")
            if sn:
                serial_to_ams_id[sn] = int(ams_unit.get("id", 0))

    # Collect all known serials for this printer (live + synthetic fallback keys)
    serials_to_query = set(serial_to_ams_id.keys())

    # Fetch labels for all known serials
    labels: dict[int, str] = {}
    if serials_to_query:
        result = await db.execute(select(AmsLabel).where(AmsLabel.ams_serial_number.in_(serials_to_query)))
        for lbl in result.scalars().all():
            aid = serial_to_ams_id.get(lbl.ams_serial_number)
            if aid is not None:
                labels[aid] = lbl.label

    # Also fetch labels stored under synthetic keys for this printer (backward compat)
    # Collect all synthetic keys first, then query with a single IN clause.
    if state and state.raw_data:
        synthetic_key_to_aid: dict[str, int] = {
            f"p{printer_id}a{int(ams_unit.get('id', 0))}": int(ams_unit.get("id", 0))
            for ams_unit in state.raw_data.get("ams", [])
            if int(ams_unit.get("id", 0)) not in labels
        }
        if synthetic_key_to_aid:
            result = await db.execute(
                select(AmsLabel).where(AmsLabel.ams_serial_number.in_(synthetic_key_to_aid.keys()))
            )
            for lbl in result.scalars().all():
                aid = synthetic_key_to_aid.get(lbl.ams_serial_number)
                if aid is not None:
                    labels[aid] = lbl.label

    return labels


@router.put("/{printer_id}/ams-labels/{ams_id}")
async def save_ams_label(
    printer_id: int,
    ams_id: int,
    body: AmsLabelBody,
    _=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Create or update the friendly name for a specific AMS unit.

    When ``ams_serial`` is provided the label is stored under that serial number so
    it survives the AMS being moved to a different printer.  When it is absent (e.g.
    older firmware that does not report a serial) a synthetic key based on the
    printer_id and ams_id is used as a fallback.
    """
    # Verify printer exists
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    if not result.scalar_one_or_none():
        raise HTTPException(404, "Printer not found")

    # Determine the serial key to store under
    stripped = body.ams_serial.strip() if body.ams_serial else ""
    serial_key = stripped if stripped else f"p{printer_id}a{ams_id}"

    result = await db.execute(select(AmsLabel).where(AmsLabel.ams_serial_number == serial_key))
    existing = result.scalar_one_or_none()

    if existing:
        existing.label = body.label
        existing.ams_id = ams_id
    else:
        db.add(AmsLabel(ams_serial_number=serial_key, ams_id=ams_id, label=body.label))

    # A label saved while the unit reported no serial lives under the position
    # key. The serial's row replaces it, or the old name would come back the day
    # the serial is not known (upstream 5eae04359).
    position_key = f"p{printer_id}a{ams_id}"
    if serial_key != position_key:
        await db.execute(delete(AmsLabel).where(AmsLabel.ams_serial_number == position_key))

    await db.commit()
    return {"ams_id": ams_id, "label": body.label}


@router.delete("/{printer_id}/ams-labels/{ams_id}")
async def delete_ams_label(
    printer_id: int,
    ams_id: int,
    ams_serial: str = Query(default="", max_length=50),
    _=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
):
    """Delete the friendly name for a specific AMS unit, reverting to the auto label."""
    stripped = ams_serial.strip() if ams_serial else ""
    # Both keys: the serial's row and the one a label was saved under while
    # the unit reported no serial, which the card falls back to.
    keys = {f"p{printer_id}a{ams_id}"}
    if stripped:
        keys.add(stripped)

    await db.execute(delete(AmsLabel).where(AmsLabel.ams_serial_number.in_(keys)))
    await db.commit()

    return {"success": True}


@router.get("/{printer_id}/external-inputs")
async def get_external_inputs(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
) -> dict[int, ExternalInputSetting]:
    """A person's names and links of this printer's external inputs, keyed by the stored index 0..8.

    Only inputs that have a name or a link are listed; the others keep their default label.
    """
    return await _external_inputs_for(printer_id, db)


async def _external_inputs_for(printer_id: int, db: AsyncSession) -> dict[int, ExternalInputSetting]:
    from backend.app.models.external_input_setting import ExternalInputSetting as ExternalInputRow

    rows = (await db.execute(select(ExternalInputRow).where(ExternalInputRow.printer_id == printer_id))).scalars()
    return {row.ext_index: ExternalInputSetting(name=row.name, link=row.link) for row in rows if row.name or row.link}


@router.put("/{printer_id}/external-inputs/{ext_index}")
async def save_external_input(
    printer_id: int,
    ext_index: int,
    body: ExternalInputBody,
    _=RequirePermission(Permission.PRINTERS_UPDATE),
    db: AsyncSession = Depends(get_db),
) -> ExternalInputSetting:
    """Set the display name and link of one external input (upstream #3874).

    ``ext_index`` is the input's stored index, 0..8 (``utils/tray_ids``), checked statically: an
    offline printer reports no layout. An empty name and link clear it back to the default label.
    """
    from backend.app.models.external_input_setting import ExternalInputSetting as ExternalInputRow

    if ext_index not in EXTERNAL_INPUT_INDEXES:
        raise HTTPException(422, "Not an external input")
    if (await db.execute(select(Printer.id).where(Printer.id == printer_id))).scalar_one_or_none() is None:
        raise HTTPException(404, "Printer not found")
    existing = (
        await db.execute(
            select(ExternalInputRow).where(
                ExternalInputRow.printer_id == printer_id, ExternalInputRow.ext_index == ext_index
            )
        )
    ).scalar_one_or_none()
    if not body.name and not body.link:
        if existing is not None:
            await db.delete(existing)
    elif existing is not None:
        existing.name = body.name
        existing.link = body.link
    else:
        db.add(ExternalInputRow(printer_id=printer_id, ext_index=ext_index, name=body.name, link=body.link))
    await db.commit()
    return ExternalInputSetting(name=body.name, link=body.link)


@router.post("/{printer_id}/debug/simulate-print-complete")
async def debug_simulate_print_complete(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
):
    """DEBUG: Simulate print completion to test freeze behavior.

    This triggers the same code path as a real print completion,
    without needing to wait for an actual print to finish.
    """
    from backend.app.main import _active_prints, on_print_complete

    # Get the most recent archive for this printer
    result = await db.execute(
        select(PrintArchive)
        .where(PrintArchive.printer_id == printer_id)
        .order_by(PrintArchive.created_at.desc())
        .limit(1)
    )
    archive = result.scalar_one_or_none()

    if not archive:
        raise HTTPException(status_code=404, detail="No archives found for this printer")

    # Register this archive as "active" so on_print_complete can find it
    filename = archive.file_path.split("/")[-1] if archive.file_path else "test.3mf"
    subtask_name = archive.print_name or "Test Print"
    _active_prints[(printer_id, filename)] = archive.id
    _active_prints[(printer_id, subtask_name)] = archive.id

    # Simulate print completion data
    data = {
        "status": "completed",
        "filename": filename,
        "subtask_name": subtask_name,
        "timelapse_was_active": False,
    }

    logger.info("Simulating print complete for printer %s, archive %s", printer_id, archive.id)

    # Call the actual on_print_complete handler
    await on_print_complete(printer_id, data)

    return {"success": True, "archive_id": archive.id, "message": "Print completion simulated"}


# =============================================================================
# Print Control Endpoints
# =============================================================================


@router.post("/{printer_id}/print/stop")
async def stop_print(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Stop/cancel the current print job."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(400, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    # Sent and marked in one step: the mark is what makes on_print_complete
    # read the resulting "failed"/"aborted" as "cancelled" — otherwise the HMS
    # heuristic in _dispatch_archive_update would mislabel a user's cancel (e.g.
    # the H2D's cancel-sequence module-0x0C HMS) as a failure, "Layer shift".
    from backend.app.services.print_control import stop_print_by_user

    if not stop_print_by_user(printer_id):
        raise HTTPException(500, "Failed to stop print")

    return {"success": True, "message": "Print stop command sent"}


@router.get("/{printer_id}/waiting-print", response_model=WaitingPrintOut)
async def get_waiting_print(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """The finished print waiting for Clear plate / Repeat, with its part rows —
    what the card's defect counters are about. 404 when nothing waits."""
    archive = await waiting_archive(db, printer_id)
    if archive is None:
        raise HTTPException(404, "No finished print is waiting on this printer")
    rows = await archive_parts.load_rows(db, archive.id)
    from backend.app.models.project import Project
    from backend.app.services.entity_codes import code_for
    from backend.app.services.order_filing import CLOSED_STATUSES
    from backend.app.services.plate_hold import waiting_row

    held = await waiting_row(db, printer_id)
    order = await db.get(Project, held.project_id) if held is not None and held.project_id is not None else None
    return WaitingPrintOut(
        archive_id=archive.id,
        print_name=archive.print_name or archive.filename,
        status=archive.status,
        quantity=int(archive.quantity or 0),
        defective_count=int(archive.defective_count or 0),
        gate_token=(await db.get(Printer, printer_id)).awaiting_plate_clear_token,
        parts=[ArchivePartRow.from_row(r) for r in rows],
        repeat_order_code=code_for("order", order.id) if order is not None else None,
        repeat_order_open=order.status not in CLOSED_STATUSES if order is not None else None,
        calibration=not archive_listing.is_listed(archive),
        outcome_unchecked=archive_outcome.is_unchecked(archive),
    )


def _plate_owner_requeued(e: PlateOwnerRequeued) -> HTTPException:
    """The gate's own row is back in the queue: name it, so the card can say what to do (spec C)."""
    return HTTPException(
        409,
        detail={
            "error": "plate_owner_requeued",
            "message": "The print on this plate was put back in the queue. Cancel that queue job "
            "or restore it in Print state diagnostics, then answer the plate",
            "item_id": e.item_id,
        },
    )


@router.post("/{printer_id}/refill-plates", response_model=PrinterResponse)
async def refill_plates(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CLEAR_PLATE),
    db: AsyncSession = Depends(get_db),
):
    """The plate changer was refilled and its bin emptied: its count starts full again (upstream #3575).

    Like clear-plate, not gated on the printer being connected: it changes only BamDude's own count.
    """
    from backend.app.services import plate_changer

    printer = await db.scalar(select(Printer).where(Printer.id == printer_id).with_for_update())
    if not printer:
        raise HTTPException(404, "Printer not found")
    if not plate_changer.counts(printer):
        raise HTTPException(400, "This printer counts no plates: it is not in Swap mode or has no plate capacity")
    plate_changer.refill(printer)
    await db.commit()
    await db.refresh(printer)
    plate_changer.after_reset(printer_id)
    await plate_changer.broadcast(printer_id, printer.plates_remaining, printer.plate_capacity)
    from backend.app.services import downtime_triggers

    await downtime_triggers.plates_refilled(printer_id)
    return printer


def _left_to_the_person(defects: DefectsResult | None) -> dict[str, int]:
    """What the defects sent with a plate's answer leave to be corrected on a shelf by hand. They are kept either
    way: the archive is the print history.

    ``ledger_refused_parts`` — products' parts. The print on the plate is usually filed under no order, so its
    defects correct a free-stock credit, and parts already spent cannot be taken back off the shelf.
    ``defects_already_used`` — pieces. The print's order had received them or given them to free stock."""
    if defects is None:
        return {"ledger_refused_parts": 0, "defects_already_used": 0}
    return {"ledger_refused_parts": len(defects.ledger_refused), "defects_already_used": defects.already_used}


@router.post("/{printer_id}/clear-plate")
async def clear_plate(
    printer_id: int,
    data: PlateAnswerIn | None = None,
    current_user: User | None = RequirePermission(Permission.PRINTERS_CLEAR_PLATE),
    db: AsyncSession = Depends(get_db),
):
    """Acknowledge that the build plate has been cleared after a finished/failed print.

    Sets a plate-cleared flag so the scheduler can start the next queued print.
    No MQTT command is sent to the printer - the scheduler's start_print command
    will override the FINISH/FAILED state when it sends the next job.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # ⚠️ A printer that is switched off is answered too (upstream #2864).
    # Clearing sends nothing to the printer: the gate is BamDude's own flag,
    # persisted precisely so it survives an Auto Power Off cycle — which is the
    # ordinary end of a print on such a farm. Refusing here (or trying to
    # reconnect to an unplugged machine first) left the gate up until somebody
    # powered each printer back on. Releasing it dispatches nothing: the
    # scheduler still needs the printer connected and idle.
    if printer_manager.is_connected(printer_id):
        # re-Connect MQTT if stalled
        if not await printer_manager.ensure_fresh_connection_for_printer(printer):
            raise HTTPException(500, "Can`t re-connect printer MQTT")

        # A stale-window reconnect (the ensure_fresh_connection call above)
        # recreates the MQTT client with a fresh PrinterState — gcode_state
        # stays at the "unknown" placeholder until the printer's first status
        # push lands ~1s later. Without this wait, clear-plate reads the
        # placeholder and 400s right after a reconnect even though the printer
        # is actually FINISH/FAILED. Poll briefly for the first real push; the
        # loop exits immediately when the state is already populated.
        state = printer_manager.get_status(printer_id)
        for _ in range(50):  # 50 × 100 ms = 5 s ceiling
            if state and state.state != "unknown":
                break
            await asyncio.sleep(0.1)
            state = printer_manager.get_status(printer_id)
        # Accept the ACK in IDLE too — after an Auto Off power cycle the printer
        # boots straight into IDLE, and the awaiting_plate_clear gate (persisted
        # from before the cycle) still needs releasing.
        if not state or state.state not in ("FINISH", "FAILED", "IDLE"):
            raise HTTPException(
                400,
                f"Printer is not in FINISH, FAILED, or IDLE state (current: {state.state if state else 'unknown'})",
            )

    defects = data.defects if data is not None else None
    write = (
        DefectsWrite(parts=tuple((p.id, p.defective) for p in defects.parts or ()), flat=defects.defective_count)
        if defects is not None
        else None
    )
    try:
        answered = await answer_plate_run(
            db,
            printer_id=printer_id,
            expected_archive_id=data.expected_archive_id if data is not None else None,
            action="clear",
            defects=write,
            actor_id=current_user.id if current_user else None,
            expected_gate_token=data.expected_gate_token if data is not None else None,
        )
    except InvalidPlateAssessment as e:
        raise HTTPException(422, str(e)) from e
    except PlateOwnerRequeued as e:
        raise _plate_owner_requeued(e) from e
    except StalePlateAnswer as e:
        raise HTTPException(409, str(e)) from e

    return {
        "success": True,
        "message": "Plate cleared, next print will start shortly",
        **_left_to_the_person(answered.defects),
    }


@router.post("/{printer_id}/repeat-print")
async def repeat_print(
    printer_id: int,
    data: PlateAnswerIn | None = None,
    current_user: User | None = RequirePermission(Permission.PRINTERS_CLEAR_PLATE),
    db: AsyncSession = Depends(get_db),
    creds: RequestCredentials = Depends(request_credentials),
):
    """Print the job that just finished again — the card's other answer to a full plate.

    The same thing as pressing reprint on the printer itself: the row that was
    waiting is re-armed in place, put at the front, and the ordinary dispatcher
    takes it from there, producing a new archive. The row is re-armed rather
    than copied because a copy list cannot be trusted to stay complete — the one
    behind ``clone_item`` had silently dropped ten print options.

    ⚠️ Releases the plate gate as part of the answer. The operator has taken the
    part off — that is what pressing this means — and while the gate is armed
    ``_is_printer_idle`` is False, so the re-armed row would never dispatch.

    Same permission as Clear plate: they are two answers to one question. A row filed
    under an order is new work under it (WS-13 E13 R11): the Workshop's filing right and
    an open order, or ``without_order`` — the operator's explicit choice to print it
    again without the order.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    if result.scalar_one_or_none() is None:
        raise HTTPException(404, "Printer not found")

    try:
        defects = data.defects if data is not None else None
        write = (
            DefectsWrite(parts=tuple((p.id, p.defective) for p in defects.parts or ()), flat=defects.defective_count)
            if defects is not None
            else None
        )
        answered = await answer_plate_run(
            db,
            printer_id=printer_id,
            expected_archive_id=data.expected_archive_id if data is not None else None,
            action="repeat",
            defects=write,
            actor_id=current_user.id if current_user else None,
            expected_gate_token=data.expected_gate_token if data is not None else None,
            may_file_future=await may_file_future(creds),
            without_order=bool(data is not None and data.without_order),
        )
    except FilingRefused as e:
        raise HTTPException(e.status, e.detail) from e
    except InvalidPlateAssessment as e:
        raise HTTPException(422, str(e)) from e
    except RepeatNotPossible as e:
        # Said out loud rather than queued and failed later: a failed dispatch
        # errors the whole queue, which is what this feature exists to avoid.
        raise HTTPException(409, str(e)) from e
    except PlateOwnerRequeued as e:
        raise _plate_owner_requeued(e) from e
    except StalePlateAnswer as e:
        raise HTTPException(409, str(e)) from e

    return {"success": True, "item_id": answered.item_id, **_left_to_the_person(answered.defects)}


@router.post("/{printer_id}/print/pause")
async def pause_print(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Pause the current print job."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    success = client.pause_print()
    if not success:
        raise HTTPException(500, "Failed to pause print")

    return {"success": True, "message": "Print pause command sent"}


@router.post("/{printer_id}/print/resume")
async def resume_print(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Resume a paused print job."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    success = client.resume_print()
    if not success:
        raise HTTPException(500, "Failed to resume print")

    return {"success": True, "message": "Print resume command sent"}


@router.post("/{printer_id}/print-speed")
async def set_print_speed(
    printer_id: int,
    # Bounded here: an unknown mode is the caller's mistake (422), not "Failed to
    # set print speed" (500) after the client refused it (upstream 85097fbfd).
    mode: int = Query(..., ge=1, le=4, description="Speed mode (1=silent, 2=standard, 3=sport, 4=ludicrous)"),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Set the print speed mode."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    success = client.set_print_speed(mode)
    if not success:
        raise HTTPException(500, "Failed to set print speed")

    speed_names = {1: "Silent", 2: "Standard", 3: "Sport", 4: "Ludicrous"}
    return {"success": True, "message": f"Print speed set to {speed_names.get(mode, 'Unknown')}"}


@router.post("/{printer_id}/bed-jog")
async def bed_jog(
    printer_id: int,
    distance: float = Query(
        ...,
        description=(
            "Signed nozzle-bed gap adjustment in mm, the same meaning on every "
            "model: positive opens the gap (bed drops on CoreXY, toolhead rises "
            "on A1 / A1 Mini / A2L), negative closes it. Positive is always the "
            "safe direction."
        ),
    ),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Adjust the nozzle-bed gap by a relative distance.

    The API for a GAP, not for an axis: ``distance`` means the same thing on
    every model (``BambuMQTTClient.move_nozzle_bed_gap``). The printer card does
    not use this route — its arrows speak BambuStudio's arrow convention and go
    through ``/jog?axis=z``, like the motion window.

    ⚠️ Until 2026-09-24 this passed ``distance`` straight to ``move_axis``, i.e.
    it spoke BS's ARROW convention ("negative = the Z part goes up") while this
    very description promised a gap. On an i3 bed-slinger those are opposite, so
    an API client that sent +5 for clearance on an A1 drove the nozzle down
    (upstream #1334, reported against the API). Decision D11 of the 1.2.5.6
    audit: the route keeps the gap it documents; the flip stays in
    ``move_axis`` (``inv-jog-mirrors-bambustudio``).

    ⚠️ This used to send its own copy of the sequence at ``F600`` while claiming
    to mirror BS "byte-for-byte". The sequence did match; the feedrate did not
    (BS drives Z at 900), and BS offers fixed 1 mm / 10 mm steps where this takes
    any distance. Both are now BS's — see ``DevAxis::Ctrl_Axis``.

    Soft-endstop policy (upstream #2579, adapted). The printer's software travel
    limits are the only thing between a jog button and a bed crash. Bambu's own
    sliced start G-code leaves them OFF — the A1 machine template ends with
    ``M211 X0 Y0 Z0`` and never restores it, and the H2D one re-enables only
    ``M211 Z1`` — so "endstops disabled" is the routine state a printer sits in
    after a print. That is why BS pushes the endstop state and then *explicitly
    enables all three axes* before every jog, and pops afterwards. We do the
    same. The previous ``force``-gated ``M211 S0`` / ``M211 S1`` wrapper is gone:
    ``M211 S<bool>`` is not a form that appears anywhere in Bambu's firmware
    dialect (there, bare ``M211 S`` means *push* and ``M211 R`` means *pop*), so
    it never disabled anything on purpose and most likely just leaked onto the
    endstop stack — while the UI sent ``force`` on every jog, leaving the move
    unprotected. ``M1002 push_ref_mode`` / ``pop_ref_mode`` bracket the move for
    the same reason BS sends them: the jog must not disturb the reference frame
    a running job depends on.

    Direction: ``G1 Z+`` opens the gap on every Bambu model — the bed drops
    away on CoreXY (X1 / P1 / H2 / P2S / X2D), the toolhead rises on the i3
    bed-slingers (A1 / A1 Mini / A2L). So the wire carries the caller's sign
    unchanged; ``move_nozzle_bed_gap`` hands ``move_axis`` a pre-flipped value
    so its one i3 flip cancels out. Safety-critical — upstream Bambuddy #1334.
    """
    if distance == 0 or abs(distance) > 200:
        raise HTTPException(400, "Distance must be non-zero and <= 200 mm")

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    if is_printer_busy(printer_id):
        # Moving the bed under a running or paused print destroys it. The
        # frontend already hides the control, but this route is reachable by
        # API key and by a tab opened before the print started.
        raise HTTPException(409, "Printer is busy – cannot jog while a job is on it")

    # One implementation for every axis — ``move_axis`` mirrors
    # ``DevAxis::Ctrl_Axis`` (the endstop sequence, the i3 flip, the choice
    # between g-code and ``xyz_ctrl``); the gap is translated into its arrow
    # value right beside it.
    if not client.move_nozzle_bed_gap(distance):
        raise HTTPException(500, "Failed to send bed-jog command")

    return {"success": True, "message": f"Bed jog {distance:+.1f} mm sent"}


@router.post("/{printer_id}/jog")
async def jog_axis(
    printer_id: int,
    axis: str = Query(..., description="Which axis: x | y | z | e"),
    distance: float = Query(
        ...,
        description=(
            "Signed millimetres in BambuStudio's arrow convention. On Z, negative moves the part that "
            "travels on Z up: the bed on CoreXY (closes the gap), the toolhead on A1 / A1 Mini / A2L "
            "(opens it) – the backend applies that flip, as BambuStudio does. For a model-independent "
            "nozzle-bed gap use /bed-jog. On E, negative retracts."
        ),
    ),
    extruder_index: int = Query(0, ge=0, le=1, description="E only: 0 = main, 1 = deputy"),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Move one axis by hand — BambuStudio's ``Ctrl_Axis``, gates included.

    ⚠️ **X and Y are refused when the printer is not homed; Z is not.** That
    asymmetry is BS's own and worth keeping straight: ``on_axis_ctrl_xy`` checks
    ``IsAxisAtHomeX/Y`` *before* moving and returns without publishing, while the
    Z handlers call ``Ctrl_Axis`` first and only then pop a recenter dialog — the
    move has already gone. So refusing X/Y here is parity, and the stricter
    not-homed modal the frontend puts in front of Z remains our own deliberate
    divergence (an HTTP surface reachable from another room is not a desktop
    window in front of the machine).

    ⚠️ **The extruder is refused below 170 °C.** BS's own threshold; cold
    extrusion grinds a flat onto the filament and packs the gear teeth.
    """
    axis = axis.lower()
    if axis not in ("x", "y", "z", "e"):
        raise HTTPException(400, "axis must be one of: x, y, z, e")
    if distance == 0 or abs(distance) > 200:
        raise HTTPException(400, "Distance must be non-zero and <= 200 mm")

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    if is_printer_busy(printer_id):
        # Moving anything under a running or paused print destroys it. The
        # frontend hides the controls, but this route is reachable by API key
        # and by a tab opened before the print started.
        raise HTTPException(409, "Printer is busy – cannot move an axis while a job is on it")

    if axis in ("x", "y") and not client.state.axis_at_home.get(axis, True):
        raise HTTPException(409, f"{axis.upper()} axis is not homed – run Auto Home first")

    if axis == "e":
        if extruder_index == 1 and not client._is_dual_nozzle:
            raise HTTPException(400, "This printer has only one extruder")
        temps = client.state.temperatures or {}
        current = temps.get("nozzle_2" if extruder_index == 1 else "nozzle")
        if current is None or current < EXTRUDER_MIN_TEMP_C:
            raise HTTPException(
                409,
                f"Nozzle is below {EXTRUDER_MIN_TEMP_C:.0f} °C – heat it before moving filament",
            )
        if not client.extruder_control(distance, extruder_index):
            raise HTTPException(500, "Failed to send extruder command")
        return {"success": True, "axis": axis, "distance": distance, "extruder_index": extruder_index}

    if not client.move_axis(axis.upper(), distance):
        raise HTTPException(500, f"Failed to move {axis.upper()} axis")

    return {"success": True, "axis": axis, "distance": distance}


def _timelapse_target(capability: dict, state: object, requested: str | None) -> str:
    """The medium these two endpoints act on: what was picked, or the default.

    Kept beside them because both must reach the same answer — one asks the
    printer about free space and the other deletes a file, and pointing those
    at different media would be worse than pointing both at the wrong one.
    """
    from backend.app.utils.timelapse import SDCARD_NONE, resolve_storage

    resolved = resolve_storage(
        requested=requested,
        supports_internal_timelapse=bool(capability.get("supports_internal")),
        sdcard_state=int(getattr(state, "sdcard_state", SDCARD_NONE) or 0),
    )
    return resolved or str(capability.get("storage") or "internal")


@router.post("/{printer_id}/timelapse/check-storage")
async def check_timelapse_storage(
    printer_id: int,
    total_layer: int = Query(..., ge=1, description="Layer count of the print about to start"),
    storage: TimelapseStorage | None = Query(None, description="Medium the operator picked"),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Ask the printer whether there is room for this print's timelapse.

    ⚠️ **The answer does not come back in a reply.** BambuStudio's
    ``ipcam_get_media_info`` is a nudge — the printer republishes
    ``device.cam.tl_*_free_kb`` in its status, which is where the figure is read
    from. So this returns the capability as currently known and the caller
    re-reads the status a moment later, rather than pretending to be a query.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    capability = timelapse_capability_for(printer.model, client.state)
    target = _timelapse_target(capability, client.state, storage)
    if not client.check_timelapse_storage(target, total_layer):
        raise HTTPException(500, "Failed to ask the printer about timelapse storage")

    return {"success": True, **capability, "storage": target}


@router.post("/{printer_id}/timelapse/delete-oldest")
async def delete_oldest_timelapse(
    printer_id: int,
    total_layer: int = Query(..., ge=1, description="Layer count of the print about to start"),
    storage: TimelapseStorage | None = Query(None, description="Medium the operator picked"),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Drop the oldest recording to make room — the "Confirm & Print" branch of
    BambuStudio's low-storage dialog.

    ⚠️ Deletes a file on the printer, and the printer chooses which one. Offered
    only where the machine has internal timelapse storage, because that is the
    only place this manages.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    capability = timelapse_capability_for(printer.model, client.state)
    if not capability.get("supports_internal"):
        raise HTTPException(409, "This printer has no internal timelapse storage to manage")

    # ⚠️ This deletes somebody's recording, so the medium had better be the one
    # they were told about. Before the picker existed this used the computed
    # default, which on any machine with internal storage was always
    # "internal" — so an operator freeing space for a print destined for the
    # card had the oldest eMMC video dropped instead, and the card stayed full.
    # The printer picks the file itself, so this is a bulk deletion: only on a
    # printer freshly observed idle with no print about to start (G10 B).
    from backend.app.services import printer_file_guard

    _refuse_wide_delete(printer_file_guard.wide_refusal(printer_id))

    target = _timelapse_target(capability, client.state, storage)
    if not client.delete_oldest_timelapse(target, total_layer):
        raise HTTPException(500, "Failed to delete the oldest timelapse")

    return {"success": True, "storage": target}


@router.post("/{printer_id}/disable-steppers")
async def disable_steppers(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Release the motors so the toolhead can be pushed by hand (``M84``).

    ⚠️ Releasing Z drops whatever the axis was holding. On a bed-on-Z machine
    that is the bed; on a bed-slinger it is the toolhead. Refused during a print
    for the same reason a jog is.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    if is_printer_busy(printer_id):
        raise HTTPException(409, "Printer is busy – cannot release the motors while a job is on it")

    if not client.disable_steppers():
        raise HTTPException(500, "Failed to release the motors")

    return {"success": True}


@router.post("/{printer_id}/home-axes")
async def home_axes(
    printer_id: int,
    axes: str = Query(
        "all",
        description=(
            "Legacy; accepted values are 'z' | 'xy' | 'all'. Always runs the "
            "printer's full auto-home sequence – see below."
        ),
    ),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Run the printer's full auto-home sequence via bare ``G28``.

    Bambu printers (H2C / H2D / H2S / X1 family) home the Z axis by moving
    the BED UP toward an endstop at the top of travel. If the toolhead is
    not already parked out of the way, a bare ``G28 Z`` will crash the bed
    into the toolhead — upstream #1052 reported exactly that on H2C: the
    bed rose without stopping because ``G28 Z`` skipped the toolhead-park
    step that a full ``G28`` runs first.

    The endpoint therefore ignores the ``axes`` argument and always sends
    a bare ``G28``, which the firmware expands into a safe multi-step
    sequence (park toolhead → home XY → home Z). The argument is kept
    only for backward-compat with existing clients; sending an invalid
    value still returns 400 so typos surface instead of silently proceeding.
    """
    axes = axes.lower()
    if axes not in ("z", "xy", "all"):
        raise HTTPException(400, "axes must be 'z', 'xy', or 'all'")

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    if is_printer_busy(printer_id):
        # ⚠️ We are STRICTER than BambuStudio here, deliberately.
        #
        # BS does not refuse a mid-print home — it degrades one
        # (``DevAxis::Ctrl_GoHome``):
        #
        #     is_in_printing() ? publish_gcode("G28 X\n") : publish_gcode("G28 \n")
        #
        # Homing X alone is safe mid-print because the bed never moves. This
        # endpoint has no such mode: it always sends a bare ``G28`` on purpose
        # (see the docstring — ``G28 Z`` skipped the toolhead park and drove the
        # bed into the head on H2C, #1052), and a bare G28 mid-print parks the
        # toolhead and re-homes every axis under a running job.
        #
        # So the honest answer is a refusal, not a degraded command we do not
        # implement. An X-only mid-print home would be a new capability, not a
        # guard, and belongs with the rest of the motion work.
        raise HTTPException(409, "Printer is busy – cannot home while a job is on it")

    if not client.status_received_at or client.is_stale() or client.state.state not in ("IDLE", "FINISH", "FAILED"):
        raise HTTPException(409, "Fresh idle printer status is required for homing")

    if not client.send_gcode("G28"):
        raise HTTPException(500, "Failed to send home command")

    return {"success": True, "message": "Full auto-home sequence sent"}


@router.post("/{printer_id}/chamber-light")
async def set_chamber_light(
    printer_id: int,
    on: bool = Query(..., description="True to turn on, False to turn off"),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Turn the chamber light on or off."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    success = client.set_chamber_light(on)
    if not success:
        raise HTTPException(500, "Failed to control chamber light")
    # An explicit switch takes the light from the camera's lease — also when it changes nothing ("on" for a
    # light the lease lit), which no report from the printer would tell it.
    from backend.app.services import camera_light

    camera_light.note_operator_switch(printer_id)

    return {"success": True, "message": f"Chamber light {'on' if on else 'off'}"}


@router.post("/{printer_id}/panda-breath")
async def send_panda_breath_command(
    printer_id: int,
    body: PandaBreathCommand,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Change one setting of the Panda Breath bound to this printer (upstream #1466).

    The device is found by the printer's serial number, never by an id the
    caller sends, so a person reaches only the heater of a printer they may
    control. It answers on the broker without the printer, so the printer need
    not be connected.
    """
    changes = body.model_dump(exclude_none=True)
    if len(changes) != 1:
        raise HTTPException(400, "Send exactly one of work_on, mode or target_temp")

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    device = panda_breath_service.device_for_serial(printer.serial_number)
    if not device:
        raise HTTPException(404, "No Panda Breath is bound to this printer")

    key, value = next(iter(changes.items()))
    if key == "work_on":
        value = "ON" if value else "OFF"
    if not await panda_breath_service.send_command(device.device_id, key, value):
        raise HTTPException(503, "The MQTT broker is not connected")
    return {"success": True}


@router.post("/{printer_id}/fan-speed")
async def set_fan_speed(
    printer_id: int,
    part_id: int = Query(..., description="Airduct part id as reported in status.airduct_fans"),
    percent: int = Query(..., ge=0, le=100, description="Fan speed, 0-100 %"),
    confirm: bool = Query(False, description='Acknowledge the mid-print warning (BS "Change Anyway")'),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Set one airduct fan's speed.

    Addressed by the part id the status reports, not by a name. The same id is a
    different fan on different models — part 10 is the left auxiliary on a P2S
    and the right one on an X2D — so a name in the API would have to be resolved
    back to an id anyway, and the resolution differs per model. The client
    speaks whichever wire protocol this printer uses; see
    ``BambuMQTTClient.set_fan_speed``.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    # Refuse an id this printer never reported rather than sending it. The parts
    # list is the hardware inventory, so an unknown id is a fan that is not
    # fitted — and a command for it would be accepted and do nothing.
    if part_id not in airduct_parts_effective(client.state, printer.model):
        raise HTTPException(400, f"Printer does not report a fan with part id {part_id}")
    # Two different refusals, because they are two different situations for
    # whoever is looking: the mode holds this fan off, or the firmware is
    # driving it. Answering "forced off" for an auto fan would send someone
    # looking for a mode setting that is not the cause.
    _control = airduct_fan_control(client.state, part_id)
    if _control == FAN_OFF:
        raise HTTPException(409, "This fan is forced off by the current airduct mode")
    if _control != FAN_CTRL:
        raise HTTPException(409, "This fan is driven automatically in the current airduct mode")

    # BS warns before changing a fan mid-print — "Changing fan speed during
    # printing may affect print quality", with a "Change Anyway" button
    # (``FanOperate::check_printing_state``). It is a warning, not a refusal, so
    # this is overridable rather than absolute.
    #
    # It still has to live here and not only in the browser: a warning that
    # exists in one client is not a warning, and this endpoint is reachable by
    # API key and by a tab left open since before the print started — the same
    # reasoning as the shared busy guards.
    if not confirm and is_printer_busy(printer_id):
        raise HTTPException(409, "Changing fan speed during a print needs confirm=true")

    if not client.set_fan_speed(part_id, percent):
        raise HTTPException(500, "Failed to set fan speed")

    return {"success": True, "part_id": part_id, "percent": percent}


@router.post("/{printer_id}/temperature")
async def set_temperature(
    printer_id: int,
    part: str = Query(..., description="Which heater: nozzle | bed | chamber"),
    target: int = Query(..., ge=0, description="Target °C. 0 turns the heater off."),
    extruder_index: int = Query(0, ge=0, le=1, description="Nozzle only: 0 = main, 1 = deputy"),
    confirm_heating_switch: bool = Query(
        False,
        description=(
            "Chamber on a direct rack (H3C): the operator confirmed that a target at or above the "
            "switch threshold turns the air duct to heating (Bambu Studio's confirmation)."
        ),
    ),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Set one heater's target temperature.

    ⚠️ **Deliberately not guarded on "printing".** Every sibling control here
    asks for ``confirm`` mid-print, and this one must not: adjusting a nozzle or
    bed while a print runs is ordinary tuning, and BS gates none of the three on
    print state either. A guard copied from the fans would be an obstacle in
    front of the normal use.

    The bounds come from ``BambuMQTTClient.temperature_limits`` — the same
    answer the status snapshot publishes, so a client that bounds its input the
    way the status told it to can never be refused here.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    if part not in ("nozzle", "bed", "chamber"):
        raise HTTPException(400, "part must be one of: nozzle, bed, chamber")

    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    if part == "chamber" and not supports_chamber_heater(printer.model):
        # BS shows the chamber field read-only unless ``SupportChamberEdit()``.
        # A sensor is not a heater: X1C and P2S report a chamber temperature they
        # cannot change.
        raise HTTPException(409, "This printer has no controllable chamber heater")

    if (
        part == "chamber"
        and tray_layout_of(printer_id, printer_manager).direct_rack
        and isinstance(client.state.airduct_modes, dict)
        and client.state.airduct_modes
    ):
        # Bambu Studio's two chamber rules on a printer whose air duct it reads
        # (``StatusPanel::on_set_chamber_temp``, ``StatusPanel.cpp:5670-5716``): no
        # change while printing in cooling mode, and a target at or above the
        # switch threshold outside heating mode is confirmed first — the printer
        # then turns the duct to heating itself. BamDude never sends ``set_airduct``
        # here (owner, 2026-11-28: as Studio).
        printing = client.state.state in ("RUNNING", "PAUSE", "PREPARE", "SLICING")
        if printing and client.state.airduct_mode == 0:
            raise HTTPException(409, "Chamber temperature cannot be changed in cooling mode while printing.")
        from backend.app.utils.printer_configs import get_device_support_flags

        threshold = int(get_device_support_flags(printer.model).get("support_chamber_temp_switch_heating") or 40)
        if target >= threshold and client.state.airduct_mode != 1 and not confirm_heating_switch:
            raise HTTPException(
                409,
                {
                    "error": "chamber_switches_to_heating",
                    "message": (
                        f"If the chamber temperature exceeds {threshold}℃, the system will automatically "
                        f"switch to heating mode. Please confirm whether to switch."
                    ),
                    "threshold": threshold,
                },
            )

    if part == "nozzle":
        if extruder_index == 1 and not client._is_dual_nozzle:
            raise HTTPException(400, "This printer has only one nozzle")
        # ⚠️ Only a machine that reported the bit may refuse. An absent entry
        # means the machine cannot detect a hotend at all (A and P series), and
        # BS defaults it to installed for exactly that reason.
        if client.state.ext_has_nozzle.get(extruder_index) is False:
            raise HTTPException(409, "No hotend detected on this extruder")

    limits = client.temperature_limits()[part]
    if not is_within(target, limits):
        raise HTTPException(400, f"{part} target must be 0 (off) or between {limits[0]} and {limits[1]} °C")

    if part == "nozzle":
        sent = client.set_nozzle_temperature(target, extruder_index)
    elif part == "bed":
        sent = client.set_bed_temperature(target)
    else:
        sent = client.set_chamber_temperature(target)

    if not sent:
        raise HTTPException(500, f"Failed to set {part} temperature")

    return {"success": True, "part": part, "target": target, "limits": list(limits)}


@router.post("/{printer_id}/airduct-mode")
async def set_airduct_mode(
    printer_id: int,
    mode_id: int = Query(..., description="Air-duct mode id, as listed in status.airduct_modes"),
    submode: int = Query(-1, description='"Filter" sub-mode: 1 on, 0 off, -1 leave alone'),
    confirm: bool = Query(False, description="Acknowledge the mid-print filtration warning"),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Set the air-duct mode, and optionally its "Filter" sub-mode.

    ⚠️ **The mode and the sub-mode are governed differently, and copying one
    rule onto the other would be wrong in both directions.** BS
    (``FanControlPopupNew``):

    * changing the **mode** while printing is **refused outright** —
      ``on_mode_changed`` shows an OK-only dialog ("The selected material only
      supports the current fan mode, and it can't be changed during printing")
      and ``return``\\ s without publishing. There is no "anyway";
    * turning **filtration on** while printing is a **warning** with a "Change
      Anyway" button, because it costs cooling rather than contradicting the
      material. Turning it off is not warned about at all.

    So this endpoint has one absolute refusal and one overridable one, and
    ``confirm`` lifts only the second.
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    # Offer only what the printer listed. BS builds one button per entry in the
    # reported modeList rather than from the AIR_DUCT enum, so a mode that is
    # merely *named* in the protocol is not necessarily one this machine has.
    available = client.state.airduct_modes or {}
    if not available:
        raise HTTPException(409, "This printer does not report an air duct")
    if mode_id not in available:
        raise HTTPException(400, f"Printer does not offer air-duct mode {mode_id}")

    busy = is_printer_busy(printer_id)
    changing_mode = mode_id != client.state.airduct_mode
    if changing_mode and busy:
        raise HTTPException(409, "The air-duct mode cannot be changed while a print is running")

    if submode != -1:
        if not (client.state.print_option_support or {}).get("cooling_filter"):
            raise HTTPException(409, "This printer has no filtration sub-mode")
        # BS shows the toggle only on the cooling mode (``UpdatePartSubMode``),
        # so a sub-mode sent with any other one is a setting with nowhere to land.
        if mode_id != AIRDUCT_COOLING_FILT:
            raise HTTPException(409, "Filtration belongs to the cooling air-duct mode")
        # Only switching it ON is warned about — filtration redirects a fan away
        # from cooling. Switching it off gives cooling back and needs no ask.
        if submode == 1 and busy and not confirm:
            raise HTTPException(409, "Enabling filtration during a print needs confirm=true")

    if not client.set_airduct_mode(mode_id, submode):
        raise HTTPException(500, "Failed to set air-duct mode")

    return {"success": True, "mode_id": mode_id, "submode": submode}


@router.post("/{printer_id}/hms/clear")
async def clear_hms_errors(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Clear HMS/print errors on the printer."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    success = client.clear_hms_errors()
    if not success:
        raise HTTPException(500, "Failed to clear HMS errors")

    return {"success": True, "message": "HMS errors cleared"}


@router.post("/{printer_id}/hms/mute")
async def mute_hms_entry(
    printer_id: int,
    body: HmsMuteBody,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Hide one ``hms[]`` entry on this printer until the printer drops it.

    The firmware owns the stack — ``/hms/clear`` empties the ``print_error``
    register and nothing else, so an entry the printer keeps re-sending could
    not be answered at all (a P2S code Bambu ships with no text, 2026-09-04).
    The mute is per printer and per FULL code, persisted so a restart does not
    ask the same question again, and it expires by itself when the entry leaves
    the stack. See ``services/hms_mute``.
    """
    from backend.app.services.hms_mute import remember

    if await db.get(Printer, printer_id) is None:
        raise HTTPException(404, "Printer not found")
    full_code = body.full_code.upper()
    await remember(db, printer_id, full_code)
    await db.commit()
    printer_manager.apply_hms_mute(printer_id, full_code)
    return {"success": True}


@router.post("/{printer_id}/hms/unmute")
async def unmute_hms_entry(
    printer_id: int,
    body: HmsMuteBody,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Show a hidden ``hms[]`` entry again — the operator changed their mind."""
    from backend.app.services.hms_mute import forget

    if await db.get(Printer, printer_id) is None:
        raise HTTPException(404, "Printer not found")
    full_code = body.full_code.upper()
    await forget(db, printer_id, {full_code})
    await db.commit()
    printer_manager.apply_hms_unmute(printer_id, full_code)
    return {"success": True}


# Seconds the /hms/execute-action route waits for a printer status push before
# deciding the firmware silently rejected the command (Bambu ACKs the QoS-1
# publish at the broker but the printer can still drop a malformed HMS command).
HMS_ACTION_ACK_WAIT_SECONDS = 2.5


@router.post("/{printer_id}/hms/execute-action")
async def execute_hms_action(
    printer_id: int,
    body: HmsActionBody,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Execute an HMS action (resume / stop / ignore / …) on the printer."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled (same idiom as the clear route)
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    # Snapshot pre-state so we can verify the printer actually acted on the command.
    # publish() success is NOT printer-ack: Bambu's firmware silently rejects malformed
    # HMS commands at QoS 1 (the broker ACKs the publish, the printer drops it — #1830).
    #
    # We probe `_last_message_time` (bumped on every inbound MQTT push regardless of
    # payload) rather than a (gcode_state, hms_errors-length) diff. The old diff missed
    # the wrong-plate IGNORE_RESUME case (#1869) where the printer briefly resumes and
    # re-pauses with the same fault inside the 2.5s window: both fields round-trip to
    # their pre-publish values → false 502 even though the firmware fully ack'd. Every
    # accepted command triggers a pushall response within ~100-500ms, so a fresh inbound
    # message after the publish is the robust ack signal.
    pre_last_message = client._last_message_time

    success = client.execute_hms_action(body.print_error, body.action, body.job_id)
    if not success:
        raise HTTPException(400, "Failed to execute HMS action")

    # The dialog's Stop Printing is a person's stop: marked before the first
    # await below, so the printer's "failed" is read as "cancelled".
    from backend.app.services.print_control import mark_hms_action

    mark_hms_action(printer_id, body.action)

    if body.action in HMS_UI_ONLY_ACTIONS:
        # These publish nothing by design — the printer's own screen owns them.
        # Running the ack probe below would wait 2.5 s for a pushall that was
        # never provoked and then 502, reporting a transmission failure for
        # something that was never a transmission. Answering honestly instead:
        # handled here, nothing sent.
        return {"success": True, "sent_to_printer": False, "message": "Handled in the interface"}

    # Give the printer time to push a status update. execute_hms_action already publishes
    # a pushall after every command, so a fresh status should arrive within ~1s; 2.5s
    # covers slower firmware. Plain sleep is fine — paho's callback runs in its own thread.
    await asyncio.sleep(HMS_ACTION_ACK_WAIT_SECONDS)

    acked = client._last_message_time > pre_last_message
    if not acked:
        # Publish succeeded but the printer sent nothing back. Almost always firmware-side
        # silent rejection (err mismatch, command/state mismatch) or a dropped MQTT route.
        # 502 makes it visible at the UI instead of the 200-but-broken loop #1830 reported.
        raise HTTPException(502, "Printer did not acknowledge HMS action within 2.5s")

    return {"success": True, "message": "HMS action executed"}


@router.get("/{printer_id}/print/objects")
async def get_printable_objects(
    printer_id: int,
    reload: bool = False,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Get the list of printable objects for the current print.

    Returns a list of objects with id, name, position (if available), and skip status.
    Objects that have already been skipped are marked in the skipped_objects list.

    Args:
        reload: If True, reload objects from the archive file (useful after restart)
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    # Reload objects from 3MF if requested or no objects loaded
    if reload or not client.state.printable_objects:
        from backend.app.services.archive import extract_printable_objects_from_3mf, extract_skip_support_from_3mf

        # Prefer the already-downloaded archive 3MF on disk. This is what makes
        # skip-objects work for prints started from the slicer: no dispatcher run
        # populated ``printable_objects``, but the archive copy already exists.
        # Falls back to an FTP pull from the printer only when no usable archive
        # file is found (the old behaviour, which fails for many slicer prints).
        # Anchored on the firmware's subtask_id, which it mints per print: the
        # newest "printing" row could be a leftover whose completion was never
        # seen, lending its objects to another job. Without an id the archive is
        # not guessed at — the FTP fallback below asks the printer (upstream cfecfa36).
        running_subtask = str(getattr(client.state, "subtask_id", "") or "").strip()
        if not client.state.printable_objects and running_subtask not in ("", "0"):
            try:
                ar = (
                    (
                        await db.execute(
                            select(PrintArchive)
                            .where(
                                PrintArchive.printer_id == printer_id,
                                PrintArchive.status == "printing",
                                PrintArchive.subtask_id == running_subtask,
                                PrintArchive.file_path != "",
                            )
                            .order_by(PrintArchive.id.desc())
                        )
                    )
                    .scalars()
                    .first()
                )
                if ar and ar.file_path:
                    disk = settings.base_dir / ar.file_path
                    if disk.exists():
                        with open(disk, "rb") as f:
                            data = f.read()
                        objects, bbox_all, approximate = extract_printable_objects_from_3mf(
                            data, plate_number=ar.plate_index, include_positions=True, with_confidence=True
                        )
                        if objects:
                            client.state.printable_objects = objects
                            client.state.printable_objects_bbox_all = bbox_all
                            client.state.printable_objects_approximate = approximate
                            # Set the UI gate too — otherwise an MQTT reconnect (which
                            # swaps in a fresh client with empty state) repopulates objects
                            # here but leaves the Skip button dark until restart.
                            client.state.skip_objects_supported = extract_skip_support_from_3mf(data)
                            logger.info(
                                "Loaded %s objects from archive %s for printer %s (skip_objects_supported=%s)",
                                len(objects),
                                ar.id,
                                printer_id,
                                client.state.skip_objects_supported,
                            )
            except Exception as e:
                logger.debug("Archive object load failed: %s", e)

        # FTP fallback — only if the archive didn't yield objects.
        subtask_name = client.state.subtask_name if not client.state.printable_objects else None
        if subtask_name:
            from backend.app.services.bambu_ftp import download_file_try_paths_async

            # Build possible 3MF filenames (try both .gcode.3mf and .3mf)
            possible_filenames = []
            if subtask_name.endswith(".3mf"):
                possible_filenames.append(subtask_name)
            else:
                possible_filenames.append(f"{subtask_name}.gcode.3mf")
                possible_filenames.append(f"{subtask_name}.3mf")

            # A title with "&" can be reported entity-encoded; the card has the plain character.
            plain = unescape_markup(subtask_name)
            if plain != subtask_name:
                possible_filenames.extend([f"{sd_stem(plain)}.gcode.3mf", f"{sd_stem(plain)}.3mf"])

            # Also try with spaces converted to underscores (Bambu Studio may normalize filenames)
            if " " in subtask_name:
                normalized = subtask_name.replace(" ", "_")
                if normalized.endswith(".3mf"):
                    possible_filenames.append(normalized)
                else:
                    possible_filenames.append(f"{normalized}.gcode.3mf")
                    possible_filenames.append(f"{normalized}.3mf")

            # Download 3MF from printer
            temp_path = settings.archive_dir / "temp" / f"objects_{printer_id}_{possible_filenames[0]}"
            temp_path.parent.mkdir(parents=True, exist_ok=True)

            # Build list of all remote paths to try
            remote_paths = []
            for filename in possible_filenames:
                remote_paths.extend([f"/{filename}", f"/cache/{filename}", f"/model/{filename}"])

            try:
                downloaded = await download_file_try_paths_async(
                    printer.ip_address,
                    printer.access_code,
                    remote_paths,
                    temp_path,
                    printer_model=printer.model,
                )
                if downloaded and temp_path.exists():
                    with open(temp_path, "rb") as f:
                        data = f.read()
                    # Scoped to the printing plate (#2522) — see the archive-backed
                    # branch above, which already passes ar.plate_index. Without it
                    # this fallback hands back plate 1's ids for whatever plate is
                    # actually running.
                    objects, bbox_all, approximate = extract_printable_objects_from_3mf(
                        data,
                        plate_number=resolve_plate_id(client.state),
                        include_positions=True,
                        with_confidence=True,
                    )
                    if objects:
                        client.state.printable_objects = objects
                        client.state.printable_objects_bbox_all = bbox_all
                        client.state.printable_objects_approximate = approximate
                        client.state.skip_objects_supported = extract_skip_support_from_3mf(data)
                        logger.info(
                            "Reloaded %s objects for printer %s (skip_objects_supported=%s)",
                            len(objects),
                            printer_id,
                            client.state.skip_objects_supported,
                        )
            except Exception as e:
                logger.debug("Failed to reload objects from printer: %s", e)
            finally:
                if temp_path.exists():
                    temp_path.unlink()

    # Return objects with their skip status and position data
    objects = []
    for obj_id, obj_data in client.state.printable_objects.items():
        # Handle both old format (string name) and new format (dict with name, x, y)
        if isinstance(obj_data, dict):
            obj_entry = {
                "id": obj_id,
                "name": obj_data.get("name", f"Object {obj_id}"),
                "x": obj_data.get("x"),
                "y": obj_data.get("y"),
                # norm=True → x/y are normalized image-space (0..1) from the pick PNG;
                # the frontend overlays them directly. False → x/y are mm (bbox center),
                # mapped via bbox_all.
                "norm": obj_data.get("norm", False),
                "skipped": obj_id in client.state.skipped_objects,
            }
        else:
            # Legacy format: obj_data is just the name string
            obj_entry = {
                "id": obj_id,
                "name": obj_data,
                "x": None,
                "y": None,
                "norm": False,
                "skipped": obj_id in client.state.skipped_objects,
            }
        objects.append(obj_entry)

    # Marker placement is computed HERE, once, and both consumers read it: the
    # web overlay and the image the Telegram bot draws. It used to live in
    # TypeScript, which was fine while the browser was the only consumer.
    #
    # ⚠️ Two copies were rejected deliberately. A marker that drifts from the
    # plate points confidently at the wrong part, and what the operator does
    # next — skip it — cannot be undone.
    from backend.app.services.plate_markers import marker_position

    bbox_all = getattr(client.state, "printable_objects_bbox_all", None)
    for index, entry in enumerate(objects):
        entry["marker"] = marker_position(entry, index, len(objects), bbox_all)

    return {
        "objects": objects,
        "total": len(objects),
        "skipped_count": len(client.state.skipped_objects),
        "is_printing": client.state.state in ("RUNNING", "PAUSE"),
        # Still served: the frontend uses it for the plate outline, and it is
        # the input the markers above were derived from.
        "bbox_all": bbox_all,
        # True when not one object could be located in the pick PNG, so every
        # marker the dialog draws came from the grid fallback rather than the
        # plate. Lets the UI say so instead of implying precision it lacks.
        "positions_approximate": getattr(client.state, "printable_objects_approximate", False),
    }


@router.post("/{printer_id}/print/skip-objects")
async def skip_objects(
    printer_id: int,
    object_ids: list[int],
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Skip specific objects during the current print.

    Args:
        object_ids: List of object identify_id values to skip
    """
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    if not object_ids:
        raise HTTPException(400, "No object IDs provided")

    # Both halves of BS's gate, neither of which was on the server. BS needs
    # ``is_support_partskip`` (``fun`` bit 49 — the printer can do it) AND
    # ``is_model_support_partskip`` (the sliced plate labelled its objects, so
    # the g-code has markers to skip by). The second was enforced in the UI
    # only, and the first was not decoded at all — so the endpoint published a
    # skip to any connected printer for any plate, and firmware's answer to
    # that is silence.
    #
    # Read from ``print_option_support`` rather than ``compute_printer_supports``
    # on purpose: that dict distinguishes "reported False" from "not reported
    # yet", and only the first is a refusal. A printer we have not heard the
    # ``fun`` word from keeps working, as it did before this guard existed.
    if (getattr(client.state, "print_option_support", None) or {}).get("partskip") is False:
        raise HTTPException(409, "This printer does not support skipping objects")
    if not client.state.skip_objects_supported:
        raise HTTPException(409, "This plate was not sliced with object labels, so its parts cannot be skipped")

    # Validate object IDs exist in printable_objects
    invalid_ids = [oid for oid in object_ids if oid not in client.state.printable_objects]
    if invalid_ids:
        raise HTTPException(400, f"Invalid object IDs: {invalid_ids}")

    success = client.skip_objects(object_ids)
    if not success:
        raise HTTPException(500, "Failed to skip objects")

    # Get names of skipped objects for response (handle both old and new format)
    skipped_names = []
    for oid in object_ids:
        obj_data = client.state.printable_objects.get(oid, str(oid))
        if isinstance(obj_data, dict):
            skipped_names.append(obj_data.get("name", str(oid)))
        else:
            skipped_names.append(obj_data)

    return {
        "success": True,
        "message": f"Skipped {len(object_ids)} object(s): {', '.join(skipped_names)}",
        "skipped_objects": object_ids,
    }


# =============================================================================
# AMS Control Endpoints
# =============================================================================


@router.post("/{printer_id}/ams/{ams_id}/slot/{slot_id}/refresh")
async def refresh_ams_slot(
    printer_id: int,
    ams_id: int,
    slot_id: int,
    _=RequirePermission(Permission.PRINTERS_AMS_RFID),
    db: AsyncSession = Depends(get_db),
):
    """Re-read RFID for an AMS slot (triggers filament info refresh)."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    # re-Connect MQTT if stalled
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")
    _refuse_direct_rack_action(client, ams_id, slot_id, "read")

    success, message = client.ams_refresh_tray(ams_id, slot_id)
    if not success:
        raise HTTPException(400, message)

    # The printer's own verdict (silence counts as accepted). A refusal is
    # reported, with the printer's reason, and schedules no PA re-apply: the
    # slot did not change (upstream 1cc4bae5d).
    accepted, reason = await client.await_rfid_refresh(ams_id, slot_id)
    if not accepted:
        logger.warning("Printer %s refused the RFID re-read of AMS %s slot %s: %s", printer_id, ams_id, slot_id, reason)
        if reason:
            raise HTTPException(400, f"The printer refused to re-read the RFID tag: {reason}")
        raise HTTPException(400, "The printer refused to re-read the RFID tag")

    # After a delay (the RFID re-read takes a few seconds): the spool's own preset over the
    # tag's profile (C33, upstream #3514), else the PA profile alone.
    spawn_background_task(
        _apply_pa_after_refresh(printer_id, ams_id, slot_id),
        name=f"apply-pa-refresh-{printer_id}",
    )

    return {"success": True, "message": message}


_LOAD_TRAY_ID_ERROR = (
    "tray_id must be 0..15 (AMS slot), 24..27 (A2L AMS-Lite), 128..135 (AMS-HT), 254 (external / Ext-L), or 255 (Ext-R)"
)


def _refuse_direct_rack_action(client, ams_id: int, tray_id: int, action: str) -> None:
    """A direct rack (H3C, P3C): refuse a load / unload / RFID read the slot cannot take now.

    The verdict is ``services/direct_rack_actions`` — Bambu Studio's per-tray
    rule, the same one the printer status carries — answered as
    ``{"error": code, "message": Studio's sentence}``. A slot the rack does not
    reach is 422. Every other printer passes through untouched.
    """
    from backend.app.services import direct_rack_actions
    from backend.app.utils.tray_ids import as_layout

    layout = as_layout(client.tray_layout())
    if not layout.direct_rack:
        return
    if not layout.accepts_slot(ams_id, tray_id):
        raise direct_rack_actions.refusal("no_slot", 422)
    verdict = direct_rack_actions.actions_of(client).get(layout.global_tray_id(ams_id, tray_id))
    if verdict is None:
        raise direct_rack_actions.refusal("no_slot", 422)
    code = {"load": verdict.load_refusal, "unload": verdict.unload_refusal, "read": verdict.read_refusal}[action]
    if code is not None:
        raise direct_rack_actions.refusal(code)


def _refuse_slot_outside_layout(printer_id: int, ams_id: int, tray_id: int) -> None:
    """422 for a slot a direct rack does not have (a P3C's input 247), as the assignment doors answer."""
    layout = tray_layout_of(printer_id, printer_manager)
    if layout.direct_rack and not layout.accepts_slot(ams_id, tray_id):
        raise HTTPException(422, "This printer has no such slot")


def _is_valid_load_tray_id(tray_id: int) -> bool:
    """Whether ``tray_id`` names a slot the load/unload commands can address.

    24-27 are the A2L AMS-Lite slots (normalised unit 6). An AMS-HT holds
    one tray, numbered by its unit id 128-135 — as ``tray_now`` reports it.
    """
    return tray_id in range(16) or tray_id in range(24, 28) or tray_id in range(128, 136) or tray_id in (254, 255)


@router.post("/{printer_id}/ams/load")
async def ams_load_filament(
    printer_id: int,
    tray_id: int = Query(
        ...,
        description=(
            "0..15 = AMS slot; 24..27 = A2L AMS-Lite; 128..135 = AMS-HT (its unit id); "
            "254 = ext spool / Ext-L; 255 = Ext-R (H2D)"
        ),
    ),
    extruder_id: int | None = Query(
        None,
        ge=0,
        le=1,
        description=(
            "Hotend to feed: 0 = right/main, 1 = left/deputy. Required for an AMS slot on a printer "
            "with a Filament Track Switch, refused on every other printer – as in BambuStudio, "
            "which sends the field only with a switch fitted."
        ),
    ),
    confirm_hot_chamber: bool = Query(
        False,
        description=(
            "A direct rack (H3C, P3C): load although the chamber is near the filament's softening "
            'temperature – Bambu Studio\'s "Continue loading", sent with temper_check false.'
        ),
    ),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Load filament from a specific AMS tray (#891 — surface the existing
    `ams_change_filament` MQTT primitive as a granular HTTP route).

    `tray_id` semantics match `BambuMQTTClient.ams_load_filament`: 0..15 for
    AMS slots, 254 for external spool / left extruder on H2D, 255 for the
    right extruder on H2D dual-nozzle. The printer no-ops gracefully if the
    target slot is empty (matches BambuStudio's UX).

    With a Filament Track Switch the firmware cannot tell which hotend an AMS
    slot should feed and drops a command that does not say (upstream 9500c046),
    so the refusals BambuStudio makes in its dialog are made here, where every
    caller meets them: a switch not yet set up (``DevFilaSwitch::IsReady``), a
    switch whose presence is not yet confirmed after a reconnect, and a load
    that names no hotend.

    A direct rack (H3C, P3C) loads as Bambu Studio does there
    (``_load_on_direct_rack``): the tray decides the PrintTool, no hotend is named.
    """
    if tray_layout_of(printer_id, printer_manager).direct_rack:
        return await _load_on_direct_rack(printer_id, tray_id, extruder_id, confirm_hot_chamber, db)
    if not _is_valid_load_tray_id(tray_id):
        raise HTTPException(400, _LOAD_TRAY_ID_ERROR)

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    state = client.state
    switch_installed = bool(state.fila_switch and state.fila_switch.installed)
    if tray_id not in (254, 255):
        if state.fts_pending_confirmation is True:
            raise HTTPException(
                409, "Waiting for the printer to confirm whether the Filament Track Switch is still connected"
            )
        if switch_installed and not switch_ready(state):
            raise HTTPException(
                409, "The Filament Track Switch is not set up yet. Assign every AMS to an inlet on the printer"
            )
        if switch_installed and extruder_id is None:
            raise HTTPException(
                400, "Choose which hotend to feed: a Filament Track Switch can route the slot to either"
            )
    if extruder_id is not None and not switch_installed:
        raise HTTPException(400, "A hotend can be chosen only on a printer with a Filament Track Switch")

    if not client.ams_load_filament(tray_id, extruder_id=extruder_id):
        raise HTTPException(400, "Failed to send load command")

    return {"success": True, "tray_id": tray_id}


async def _connected_client(printer_id: int, db: AsyncSession):
    """The printer's live client after a fresh-connection check (the load / unload doors' preamble)."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")
    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")
    client = printer_manager.get_client(printer_id)
    if not client or not client.state.connected:
        raise HTTPException(400, "Printer not connected")
    return client


async def _load_on_direct_rack(
    printer_id: int, tray_id: int, extruder_id: int | None, confirm_hot_chamber: bool, db: AsyncSession
):
    """A direct rack's load — Bambu Studio's ``AFH/PageFilament.cpp`` / ``ConnectedSlots`` path.

    The slot's verdict (``direct_rack_actions``) first; then BS62's chamber
    check (``check_chamber_soft_temp``): with the chamber at or above the
    filament's vitrification temperature − 5 (43 for a filament without its
    preset) the load is refused until the operator confirms, and the confirmed
    command carries ``temper_check: false``. No Filament Track Switch exists on
    a direct rack, and no hotend is named — the tray decides the PrintTool.
    """
    from backend.app.services import filament_dev_params

    if extruder_id not in (None, 0):
        raise HTTPException(422, "A direct rack names no hotend in a load: the slot decides the PrintTool")
    client = await _connected_client(printer_id, db)
    layout = client.tray_layout()
    ams_id, slot = layout.slot_key(tray_id)
    _refuse_direct_rack_action(client, ams_id, slot, "load")
    if not confirm_hot_chamber:
        chamber = client.state.temperatures.get("chamber")
        limit = filament_dev_params.chamber_limit(_tray_filament_id(client, tray_id))
        if isinstance(chamber, (int, float)) and int(chamber) >= limit:
            raise HTTPException(
                409,
                {
                    "error": "chamber_too_hot_for_load",
                    "message": (
                        f"The chamber temperature is too high, which may cause the filament to soften. "
                        f"Please wait until the chamber temperature drops below {limit}℃. "
                        f"You may open the front door or enable fans to cool down."
                    ),
                    "limit": limit,
                },
            )
    if not client.ams_load_filament(tray_id, temper_check=not confirm_hot_chamber):
        raise HTTPException(400, "Failed to send load command")
    return {"success": True, "tray_id": tray_id}


def _tray_filament_id(client, tray_id: int) -> str | None:
    """The filament id (``tray_info_idx``) a tray reports, from the live feed telemetry."""
    telemetry = getattr(client.state, "feed_telemetry", None)
    if telemetry is None:
        return None
    layout = client.tray_layout()
    if layout.is_external(tray_id):
        tray = telemetry.external.get(tray_id) or {}
    else:
        unit, slot = layout.slot_key(tray_id)
        tray = next(
            (t for t in (telemetry.units.get(unit) or {}).get("tray", []) or [] if str(t.get("id")) == str(slot)),
            {},
        )
    return str(tray.get("tray_info_idx") or "") or None


@router.post("/{printer_id}/ams/unload")
async def ams_unload_filament(
    printer_id: int,
    tray_id: int | None = Query(
        None,
        description=(
            "Slot to unload, same encoding as the load route. On a dual-nozzle printer it says which "
            "hotend to unload – the printer's single tray_now names only one of two loaded hotends. "
            "Omit to unload whatever tray_now names."
        ),
    ),
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Unload filament — from the slot named, or the currently loaded one (#891).

    Without ``tray_id`` the source AMS comes from ``tray_now``; with it, from
    the slot, and on a dual-nozzle printer only a slot some hotend is fed from
    is unloaded (BambuStudio ``StatusPanel::on_ams_unload``; upstream 9500c046).
    Nozzle temperature is derived from `state.temperatures` with a PLA-safe
    fallback when the nozzle is cold.
    """
    if tray_layout_of(printer_id, printer_manager).direct_rack:
        # A direct rack (H3C, P3C): the slot named, or without one the slot the toolhead
        # holds (upstream's door — Studio has none), unloaded in Studio's shape.
        client = await _connected_client(printer_id, db)
        layout = client.tray_layout()
        source = tray_id if tray_id is not None else client.direct_rack_source_now()
        if source is None:
            raise HTTPException(409, "No hotend is loaded from that slot")
        _refuse_direct_rack_action(client, *layout.slot_key(source), "unload")
        if not client.ams_unload_filament(source):
            raise HTTPException(400, "Failed to send unload command")
        return {"success": True}
    if tray_id is not None and not _is_valid_load_tray_id(tray_id):
        raise HTTPException(400, _LOAD_TRAY_ID_ERROR)

    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    if not await printer_manager.ensure_fresh_connection_for_printer(printer):
        raise HTTPException(500, "Can`t re-connect printer MQTT")

    client = printer_manager.get_client(printer_id)
    if not client:
        raise HTTPException(400, "Printer not connected")

    if not client.state.connected:
        raise HTTPException(400, "Printer not connected")

    if not client.ams_unload_filament(tray_id):
        # Connected, so a named slot refused means no hotend holds it — a no-op
        # the operator can act on, not a fault.
        if tray_id is not None:
            raise HTTPException(409, "No hotend is loaded from that slot")
        raise HTTPException(400, "Failed to send unload command")

    return {"success": True}


@router.post("/{printer_id}/ams/unload-all")
async def ams_unload_all(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Unload every loaded hotend of a direct rack (H3C, P3C) at once – Bambu Studio's Unload (upstream #3531, #3737).

    The trays are the ones Studio's batch Unload lets the operator pick, asked
    of the same verdict the slot buttons show (``direct_rack_actions.unload_all``),
    sent as one ``multi_slot_ams_change_filament``. The printer unloads them one
    after another and then asks for the filament to be pulled out by hand.
    """
    from backend.app.services import direct_rack_actions

    if not tray_layout_of(printer_id, printer_manager).direct_rack:
        raise HTTPException(422, "Unload all is only for a printer with a hotend rack")
    client = await _connected_client(printer_id, db)
    trays, code = direct_rack_actions.unload_all(client)
    if code is not None:
        raise direct_rack_actions.refusal(code)
    if not client.rack_unload_trays(trays):
        raise HTTPException(400, "Failed to send unload command")
    return {"success": True, "trays": trays}


@router.post("/{printer_id}/ams/{ams_id}/read-all")
async def read_all_ams_rfid(
    printer_id: int,
    ams_id: int,
    _=RequirePermission(Permission.PRINTERS_AMS_RFID),
    db: AsyncSession = Depends(get_db),
):
    """P3C "Read all": every AMS 3P slot's tag (``ams_get_slots_rfid {ams_id, mode 1}``, BS62).

    Studio offers it only on a type-B rack and refuses it only while upgrading
    (BS62 ``AFH/PageFilament.cpp:349-362``: "Cannot read all while upgrading").
    """
    from backend.app.services.bambu_mqtt import UPGRADING_STATUSES
    from backend.app.utils.tray_ids import AmsType

    client = await _connected_client(printer_id, db)
    if client.tray_layout().ams_type(ams_id) != AmsType.ZMULTI_B:
        raise HTTPException(422, "Read all is offered only for an AMS 3P")
    if client.state.firmware_upgrade_status in UPGRADING_STATUSES:
        raise HTTPException(409, "Cannot read all while upgrading")
    if not client.ams_read_all_rfid(ams_id):
        raise HTTPException(400, "Failed to send the read command")
    return {"success": True}


@router.post("/{printer_id}/ams/filament-change/{action}")
async def control_filament_change(
    printer_id: int,
    action: Literal["retry", "stop"],
    _=RequirePermission(Permission.PRINTERS_CONTROL),
    db: AsyncSession = Depends(get_db),
):
    """Retry or stop a direct rack's running filament change — Bambu Studio's two buttons.

    Retry is ``ams_control resume`` and only while the change is abnormal;
    Stop is ``ams_control abort`` and refused while printing or calibrating
    (``AFH/PageFilament.cpp:457-474``, ``BuilderFilamentChangeStatus.cpp``).
    """
    client = await _connected_client(printer_id, db)
    if not client.tray_layout().direct_rack:
        raise HTTPException(422, "Retry and stop of a filament change are for H3C and P3C printers")
    change = client.filament_change()
    if not change.active:
        raise HTTPException(409, "No filament change is running")
    if action == "retry":
        if not change.abnormal:
            raise HTTPException(409, "The filament change can be retried only after it stopped with an error")
        sent = client.ams_control("resume")
    else:
        if client.busy_on_other_job() and client.state.state in ("RUNNING", "PAUSE", "PREPARE", "SLICING"):
            raise HTTPException(409, "Cannot stop filament change while printing or calibrating")
        if client.state.extrusion_cali_status == "running":
            raise HTTPException(409, "Cannot stop filament change while printing or calibrating")
        sent = client.ams_control("abort")
    if not sent:
        raise HTTPException(400, "Failed to send the command")
    return {"success": True}


def _slot_tray(state, ams_id: int, slot_id: int) -> dict | None:
    """The slot's live tray; an external input's (255, index) too: an H3C's reads tags (upstream #3992)."""
    from backend.app.api.routes.inventory import _find_tray_in_ams_data
    from backend.app.services.spool_tag_matcher import external_unit

    units = state.raw_data.get("ams")
    if isinstance(units, dict):
        units = units.get("ams")
    units = units if isinstance(units, list) else []
    return _find_tray_in_ams_data([*units, external_unit(state.raw_data)], ams_id, slot_id)


async def _spoolman_spool_of_slot(
    db: AsyncSession, client, printer_id: int, ams_id: int, slot_id: int, tray: dict
) -> dict | None:
    """The Spoolman spool whose reel the slot reads: its row's, else the one the tag names.

    A row is confirmed first (m266): another spool under its number, a gone or an archived one, or a slot that
    reads another reel is no binding to send from; one from before m266 adopts the stamp. The automatic AMS pass
    goes by the tag and writes no row, so a slot without a row that holds has the spool that pass found.
    """
    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
    from backend.app.services import spoolman_spool_identity as identity
    from backend.app.services.spoolman import SpoolmanNotFoundError
    from backend.app.services.spoolman_pending_config import reads_another_reel

    bound = (
        await db.execute(
            select(SpoolmanSlotAssignment.spoolman_spool_id, SpoolmanSlotAssignment.spool_registered).where(
                SpoolmanSlotAssignment.printer_id == printer_id,
                SpoolmanSlotAssignment.ams_id == ams_id,
                SpoolmanSlotAssignment.tray_id == slot_id,
            )
        )
    ).one_or_none()
    await db.commit()  # no read transaction is carried into the network read
    if bound is not None:
        number, stored = bound
        try:
            spool = await client.get_spool(number)
        except SpoolmanNotFoundError:
            spool = None
        judged = identity.verdict(stored, spool)
        if (
            judged not in (identity.OTHER, identity.GONE)
            and not spool.get("archived")
            and not reads_another_reel(tray, spool)
        ):
            if judged == identity.UNKNOWN:
                await identity.adopt(db, number, identity.stamp_of(spool))
                await db.commit()
            return spool
    reel = client.parse_ams_tray(ams_id, tray)
    return await client.find_spool_of_tray(reel, await client.get_spools()) if reel is not None else None


async def _apply_tag_preset_after_refresh(printer_id: int, ams_id: int, slot_id: int) -> bool:
    """The spool's own preset over the tag's profile after a Re-read RFID (C33, upstream #3514).

    Decided although the slot's filament id may not have changed: the spool can have been
    given its preset while the slot was already on the tag's profile. A re-read still running
    when this looks is decided by the AMS report that brings the tag's profile back
    (``services/tag_preset``). Under the printer's assignment lock, as every AMS-report caller
    of the check. With Spoolman the spool is :func:`_spoolman_spool_of_slot`'s. The second send
    of a preset the printer refused goes this way too (``main._retry_unconfirmed_tag_preset``).
    Returns True when the preset went out (its K-profile with it). Never raises.
    """
    try:
        from backend.app.api.routes.settings import get_setting
        from backend.app.core.database import async_session
        from backend.app.main import _get_ams_assignment_lock
        from backend.app.models.spool import Spool
        from backend.app.models.spool_assignment import SpoolAssignment as SA
        from backend.app.services import tag_preset
        from backend.app.services.spool_tag_matcher import is_bambu_tag
        from backend.app.services.spoolman import get_spoolman_client

        state = printer_manager.get_status(printer_id)
        if not state or not state.raw_data:
            return False
        tray = _slot_tray(state, ams_id, slot_id)
        if not tray or not tray.get("tray_type") or not tray.get("tray_info_idx"):
            return False
        if not is_bambu_tag(tray.get("tag_uid", ""), tray.get("tray_uuid", ""), tray.get("tray_info_idx", "")):
            return False

        async with _get_ams_assignment_lock(printer_id), async_session() as db:
            if (await get_setting(db, "spoolman_enabled") or "").lower() == "true":
                client = await get_spoolman_client()
                if client is None:
                    return False
                spoolman_spool = await _spoolman_spool_of_slot(db, client, printer_id, ams_id, slot_id, tray)
                if spoolman_spool is None:
                    return False
                return await tag_preset.apply_spoolman_spool_preset(
                    db,
                    printer_id=printer_id,
                    ams_id=ams_id,
                    tray_id=slot_id,
                    spoolman_spool=spoolman_spool,
                    current_tray_info_idx=str(tray.get("tray_info_idx") or ""),
                    new_load=False,
                    tag_read=True,
                )
            assignment = (
                await db.execute(
                    select(SA)
                    .options(selectinload(SA.spool).selectinload(Spool.k_profiles))
                    .where(SA.printer_id == printer_id, SA.ams_id == ams_id, SA.tray_id == slot_id)
                )
            ).scalar_one_or_none()
            if assignment is None or assignment.spool is None:
                return False
            return await tag_preset.apply_internal_spool_preset(
                db,
                printer_id=printer_id,
                ams_id=ams_id,
                tray_id=slot_id,
                spool=assignment.spool,
                current_tray=tray,
                new_load=False,
                owner_identity=assignment.preset_owner_identity,
                tag_read=True,
            )
    except Exception as e:  # noqa: BLE001 — the PA re-apply still runs
        logger.warning("Spool preset not applied after RFID re-read on AMS%d-T%d: %s", ams_id, slot_id, e)
        return False


async def _apply_pa_after_refresh(printer_id: int, ams_id: int, slot_id: int):
    """Apply the spool's own preset, else the active calibration, after an RFID re-read.

    Sleeps 5 s for the printer to finish processing the RFID data. A spool whose own
    preset differs from the tag's profile gets it, its K-profile included
    (:func:`_apply_tag_preset_after_refresh`, C33). Otherwise only the K-profile goes
    out: :func:`apply_active_calibration_to_slot` resolves the spool link → cache row →
    live ``cali_idx``, and the tag's own filament setting is left alone (re-sending it
    would turn the slicer's eye icon into a pen).
    """
    await asyncio.sleep(5)
    if await _apply_tag_preset_after_refresh(printer_id, ams_id, slot_id):
        return
    try:
        from backend.app.core.database import async_session
        from backend.app.models.spool import Spool
        from backend.app.models.spool_assignment import SpoolAssignment as SA
        from backend.app.services.calibration_service import (
            apply_active_calibration_to_slot,
            derive_effective_filament_id,
        )
        from backend.app.services.spool_tag_matcher import is_bambu_tag

        client = printer_manager.get_client(printer_id)
        if not client:
            return

        state = printer_manager.get_status(printer_id)
        if not state or not state.raw_data:
            return

        tray = _slot_tray(state, ams_id, slot_id)
        if not tray or not tray.get("tray_type"):
            logger.debug("PA re-apply: no tray data for AMS%d-T%d", ams_id, slot_id)
            return

        tag_uid = tray.get("tag_uid", "")
        tray_uuid = tray.get("tray_uuid", "")
        tray_info_idx = tray.get("tray_info_idx", "")
        if not is_bambu_tag(tag_uid, tray_uuid, tray_info_idx):
            return

        async with async_session() as db:
            from sqlalchemy import select as sa_select
            from sqlalchemy.orm import selectinload

            result = await db.execute(
                sa_select(SA)
                .options(selectinload(SA.spool).selectinload(Spool.k_profiles))
                .where(SA.printer_id == printer_id, SA.ams_id == ams_id, SA.tray_id == slot_id)
            )
            assignment = result.scalar_one_or_none()
            if not assignment or not assignment.spool:
                return
            spool = assignment.spool
            nozzle = slot_nozzle(state, ams_id, slot_id)

            effective_filament_id = await derive_effective_filament_id(
                spool=spool, slot_tray_info_idx=tray_info_idx or None, db=db
            )
            if not effective_filament_id:
                return

            fired, fc = await apply_active_calibration_to_slot(
                db=db,
                printer_id=printer_id,
                ams_id=ams_id,
                slot_id=slot_id,
                filament_id=effective_filament_id,
                nozzle_diameter=nozzle.diameter_float,
                nozzle_volume_type=nozzle.flow_or_standard,
                extruder_id=nozzle.extruder_or_default,
                spool_id=spool.id,
            )
            if fired and fc:
                logger.info(
                    "Applied PA profile (k=%.3f, name=%r) to printer %d AMS%d-T%d after RFID refresh",
                    fc.pa_k_value or 0,
                    fc.name,
                    printer_id,
                    ams_id,
                    slot_id,
                )
    except Exception as e:
        logger.warning("Failed to apply PA profile after RFID re-read: %s", e)


@router.get("/{printer_id}/runtime-debug")
async def get_runtime_debug(
    printer_id: int,
    _=RequirePermission(Permission.PRINTERS_READ),
    db: AsyncSession = Depends(get_db),
):
    """Debug endpoint: Get runtime tracking status for a printer."""
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(404, "Printer not found")

    state = printer_manager.get_status(printer_id)

    return {
        "printer_name": printer.name,
        "runtime_seconds": printer.runtime_seconds,
        "runtime_hours": printer.runtime_seconds / 3600.0 if printer.runtime_seconds else 0,
        "print_hours_offset": printer.print_hours_offset,
        "total_hours": (printer.runtime_seconds / 3600.0 if printer.runtime_seconds else 0)
        + (printer.print_hours_offset or 0),
        "last_runtime_update": printer.last_runtime_update.isoformat() if printer.last_runtime_update else None,
        "mqtt_state": {
            "connected": state.connected if state else False,
            "state": state.state if state else None,
            "progress": state.progress if state else None,
            "gcode_file": state.gcode_file if state else None,
        }
        if state
        else None,
        "is_active": printer.is_active,
    }
