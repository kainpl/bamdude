"""Maintenance tracking API routes."""

import json
import logging
import math
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.auth import RequirePermission, acting_user
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import allows, request_printer_scope, where_strict
from backend.app.models.maintenance import MaintenanceHistory, MaintenanceType, PrinterMaintenance
from backend.app.models.printer import Printer
from backend.app.models.user import User
from backend.app.schemas.maintenance import (
    MaintenanceHistoryResponse,
    MaintenanceStatus,
    MaintenanceTypeCreate,
    MaintenanceTypeResponse,
    MaintenanceTypeUpdate,
    PerformMaintenanceRequest,
    PrinterMaintenanceOverview,
    PrinterMaintenanceResponse,
    PrinterMaintenanceUpdate,
    PrinterReminderOut,
)
from backend.app.schemas.printer_location import PrinterLocationOut
from backend.app.services import downtime_records, printer_reminders
from backend.app.services.content_delete_rows import delete_maintenance_history, detach_maintenance_history
from backend.app.services.maintenance_reset import Performer, announce_reset, record_reset
from backend.app.services.notification_service import notification_service
from backend.app.utils.http import build_content_disposition
from backend.app.utils.printer_models import get_rod_type, normalize_model_name

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/maintenance", tags=["maintenance"])

# Default maintenance types
DEFAULT_MAINTENANCE_TYPES = [
    # Carbon rod models only (X1/P1)
    {
        "type_code": "clean_carbon_rods",
        "name": "Clean Carbon Rods",
        "description": "Wipe carbon rods with a dry cloth",
        "default_interval_hours": 100.0,
        "icon": "Sparkles",
        "printer_models": '["X1C", "X1", "X1E", "P1P", "P1S"]',
    },
    # Steel rod models only (P2S, X2D — X2D shares P2S's hardened-steel gantry, #988)
    {
        "type_code": "lubricate_steel_rods",
        "name": "Lubricate Steel Rods",
        "description": "Apply lubricant to steel rods for smooth motion",
        "default_interval_hours": 50.0,
        "icon": "Droplet",
        "printer_models": '["P2S", "X2D"]',
    },
    {
        "type_code": "clean_steel_rods",
        "name": "Clean Steel Rods",
        "description": "Wipe steel rods with a dry cloth",
        "default_interval_hours": 100.0,
        "icon": "Sparkles",
        "printer_models": '["P2S", "X2D"]',
    },
    # Linear rail models only (A1/H2)
    {
        "type_code": "lubricate_linear_rails",
        "name": "Lubricate Linear Rails",
        "description": "Apply lubricant to linear rails for smooth motion",
        "default_interval_hours": 50.0,
        "icon": "Droplet",
        "printer_models": '["A1", "A1 Mini", "H2D", "H2D Pro", "H2C", "H2S"]',
    },
    {
        "type_code": "clean_linear_rails",
        "name": "Clean Linear Rails",
        "description": "Wipe linear rails with a dry cloth to remove dust and debris",
        "default_interval_hours": 100.0,
        "icon": "Sparkles",
        "printer_models": '["A1", "A1 Mini", "H2D", "H2D Pro", "H2C", "H2S"]',
    },
    # Universal (all models)
    {
        "type_code": "clean_nozzle",
        "name": "Clean Nozzle/Hotend",
        "description": "Clean nozzle exterior and perform cold pull if needed",
        "default_interval_hours": 100.0,
        "icon": "Flame",
        "printer_models": '["*"]',
    },
    {
        "type_code": "check_belt_tension",
        "name": "Check Belt Tension",
        "description": "Verify and adjust belt tension for X/Y axes",
        "default_interval_hours": 200.0,
        "icon": "Ruler",
        "printer_models": '["*"]',
    },
    {
        "type_code": "clean_build_plate",
        "name": "Clean Build Plate",
        "description": "Deep clean build plate with IPA or soap",
        "default_interval_hours": 25.0,
        "icon": "Square",
        "printer_models": '["*"]',
    },
    {
        "type_code": "check_ptfe_tube",
        "name": "Check PTFE Tube",
        "description": "Inspect PTFE tube for wear or discoloration",
        "default_interval_hours": 500.0,
        "icon": "Cable",
        "printer_models": '["*"]',
    },
]

