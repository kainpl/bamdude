"""What an AMS dryer should dry its spools at: one plan for auto-drying and the drying popover (upstream #3892).

Auto-drying and the popover used to decide this separately: auto-drying took
the lowest temperature and longest time of every tray in the unit from the
material table (or, on a rack AMS, from Studio's defaults with Bambu PLA
Basic's for an unknown filament), the popover took the first spool's row. They
disagreed on any mixed unit. ``plan_drying`` answers for both.

Where a tray's settings come from, in order:

1. ``studio``: Bambu Studio's settings for the tray's filament id
   (``tray_info_idx``), per AMS type (``filament_dev_params.studio_drying``,
   the exact id only).
2. ``tag``: the drying temperature and time on the spool's RFID tag
   (``drying_temp`` / ``drying_time``), for a filament Studio has no profile for.
3. ``material``: the material table (the ``drying_presets`` setting,
   ``DEFAULT_MATERIAL_TABLE`` until edited), by the tray's material. It stays
   editable for filaments without a Studio profile; it has AMS 2 Pro and AMS HT
   columns only, so the AMS 3H reads the HT one and the AMS 3P the AMS 2 Pro one
   (``MATERIAL_COLUMNS``).

Studio's settings win over an edited material table row: the table is the
fallback, not an override. One thing in the table still applies to every spool:
an empty row (``"PLA": {}``) has always meant "do not auto-dry this material",
and it keeps meaning it, Studio profile or not. Such a tray is reported
(``opted_out``) and adds nothing to the plan.

A tag's temperature is not per AMS type (a PLA tag says 55 °C whichever unit
dries it), so it is held to the hottest temperature Studio gives any filament
in that AMS type, and to the material table's temperature for the same
material and column when the table has one.

Every spool in the dryer is heated together, so the unit dries at the lowest
temperature any of them takes, for the longest time any of them needs, and the
spool that set the temperature is named (Studio's combination).

- Idle, a Studio row takes its idle temperature.
- While the printer prints, a Studio row takes the lowest of its printing,
  softening and heat distortion temperatures in that AMS type (Studio:
  "the drying temperature must not exceed the filament's softening
  temperature" during Print While Drying). A tag or material row knows none of
  those, so it keeps the cap mid-print drying has always had: 5 °C under its
  idle temperature, never below 40 °C.

``temp`` is that recommendation. A filament end left in the AMS inlet can
soften above its spool's heat distortion temperature and clog the inlet, so
Studio's drying window marks every loaded spool whose heat distortion
temperature is below the chosen one and starts only once they are pulled out
(AMSDryControl.cpp, ``update_filament_guide_info``). The plan names those slots
(``pull_out_slots``) and the highest temperature that needs none pulled out
(``inlet_safe_temp``). The popover can offer either; auto-drying runs
unattended and dries at ``inlet_safe_temp``.

A spool put in a slot without its filament fed leaves the slot blank to the
printer, but it is in the dryer all the same. When the inventory has a spool
assigned to such a slot, the slot is planned from that spool
(``assigned_trays``) and marked ``assigned_not_loaded``: its end is not in the
inlet, so it names no slot to pull out. A tray the printer reports wins over an
assignment.

Soft TPU on a direct rack (H3C, P3C) is fed through the hotend's bypass inlet
while its spool sits in the rack slot of the same hotend: the printer reports
the slot empty and the filament on that hotend's external input. Such a dryer
slot is planned from the input's tray (``bypass_trays``), marked ``bypass``;
it is printer data, so it wins over an assignment, and it counts as loaded.

A filament Studio says this AMS type cannot dry completely is reported
(``fully_dryable``) but still counted: Studio only warns about it, and leaving
it out would let the spool next to it heat it above its own temperature.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.settings import Settings
from backend.app.services import filament_dev_params
from backend.app.utils.ams_humidity import ams_humidity_percent
from backend.app.utils.direct_rack import dry_zone_slots
from backend.app.utils.filament_ids import normalize_slicer_filament
from backend.app.utils.material_keys import normalize_material, resolve_material_key
from backend.app.utils.tray_ids import (
    DIRECT_RACK_EXTERNAL_IDS,
    AmsType,
    as_int,
    external_print_tool,
    unit_type,
)

logger = logging.getLogger(__name__)

# The material table's built-in rows, per material family, from Bambu Studio's
# filament profiles: { n3f temp, n3s temp, n3f hours, n3s hours }. The user's
# copy is the ``drying_presets`` setting.
DEFAULT_MATERIAL_TABLE: dict[str, dict[str, int]] = {
    "PLA": {"n3f": 45, "n3s": 45, "n3f_hours": 12, "n3s_hours": 12},
    "PETG": {"n3f": 65, "n3s": 65, "n3f_hours": 12, "n3s_hours": 12},
    "TPU": {"n3f": 65, "n3s": 75, "n3f_hours": 12, "n3s_hours": 18},
    "ABS": {"n3f": 65, "n3s": 80, "n3f_hours": 12, "n3s_hours": 8},
    "ASA": {"n3f": 65, "n3s": 80, "n3f_hours": 12, "n3s_hours": 8},
    "PA": {"n3f": 65, "n3s": 85, "n3f_hours": 12, "n3s_hours": 12},
    "PC": {"n3f": 65, "n3s": 80, "n3f_hours": 12, "n3s_hours": 8},
    "PVA": {"n3f": 65, "n3s": 85, "n3f_hours": 12, "n3s_hours": 18},
}

# The dryers, by the module_type the API names them with: the AMS 2 Pro and the
# AMS HT dry every slot; the rack AMS of the H3C (AMS 3H) and the P3C (AMS 3P)
# only the slots of their dryer.
WHOLE_UNIT_DRYERS = ("n3f", "n3s")
RACK_DRYERS: dict[AmsType, str] = {AmsType.ZMULTI_A: "n10a", AmsType.ZMULTI_B: "n11a"}
DRYER_AMS_TYPES: dict[str, AmsType] = {
    "n3f": AmsType.N3F,
    "n3s": AmsType.N3S,
    "n10a": AmsType.ZMULTI_A,
    "n11a": AmsType.ZMULTI_B,
}

# The material table's column for each dryer. The AMS 3H dries at 45-85 °C like
# the AMS HT and the popover has always used the HT column for it; the AMS 3P's
# dryer goes to 75 °C, so it takes the cooler AMS 2 Pro column.
MATERIAL_COLUMNS = {"n3f": "n3f", "n3s": "n3s", "n10a": "n3s", "n11a": "n3f"}

# Mid-print cap for tag and material rows, unchanged from auto-drying's: Bambu
# warns the drying temperature must not exceed the filament's softening
# temperature during Print While Drying, and these rows do not know it.
MID_PRINT_MARGIN = 5
MID_PRINT_FLOOR = 40
# A dryer Studio has no settings for at all (none here does) keeps the AMS 2 Pro's ceiling.
_DRYER_MAX_TEMP_FALLBACK = 65

Source = Literal["studio", "tag", "material"]

# Marks a tray built from an assigned spool rather than reported by the printer.
ASSIGNED_NOT_LOADED = "assigned_not_loaded"
# Marks a tray taken from the external input that feeds a blank rack slot's hotend.
BYPASS = "bypass"


def dryer_max_temp(dryer: str) -> int:
    """The hottest temperature Studio gives any filament in this dryer's AMS type: a tag is held to it."""
    found = filament_dev_params.max_idle_drying_temp(DRYER_AMS_TYPES[dryer])
    return found if found is not None else _DRYER_MAX_TEMP_FALLBACK


