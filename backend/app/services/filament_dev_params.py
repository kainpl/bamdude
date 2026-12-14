"""A spool's drying, softening and vitrification temperatures — looked up as Bambu Studio looks them up.

Studio reads them from the filament preset the tray names. The presets'
values are mirrored in ``data/filament_dev_params.json`` by
``scripts/sync_bs_filament_dev_params.py``; the lookup is Studio's:

* the tray's exact filament id (``tray_info_idx``) among the system presets
  (``DevUtilBackend::GetFilamentDryingPreset``, ``DevUtilBackend.cpp:163-198``);
* drying without one — Bambu PLA Basic ``GFA00``, as BS62's dryer takes an
  unknown or preset-less tray (``DevDryer::GetTrayFilamentDryingInfo``,
  ``FALLBACK_FILAMENT_ID``);
* the chamber check before a load without one — 43 °C (BS62
  ``check_chamber_soft_temp``: "an unknown filament counts as 43").

There is no "generic profile of the material" step: Studio has none. The
drying plan (``services/drying_plan.py``) asks ``studio_drying``, which answers
only for the exact id: its own fallbacks (the spool's tag, the material table)
come after Studio's profile, not Bambu PLA Basic's.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from backend.app.utils.tray_ids import AmsType

_DATA = Path(__file__).resolve().parents[1] / "data" / "filament_dev_params.json"

FALLBACK_FILAMENT_ID = "GFA00"
#: BS62 ``check_chamber_soft_temp``'s value for a filament without a preset.
UNKNOWN_VITRIFICATION = 43
#: The chamber stays this far below the vitrification temperature (``SOFT_TEMP_MARGIN``).
SOFT_TEMP_MARGIN = 5

#: ``filament_dev_ams_drying_temperature`` / ``_time``: ``(idle, print)`` index per AMS type
#: (``DevUtilBackend.cpp:66-78``).
_DRYING_INDEX = {
    AmsType.N3F: (0, 2),
    AmsType.N3S: (1, 3),
    AmsType.ZMULTI_A: (4, 5),
    AmsType.ZMULTI_B: (6, 7),
}
#: ``filament_dev_drying_softening_temperature`` / ``…heat_distortion…``: one value per AMS type.
_PER_TYPE_INDEX = {AmsType.N3F: 0, AmsType.N3S: 1, AmsType.ZMULTI_A: 2, AmsType.ZMULTI_B: 3}
#: ``filament_dev_ams_drying_ams_limitations`` codes.
_LIMITATION_CODE = {AmsType.N3F: "0", AmsType.N3S: "1", AmsType.ZMULTI_A: "2", AmsType.ZMULTI_B: "3"}


@lru_cache(maxsize=1)
def _table() -> dict:
    return json.loads(_DATA.read_text(encoding="utf-8"))


def entry(filament_id: str | None) -> dict | None:
    """The mirrored preset of exactly this filament id, else None."""
    if not filament_id:
        return None
    return _table()["filaments"].get(filament_id)


def _drying_entry(filament_id: str | None) -> dict:
    return entry(filament_id) or _table()["filaments"][FALLBACK_FILAMENT_ID]


def _at(values: object, index: int) -> int | None:
    """``ConfigOptionFloats::get_at``: an old one-value preset answers its only value."""
    if not isinstance(values, list) or not values:
        return None
    value = values[index] if index < len(values) else values[0]
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def vitrification(filament_id: str | None) -> int:
    """The filament's ``temperature_vitrification``; 43 without its preset (BS62)."""
    found = entry(filament_id)
    if found is None:
        return UNKNOWN_VITRIFICATION
    value = found.get("temperature_vitrification")
    return int(value) if isinstance(value, (int, float)) else UNKNOWN_VITRIFICATION


def chamber_limit(filament_id: str | None) -> int:
    """The chamber temperature a load must stay below (BS62 ``check_chamber_soft_temp``)."""
    return vitrification(filament_id) - SOFT_TEMP_MARGIN


