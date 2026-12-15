"""Built-in inventory stock per filament identity (upstream #3590, G02 N16).

What the AutoQueue dialog offers beside the loaded filaments («In inventory, not
loaded») and what the queue asks before it writes «none left in inventory». An
entry is keyed like a filament override: type + colour, plus the variant
(``tray_info_idx``) only where it is needed to tell variants apart. Spoolman
mode has no built-in stock, so everything here answers ``None``.

A spool's identity is the one its slot gets, read without a printer: the type
of its family (a spool without one keeps ITS type, ``inv-a-spool-without-a-
profile-keeps-its-type``), the routing reading of that type, the family id as
the variant unless the family is a generic one, and the colour of its ``rgba``.
A spool without a colour has no identity here — no colour is not white.

Why the variant is rare: a tray reports its own id after a K-profile realign, a
per-model preset or a manual load, so an entry carries one only when the active
inventory holds more than one specific id for the same type + colour; otherwise
the group is one entry per type + colour.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.spool import Spool
from backend.app.utils.color_utils import forced_colors_match
from backend.app.utils.filament_catalog import generic_family_ids, get_family
from backend.app.utils.filament_types import canonical_filament_type, routing_filament_type

SETTING_KEY = "filament_override_inventory"


def colour_key(value: str | None) -> str | None:
    """``RRGGBB`` upper-cased, or ``None`` for anything that is not a colour."""
    value = (value or "").strip().lstrip("#").upper()
    if len(value) not in (6, 8) or any(c not in "0123456789ABCDEF" for c in value):
        return None
    return value[:6]


@dataclass(frozen=True)
class SpoolIdentity:
    type: str  # the routing reading of the slot's type ("PLA", "PLA-S")
    color: str  # "#RRGGBB"
    tray_info_idx: str  # "" unless a specific (non-generic) family


def spool_identity(material: str | None, family_id: str | None, rgba: str | None) -> SpoolIdentity | None:
    """The identity a spool's slot gets, or ``None`` when it has no type or no colour."""
    colour = colour_key(rgba)
    if colour is None:
        return None
    family = get_family(family_id) if family_id else None
    slot_type = ((family.filament_type if family is not None else None) or material or "").strip()
    if not slot_type:
        return None
    idx = family.filament_id if family is not None and family.filament_id not in generic_family_ids() else ""
    return SpoolIdentity(routing_filament_type(slot_type.upper(), family_id), f"#{colour}", idx)


def identity_matches(
    a_type: str | None,
    a_color: str | None,
    a_idx: str | None,
    b_type: str | None,
    b_color: str | None,
    b_idx: str | None,
) -> bool:
    """A forced channel's match: type as routing compares it, the colour (``forced_colors_match``: one no eye
    tells apart counts, #3763), and the variant when both name one."""
    if canonical_filament_type(a_type) != canonical_filament_type(b_type):
        return False
    if not forced_colors_match(a_color, b_color):
        return False
    return not (a_idx and b_idx and a_idx != b_idx)


@dataclass(frozen=True)
class StockEntry:
    type: str
    color: str  # "#RRGGBB"
    tray_info_idx: str
    subtype: str
    color_name: str
    rgba: str | None
    extra_colors: str | None
    effect_type: str | None
    spool_count: int  # active spools not known to be empty (an unknown weight counts as present)
    remaining_grams: float  # an unknown weight adds 0 g
    unknown_weight_spools: int = 0  # of ``spool_count``: so ``remaining_grams`` is a lower bound, not the stock


def _most_common(values: Iterable[str]) -> str:
    counted = Counter(v for v in values if v)
    return counted.most_common(1)[0][0] if counted else ""


_COLUMNS = (
    Spool.id,
    Spool.material,
    Spool.subtype,
    Spool.color_name,
    Spool.rgba,
    Spool.extra_colors,
    Spool.effect_type,
    Spool.filament_family_id,
    Spool.label_weight,
    Spool.weight_used,
    Spool.archived_at,
)


async def inventory_stock(
    db: AsyncSession, *, include_archived: bool = False, collapse_idx: bool = True
) -> list[StockEntry] | None:
    """Stock grouped by type + colour (+ variant where variants differ); ``None`` in Spoolman mode.

    Counts and grams come from active spools only. ``include_archived`` adds the
    groups only archived spools still name (count 0), so a lookup can tell «ran
    out» from «never stocked». ``collapse_idx=False`` keeps every specific variant
    as its own entry, so a lookup for one variant does not count another's spools.
    """
    from backend.app.services.spoolman_source_changes import mode_on as spoolman_mode_on  # noqa: PLC0415

    if await spoolman_mode_on(db):
        return None
    query = select(*_COLUMNS).order_by(Spool.id)
    if not include_archived:
        query = query.where(Spool.archived_at.is_(None))
    rows = (await db.execute(query)).all()

    idents = [(row, spool_identity(row.material, row.filament_family_id, row.rgba)) for row in rows]
    idents = [(row, ident) for row, ident in idents if ident is not None]
    # The distinct specific variants per type + colour among the ACTIVE spools decide which groups keep theirs.
    variants: dict[tuple[str, str], set[str]] = {}
    for row, ident in idents:
        if ident.tray_info_idx and row.archived_at is None:
            variants.setdefault((canonical_filament_type(ident.type), ident.color), set()).add(ident.tray_info_idx)

    groups: dict[tuple[str, str, str], list[tuple[object, SpoolIdentity]]] = {}
    for row, ident in idents:
        base = (canonical_filament_type(ident.type), ident.color)
        idx = ident.tray_info_idx if not collapse_idx or len(variants.get(base, ())) > 1 else ""
        groups.setdefault((*base, idx), []).append((row, ident))

    entries: list[StockEntry] = []
    for (_canonical, colour, idx), members in groups.items():
        active = [row for row, _ in members if row.archived_at is None]
        count = 0
        unknown = 0
        grams = 0.0
        for row in active:
            if (row.label_weight or 0) <= 0:
                count += 1  # weight unknown: present, never «none left»
                unknown += 1
                continue
            remaining = max(0.0, float(row.label_weight) - float(row.weight_used or 0))
            if remaining > 0:
                count += 1
                grams += remaining
        representative = (active or [row for row, _ in members])[0]
        entries.append(
            StockEntry(
                # Aliases (PA-CF / PAHT-CF) share one entry; the most common spelling names it.
                type=_most_common(ident.type for _, ident in members),
                color=colour,
                tray_info_idx=idx,
                subtype=_most_common((row.subtype or "") for row, _ in members),
                color_name=_most_common((row.color_name or "").strip() for row, _ in members),
                rgba=representative.rgba,
                extra_colors=representative.extra_colors,
                effect_type=representative.effect_type,
                spool_count=count,
                remaining_grams=round(grams, 1),
                unknown_weight_spools=unknown,
            )
        )
    entries.sort(key=lambda e: (e.spool_count == 0, e.type, e.color, e.tray_info_idx))
    return entries