async def load_material_table(db: AsyncSession) -> dict[str, dict[str, int]]:
    """The user's material table (the ``drying_presets`` setting), else the built-in one."""
    result = await db.execute(select(Settings).where(Settings.key == "drying_presets"))
    setting = result.scalar_one_or_none()
    if setting and setting.value:
        try:
            table = json.loads(setting.value)
            if isinstance(table, dict) and table:
                return table
        except json.JSONDecodeError:
            pass
    return DEFAULT_MATERIAL_TABLE


def dryer_type(unit: Mapping[str, Any]) -> str | None:
    """The dryer an AMS unit is ("n3f", "n3s", "n10a", "n11a"), or None when it cannot dry.

    A rack AMS is known by its AMS type (``info``, else unit id 32 / 33); the
    AMS 2 Pro and the AMS HT by ``module_type``, as auto-drying always required.
    Whether a rack AMS has its dryer now (an AMS 3H's zone, the P3C's module)
    is ``drying_preflight.has_dryer``'s to say.
    """
    typed = unit_type(unit)
    if typed is not None and typed[1] in RACK_DRYERS:
        return RACK_DRYERS[typed[1]]
    module_type = str(unit.get("module_type") or "")
    if module_type in RACK_DRYERS.values():
        return module_type
    return module_type if module_type in WHOLE_UNIT_DRYERS else None


