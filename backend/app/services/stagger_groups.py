"""Which stagger group(s) a printer heats in.

Staggered start caps how many printers heat at once. On a farm fed from
several electrical phases the cap is per phase, and the operator describes the
phases with printer tags, printer locations, or both (design:
docs/superpowers/specs/2026-09-05-stagger-groups-design.md). This module turns
that description into one question the scheduler asks in memory:
``groups_for(printer_id)``.

Rules (spec decisions 3, 5, 6):
- A group key is ``(tag_id, location_id)``. An axis that is off, or on with
  nothing picked, contributes ``None``. Both off → the single key ``GLOBAL``,
  today's one bucket, byte for byte.
- A printer with none of the picked tags is a WILDCARD on that axis: it
  belongs to every picked tag's group. Its phase is unknown, so it may be on
  any. Likewise a printer with no picked ancestor on the location axis.
- On the location axis a printer belongs to the nearest picked ancestor of its
  location, the location itself included.
- Two axes on → the Cartesian product.

It also says what a printer adds to those groups while it heats:
``load_for(printer_id)`` — its own ``stagger_load``, else its model's number,
else the default. A number nobody can read is the WHOLE group, never 1: what we
do not know, we count in full.

Loaded once per scheduler tick and never stored on a slot: a tag pinned, or a
load changed, while a printer heats counts on the next tick.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import product
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.utils.printer_models import model_key

logger = logging.getLogger(__name__)

GroupKey = tuple[int | None, int | None]
GLOBAL: GroupKey = (None, None)

SETTING_BY_TAGS = "stagger_split_by_tags"
SETTING_TAG_IDS = "stagger_group_tag_ids"
SETTING_BY_LOCATION = "stagger_split_by_location"
SETTING_LOCATION_IDS = "stagger_group_location_ids"
SETTING_TAG_LIMITS = "stagger_tag_limits"
SETTING_LOCATION_LIMITS = "stagger_location_limits"
SETTING_DEFAULT_LOAD = "stagger_default_load"
SETTING_MODEL_LOADS = "stagger_model_loads"

#: The largest load and the largest limit.
MAX_LOAD = 100_000
#: What a load nobody can read weighs: every limit is smaller, so such a printer heats alone.
WHOLE_GROUP = sys.maxsize

_model_key = lru_cache(maxsize=256)(model_key)


@lru_cache(maxsize=256)
def _warn_once(message: str) -> None:
    """These rows are read on every scheduler tick; a bad one is said once."""
    logger.warning("%s", message)


class LoadFacts(NamedTuple):
    """What one printer's load is worked out from."""

    model: str | None
    own: int | None
    archived: bool = False


def parse_id_list(raw: str | None) -> frozenset[int]:
    """The JSON array a settings row holds, or nothing. Malformed → nothing, said in the log."""
    if not raw or raw == "None":
        return frozenset()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Stagger group id list is not JSON, ignoring: %r", raw)
        return frozenset()
    if not isinstance(parsed, list) or not all(isinstance(v, int) and not isinstance(v, bool) for v in parsed):
        logger.warning("Stagger group id list is not a list of integers, ignoring: %r", raw)
        return frozenset()
    return frozenset(parsed)


def parse_limit_map(raw: str | None) -> dict[int, int]:
    """The JSON object a limits row holds (``{"5": 2}``), or nothing. Malformed → nothing, said in the log.

    Lenient on purpose — this runs on every scheduler tick, where a bad row must
    degrade to "no override", never to a stalled queue. The settings validator is
    the strict half; it refuses the shapes this drops.
    """
    if not raw or raw == "None":
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Stagger limit map is not JSON, ignoring: %r", raw)
        return {}
    if not isinstance(parsed, dict):
        logger.warning("Stagger limit map is not an object, ignoring: %r", raw)
        return {}
    limits: dict[int, int] = {}
    for key, value in parsed.items():
        try:
            ident = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            limits[ident] = value
    return limits