# H3C tasks (upstream ``c8fb2c7ea``, from Bambu's H3C and AMS 3H maintenance guides). Those give
# an interval only for the air filter (1440 h of printing); the others follow Bambu's H2C table,
# and the AMS 3H ones, which have none published, use conservative defaults. Every interval is
# editable per printer.
H3C_MAINTENANCE_TYPES = [
    {
        "type_code": "h3c_lubricate_xy_rails",
        "name": "Lubricate X/Y Rails (H3C)",
        "description": "Wipe old oil and dust off the X and Y guide rails, put a drop of lubricant oil along each (oil only, no grease), then run Vibration Compensation",
        "default_interval_hours": 30.0,
        "interval_type": "days",
        "icon": "Droplet",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/lubricate-x-y-z-axis",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_grease_z_screws",
        "name": "Grease Z Screws (H3C)",
        "description": "Wipe and lightly grease all three Z lead screws, wipe and oil the Z linear rods, then run Vibration Compensation",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Droplet",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/lubricate-x-y-z-axis",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_oil_idler_pulleys",
        "name": "Oil XY Idler Pulleys (H3C)",
        "description": "Wipe the 12 XY idler pulleys and oil their bearings; sooner if the toolhead gets noisy",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Cog",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/idle-gear",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_grease_toolhead",
        "name": "Grease Toolhead (H3C)",
        "description": "Take off the toolhead front-left cover, grease the pitch change cam and the ToolLock pin, and turn both motors with the release socket to spread it",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Wrench",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/periodic-maintenance",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_oil_swaptek_rack",
        "name": "Oil SwapTek Rack (H3C)",
        "description": "Wipe both ends of the SwapTek rack hanger, add a drop of lubricating oil to each bearing and push the hanger up and down",
        "default_interval_hours": 30.0,
        "interval_type": "days",
        "icon": "Layers",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/periodic-maintenance",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_clean_hotends",
        "name": "Clean Hotends (H3C)",
        "description": "Fetch each hotend, heat it above the filament's softening point and wipe it with the nozzle cleaning sponge",
        "default_interval_hours": 100.0,
        "interval_type": "hours",
        "icon": "Flame",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/periodic-maintenance",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_clean_extruder_wheel",
        "name": "Clean Extruder Wheel (H3C)",
        "description": "Check the toolhead extruder wheel for filament debris and brush it clean",
        "default_interval_hours": 7.0,
        "interval_type": "days",
        "icon": "CircleDot",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/troubleshooting/extruder-cleaning-guide",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_clean_cameras",
        "name": "Clean Cameras (H3C)",
        "description": "Wipe the live view, toolhead and BirdsEye camera lenses with a cleaning wipe",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Target",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/periodic-maintenance",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_clean_fans",
        "name": "Clean Fans (H3C)",
        "description": "Brush the dust off the part cooling, hotend cooling and chamber cooling fans",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Fan",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/periodic-maintenance",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_replace_air_filter",
        "name": "Replace Air Filter (H3C)",
        "description": "Bambu rates the filter for 1440 hours of printing (about 60 days)",
        "default_interval_hours": 1440.0,
        "interval_type": "hours",
        "icon": "Filter",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/replace-air-filter",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "h3c_check_filament_tubes",
        "name": "Check Filament Tubes (H3C)",
        "description": "Look for tubes bent out of shape behind the purge wiper and for worn AMS 3H tubes; straighten or replace them",
        "default_interval_hours": 500.0,
        "interval_type": "hours",
        "icon": "Cable",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/periodic-maintenance",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "ams3h_check_desiccant",
        "name": "AMS 3H: Check Desiccant",
        "description": "Check the desiccant on the drying chamber cover; dry or replace it when it is spent",
        "default_interval_hours": 30.0,
        "interval_type": "days",
        "icon": "Wind",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/ams_3h",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "ams3h_inlets_gears",
        "name": "AMS 3H: Inlets & Gears",
        "description": "Clear filament debris from the inlet funnels, grease the loading gears and the air inlet/outlet flap gears",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Box",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/ams_3h",
        "printer_models": '["H3C"]',
    },
    {
        "type_code": "ams3h_clean_dryer_fans",
        "name": "AMS 3H: Clean Dryer Fans",
        "description": "Unload all filament, lift the AMS 3H off and brush the dust off the heating unit fans",
        "default_interval_hours": 180.0,
        "interval_type": "days",
        "icon": "Thermometer",
        "wiki_url": "https://wiki.bambulab.com/en/h3c/maintenance/ams_3h",
        "printer_models": '["H3C"]',
    },
]

# P3C tasks: the sections of Bambu's "P3C Regular Cleaning and Maintenance" page (the owner
# pasted it, 2026-11-29 — the wiki refuses automated reads). It states one interval, the filter's
# 1440 h; the rest take the interval of the H3C task of the same component, as upstream did for
# the H3C. The page has no AMS 3P section, so there are no AMS 3P tasks (N01 stage D §8.2).
P3C_MAINTENANCE_TYPES = [
    {
        "type_code": "p3c_xyz_axes",
        "name": "Clean & Lubricate XYZ Axes (P3C)",
        "description": "The printer checks the XYZ axes and prompts when they need cleaning and lubrication; then follow the XYZ Axis Lubrication Guide",
        "default_interval_hours": 30.0,
        "interval_type": "days",
        "icon": "Droplet",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_grease_toolhead",
        "name": "Grease Toolhead (P3C)",
        "description": "Grease the FlexFeed cam and the ToolLock gear and locking pin, and turn both with the release socket to spread it",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Wrench",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_clean_extruder_wheel",
        "name": "Clean Extruder Wheel (P3C)",
        "description": "Check the extruder wheel for filament debris and brush it clean",
        "default_interval_hours": 7.0,
        "interval_type": "days",
        "icon": "CircleDot",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_clean_hotends",
        "name": "Clean Hotends (P3C)",
        "description": "Fetch each hotend, heat it above the filament's softening point and wipe it with the nozzle cleaning sponge",
        "default_interval_hours": 100.0,
        "interval_type": "hours",
        "icon": "Flame",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_oil_swaptek_rack",
        "name": "Oil SwapTek Rack (P3C)",
        "description": "Wipe both ends of the rack, add a drop of lubricant oil to each bearing and push the rack up and down",
        "default_interval_hours": 30.0,
        "interval_type": "days",
        "icon": "Layers",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_clean_cameras",
        "name": "Clean Cameras (P3C)",
        "description": "Wipe the Live View and (optional) BirdsEye camera lenses with a cleaning wipe",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Target",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_clean_fans",
        "name": "Clean Fans (P3C)",
        "description": "Brush the dust off the rear Adaptive Airflow, part cooling and hotend cooling fans",
        "default_interval_hours": 90.0,
        "interval_type": "days",
        "icon": "Fan",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_replace_air_filter",
        "name": "Replace Air Filter (P3C)",
        "description": "Bambu rates the filter for 1440 hours of printing (about 60 days)",
        "default_interval_hours": 1440.0,
        "interval_type": "hours",
        "icon": "Filter",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/replace-air-filter",
        "printer_models": '["P3C"]',
    },
    {
        "type_code": "p3c_check_filament_tubes",
        "name": "Check Filament Tubes (P3C)",
        "description": "Look for tubes bent out of shape behind the purge wiper; straighten or replace them",
        "default_interval_hours": 500.0,
        "interval_type": "hours",
        "icon": "Cable",
        "wiki_url": "https://wiki.bambulab.com/en/p3c/maintenance/periodic-maintenance",
        "printer_models": '["P3C"]',
    },
]

# A model's own system types (short model name): seeded and listed only while a printer of that
# model exists, so every other install sees just the defaults above (upstream).
MODEL_MAINTENANCE_TYPES: dict[str, list[dict]] = {"H3C": H3C_MAINTENANCE_TYPES, "P3C": P3C_MAINTENANCE_TYPES}
_MODEL_ONLY_CODES: dict[str, str] = {t["type_code"]: m for m, types in MODEL_MAINTENANCE_TYPES.items() for t in types}