def dryer_slots(unit: Mapping[str, Any]) -> tuple[int, ...] | None:
    """The slots the dryer heats: None for a whole-unit dryer, else the dryer's (empty while unreported).

    A rack AMS dries only its dryer's slots, which ``direct_rack.lift_rack_drying``
    puts on the unit (``dry_zone_slots``). Until it has, no slot is known to be
    in the dryer, and none is read as one.
    """
    if dryer_type(unit) in WHOLE_UNIT_DRYERS:
        return None
    return dry_zone_slots(unit)


def is_blank_tray(tray: Mapping[str, Any]) -> bool:
    """Whether the printer reports no filament in this tray (no tray_type)."""
    return not normalize_material(str(tray.get("tray_type") or ""))


def is_physically_empty(tray: Mapping[str, Any]) -> bool:
    """Whether the printer reports no spool in this tray at all.

    ``exists`` (from ``tray_exist_bits``) decides when it is known; else the
    state the firmware gives an empty slot (9 / 10). A blank tray with a spool
    in it is one the printer cannot identify, not an empty one.
    """
    if not is_blank_tray(tray):
        return False
    exists = tray.get("exists")
    if isinstance(exists, bool):
        return not exists
    return as_int(tray.get("state")) in (9, 10)


def dryer_trays(
    unit: Mapping[str, Any], assigned: Mapping[int, Mapping[str, Any]] | None = None
) -> list[tuple[int, dict]]:
    """(slot, tray) for each tray the dryer heats, in slot order.

    A tray's slot is its ``id`` when the unit's ids are distinct, else its
    position. ``assigned`` (``blank_slot_trays``) stands in for a slot the
    printer reports blank; a slot outside the dryer stays outside it.
    """
    raw = unit.get("tray")
    trays = [tray for tray in raw if isinstance(tray, dict)] if isinstance(raw, list) else []
    ids = [as_int(tray.get("id")) for tray in trays]
    known = [tray_id for tray_id in ids if tray_id is not None]
    usable = len(known) == len(trays) and len(set(known)) == len(known)
    slotted = [(known[i] if usable else i, tray) for i, tray in enumerate(trays)]
    slots = dryer_slots(unit)
    if slots is not None:
        slotted = [(slot, tray) for slot, tray in slotted if slot in slots]
    if assigned:
        slotted = [
            (slot, dict(assigned[slot]) if slot in assigned and is_blank_tray(tray) else tray) for slot, tray in slotted
        ]
    return sorted(slotted, key=lambda pair: pair[0])


def bypass_trays(unit: Mapping[str, Any], vt_tray: object) -> dict[int, dict[str, Any]]:
    """{slot: tray} for a rack AMS's physically empty dryer slots whose hotend's external input is loaded.

    Rack slot ``k`` feeds PrintTool ``k + 1``, which external input
    ``256 - (k + 1)`` feeds too (``external_print_tool``). Each tray is a copy
    of the input's, marked ``bypass``. Empty for any AMS but a rack one.
    """
    if dryer_type(unit) not in RACK_DRYERS.values() or not isinstance(vt_tray, list):
        return {}
    loaded: dict[int, dict[str, Any]] = {}
    for vt in vt_tray:
        vt_id = as_int(vt.get("id")) if isinstance(vt, dict) else None
        if vt_id is not None and vt_id in DIRECT_RACK_EXTERNAL_IDS and not is_blank_tray(vt):
            loaded.setdefault(external_print_tool(vt_id) - 1, vt)
    return {
        slot: {**loaded[slot], BYPASS: True}
        for slot, tray in dryer_trays(unit)
        if slot in loaded and is_physically_empty(tray)
    }


def assigned_spool_tray(spool: Any) -> dict[str, Any]:
    """A tray as the printer would report this spool once its filament is fed.

    ``spool`` is a built-in inventory spool, or a Spoolman spool as
    ``_map_spoolman_spool`` maps it (the same field names). ``slicer_filament``
    is a filament id ("GFA01") or a setting id ("GFSA01_07"); either names the
    Studio profile (``normalize_slicer_filament``). A custom preset names none,
    and the spool falls back to its material.
    """

    def field(key: str) -> str:
        value = spool.get(key) if isinstance(spool, Mapping) else getattr(spool, key, None)
        return value.strip() if isinstance(value, str) else ""

    material = field("material")
    preset = field("slicer_filament")
    name = field("slicer_filament_name") or " ".join(part for part in (material, field("subtype")) if part)
    return {
        "tray_type": material,
        "tray_info_idx": normalize_slicer_filament(preset)[0] if preset else "",
        "tray_sub_brands": name,
        ASSIGNED_NOT_LOADED: True,
    }