def _load(value: object) -> int | None:
    """A readable load, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_LOAD else None


def parse_default_load(raw: str | None) -> int:
    """The default load; a missing row is 1, an unreadable one the whole group."""
    if not raw or raw == "None":
        return 1
    try:
        load = _load(int(raw))
    except ValueError:
        load = None
    if load is None:
        _warn_once(f"Staggered start: the default load is unreadable, such printers heat alone: {raw!r}")
        return WHOLE_GROUP
    return load


def parse_model_loads(raw: str | None) -> dict[str, int] | None:
    """``{"H2D": 4}`` keyed by ``model_key``; an unreadable number is the whole group, an unreadable
    object None -- then nobody knows any model's load. Two spellings of one model: the heavier."""
    if not raw or raw == "None":
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = None
    if not isinstance(parsed, dict):
        _warn_once(f"Staggered start: the models' loads are unreadable, such printers heat alone: {raw!r}")
        return None
    loads: dict[str, int] = {}
    for model, value in parsed.items():
        load = _load(value)
        if load is None:
            _warn_once(f"Staggered start: the load of {model!r} is unreadable, it heats alone: {value!r}")
            load = WHOLE_GROUP
        key = _model_key(model)
        loads[key] = max(load, loads.get(key, 0))
    return loads


@dataclass(frozen=True)
class StaggerSplit:
    """The eight settings, parsed. ``active`` is what the scheduler branches on."""

    by_tags: bool = False
    tag_ids: frozenset[int] = frozenset()
    by_location: bool = False
    location_ids: frozenset[int] = frozenset()
    # Per-group cap overrides (spec 2026-09-06, decision 1): id → cap. A missing
    # id means the global ``stagger_concurrent``. Plain dicts: nothing hashes a
    # split, and a frozen dataclass only fails on hash, not on construction.
    tag_limits: Mapping[int, int] = field(default_factory=dict)
    location_limits: Mapping[int, int] = field(default_factory=dict)
    # What a printer adds to its groups: ``model_key`` → load, None when the row is unreadable.
    default_load: int = 1
    model_loads: Mapping[str, int] | None = field(default_factory=dict)

    @property
    def tags_active(self) -> bool:
        return self.by_tags and bool(self.tag_ids)

    @property
    def location_active(self) -> bool:
        return self.by_location and bool(self.location_ids)

    @property
    def active(self) -> bool:
        return self.tags_active or self.location_active

    @classmethod
    async def from_settings(cls, db: AsyncSession) -> StaggerSplit:
        """The eight rows in ONE round-trip.

        This runs on every scheduler tick, so the keys are read with a single
        ``IN`` query rather than eight separate ``get_setting`` calls. A key with
        no row reads as None — exactly what ``get_setting`` returned for it — so
        the parsing below is unchanged.
        """
        from backend.app.models.settings import Settings

        def _bool(value: str | None) -> bool:
            return (value or "false").lower() == "true"

        rows = await db.execute(
            select(Settings.key, Settings.value).where(
                Settings.key.in_(
                    [
                        SETTING_BY_TAGS,
                        SETTING_TAG_IDS,
                        SETTING_BY_LOCATION,
                        SETTING_LOCATION_IDS,
                        SETTING_TAG_LIMITS,
                        SETTING_LOCATION_LIMITS,
                        SETTING_DEFAULT_LOAD,
                        SETTING_MODEL_LOADS,
                    ]
                )
            )
        )
        values: dict[str, str | None] = dict(rows.all())

        return cls(
            by_tags=_bool(values.get(SETTING_BY_TAGS)),
            tag_ids=parse_id_list(values.get(SETTING_TAG_IDS)),
            by_location=_bool(values.get(SETTING_BY_LOCATION)),
            location_ids=parse_id_list(values.get(SETTING_LOCATION_IDS)),
            tag_limits=parse_limit_map(values.get(SETTING_TAG_LIMITS)),
            location_limits=parse_limit_map(values.get(SETTING_LOCATION_LIMITS)),
            default_load=parse_default_load(values.get(SETTING_DEFAULT_LOAD)),
            model_loads=parse_model_loads(values.get(SETTING_MODEL_LOADS)),
        )