def stock_in(
    entries: Iterable[StockEntry], type: str, color: str, tray_info_idx: str | None
) -> tuple[int, float] | None:
    """(spool count, remaining grams) of the entries a forced channel matches.

    ``None`` when no entry matches: the inventory never knew this filament, which
    is not «none left». A channel without a variant matches every variant.
    """
    known = False
    count = 0
    grams = 0.0
    for entry in entries:
        if identity_matches(type, color, tray_info_idx, entry.type, entry.color, entry.tray_info_idx):
            known = True
            count += entry.spool_count
            grams += entry.remaining_grams
    return (count, grams) if known else None


class StockLookup:
    """The inventory's stock, read at most once and only when a forced channel asks (one queue pass).

    Unknown is not zero: Spoolman mode, a failed read and a filament the
    inventory never held all answer «not out of stock». The read runs in a
    savepoint, so a failure cannot poison the caller's session. ``failed`` says
    the read was tried and failed: what was sent for a channel stays, since
    nothing was learnt about it.
    """

    def __init__(self) -> None:
        self._entries: tuple[list[StockEntry] | None] | None = None
        self.failed = False

    async def entries(self, db: AsyncSession) -> list[StockEntry] | None:
        if self._entries is None:
            entries: list[StockEntry] | None = None
            try:
                async with db.begin_nested():
                    entries = await inventory_stock(db, include_archived=True, collapse_idx=False)
            except Exception as exc:  # noqa: BLE001 — a hint, never the pass's failure
                import logging  # noqa: PLC0415

                logging.getLogger(__name__).warning("Inventory stock lookup failed: %s", exc)
                self.failed = True
            self._entries = (entries,)
        return self._entries[0]

    async def none_left(self, db: AsyncSession, type: str, color: str, tray_info_idx: str | None) -> bool | None:
        """True when the inventory knew this filament and has no spool of it left; ``None`` when the inventory
        could not be read."""
        entries = await self.entries(db)
        if entries is None:
            return None
        stock = stock_in(entries, type, color, tray_info_idx)
        return stock is not None and stock[0] == 0


@dataclass(frozen=True)
class OutOfStock:
    """A strict channel a job waits for whose filament the inventory has none of (G02 N16).

    ``key`` is the observed fact a notice is sent once for; ``text`` is how the
    waiting reason named it, for the notice's body; ``shown`` is the phrase the
    waiting reason carries for it («… – none left in inventory»), by which a
    restart tells a fact the row already showed.
    """

    slot: int
    type: str
    color: str
    tray_info_idx: str
    text: str = ""
    shown: str = ""

    @property
    def key(self) -> tuple:
        return (self.slot, canonical_filament_type(self.type), self.color, self.tray_info_idx)


def reason_shows(reason: str | None, phrase: str) -> bool:
    """Whether a waiting reason carries ``phrase`` (an :class:`OutOfStock`'s ``shown``) as its own words. Every
    sentence puts a space, or the reason's start, before a channel's phrase, so «PA-CF in Black – none left» is not
    read inside «PPA-CF in Black – none left»."""
    return bool(phrase) and f" {phrase}" in f" {reason or ''}"


async def none_left_channel(
    db: AsyncSession, stock: StockLookup | None, slots: list[dict] | None, slot_id
) -> OutOfStock | None:
    """The channel ``slot_id`` of ``slots`` (``filament_routing.effective_slots``) when it is strict,
    names a colour, and the inventory knew that filament and has none of it left; else ``None``.

    ``stock`` is ``None`` while the setting is off: nothing is asked then.
    """
    if stock is None or not slots or slot_id is None:
        return None
    slot = next((s for s in slots if s.get("slot_id") == slot_id), None)
    if slot is None or not slot.get("strict"):
        return None
    colour = colour_key(slot.get("color"))
    if colour is None:
        return None
    idx = slot.get("tray_info_idx") or ""
    if idx in generic_family_ids():
        idx = ""  # a generic preset names no variant, as a spool of a generic family has none
    if not await stock.none_left(db, slot.get("type") or "", f"#{colour}", idx):
        return None
    return OutOfStock(slot_id, slot.get("type") or "", f"#{colour}", idx)