def softening(filament_id: str | None, ams_type: AmsType) -> int:
    """``filament_dev_drying_softening_temperature`` for this AMS type — the drying ``cooling_temp``."""
    index = _PER_TYPE_INDEX.get(ams_type, 0)
    value = _at(_drying_entry(filament_id).get("filament_dev_drying_softening_temperature"), index)
    return value if value is not None else 50


def dries_completely(filament_id: str | None, ams_type: AmsType) -> bool:
    """Whether the preset lists this AMS type in ``filament_dev_ams_drying_ams_limitations`` (else Studio warns)."""
    code = _LIMITATION_CODE.get(ams_type)
    listed = _drying_entry(filament_id).get("filament_dev_ams_drying_ams_limitations")
    return code is None or not isinstance(listed, list) or code in listed


@dataclass(frozen=True)
class StudioDrying:
    """Studio's drying settings of one filament in one AMS type, as its drying window reads them (BS62 ``DevDryer``).

    ``idle_*`` while the printer is idle, ``print_*`` while it prints; the
    softening and heat distortion temperatures are the AMS type's own.
    """

    idle_temp: int
    idle_hours: int
    print_temp: int
    print_hours: int
    softening: int
    heat_distortion: int
    fully_dryable: bool


def studio_drying(filament_id: str | None, ams_type: AmsType) -> StudioDrying | None:
    """The drying settings of exactly this filament id's preset in this AMS type; None without one.

    No Bambu PLA Basic fallback here, unlike the softening temperature: a
    filament Studio has no profile for is dried by what the drying plan knows
    of it instead (its tag, the material table).
    """
    found = entry(filament_id)
    indexes = _DRYING_INDEX.get(ams_type)
    if found is None or indexes is None:
        return None
    per_type = _PER_TYPE_INDEX[ams_type]
    values = (
        _at(found.get("filament_dev_ams_drying_temperature"), indexes[0]),
        _at(found.get("filament_dev_ams_drying_time"), indexes[0]),
        _at(found.get("filament_dev_ams_drying_temperature"), indexes[1]),
        _at(found.get("filament_dev_ams_drying_time"), indexes[1]),
        _at(found.get("filament_dev_drying_softening_temperature"), per_type),
        _at(found.get("filament_dev_ams_drying_heat_distortion_temperature"), per_type),
    )
    if any(value is None for value in values):
        return None
    idle_temp, idle_hours, print_temp, print_hours, soft, distortion = (int(value) for value in values)
    return StudioDrying(
        idle_temp, idle_hours, print_temp, print_hours, soft, distortion, dries_completely(filament_id, ams_type)
    )


@lru_cache(maxsize=8)
def max_idle_drying_temp(ams_type: AmsType) -> int | None:
    """The hottest idle drying temperature Studio gives any filament in this AMS type; None for a type it has none for."""
    temps = [
        found.idle_temp
        for filament_id in _table()["filaments"]
        if (found := studio_drying(filament_id, ams_type)) is not None
    ]
    return max(temps, default=None)


def preset_name(filament_id: str | None) -> str | None:
    """The preset's name as Studio shows it ("Bambu PLA Basic"), None without its preset."""
    found = entry(filament_id)
    name = str(found.get("preset") or "").split(" @", 1)[0].strip() if found else ""
    return name or None


def preset_type(filament_id: str | None) -> str | None:
    """The preset's ``filament_type`` (``PLA``, ``PETG`` ...), None without its preset."""
    found = entry(filament_id)
    return found.get("filament_type") if found else None


def high_temp_filament_types() -> frozenset[str]:
    """``resources/info/filament_info.json`` ``high_temp_filament`` (the low-temperature-residue check)."""
    return frozenset(_table()["high_temp_filament"])


def low_temp_filament_types() -> frozenset[str]:
    return frozenset(_table()["low_temp_filament"])