async def _spoolman_assigned_trays(
    db: AsyncSession, printer_id: int, ams_id: int, blank_slots: set[int]
) -> dict[int, dict[str, Any]]:
    """{slot: tray} for the blank dryer slots Spoolman has a spool assigned to.

    The spool's filament comes from Spoolman. The binding is confirmed by its
    stamp (``spoolman_spool_identity.verdict``): a number that names another
    spool now, or none, is left out of the plan. The plan only reads, so it
    removes no binding; the binding's next confirming writer does. A spool
    Spoolman cannot return, or an archived one, is left out too.
    """
    from backend.app.api.routes._spoolman_helpers import _map_spoolman_spool
    from backend.app.models.spoolman_slot_assignment import SpoolmanSlotAssignment
    from backend.app.services import spoolman, spoolman_spool_identity

    rows = (
        await db.execute(
            select(
                SpoolmanSlotAssignment.tray_id,
                SpoolmanSlotAssignment.spoolman_spool_id,
                SpoolmanSlotAssignment.spool_registered,
            ).where(
                SpoolmanSlotAssignment.printer_id == printer_id,
                SpoolmanSlotAssignment.ams_id == ams_id,
                SpoolmanSlotAssignment.tray_id.in_(blank_slots),
            )
        )
    ).all()
    if not rows:
        return {}
    client = await spoolman.get_spoolman_client()
    if client is None:
        logger.info(
            "Drying plan: Spoolman is not connected, so spools assigned to printer %d AMS %d blank slots are not read",
            printer_id,
            ams_id,
        )
        return {}
    trays: dict[int, dict[str, Any]] = {}
    for tray_id, spool_id, stamp in rows:
        try:
            try:
                raw = await client.get_spool(spool_id)
            except spoolman.SpoolmanNotFoundError:
                raw = None
            if spoolman_spool_identity.verdict(stamp, raw) in (
                spoolman_spool_identity.OTHER,
                spoolman_spool_identity.GONE,
            ):
                logger.info(
                    "Drying plan: Spoolman spool %d (printer %d AMS %d) left out: the number names %s now",
                    spool_id,
                    printer_id,
                    ams_id,
                    "no spool" if raw is None else "another spool",
                )
                continue
            spool = _map_spoolman_spool(raw)
        except Exception as exc:  # noqa: BLE001 - one unreadable spool must not drop the others
            logger.warning(
                "Drying plan: Spoolman spool %d (printer %d AMS %d) not read: %s", spool_id, printer_id, ams_id, exc
            )
            continue
        if not raw.get("archived"):
            trays[int(tray_id)] = assigned_spool_tray(spool)
    return trays


