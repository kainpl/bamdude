"""The nozzle temperature range a spool's preset carries (upstream #3769).

The spool dialog offers the range as an optional field and fills it in from
the filament the person picks, so a spool made from a preset does not need the
range typed a second time. Nothing is stored here: the caller gets the numbers,
and the dialog saves them only while they are still in the field.

A spool's identity is its filament family, and a family has one preset per
printer and nozzle whose ranges can differ (Bambu TPU 90A: 200–240 °C on most
printers, 200–250 °C on the H2D). A range stored on the spool replaces every
printer's own preset range when the spool is assigned to a slot
(``slot_assignment.build_slot_assignment``), so a family answers a range only
when all of its presets that state one agree; otherwise it answers none, and
each printer keeps its own preset's range. Upstream took Orca's ``@base``
profile from GitHub instead; ours reads what is already here:

- a system family: its presets in the bundled catalogue (no network);
- a family of the user's own: its preset mirrors the caller may use — shared
  ones, and their own when they may use the cloud (the assign path's rule);
- a legacy preset code (a setting id, a cloud id, a local preset number):
  that one preset's range, through :func:`filament_identity.resolve_raw`.

Anything unknown and any preset without a range gives ``None``: no range is an
answer, not an error.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.user_filament import UserFilamentPreset
from backend.app.services import filament_identity
from backend.app.utils import filament_catalog as catalog

RangeSource = Literal["system", "cloud", "local"]


@dataclass(frozen=True)
class PresetNozzleRange:
    min: int
    max: int
    source: RangeSource


def _valid(low: object, high: object) -> tuple[int, int] | None:
    """The pair as a range, or ``None`` when it is not one (missing, zero, or not ascending)."""
    if not isinstance(low, int) or not isinstance(high, int) or isinstance(low, bool) or isinstance(high, bool):
        return None
    if low <= 0 or high <= low:
        return None
    return low, high


def _agreed(pairs: list[tuple[object, object]]) -> tuple[int, int] | None:
    """The one range every pair that states one gives, or ``None`` when there is none or they differ."""
    ranges = {r for r in (_valid(low, high) for low, high in pairs) if r is not None}
    return ranges.pop() if len(ranges) == 1 else None


def _source_of(origin: str | None) -> RangeSource:
    if origin == "system":
        return "system"
    return "local" if origin == "local" else "cloud"


async def _user_family_range(db: AsyncSession, family_id: str, owner_user_id: int | None) -> PresetNozzleRange | None:
    owner = UserFilamentPreset.owner_user_id
    visible = owner.is_(None) if owner_user_id is None else or_(owner.is_(None), owner == owner_user_id)
    rows = (
        await db.execute(
            select(UserFilamentPreset.nozzle_temp_min, UserFilamentPreset.nozzle_temp_max, UserFilamentPreset.source)
            .where(UserFilamentPreset.family_filament_id == family_id)
            .where(visible)
        )
    ).all()
    agreed = _agreed([(row.nozzle_temp_min, row.nozzle_temp_max) for row in rows])
    if agreed is None:
        return None
    sources = {row.source for row in rows if _valid(row.nozzle_temp_min, row.nozzle_temp_max) is not None}
    return PresetNozzleRange(*agreed, source="local" if sources == {"local"} else "cloud")


async def resolve_preset_nozzle_range(
    db: AsyncSession,
    slicer_filament: str | None,
    *,
    owner_user_id: int | None,
) -> PresetNozzleRange | None:
    """The nozzle temperature range of the filament ``slicer_filament`` names, or ``None``.

    ``owner_user_id`` is the person whose own cloud mirrors may answer: the
    caller (or an API key's owner) when they may use the cloud, else ``None``
    (shared presets only).
    """
    value = (slicer_filament or "").strip()
    if not value:
        return None

    if catalog.get_family(value) is not None:
        agreed = _agreed([(p.nozzle_temp_min, p.nozzle_temp_max) for p in catalog.presets_for_family(value)])
        return PresetNozzleRange(*agreed, source="system") if agreed else None

    if (await filament_identity.resolve_tray(db, value)).family is not None:
        return await _user_family_range(db, value, owner_user_id)

    resolved = await filament_identity.resolve_raw(db, value, owner_user_id=owner_user_id, scope_cloud_presets=True)
    pair = _valid(resolved.nozzle_temp_min, resolved.nozzle_temp_max)
    if resolved.family is None or pair is None:
        return None
    return PresetNozzleRange(*pair, source=_source_of(resolved.origin))