# Generic system types a model's own tasks replace there. H3C: upstream's four. P3C also every
# rod-type task: its rod type is unknown, and its own XYZ task covers the axes.
_ROD_TYPE_CODES = (
    "clean_carbon_rods",
    "lubricate_steel_rods",
    "clean_steel_rods",
    "lubricate_linear_rails",
    "clean_linear_rails",
)
_REPLACED_ON_MODELS: dict[str, frozenset[str]] = {
    **{code: frozenset({"P3C"}) for code in _ROD_TYPE_CODES},
    "lubricate_linear_rails": frozenset({"H3C", "P3C"}),
    "clean_linear_rails": frozenset({"H3C", "P3C"}),
    "clean_nozzle": frozenset({"H3C", "P3C"}),
    "check_ptfe_tube": frozenset({"H3C", "P3C"}),
}


def _short_model(printer_model: str | None) -> str:
    """Any spelling of a model as one key: "N10", "Bambu Lab H3C" or "H3C" -> "H3C"; "A1 Mini" -> "A1MINI"."""
    if not printer_model:
        return ""
    short = normalize_model_name(printer_model.strip()) or printer_model
    return short.strip().upper().replace(" ", "").replace("-", "")


# System types that only apply to printers with a specific rod/rail type.
# Keyed by type_code. Types not listed here apply to all printers.
_ROD_TYPE_REQUIREMENTS: dict[str, str] = {
    "clean_carbon_rods": "carbon",
    "lubricate_steel_rods": "steel_rod",
    "clean_steel_rods": "steel_rod",
    "lubricate_linear_rails": "linear_rail",
    "clean_linear_rails": "linear_rail",
}


def _should_apply_to_printer(type_code: str | None, printer_model: str | None) -> bool:
    """Check if a system maintenance type should apply to a given printer model."""
    if not type_code:
        return True
    model = _short_model(printer_model)
    only_on = _MODEL_ONLY_CODES.get(type_code)
    if only_on is not None:
        return model == only_on
    if model in _REPLACED_ON_MODELS.get(type_code, frozenset()):
        return False
    rod_requirement = _ROD_TYPE_REQUIREMENTS.get(type_code)
    if rod_requirement is None:
        return True  # Not model-specific, applies to all

    rod_type = get_rod_type(printer_model)
    if rod_type is None:
        # Unknown model - default to carbon rods (legacy behavior)
        return rod_requirement == "carbon"

    return rod_type == rod_requirement


def _scope_printers(query, request):
    scope = request_printer_scope(request)
    return query if scope is None else query.where(Printer.id.in_(scope))


def _scope_history(query, request):
    # N09: the entry's own printer. An entry of a deleted printer (printer_id NULL) is seen
    # only without a printer scope (where_strict), as upstream.
    clause = where_strict(request_printer_scope(request), MaintenanceHistory.printer_id)
    return query if clause is None else query.where(clause)


def _history_entry(h: MaintenanceHistory) -> dict:
    """One entry as the History tab lists it: the names as they were at the reset."""
    return {
        "id": h.id,
        "printer_maintenance_id": h.printer_maintenance_id,
        "printer_id": h.printer_id,
        "performed_at": h.performed_at.isoformat() if h.performed_at else None,
        "hours_at_maintenance": h.hours_at_maintenance,
        "notes": h.notes,
        "printer_name": h.printer_name or None,
        "maintenance_type_name": h.maintenance_type_name or None,
        "performed_by_user_id": h.performed_by_user_id,
        "performed_by_chat_id": h.performed_by_chat_id,
        "performed_by_name": h.performed_by_name,
        "downtime_record_id": h.downtime_record_id,
    }


async def get_printer_total_hours(db: AsyncSession, printer_id: int) -> float:
    """Calculate total active hours for a printer from runtime counter plus offset.

    Uses the runtime_seconds counter which tracks actual machine active time
    (RUNNING state only; paused time is excluded — #1521).
    """
    # Get printer runtime and offset
    result = await db.execute(
        select(Printer.runtime_seconds, Printer.print_hours_offset).where(Printer.id == printer_id)
    )
    row = result.one_or_none()
    if not row:
        return 0.0

    runtime_seconds = row[0] or 0
    offset = row[1] or 0.0

    runtime_hours = runtime_seconds / 3600.0
    return runtime_hours + offset


# Interval types counted from the printer's print and filament counters rather than a clock (N47,
# upstream #3086): ``prints`` (successful prints) and ``grams`` (grams of filament).
COUNTED_INTERVAL_TYPES = ("prints", "grams")


async def _printer_models_present(db: AsyncSession) -> set[str]:
    """The short model names of the printers this install has."""
    models = (await db.execute(select(Printer.model).distinct())).scalars().all()
    return {_short_model(m) for m in models if m}


def _hidden_model_type(maint_type: MaintenanceType, models_present: set[str]) -> bool:
    """A model's own system type while no printer of that model exists."""
    model = _MODEL_ONLY_CODES.get(maint_type.type_code or "")
    return bool(maint_type.is_system) and model is not None and model not in models_present


async def _localized_type_texts(db: AsyncSession) -> dict[str, dict]:
    """``maintenance_types_{lang}.json`` of the system language: a type seeded at runtime (a model's
    tasks when its first printer is added) is named in it at once, not at the next startup."""
    from backend.app.api.routes.settings import get_setting
    from backend.app.services.locale_updater import DATA_DIR

    lang = await get_setting(db, "language") or "en"
    path = DATA_DIR / f"maintenance_types_{lang}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}


async def ensure_default_types(db: AsyncSession) -> None:
    """Ensure default maintenance types exist. Never deletes - only adds missing ones.

    A model's own types (``MODEL_MAINTENANCE_TYPES``) are added only while a printer of that model
    exists (upstream). Each new row takes its interval type and wiki link from its definition, and
    its name and description in the system language.
    """
    result = await db.execute(select(MaintenanceType).where(MaintenanceType.is_system.is_(True)))
    existing = result.scalars().all()
    existing_codes = {t.type_code for t in existing if t.type_code}

    models_present = await _printer_models_present(db)
    wanted = DEFAULT_MAINTENANCE_TYPES + [
        type_def for model, types in MODEL_MAINTENANCE_TYPES.items() if model in models_present for type_def in types
    ]
    missing = [type_def for type_def in wanted if type_def["type_code"] not in existing_codes]
    texts = await _localized_type_texts(db) if missing else {}

    added = False
    for type_def in missing:
        local = texts.get(type_def["type_code"]) or {}
        new_type = MaintenanceType(
            type_code=type_def["type_code"],
            name=local.get("name") or type_def["name"],
            description=local.get("description") or type_def["description"],
            default_interval_hours=type_def["default_interval_hours"],
            interval_type=type_def.get("interval_type", "hours"),
            icon=type_def["icon"],
            wiki_url=type_def.get("wiki_url"),
            printer_models=type_def.get("printer_models", '["*"]'),
            is_system=True,
        )
        db.add(new_type)
        added = True

    if added:
        await db.commit()