async def assigned_trays(db: AsyncSession, printer_id: int, unit: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    """{slot: tray} for the dryer's blank slots that have an inventory spool assigned.

    Empty when no dryer slot is blank, the usual case, which needs no query.
    The inventory that holds the assignments answers: the built-in one, or in
    Spoolman mode Spoolman's slot rows.
    """
    if dryer_type(unit) is None:
        return {}
    blank_slots = {slot for slot, tray in dryer_trays(unit) if is_blank_tray(tray)}
    if not blank_slots:
        return {}
    ams_id = as_int(unit.get("id")) or 0
    from backend.app.models.spool import Spool
    from backend.app.models.spool_assignment import SpoolAssignment
    from backend.app.services.spool_drying import spoolman_owns_slots

    try:
        if await spoolman_owns_slots(db):
            return await _spoolman_assigned_trays(db, printer_id, ams_id, blank_slots)
        result = await db.execute(
            select(SpoolAssignment.tray_id, Spool)
            .join(Spool, SpoolAssignment.spool_id == Spool.id)
            .where(
                SpoolAssignment.printer_id == printer_id,
                SpoolAssignment.ams_id == ams_id,
                SpoolAssignment.tray_id.in_(blank_slots),
                Spool.archived_at.is_(None),
            )
        )
        return {int(tray_id): assigned_spool_tray(spool) for tray_id, spool in result.all()}
    except Exception as exc:  # noqa: BLE001 - the plan still stands on what the printer reports
        logger.warning("Drying plan: spools assigned to printer %d AMS %d not read: %s", printer_id, ams_id, exc)
        return {}


async def blank_slot_trays(
    db: AsyncSession, printer_id: int, unit: Mapping[str, Any], vt_tray: object
) -> dict[int, dict[str, Any]]:
    """{slot: tray} for the dryer's blank slots that hold a spool anyway: ``dryer_trays``'s ``assigned``.

    Bypass-fed filament (``bypass_trays``) first: the printer reports it, an
    assignment is only what someone last told BamDude. The popover's plan and
    auto-drying both read this.
    """
    return {**await assigned_trays(db, printer_id, unit), **bypass_trays(unit, vt_tray)}


def dryer_humidity_percent(unit: Mapping[str, Any]) -> float | None:
    """The humidity drying acts on: a rack AMS's dryer reading, else the unit's.

    A rack AMS's own humidity is its ambient zone's, which drying cannot lower;
    starting cycles on it would loop until auto-drying suspends the unit.
    """
    if dryer_type(unit) in RACK_DRYERS.values():
        value = unit.get("dry_zone_humidity")
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    return ams_humidity_percent(unit)


@dataclass(frozen=True)
class TrayDrying:
    """One tray of the dryer and what it should be dried at.

    ``source`` None with a ``material`` means no settings were found for it, or
    that the material table opts it out (``opted_out``); with no ``material``
    the slot is empty. Either way it adds nothing to the plan.
    ``fully_dryable`` and ``heat_distortion_temp`` are None when the source
    does not say (tag, material).
    """

    slot: int
    material: str | None
    filament_id: str | None
    name: str | None
    filament: str | None
    source: Source | None
    temp: int | None
    hours: int | None
    fully_dryable: bool | None
    heat_distortion_temp: int | None = None
    opted_out: bool = False
    limiting: bool = False
    longest: bool = False
    assigned_not_loaded: bool = False
    bypass: bool = False


@dataclass(frozen=True)
class DryingPlan:
    """What one AMS dryer should dry at; ``temp`` / ``hours`` / ``filament`` are None when nothing counts.

    ``filament`` is the material the start command names, the limiting tray's.
    ``inlet_safe_temp`` / ``pull_out_slots``: see the module docstring; ``temp``
    and no slots when no spool's heat distortion temperature is below ``temp``.
    """

    ams_id: int
    dryer: str
    printing: bool
    dryer_slots: tuple[int, ...] | None
    trays: tuple[TrayDrying, ...]
    temp: int | None
    hours: int | None
    filament: str | None
    inlet_safe_temp: int | None = None
    pull_out_slots: tuple[int, ...] = ()

    @property
    def limiting_slots(self) -> tuple[int, ...]:
        """The slots whose spool set the temperature."""
        return tuple(tray.slot for tray in self.trays if tray.limiting)

    @property
    def longest_slots(self) -> tuple[int, ...]:
        """The slots whose spool set the time."""
        return tuple(tray.slot for tray in self.trays if tray.longest)


def _number(value: object) -> int | None:
    """A tag number ("55", "8.0", 55) as a positive int, else None ("", "0", missing)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return int(round(number)) if math.isfinite(number) and number > 0 else None


def _mid_print_cap(temp: int) -> int:
    return max(MID_PRINT_FLOOR, temp - MID_PRINT_MARGIN)


def plan_tray(
    slot: int, tray: Mapping[str, Any], dryer: str, material_table: Mapping[str, Mapping[str, int]], printing: bool
) -> TrayDrying:
    """What one tray should be dried at in a dryer of type ``dryer``."""
    tray_type = str(tray.get("tray_type") or "")
    material = normalize_material(tray_type) or None
    filament_id = str(tray.get("tray_info_idx") or "") or None
    name = filament_dev_params.preset_name(filament_id) or (
        str(tray.get("tray_sub_brands") or "").strip() or tray_type.strip() or None
    )
    row = TrayDrying(
        slot,
        material,
        filament_id,
        name,
        None,
        None,
        None,
        None,
        None,
        assigned_not_loaded=bool(tray.get(ASSIGNED_NOT_LOADED)),
        bypass=bool(tray.get(BYPASS)),
    )
    if material is None:
        # An empty slot. Studio does the same: a tray with no filament type has no settings.
        return row
    key = resolve_material_key(tray_type, material_table)
    preset = material_table[key] if key is not None else None
    # The table is user-editable JSON with no per-row validation, so a row can
    # be present and empty. That has always meant "do not dry this material",
    # and it keeps meaning it whatever else knows the filament: an opt-out, not
    # a value Studio's settings override. The material reads below would
    # otherwise fall back to 55 °C / 12 h, which nobody chose.
    if preset is not None and not preset:
        return replace(row, opted_out=True)
    row = replace(row, filament=key or material)
    column = MATERIAL_COLUMNS[dryer]

    studio = filament_dev_params.studio_drying(filament_id, DRYER_AMS_TYPES[dryer])
    if studio is not None:
        if printing:
            temp = min(studio.print_temp, studio.softening, studio.heat_distortion)
            hours = studio.print_hours
        else:
            temp, hours = studio.idle_temp, studio.idle_hours
        return replace(
            row,
            source="studio",
            temp=temp,
            hours=hours,
            fully_dryable=studio.fully_dryable,
            heat_distortion_temp=studio.heat_distortion,
        )

    tag_temp, tag_hours = _number(tray.get("drying_temp")), _number(tray.get("drying_time"))
    if tag_temp is not None and tag_hours is not None:
        temp = min(tag_temp, dryer_max_temp(dryer))
        # Held to the table's temperature for this material and column, where
        # it has one: the tag does not know which AMS dries it.
        table_temp = _number(preset.get(column)) if preset else None
        if table_temp is not None:
            temp = min(temp, table_temp)
        return replace(row, source="tag", temp=_mid_print_cap(temp) if printing else temp, hours=tag_hours)

    if not preset:
        return row
    temp = preset.get(column, 55)
    hours = preset.get(f"{column}_hours", 12)
    return replace(row, source="material", temp=_mid_print_cap(temp) if printing else temp, hours=hours)


def plan_drying(
    unit: Mapping[str, Any],
    material_table: Mapping[str, Mapping[str, int]],
    *,
    printing: bool,
    assigned: Mapping[int, Mapping[str, Any]] | None = None,
) -> DryingPlan | None:
    """The drying plan for one AMS unit (as in ``raw_data["ams"]``), or None when it is not a dryer.

    ``printing``: whether the printer is printing, which lowers each Studio row
    to its printing / softening / heat distortion limit and caps the rest.
    ``assigned``: ``blank_slot_trays`` for the unit.
    """
    dryer = dryer_type(unit)
    if dryer is None:
        return None
    rows = [plan_tray(slot, tray, dryer, material_table, printing) for slot, tray in dryer_trays(unit, assigned)]
    temps = {row.slot: row.temp for row in rows if row.source is not None and row.temp is not None}
    hours_by_slot = {row.slot: row.hours for row in rows if row.source is not None and row.hours is not None}
    temp = min(temps.values(), default=None)
    hours = max(hours_by_slot.values(), default=None)
    # Studio will not start above a loaded spool's heat distortion temperature
    # until that spool's filament end is out of the inlet. While printing each
    # Studio row is already at or below its own, so only an idle cycle has
    # slots to pull out. A spool whose filament was never fed has no end there.
    distortions = {
        row.slot: row.heat_distortion_temp
        for row in rows
        if row.slot in temps and row.heat_distortion_temp is not None and not row.assigned_not_loaded
    }
    pull_out = tuple(slot for slot, hdt in distortions.items() if temp is not None and hdt < temp)
    inlet_safe = min([temp, *(distortions[slot] for slot in pull_out)]) if temp is not None else None
    rows = [
        replace(
            row,
            limiting=row.slot in temps and temps[row.slot] == temp,
            longest=row.slot in hours_by_slot and hours_by_slot[row.slot] == hours,
        )
        for row in rows
    ]
    limiting = next((row for row in rows if row.limiting), None)
    return DryingPlan(
        ams_id=as_int(unit.get("id")) or 0,
        dryer=dryer,
        printing=printing,
        dryer_slots=dryer_slots(unit),
        trays=tuple(rows),
        temp=temp,
        hours=hours,
        filament=limiting.filament if limiting else None,
        inlet_safe_temp=inlet_safe,
        pull_out_slots=pull_out,
    )
