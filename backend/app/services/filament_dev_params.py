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

There is no "generic profile of the material" step: Studio has none.
"""

from __future__ import annotations

import json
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


def drying_defaults(filament_id: str | None, ams_type: AmsType, *, printing: bool = False) -> tuple[int, int] | None:
    """``(temperature, hours)`` Studio proposes for drying this filament in this AMS type; None when it has none."""
    indexes = _DRYING_INDEX.get(ams_type)
    if indexes is None:
        return None
    index = indexes[1] if printing else indexes[0]
    preset = _drying_entry(filament_id)
    temp = _at(preset.get("filament_dev_ams_drying_temperature"), index)
    hours = _at(preset.get("filament_dev_ams_drying_time"), index)
    if temp is None or hours is None:
        return None
    return temp, hours


def dries_completely(filament_id: str | None, ams_type: AmsType) -> bool:
    """Whether the preset lists this AMS type in ``filament_dev_ams_drying_ams_limitations`` (else Studio warns)."""
    code = _LIMITATION_CODE.get(ams_type)
    listed = _drying_entry(filament_id).get("filament_dev_ams_drying_ams_limitations")
    return code is None or not isinstance(listed, list) or code in listed


def preset_type(filament_id: str | None) -> str | None:
    """The preset's ``filament_type`` (``PLA``, ``PETG`` ...), None without its preset."""
    found = entry(filament_id)
    return found.get("filament_type") if found else None


def high_temp_filament_types() -> frozenset[str]:
    """``resources/info/filament_info.json`` ``high_temp_filament`` (the low-temperature-residue check)."""
    return frozenset(_table()["high_temp_filament"])


def low_temp_filament_types() -> frozenset[str]:
    return frozenset(_table()["low_temp_filament"])