# ============== Maintenance Types ==============


@router.get("/types", response_model=list[MaintenanceTypeResponse])
async def get_maintenance_types(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Get all maintenance types."""
    await ensure_default_types(db)
    result = await db.execute(
        select(MaintenanceType)
        .where(MaintenanceType.is_deleted.is_(False))
        .order_by(MaintenanceType.is_system.desc(), MaintenanceType.name)
    )
    models_present = await _printer_models_present(db)
    return [t for t in result.scalars().all() if not _hidden_model_type(t, models_present)]


@router.post("/types", response_model=MaintenanceTypeResponse)
async def create_maintenance_type(
    data: MaintenanceTypeCreate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_CREATE),
):
    """Create a custom maintenance type."""
    import json as _json

    new_type = MaintenanceType(
        name=data.name,
        description=data.description,
        default_interval_hours=data.default_interval_hours,
        interval_type=data.interval_type,
        icon=data.icon,
        wiki_url=data.wiki_url,
        printer_models=_json.dumps(data.printer_models),
        is_system=False,
    )
    db.add(new_type)
    await db.commit()
    await db.refresh(new_type)

    # Set type_code for custom types after id is assigned
    new_type.type_code = f"custom_{new_type.id}"
    await db.commit()
    await db.refresh(new_type)
    return new_type


@router.patch("/types/{type_id}", response_model=MaintenanceTypeResponse)
async def update_maintenance_type(
    type_id: int,
    data: MaintenanceTypeUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """Update a maintenance type."""
    result = await db.execute(select(MaintenanceType).where(MaintenanceType.id == type_id))
    maint_type = result.scalar_one_or_none()
    if not maint_type:
        raise HTTPException(status_code=404, detail="Maintenance type not found")

    import json as _json

    update_data = data.model_dump(exclude_unset=True)
    if "printer_models" in update_data:
        update_data["printer_models"] = _json.dumps(update_data["printer_models"])
    for key, value in update_data.items():
        setattr(maint_type, key, value)

    await db.commit()
    await db.refresh(maint_type)
    return maint_type


@router.delete("/types/{type_id}")
async def delete_maintenance_type(
    type_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_DELETE),
):
    """Delete a maintenance type."""
    result = await db.execute(select(MaintenanceType).where(MaintenanceType.id == type_id))
    maint_type = result.scalar_one_or_none()
    if not maint_type:
        raise HTTPException(status_code=404, detail="Maintenance type not found")

    if maint_type.is_system:
        maint_type.is_deleted = True
        await db.commit()
        return {"status": "deleted"}

    # The items go with the type (ORM cascade); their history stays (N09).
    item_ids = (
        (await db.execute(select(PrinterMaintenance.id).where(PrinterMaintenance.maintenance_type_id == type_id)))
        .scalars()
        .all()
    )
    await detach_maintenance_history(db, item_ids)
    await db.delete(maint_type)
    await db.commit()
    return {"status": "deleted"}


@router.post("/types/restore-defaults")
async def restore_default_maintenance_types(
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_DELETE),
):
    """Restore deleted default maintenance types."""
    await ensure_default_types(db)
    result = await db.execute(
        select(MaintenanceType).where(MaintenanceType.is_system.is_(True)).where(MaintenanceType.is_deleted.is_(True))
    )
    deleted_types = result.scalars().all()
    for maint_type in deleted_types:
        maint_type.is_deleted = False

    await db.commit()
    return {"restored": len(deleted_types)}


# ============== Printer Maintenance ==============


async def _find_maintenance_item(db: AsyncSession, printer_id: int, type_id: int) -> PrinterMaintenance | None:
    return await db.scalar(
        select(PrinterMaintenance)
        .where(
            PrinterMaintenance.printer_id == printer_id,
            PrinterMaintenance.maintenance_type_id == type_id,
        )
        .options(selectinload(PrinterMaintenance.maintenance_type))
        .execution_options(populate_existing=True)
    )


async def _get_or_create_maintenance_item(
    db: AsyncSession, printer_id: int, type_id: int, *, counters: tuple[int, float] = (0, 0.0)
) -> tuple[PrinterMaintenance, bool]:
    """The printer's row for this type and whether this call created it.

    The insert runs in a savepoint: two reads of a new printer (two tabs, or the page and the check after a
    finished print) each used to create the row. The unique index refuses the second insert; only the
    savepoint is rolled back and the row the other reader created is taken instead.

    ``counters`` is where a task counted in prints or grams starts (N47): a system task materialized
    on a read starts at 0, as it does at hour 0 and as its virtual default reads; an assigned custom
    task starts at the printer's counters now.
    """
    item = PrinterMaintenance(
        printer_id=printer_id,
        maintenance_type_id=type_id,
        enabled=True,
        last_performed_hours=0.0,
        last_performed_prints=counters[0],
        last_performed_grams=counters[1],
    )
    try:
        async with db.begin_nested():
            db.add(item)
            await db.flush()
    except IntegrityError:
        existing = await _find_maintenance_item(db, printer_id, type_id)
        if existing is None:
            # Not the pair's uniqueness (a printer or type deleted meanwhile): the caller's error.
            raise
        return existing, False
    return item, True


async def _reminder_language(db: AsyncSession) -> str | None:
    """The system language while Extended maintenance is on; None — no printer reminders — while it is off."""
    if not await downtime_records.is_enabled(db):
        return None
    from backend.app.api.routes.settings import get_setting

    return await get_setting(db, "language") or "en"


def _fill_reminders(overview: PrinterMaintenanceOverview, printer: Printer, lang: str) -> None:
    """The printer's own reminders onto the printer and onto its enabled tasks they concern."""
    reminders = []
    asks: dict[int, list[PrinterReminderOut]] = {}
    for reminder in printer_reminders.reminders_of(printer, lang):
        tasks = [
            status
            for status in overview.maintenance_items
            if status.enabled and (status.maintenance_type_code or "") in reminder.type_codes
        ]
        out = PrinterReminderOut(code=reminder.code, text=reminder.text, task_ids=[status.id for status in tasks])
        reminders.append(out)
        for status in tasks:
            asks.setdefault(id(status), []).append(out)
    overview.printer_reminders = reminders
    for status in overview.maintenance_items:
        status.printer_asks = asks.get(id(status), [])


async def _get_printer_maintenance_internal(
    printer_id: int,
    db: AsyncSession,
    commit: bool = True,
    reminder_lang: str | None = None,
) -> PrinterMaintenanceOverview:
    """Internal helper to get maintenance overview for a specific printer.

    ``reminder_lang`` — the printer's own reminders are filled in that language (the routes pass
    :func:`_reminder_language`); None leaves them out.
    """
    await ensure_default_types(db)

    # Get printer
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    total_hours = await get_printer_total_hours(db, printer_id)

    # Get all maintenance types
    result = await db.execute(select(MaintenanceType).where(MaintenanceType.is_deleted.is_(False)))
    all_types = result.scalars().all()

    # Get printer's maintenance items
    result = await db.execute(
        select(PrinterMaintenance)
        .where(PrinterMaintenance.printer_id == printer_id)
        .options(selectinload(PrinterMaintenance.maintenance_type))
    )
    existing_items = {item.maintenance_type_id: item for item in result.scalars().all()}

    now = datetime.now(timezone.utc)
    overview = _maintenance_overview(printer, total_hours, all_types, existing_items, now)
    # Only the existing detail workflow materializes missing system items.
    created_ids: dict[int, int] = {}
    taken = False
    for status in overview.maintenance_items:
        if status.id == 0:
            item, created = await _get_or_create_maintenance_item(db, printer_id, status.maintenance_type_id)
            status.id = item.id
            if created:
                created_ids[status.maintenance_type_id] = item.id
            else:
                existing_items[status.maintenance_type_id] = item
                taken = True
    if taken:
        # A concurrent reader created some of the rows first, and they may already carry settings or a
        # performance: the answer is computed again from the rows as they are, never from the defaults.
        overview = _maintenance_overview(printer, total_hours, all_types, existing_items, now)
        for status in overview.maintenance_items:
            if status.id == 0:
                status.id = created_ids[status.maintenance_type_id]
    if reminder_lang is not None:
        _fill_reminders(overview, printer, reminder_lang)
    if commit:
        await db.commit()
    return overview


def _maintenance_overview(printer, total_hours, all_types, existing_items, now):
    """Pure detail/summary calculator; missing system items are virtual defaults."""
    printer_id = printer.id
    maintenance_items = []
    due_count = 0
    warning_count = 0

    for maint_type in all_types:
        # Skip system types that don't apply to this printer model
        # (e.g., "Clean Carbon Rods" for H2D which has steel rods)
        if maint_type.is_system and not _should_apply_to_printer(maint_type.type_code, printer.model):
            continue

        item = existing_items.get(maint_type.id)
        default_interval_type = getattr(maint_type, "interval_type", "hours") or "hours"

        if item:
            interval = item.custom_interval_hours or maint_type.default_interval_hours
            # Use custom interval type if set, otherwise use type's default
            interval_type = getattr(item, "custom_interval_type", None) or default_interval_type
            enabled = item.enabled
            last_performed_hours = item.last_performed_hours
            last_performed_prints = item.last_performed_prints or 0
            last_performed_grams = item.last_performed_grams or 0.0
            last_performed_at = item.last_performed_at
            item_id = item.id
        else:
            # Only auto-create maintenance items for system types
            # Custom types need to be manually assigned per printer
            if not maint_type.is_system:
                continue

            # Check if this type applies to this printer's model
            import json as _json

            try:
                type_models = (
                    _json.loads(maint_type.printer_models)
                    if isinstance(maint_type.printer_models, str)
                    else (maint_type.printer_models or ["*"])
                )
            except (ValueError, TypeError):
                type_models = ["*"]
            if "*" not in type_models:
                # One spelling for both sides ("N10" / "Bambu Lab H3C" / "H3C", "A1 Mini").
                if printer.model and _short_model(printer.model) not in {_short_model(m) for m in type_models}:
                    continue

            item_id = 0  # Virtual system default; summary is a read, never an assignment.

            interval = maint_type.default_interval_hours
            interval_type = default_interval_type
            enabled = True
            last_performed_hours = 0.0
            last_performed_prints = 0
            last_performed_grams = 0.0
            last_performed_at = None

        # A model's own task never performed counts from when the printer was added, not from
        # "never" — or a new H3C opens with every calendar task overdue. A clock only: the
        # answer's last_performed_at stays empty, no performance is claimed and nothing is
        # written (the overview is a read; acceptance A1-02). Hours-based ones start at hour 0,
        # as upstream (stage D §12).
        clock_start = last_performed_at
        if clock_start is None and (maint_type.type_code or "") in _MODEL_ONLY_CODES:
            clock_start = getattr(printer, "created_at", None)

        # Calculate status based on interval type
        count_since: float | None = None
        count_until: float | None = None
        if interval_type in COUNTED_INTERVAL_TYPES:
            # Counted from the printer's counters at the last reset (N47): prints, or grams of
            # filament, since then -- earlier ones are not this task's.
            if interval_type == "prints":
                count_since = float((printer.print_count or 0) - last_performed_prints)
            else:
                count_since = (printer.filament_grams_total or 0.0) - last_performed_grams
            count_until = interval - count_since
            is_due = count_until <= 0
            is_warning = count_until <= (interval * 0.1) and not is_due
            hours_since = total_hours - last_performed_hours
            hours_until = 0  # Not applicable for a counted interval
            days_since = None
            days_until = None
            if last_performed_at and last_performed_at.tzinfo is None:
                last_performed_at = last_performed_at.replace(tzinfo=timezone.utc)
        elif interval_type == "days":
            # Time-based: calculate days since last performed
            if clock_start:
                # DB stores naive datetimes; treat as UTC for comparison
                if clock_start.tzinfo is None:
                    clock_start = clock_start.replace(tzinfo=timezone.utc)
                days_since = (now - clock_start).total_seconds() / 86400.0
            else:
                # Never performed - consider it due
                days_since = interval + 1

            days_until = interval - days_since
            is_due = days_until <= 0
            is_warning = days_until <= (interval * 0.1) and not is_due

            # For compatibility, also set hours values (but they won't be primary)
            hours_since = total_hours - last_performed_hours
            hours_until = 0  # Not applicable for time-based
        else:
            # Print-hours based (default)
            hours_since = total_hours - last_performed_hours
            hours_until = interval - hours_since
            is_due = hours_until <= 0
            is_warning = hours_until <= (interval * 0.1) and not is_due

            # Calculate days for reference
            if last_performed_at:
                if last_performed_at.tzinfo is None:
                    last_performed_at = last_performed_at.replace(tzinfo=timezone.utc)
                days_since = (now - last_performed_at).total_seconds() / 86400.0
            else:
                days_since = None
            days_until = None

        if enabled:
            if is_due:
                due_count += 1
            elif is_warning:
                warning_count += 1

        maintenance_items.append(
            MaintenanceStatus(
                id=item_id,
                printer_id=printer_id,
                printer_name=printer.name,
                printer_model=printer.model,
                maintenance_type_id=maint_type.id,
                maintenance_type_name=maint_type.name,
                maintenance_type_code=maint_type.type_code,
                maintenance_type_icon=maint_type.icon,
                maintenance_type_wiki_url=getattr(maint_type, "wiki_url", None),
                enabled=enabled,
                interval_hours=interval,
                interval_type=interval_type,
                current_hours=total_hours,
                hours_since_maintenance=hours_since,
                hours_until_due=hours_until,
                days_since_maintenance=days_since if interval_type == "days" else None,
                days_until_due=days_until if interval_type == "days" else None,
                count_since_maintenance=count_since,
                count_until_due=count_until,
                is_due=is_due,
                is_warning=is_warning,
                last_performed_at=last_performed_at,
            )
        )

    return PrinterMaintenanceOverview(
        printer_id=printer_id,
        printer_name=printer.name,
        printer_model=printer.model,
        printer_location=(PrinterLocationOut.from_location(printer.location)),
        total_print_hours=total_hours,
        maintenance_items=maintenance_items,
        due_count=due_count,
        warning_count=warning_count,
    )


@router.get("/printers/{printer_id}", response_model=PrinterMaintenanceOverview)
async def get_printer_maintenance(
    printer_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Get maintenance overview for a specific printer."""
    return await _get_printer_maintenance_internal(
        printer_id, db, commit=True, reminder_lang=await _reminder_language(db)
    )


@router.get("/overview", response_model=list[PrinterMaintenanceOverview])
async def get_all_maintenance_overview(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Get maintenance overview for all active printers."""
    await ensure_default_types(db)

    result = await db.execute(
        _scope_printers(
            select(Printer).where(Printer.is_active.is_(True), Printer.archived.is_(False)), request
        ).order_by(Printer.name, Printer.id)
    )
    printers = result.scalars().all()
    reminder_lang = await _reminder_language(db)

    overviews = []
    for printer in printers:
        # Don't commit after each printer, commit once at the end
        overview = await _get_printer_maintenance_internal(printer.id, db, commit=False, reminder_lang=reminder_lang)
        overviews.append(overview)

    # Commit any new maintenance items created
    await db.commit()

    return overviews


@router.patch("/items/{item_id}", response_model=PrinterMaintenanceResponse)
async def update_printer_maintenance(
    item_id: int,
    data: PrinterMaintenanceUpdate,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """Update a printer maintenance item (e.g., custom interval, enabled)."""
    result = await db.execute(
        select(PrinterMaintenance)
        .where(PrinterMaintenance.id == item_id)
        .options(selectinload(PrinterMaintenance.maintenance_type))
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Maintenance item not found")

    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(item, key, value)

    await db.commit()
    await db.refresh(item)
    return item


@router.post("/printers/{printer_id}/assign/{type_id}", response_model=PrinterMaintenanceResponse)
async def assign_maintenance_type(
    printer_id: int,
    type_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_CREATE),
):
    """Assign a maintenance type to a specific printer (for custom types)."""
    # Verify printer exists
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    # Verify maintenance type exists
    result = await db.execute(select(MaintenanceType).where(MaintenanceType.id == type_id))
    maint_type = result.scalar_one_or_none()
    if not maint_type:
        raise HTTPException(status_code=404, detail="Maintenance type not found")

    # Check if already assigned
    result = await db.execute(
        select(PrinterMaintenance).where(
            PrinterMaintenance.printer_id == printer_id,
            PrinterMaintenance.maintenance_type_id == type_id,
        )
    )
    existing = result.scalars().first()
    if existing:
        raise HTTPException(status_code=400, detail="Maintenance type already assigned to this printer")

    # Create the assignment. A concurrent assign (a double click) passed the check above too; the unique
    # index refuses this one, and it gets the same answer as a late one.
    # A task assigned now counts the prints and grams from now on, not the printer's earlier ones (N47).
    item, created = await _get_or_create_maintenance_item(
        db, printer_id, type_id, counters=(printer.print_count or 0, printer.filament_grams_total or 0.0)
    )
    if not created:
        raise HTTPException(status_code=400, detail="Maintenance type already assigned to this printer")
    await db.commit()

    # Re-fetch with relationship loaded for response serialization
    from sqlalchemy.orm import selectinload

    result = await db.execute(
        select(PrinterMaintenance)
        .options(selectinload(PrinterMaintenance.maintenance_type))
        .where(PrinterMaintenance.id == item.id)
    )
    item = result.scalar_one()

    return item


@router.delete("/items/{item_id}")
async def remove_maintenance_item(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_DELETE),
):
    """Remove a maintenance item (unassign a custom type from a printer)."""
    result = await db.execute(
        select(PrinterMaintenance)
        .where(PrinterMaintenance.id == item_id)
        .options(selectinload(PrinterMaintenance.maintenance_type))
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Maintenance item not found")

    # Only allow removing custom (non-system) types
    if item.maintenance_type.is_system:
        raise HTTPException(status_code=400, detail="Cannot remove system maintenance types")

    await detach_maintenance_history(db, [item.id])  # the history stays (N09)
    await db.delete(item)
    await db.commit()

    return {"status": "removed"}


@router.post("/items/{item_id}/perform", response_model=MaintenanceStatus)
async def perform_maintenance(
    item_id: int,
    data: PerformMaintenanceRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """Mark maintenance as performed (reset the counter)."""
    result = await db.execute(
        select(PrinterMaintenance)
        .where(PrinterMaintenance.id == item_id)
        .options(selectinload(PrinterMaintenance.maintenance_type))
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Maintenance item not found")

    # Get printer for name
    result = await db.execute(select(Printer).where(Printer.id == item.printer_id))
    printer = result.scalar_one()

    # Get current hours
    current_hours = await get_printer_total_hours(db, item.printer_id)

    # An API key's reset is its owner's (N09, upstream 8afcb3fbd); no credential is nobody.
    performer = await acting_user(request, db, current_user)

    # The one writer of a reset: the history row with today's names (N09) and the counter.
    await record_reset(db, item, performer=Performer.of_user(performer), notes=data.notes, hours=current_hours)
    await db.commit()

    await announce_reset(item.printer_id, printer.name, item.maintenance_type.name)

    # Calculate status
    interval = item.custom_interval_hours or item.maintenance_type.default_interval_hours
    # The item's own interval type first, as the status list reads it.
    interval_type = item.custom_interval_type or getattr(item.maintenance_type, "interval_type", "hours") or "hours"
    hours_since = current_hours - item.last_performed_hours
    hours_until = interval - hours_since

    return MaintenanceStatus(
        id=item.id,
        printer_id=item.printer_id,
        printer_name=printer.name,
        printer_model=printer.model,
        maintenance_type_id=item.maintenance_type_id,
        maintenance_type_name=item.maintenance_type.name,
        maintenance_type_code=item.maintenance_type.type_code,
        maintenance_type_icon=item.maintenance_type.icon,
        maintenance_type_wiki_url=getattr(item.maintenance_type, "wiki_url", None),
        enabled=item.enabled,
        interval_hours=interval,
        interval_type=interval_type,
        current_hours=current_hours,
        hours_since_maintenance=hours_since,
        hours_until_due=hours_until if interval_type == "hours" else 0,
        days_since_maintenance=0 if interval_type == "days" else None,
        days_until_due=interval if interval_type == "days" else None,
        count_since_maintenance=0.0 if interval_type in COUNTED_INTERVAL_TYPES else None,
        count_until_due=interval if interval_type in COUNTED_INTERVAL_TYPES else None,
        is_due=False,
        is_warning=False,
        last_performed_at=item.last_performed_at,
    )


@router.get("/history/export")
async def export_maintenance_history(
    request: Request,
    printer_id: int | None = Query(default=None),
    format: str = Query(default="xlsx", pattern="^(xlsx|csv)$"),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Export maintenance history as Excel (.xlsx) or CSV, optionally filtered by printer."""
    import io
    from datetime import datetime as dt

    from fastapi.responses import StreamingResponse
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    query = select(MaintenanceHistory).order_by(MaintenanceHistory.performed_at.desc())
    if printer_id is not None:
        query = query.where(MaintenanceHistory.printer_id == printer_id)
    result = await db.execute(_scope_history(query, request))
    items = result.scalars().all()

    headers = ["Date", "Printer", "Type", "Hours", "Performed by", "Notes"]
    if format == "csv":
        return _history_csv(items, headers, f"maintenance_history_{dt.now().strftime('%Y%m%d')}.csv")

    wb = Workbook()
    ws = wb.active
    ws.title = "Maintenance History"

    # Header style
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="00AE42", end_color="00AE42", fill_type="solid")

    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill

    for row_idx, h in enumerate(items, 2):
        ws.cell(row=row_idx, column=1, value=h.performed_at)
        ws.cell(row=row_idx, column=2, value=h.printer_name or "")
        ws.cell(row=row_idx, column=3, value=h.maintenance_type_name or "")
        ws.cell(row=row_idx, column=4, value=round(h.hours_at_maintenance, 1))
        ws.cell(row=row_idx, column=5, value=h.performed_by_name or "")
        ws.cell(row=row_idx, column=6, value=h.notes or "")

    # Auto-width columns
    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 40)

    # Date column format
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, min_col=1, max_col=1):
        for cell in row:
            cell.number_format = "YYYY-MM-DD HH:MM"

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"maintenance_history_{dt.now().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": build_content_disposition(filename)},
    )


@router.get("/history")
async def get_all_maintenance_history(
    request: Request,
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=25, ge=1, le=100),
    sort_by: str = Query(default="date"),
    sort_dir: str = Query(default="desc"),
    printer_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Get all maintenance history, optionally filtered by printer."""
    # Count with optional printer filter
    count_query = select(func.count()).select_from(MaintenanceHistory)
    if printer_id is not None:
        count_query = count_query.where(MaintenanceHistory.printer_id == printer_id)
    count_result = await db.execute(_scope_history(count_query, request))
    total = count_result.scalar() or 0

    # The names kept at the reset (N09): a user's later rename or deletion changes nothing.
    order_col = MaintenanceHistory.performed_by_name if sort_by == "user" else MaintenanceHistory.performed_at
    order = order_col.asc() if sort_dir == "asc" else order_col.desc()
    query = select(MaintenanceHistory)
    if printer_id is not None:
        query = query.where(MaintenanceHistory.printer_id == printer_id)

    result = await db.execute(
        _scope_history(query, request)
        .order_by(order, MaintenanceHistory.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    items = result.scalars().all()

    return {
        "items": [_history_entry(h) for h in items],
        "total": total,
        "page": page,
        "per_page": per_page,
        "last_page": math.ceil(total / per_page) if total > 0 else 1,
    }


@router.get("/items/{item_id}/history", response_model=list[MaintenanceHistoryResponse])
async def get_maintenance_history(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Get maintenance history for a specific item."""
    result = await db.execute(
        select(MaintenanceHistory)
        .where(MaintenanceHistory.printer_maintenance_id == item_id)
        .order_by(MaintenanceHistory.performed_at.desc())
    )
    return [MaintenanceHistoryResponse.model_validate(h) for h in result.scalars().all()]


@router.delete("/history")
async def clear_maintenance_history(
    request: Request,
    older_than_days: int = Query(ge=1, le=36500),
    printer_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_DELETE),
):
    """Delete history entries older than N days, of one printer or of all in reach (N09).

    The tasks stay as they are: their last reset is untouched.
    """
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=older_than_days)
    conditions = [MaintenanceHistory.performed_at < cutoff]
    if printer_id is not None:
        conditions.append(MaintenanceHistory.printer_id == printer_id)
    clause = where_strict(request_printer_scope(request), MaintenanceHistory.printer_id)
    if clause is not None:
        conditions.append(clause)
    deleted = await delete_maintenance_history(db, *conditions)
    await db.commit()
    return {"deleted": deleted}


@router.delete("/history/{entry_id}")
async def delete_maintenance_history_entry(
    entry_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_DELETE),
):
    """Delete one history entry (N09). An entry of a deleted printer only without a printer scope."""
    entry = await db.get(MaintenanceHistory, entry_id)
    scope = request_printer_scope(request)
    if entry is None or (scope is not None and (entry.printer_id is None or not allows(scope, entry.printer_id))):
        raise HTTPException(status_code=404, detail="Maintenance history entry not found")
    deleted = await delete_maintenance_history(db, MaintenanceHistory.id == entry_id)
    await db.commit()
    return {"deleted": deleted}


def _history_csv(items, headers: list[str], filename: str):
    """The CSV export (N09): the xlsx's columns, formula-like cells as text, and a BOM so
    Excel reads the file as UTF-8 (Ukrainian names otherwise open garbled)."""
    import csv
    import io

    from fastapi.responses import Response

    from backend.app.utils.spreadsheet import csv_literal

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    for h in items:
        writer.writerow(
            [
                h.performed_at.isoformat(sep=" ", timespec="seconds") if h.performed_at else "",
                csv_literal(h.printer_name or ""),
                csv_literal(h.maintenance_type_name or ""),
                round(h.hours_at_maintenance, 1),
                csv_literal(h.performed_by_name or ""),
                csv_literal(h.notes or ""),
            ]
        )
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": build_content_disposition(filename)},
    )


@router.get("/summary")
async def get_maintenance_summary(
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_READ),
):
    """Get a summary of maintenance status across all printers."""
    result = await db.execute(
        _scope_printers(select(Printer).where(Printer.is_active.is_(True), Printer.archived.is_(False)), request)
    )
    printers = result.scalars().all()
    all_types = (await db.scalars(select(MaintenanceType).where(MaintenanceType.is_deleted.is_(False)))).all()
    items = (
        await db.scalars(select(PrinterMaintenance).where(PrinterMaintenance.printer_id.in_([p.id for p in printers])))
    ).all()
    by_printer = {}
    for item in items:
        by_printer.setdefault(item.printer_id, {})[item.maintenance_type_id] = item
    total_due = total_warning = 0
    printers_with_issues = []
    now = datetime.now(timezone.utc)
    for printer in printers:
        hours = (printer.runtime_seconds or 0) / 3600.0 + (printer.print_hours_offset or 0.0)
        overview = _maintenance_overview(printer, hours, all_types, by_printer.get(printer.id, {}), now)
        total_due += overview.due_count
        total_warning += overview.warning_count
        if overview.due_count or overview.warning_count:
            printers_with_issues.append(
                {
                    "printer_id": printer.id,
                    "printer_name": printer.name,
                    "due_count": overview.due_count,
                    "warning_count": overview.warning_count,
                }
            )

    return {
        "total_due": total_due,
        "total_warning": total_warning,
        "printers_with_issues": printers_with_issues,
    }


@router.patch("/printers/{printer_id}/hours")
async def set_printer_hours(
    printer_id: int,
    total_hours: float,
    db: AsyncSession = Depends(get_db),
    _: User | None = RequirePermission(Permission.MAINTENANCE_UPDATE),
):
    """Set the total print hours for a printer (adjusts offset to match).

    The offset is calculated as: offset = total_hours - runtime_hours
    Where runtime_hours comes from the runtime_seconds counter that tracks
    actual machine active time (RUNNING state only; #1521).
    """
    # Get printer
    result = await db.execute(select(Printer).where(Printer.id == printer_id))
    printer = result.scalar_one_or_none()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    # Get current runtime hours
    runtime_hours = (printer.runtime_seconds or 0) / 3600.0

    # The offset that brings the runtime to the total; the parts on the printer keep their hours.
    from backend.app.services import printer_hours

    await printer_hours.set_total(db, printer, total_hours)

    await db.commit()

    # Check for maintenance items that need attention and send notification
    try:
        await ensure_default_types(db)
        overview = await _get_printer_maintenance_internal(printer_id, db, commit=True)

        items_needing_attention = [
            {
                "id": item.id,
                "name": item.maintenance_type_name,
                "is_due": item.is_due,
                "is_warning": item.is_warning,
            }
            for item in overview.maintenance_items
            if item.enabled and (item.is_due or item.is_warning)
        ]

        if items_needing_attention:
            await notification_service.on_maintenance_due(printer_id, printer.name, items_needing_attention, db)
            from backend.app.services.mqtt_relay import mqtt_relay

            await mqtt_relay.on_maintenance_items_due(
                printer_id,
                printer.name,
                [i for i in overview.maintenance_items if i.enabled and (i.is_due or i.is_warning)],
            )
            logger.info(
                f"Sent maintenance notification for printer {printer_id}: "
                f"{len(items_needing_attention)} items need attention"
            )
    except Exception as e:
        logger.warning("Failed to send maintenance notification: %s", e)

    return {
        "printer_id": printer_id,
        "total_hours": total_hours,
        "runtime_hours": runtime_hours,
        "offset_hours": printer.print_hours_offset,
    }