class StaggerGroupResolver:
    """Built once from a session; every question after that is answered in memory."""

    def __init__(
        self,
        split: StaggerSplit,
        *,
        tags_by_printer: dict[int, frozenset[int]],
        tag_names: dict[int, str],
        tag_colors: dict[int, str | None] | None = None,
        location_by_printer: dict[int, int | None],
        parent_by_location: dict[int, int | None],
        location_names: dict[int, str],
        load_facts: Mapping[int, LoadFacts] | None = None,
    ) -> None:
        self.split = split
        self._load_facts = load_facts or {}
        # Only ids that still exist: a deleted tag left in Settings is nobody's group.
        self._tag_ids: frozenset[int] = (
            frozenset(t for t in split.tag_ids if t in tag_names) if split.tags_active else frozenset()
        )
        self._location_ids: frozenset[int] = (
            frozenset(loc for loc in split.location_ids if loc in location_names)
            if split.location_active
            else frozenset()
        )
        self._tags_by_printer = tags_by_printer
        self._tag_names = tag_names
        self._tag_colors = tag_colors or {}
        self._location_by_printer = location_by_printer
        self._parent_by_location = parent_by_location
        self._location_names = location_names

    @classmethod
    def global_only(cls) -> StaggerGroupResolver:
        """One bucket for everyone, each weighing one — what a disabled stagger means."""
        return cls(
            StaggerSplit(),
            tags_by_printer={},
            tag_names={},
            location_by_printer={},
            parent_by_location={},
            location_names={},
        )

    @classmethod
    async def load(cls, db: AsyncSession, split: StaggerSplit) -> StaggerGroupResolver:
        from backend.app.models.printer import Printer

        load_facts: dict[int, LoadFacts] = {}
        location_by_printer: dict[int, int | None] = {}
        for printer_id, model, own, archived, location_id in (
            await db.execute(
                select(Printer.id, Printer.model, Printer.stagger_load, Printer.archived, Printer.location_id)
            )
        ).all():
            load_facts[printer_id] = LoadFacts(model, own, bool(archived))
            location_by_printer[printer_id] = location_id

        tags_by_printer: dict[int, set[int]] = {}
        tag_names: dict[int, str] = {}
        tag_colors: dict[int, str | None] = {}
        parent_by_location: dict[int, int | None] = {}
        location_names: dict[int, str] = {}

        if split.tags_active:
            from backend.app.models.printer_tag import PrinterTag, PrinterTagLink

            for tag_id, name, color in (
                await db.execute(
                    select(PrinterTag.id, PrinterTag.name, PrinterTag.color).where(PrinterTag.id.in_(split.tag_ids))
                )
            ).all():
                tag_names[tag_id] = name
                tag_colors[tag_id] = color
            for printer_id, tag_id in (
                await db.execute(
                    select(PrinterTagLink.printer_id, PrinterTagLink.tag_id).where(
                        PrinterTagLink.tag_id.in_(split.tag_ids)
                    )
                )
            ).all():
                tags_by_printer.setdefault(printer_id, set()).add(tag_id)

        if split.location_active:
            from backend.app.models.printer_location import PrinterLocation

            for loc_id, parent_id, name in (
                await db.execute(select(PrinterLocation.id, PrinterLocation.parent_id, PrinterLocation.name))
            ).all():
                parent_by_location[loc_id] = parent_id
                location_names[loc_id] = name

        return cls(
            split,
            tags_by_printer={k: frozenset(v) for k, v in tags_by_printer.items()},
            tag_names=tag_names,
            tag_colors=tag_colors,
            location_by_printer=location_by_printer,
            parent_by_location=parent_by_location,
            location_names=location_names,
            load_facts=load_facts,
        )

    # ── what is in effect ─────────────────────────────────────────────────

    @property
    def tags_split(self) -> bool:
        return bool(self._tag_ids)

    @property
    def location_split(self) -> bool:
        return bool(self._location_ids)

    # ── axis values ───────────────────────────────────────────────────────

    def _own_tags(self, printer_id: int) -> frozenset[int]:
        return self._tags_by_printer.get(printer_id, frozenset()) & self._tag_ids

    def _tag_values(self, printer_id: int) -> frozenset[int | None]:
        if not self._tag_ids:
            return frozenset({None})
        return self._own_tags(printer_id) or self._tag_ids  # wildcard: every picked tag

    def _nearest_picked_location(self, printer_id: int) -> int | None:
        """Up the parent chain from the printer's own place. The visited set is not
        paranoia: a ring here would spin inside the scheduler tick."""
        current = self._location_by_printer.get(printer_id)
        seen: set[int] = set()
        while current is not None and current not in seen:
            if current in self._location_ids:
                return current
            seen.add(current)
            current = self._parent_by_location.get(current)
        return None

    def _location_values(self, printer_id: int) -> frozenset[int | None]:
        if not self._location_ids:
            return frozenset({None})
        nearest = self._nearest_picked_location(printer_id)
        return frozenset({nearest}) if nearest is not None else self._location_ids  # wildcard

    # ── questions ─────────────────────────────────────────────────────────

    def groups_for(self, printer_id: int) -> frozenset[GroupKey]:
        return frozenset(product(self._tag_values(printer_id), self._location_values(printer_id)))

    def is_wildcard(self, printer_id: int) -> bool:
        tag_wild = bool(self._tag_ids) and not self._own_tags(printer_id)
        location_wild = bool(self._location_ids) and self._nearest_picked_location(printer_id) is None
        return tag_wild or location_wild

    @property
    def universe(self) -> frozenset[GroupKey]:
        tags: frozenset[int | None] = self._tag_ids or frozenset({None})
        locations: frozenset[int | None] = self._location_ids or frozenset({None})
        return frozenset(product(tags, locations))

    def label(self, key: GroupKey) -> str | None:
        """The group's name: "Фаза 1 · Цех 2". None for the global group."""
        tag_id, location_id = key
        parts = [
            self._tag_names.get(tag_id) if tag_id is not None else None,
            self._location_names.get(location_id) if location_id is not None else None,
        ]
        present = [p for p in parts if p]
        return " · ".join(present) if present else None

    def color_for(self, key: GroupKey) -> str | None:
        """The colour of the group's tag, for the banner. A location-only group has none."""
        return self._tag_colors.get(key[0]) if key[0] is not None else None

    def load_for(self, printer_id: int) -> int:
        """What the printer adds to each of its groups while it heats: its own number, its model's, the default."""
        facts = self._load_facts.get(printer_id)
        if facts is not None and facts.own is not None:
            own = _load(facts.own)
            if own is None:
                _warn_once(
                    f"Staggered start: printer {printer_id} has an unreadable load, it heats alone: {facts.own!r}"
                )
            return own or WHOLE_GROUP
        if self.split.model_loads is None:
            return WHOLE_GROUP
        key = _model_key(facts.model) if facts is not None and facts.model else ""
        return self.split.model_loads.get(key, self.split.default_load)

    @property
    def loads_uneven(self) -> bool:
        """Whether some printer of the farm weighs other than 1 -- the limit then counts loads, not printers."""
        return any(self.load_for(p) != 1 for p, facts in self._load_facts.items() if not facts.archived)

    def cap_for(self, key: GroupKey, global_cap: int) -> int:
        """Each active axis overrides the default; their intersection takes the minimum.

        An empty override inherits ``global_cap`` on that axis only. No axes
        means the farm-wide default. Zero remains zero for disabled snapshots.
        """
        if global_cap <= 0:
            return global_cap
        tag_id, location_id = key
        caps = []
        if tag_id is not None and tag_id in self._tag_ids:
            caps.append(self.split.tag_limits.get(tag_id, global_cap))
        if location_id is not None and location_id in self._location_ids:
            caps.append(self.split.location_limits.get(location_id, global_cap))
        return min(caps) if caps else global_cap
